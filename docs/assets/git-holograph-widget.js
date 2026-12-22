/**
 * git-holograph-widget.js - Zero-dependency drop-in web colophon & replay widget.
 *
 * Usage (any webpage):
 *   <div data-git-holograph="path/to/essay.proof.md"></div>
 *   <script src="git-holograph-widget.js"></script>
 *
 * Or simply include the <!-- proof-of-composition/0.2-pq { ... } --> comment
 * anywhere in your page HTML alongside <div data-git-holograph></div>.
 */
(function () {
  const SPEC = "proof-of-composition/0.2-pq";

  function b64ToBytes(b64) {
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return arr;
  }

  async function zlibDecompress(b64) {
    const raw = b64ToBytes(b64);
    const ds = new DecompressionStream("deflate");
    const writer = ds.writable.getWriter();
    writer.write(raw);
    writer.close();
    const buf = await new Response(ds.readable).arrayBuffer();
    return JSON.parse(new TextDecoder().decode(buf));
  }

  function canonicalJson(obj) {
    if (Array.isArray(obj)) return "[" + obj.map(canonicalJson).join(",") + "]";
    if (obj && typeof obj === "object") {
      const keys = Object.keys(obj).sort();
      return "{" + keys.map((k) => JSON.stringify(k) + ":" + canonicalJson(obj[k])).join(",") + "}";
    }
    return JSON.stringify(obj);
  }

  async function verifyEcdsa(colophon) {
    try {
      const pem = colophon.pubkey
        .replace(/-----BEGIN PUBLIC KEY-----/g, "")
        .replace(/-----END PUBLIC KEY-----/g, "")
        .replace(/\s+/g, "");
      const key = await crypto.subtle.importKey(
        "spki",
        b64ToBytes(pem),
        { name: "ECDSA", namedCurve: "P-256" },
        false,
        ["verify"]
      );
      const payload = {
        attestation: colophon.attestation,
        author: colophon.author,
        chain_root: colophon.chain_root,
        created_at: colophon.created_at,
        file: colophon.file,
        seismograph: colophon.seismograph,
        stats: colophon.stats,
        text_sha256: colophon.text_sha256,
        version: colophon.version,
      };
      if (colophon.platform_attest) {
        payload.platform_attest = colophon.platform_attest;
      }
      if (colophon.session_start) {
        payload.session_start = colophon.session_start;
      }
      if (colophon.tsa_anchors && colophon.tsa_anchors.length) {
        payload.tsa_anchors = colophon.tsa_anchors;
      }
      const data = new TextEncoder().encode(canonicalJson(payload));
      // Convert DER signature to IEEE P1363 (r||s 64 bytes) for WebCrypto
      const der = b64ToBytes(colophon.signature);
      let idx = 2; // skip 0x30 len
      const rLen = der[idx + 1];
      const rBytes = der.slice(idx + 2, idx + 2 + rLen);
      idx += 2 + rLen;
      const sLen = der[idx + 1];
      const sBytes = der.slice(idx + 2, idx + 2 + sLen);
      const sig = new Uint8Array(64);
      sig.set(rBytes.slice(-32), 32 - Math.min(32, rBytes.length));
      sig.set(sBytes.slice(-32), 64 - Math.min(32, sBytes.length));
      return await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, sig, data);
    } catch {
      return false;
    }
  }

  function findEmbeddedColophon() {
    const walker = document.createTreeWalker(document, NodeFilter.SHOW_COMMENT);
    let node;
    while ((node = walker.nextNode())) {
      const val = node.nodeValue || "";
      if (val.trim().startsWith(SPEC)) {
        const jsonStr = val.trim().slice(SPEC.length).trim();
        return JSON.parse(jsonStr);
      }
    }
    return null;
  }

  async function sha256Hex(str) {
    const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(str));
    return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, "0")).join("");
  }

  async function computeFingerprint(pubkeyPem, pqPubkeyStr) {
    try {
      const pemBytes = new TextEncoder().encode((pubkeyPem || "").trim());
      const pqB64 = (pqPubkeyStr || "").includes(":") ? pqPubkeyStr.split(":").slice(1).join(":") : (pqPubkeyStr || "");
      const pqBytes = pqB64 ? b64ToBytes(pqB64) : new Uint8Array(0);
      const combined = new Uint8Array(pemBytes.length + pqBytes.length);
      combined.set(pemBytes, 0);
      combined.set(pqBytes, pemBytes.length);
      const buf = await crypto.subtle.digest("SHA-256", combined);
      const h = Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, "0")).join("");
      return `${h.slice(0, 4)}-${h.slice(4, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}`;
    } catch {
      return "";
    }
  }

  async function renderWidget(host, colophon, textPart) {
    const shadow = host.attachShadow({ mode: "open" });
    const sigOk = await verifyEcdsa(colophon);
    const textOk = textPart !== null ? (await sha256Hex(textPart)) === colophon.text_sha256 : true;
    const computedFp = await computeFingerprint(colophon.pubkey, colophon.pq_pubkey);
    const fpOk = !colophon.fingerprint || computedFp === colophon.fingerprint;
    const ok = sigOk && textOk && fpOk;
    const seismo = colophon.seismograph ? await zlibDecompress(colophon.seismograph) : [];
    const events = colophon.events_gz ? await zlibDecompress(colophon.events_gz) : [];
    const s = colophon.stats || {};
    const secs = ((s.duration_ms || 0) / 1000).toFixed(1);
    const dwell = s.median_dwell_ms ? ` · ${s.median_dwell_ms}ms dwell` : "";
    const drand = (s.drand_start_round && s.drand_end_round && s.drand_end_round !== s.drand_start_round)
      ? ` · drand#${s.drand_start_round}..${s.drand_end_round}`
      : (s.drand_start_round ? ` · drand#${s.drand_start_round}` : "");

    shadow.innerHTML = `
      <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: "Helvetica Neue", Helvetica, sans-serif; border-radius: 0; }
        .box { background: var(--surface, #181818); color: var(--ink, #f0f0f0); border: 1px solid var(--border, #4a4a4a); padding: 12px 14px; display: flex; flex-direction: column; gap: 10px; }
        .row { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; font-size: 11px; color: var(--ink-2, #a8a8a8); }
        .row strong { color: var(--ink, #f0f0f0); font-weight: 500; }
        canvas { width: 100%; height: 40px; background: var(--bg, #111111); border: 1px solid var(--rule, #333333); display: block; }
        .bar { display: flex; align-items: center; gap: 10px; font-size: 11px; color: var(--ink-2, #a8a8a8); }
        input[type="range"] { flex: 1; -webkit-appearance: none; appearance: none; height: 1px; background: var(--border, #4a4a4a); outline: none; cursor: pointer; }
        input[type="range"]::-webkit-slider-thumb { -webkit-appearance: none; width: 10px; height: 14px; background: var(--ink, #f0f0f0); border: none; border-radius: 0; }
        input[type="range"]::-moz-range-thumb { width: 10px; height: 14px; background: var(--ink, #f0f0f0); border: none; border-radius: 0; }
        .replay { display: none; background: var(--bg, #111111); border: 1px solid var(--rule, #333333); padding: 10px 12px; font-size: 13px; line-height: 1.55; white-space: pre-wrap; color: var(--ink, #d4d4d4); max-height: 200px; overflow-y: auto; }
        .replay.open { display: block; }
      </style>
      <div class="box">
        <div class="row">
          <span><strong>${s.keystrokes || 0}</strong> keystrokes · <strong>${s.deletions || 0}</strong> deletions · <strong>${s.pastes || 0}</strong> pastes${dwell} · <strong>${secs}s</strong></span>
          <span>${(colophon.commit || "").slice(0, 8)} · fp:${computedFp}${drand} · ${ok ? "verified" : "invalid"}</span>
        </div>
        <canvas width="640" height="40"></canvas>
        ${events.length ? `<div class="bar"><span>Replay</span><input type="range" min="0" max="${events.length}" value="${events.length}" /></div><div class="replay"></div>` : ""}
      </div>
    `;

    const canvas = shadow.querySelector("canvas");
    function drawCanvas() {
      const cs = getComputedStyle(host);
      const cBg = cs.getPropertyValue("--bg").trim() || "#111111";
      const cRule = cs.getPropertyValue("--rule").trim() || cs.getPropertyValue("--border").trim() || "#333333";
      const cInk = cs.getPropertyValue("--ink").trim() || "#eeeeee";
      const cMuted = cs.getPropertyValue("--ink-2").trim() || "#888888";
      const ctx = canvas.getContext("2d");
      const w = canvas.width, h = canvas.height, mid = h / 2;
      ctx.fillStyle = cBg;
      ctx.fillRect(0, 0, w, h);
      ctx.strokeStyle = cRule;
      ctx.beginPath(); ctx.moveTo(0, mid); ctx.lineTo(w, mid); ctx.stroke();

      const totalDt = seismo.reduce((a, b) => a + Math.min(b[0], 3000), 0) || 1;
      let acc = 0;
      for (const [dt, op] of seismo) {
        acc += Math.min(dt, 3000);
        const x = (acc / totalDt) * (w - 8) + 4;
        if (op === 1) {
          ctx.strokeStyle = cInk;
          ctx.beginPath(); ctx.moveTo(x, mid); ctx.lineTo(x, mid - 12); ctx.stroke();
        } else if (op === -1) {
          ctx.strokeStyle = cMuted;
          ctx.beginPath(); ctx.moveTo(x, mid); ctx.lineTo(x, mid + 12); ctx.stroke();
        } else if (op === 2) {
          ctx.fillStyle = cInk;
          ctx.fillRect(x - 2, 4, 4, h - 8);
        }
      }
    }
    drawCanvas();
    new MutationObserver(drawCanvas).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    if (window.matchMedia) {
      window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", drawCanvas);
    }

    const range = shadow.querySelector('input[type="range"]');
    const replayEl = shadow.querySelector(".replay");
    if (range && replayEl) {
      range.addEventListener("input", () => {
        replayEl.classList.add("open");
        const n = parseInt(range.value, 10);
        let buf = "";
        for (let i = 0; i < n && i < events.length; i++) {
          const ev = events[i];
          if (ev.op === "ins" || ev.op === "paste") buf = buf.slice(0, ev.pos) + (ev.text || "") + buf.slice(ev.pos);
          else if (ev.op === "del") buf = buf.slice(0, ev.pos) + buf.slice(ev.pos + (ev.len || 1));
          else if (ev.op === "ext") buf = buf.slice(0, ev.pos) + (ev.text || "") + buf.slice(ev.pos + (ev.del_len || 0));
        }
        replayEl.textContent = buf;
      });
    }
  }

  async function init() {
    const hosts = document.querySelectorAll("[data-git-holograph]");
    for (const host of hosts) {
      const src = host.getAttribute("data-git-holograph");
      let colophon = null;
      let textPart = null;
      if (src) {
        const txt = await fetch(src).then((r) => r.text());
        const marker = `\n\n---\n<!-- ${SPEC}\n`;
        if (txt.includes(marker)) {
          const parts = txt.split(marker);
          textPart = parts[0];
          colophon = JSON.parse(parts[1].split("\n-->")[0].trim());
        }
      } else {
        colophon = findEmbeddedColophon();
      }
      if (colophon) await renderWidget(host, colophon, textPart);
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
