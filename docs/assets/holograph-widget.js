/**
 * holograph-widget.js - Zero-dependency Holograph-Norm-v1, Holograph-Merkle-v1,
 * Holograph-Sign-v1 (Ed25519 WebCrypto), and Shadow DOM verification widget.
 *
 * Discovery modes:
 *   1. <div data-holograph="./essay.proof.md"></div>
 *   2. <div data-holograph></div> alongside <!-- holograph-proof-v1 { ... } -->
 *   3. <link rel="holograph-proof" href="./essay.proof.md"> (auto-attaches after <article>)
 *   4. Static verifier hash URL: #article=<encoded-url>&proof=<encoded-url>
 */
(function (root) {
  "use strict";

  const SPEC = "holograph-proof-v1";
  const NORM_VERSION = "Holograph-Norm-v1";
  const SIGN_PREIMAGE_VERSION = "Holograph-Sign-v1";

  const IGNORED_TAGS = new Set([
    "SCRIPT", "STYLE", "NAV", "FOOTER", "ASIDE", "FIGCAPTION",
    "IMG", "SVG", "HR", "NOSCRIPT", "TEMPLATE"
  ]);
  const BLOCK_TAGS = new Set([
    "P", "H1", "H2", "H3", "H4", "H5", "H6",
    "LI", "BLOCKQUOTE", "PRE", "UL", "OL",
    "DIV", "SECTION", "ARTICLE", "HEADER", "MAIN", "FIGURE"
  ]);
  const WHITESPACE_CODES = new Set([
    0x0009, 0x000a, 0x000b, 0x000c, 0x000d,
    0x0020, 0x0085, 0x1680, 0x2028, 0x2029
  ]);
  const DELETE_CODES = new Set([0x00ad, 0x200b, 0x2060, 0xfeff]);
  const SINGLE_QUOTES = new Set([0x2018, 0x2019, 0x201a, 0x201b, 0x2032]);
  const DOUBLE_QUOTES = new Set([0x201c, 0x201d, 0x201e, 0x201f, 0x2033, 0x00ab, 0x00bb]);
  const DASH_CODES = new Set([0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212]);

  const utf8Encoder = new TextEncoder();

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function stripYamlFrontmatter(md) {
    let rest = null;
    if (md.startsWith("---\r\n")) rest = md.slice(5);
    else if (md.startsWith("---\n")) rest = md.slice(4);
    else return md;
    const lines = rest.split(/\r?\n/);
    let offset = 0;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const nlLen = rest.slice(offset + line.length, offset + line.length + 2).startsWith("\r\n") ? 2 : 1;
      offset += line.length + nlLen;
      if (line === "---" || line === "...") {
        return rest.slice(offset);
      }
    }
    return md;
  }

  /**
   * Lightweight Markdown block extractor for client-side .proof.md fallback
   * (strips YAML frontmatter, images, link URLs, code fences, and inline markers).
   */
  function extractBlocksFromMarkdown(md) {
    const clean = stripYamlFrontmatter(String(md || "")).replace(/\r\n/g, "\n");
    const lines = clean.split("\n");
    const blocks = [];
    let buf = [];
    let inFence = false;
    let fenceBuf = [];

    function flushBuf() {
      if (!buf.length) return;
      let s = buf.join(" ");
      // Drop images ![alt](url)
      s = s.replace(/!\[[^\]]*\]\([^)]*\)/g, "");
      // Keep link visible text [label](url) -> label
      s = s.replace(/\[([^\]]+)\]\([^)]*\)/g, "$1");
      // Strip inline <br> -> space, inline HTML tags, and markdown emphasis/backticks
      s = s.replace(/<br\s*\/?>/gi, " ");
      s = s.replace(/`([^`]+)`/g, "$1");
      s = s.replace(/(\*\*|__|~~|\*|_)/g, "");
      const norm = normalizeBlock(s);
      if (norm) blocks.push(norm);
      buf = [];
    }

    for (let i = 0; i < lines.length; i++) {
      const rawLine = lines[i];
      const trimmed = rawLine.trim();
      if (inFence) {
        if (/^(`{3,}|~{3,})\s*$/.test(trimmed)) {
          const norm = normalizeBlock(fenceBuf.join(" "));
          if (norm) blocks.push(norm);
          fenceBuf = [];
          inFence = false;
        } else {
          fenceBuf.push(rawLine);
        }
        continue;
      }
      if (/^(`{3,}|~{3,})/.test(trimmed)) {
        flushBuf();
        inFence = true;
        fenceBuf = [];
        continue;
      }
      if (trimmed === "" || /^([-*_])\1{2,}$/.test(trimmed)) {
        flushBuf();
        continue;
      }
      if (/^#{1,6}\s+/.test(trimmed)) {
        flushBuf();
        buf.push(trimmed.replace(/^#{1,6}\s+/, ""));
        flushBuf();
        continue;
      }
      if (/^\s*[-*+]\s+/.test(rawLine) || /^\s*\d+\.\s+/.test(rawLine)) {
        flushBuf();
        buf.push(rawLine.replace(/^\s*(?:[-*+]|\d+\.)\s+/, ""));
        continue;
      }
      if (/^\s*>\s?/.test(rawLine)) {
        const inner = rawLine.replace(/^\s*>\s?/, "");
        if (inner.trim() === "") flushBuf();
        else buf.push(inner);
        continue;
      }
      buf.push(trimmed);
    }
    flushBuf();
    return blocks;
  }

  function toHex(bytes) {
    let out = "";
    for (let i = 0; i < bytes.length; i++) {
      out += bytes[i].toString(16).padStart(2, "0");
    }
    return out;
  }

  function fromHex(hex) {
    const out = new Uint8Array(hex.length / 2);
    for (let i = 0; i < out.length; i++) {
      out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
    }
    return out;
  }

  function b64ToBytes(b64) {
    if (typeof Buffer !== "undefined") {
      return new Uint8Array(Buffer.from(b64, "base64"));
    }
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function bytesToB64(bytes) {
    if (typeof Buffer !== "undefined") {
      return Buffer.from(bytes).toString("base64");
    }
    let bin = "";
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
  }

  function getSubtle() {
    if (typeof crypto !== "undefined" && crypto.subtle) return crypto.subtle;
    throw new Error("WebCrypto crypto.subtle is unavailable");
  }

  async function sha256Bytes(bytes) {
    const buf = await getSubtle().digest("SHA-256", bytes);
    return new Uint8Array(buf);
  }

  async function sha256Hex(str) {
    return toHex(await sha256Bytes(utf8Encoder.encode(str)));
  }

  /**
   * Holograph-Norm-v1 per-block normalization (exact order):
   * 1. NFKC
   * 2. Delete ONLY U+00AD, U+200B, U+2060, U+FEFF (preserve U+200C / U+200D)
   * 3. Fold typographic punctuation to ASCII
   * 4. Map explicit 10-code-point whitespace set to U+0020, collapse runs, trim
   */
  function normalizeBlock(input) {
    const nfkc = String(input || "").normalize("NFKC");
    let out = "";
    let prevSpace = false;

    for (const ch of nfkc) {
      const cp = ch.codePointAt(0);
      if (DELETE_CODES.has(cp)) continue;

      let mapped = ch;
      if (SINGLE_QUOTES.has(cp)) mapped = "'";
      else if (DOUBLE_QUOTES.has(cp)) mapped = '"';
      else if (DASH_CODES.has(cp)) mapped = "-";
      else if (WHITESPACE_CODES.has(cp)) mapped = " ";

      if (mapped === " ") {
        if (out.length > 0 && !prevSpace) {
          out += " ";
          prevSpace = true;
        }
      } else {
        out += mapped;
        prevSpace = false;
      }
    }

    if (out.endsWith(" ")) out = out.slice(0, -1);
    return out;
  }

  /**
   * Extract ordered normalized text blocks from a DOM subtree (never uses innerText).
   * Returns array of { text, element }.
   */
  function extractBlocksFromDom(rootNode) {
    const blocks = [];
    let buf = "";
    let currentEl = null;

    function flush() {
      if (buf.length > 0) {
        const norm = normalizeBlock(buf);
        if (norm.length > 0) {
          blocks.push({ text: norm, element: currentEl });
        }
        buf = "";
      }
      currentEl = null;
    }

    function walk(node, activeBlockEl) {
      if (!node) return;
      if (node.nodeType === 3) {
        if (!currentEl && activeBlockEl) currentEl = activeBlockEl;
        buf += node.nodeValue || "";
        return;
      }
      if (node.nodeType === 8) return;
      if (node.nodeType === 9 || node.nodeType === 11) {
        const kids = node.childNodes || [];
        for (let i = 0; i < kids.length; i++) walk(kids[i], activeBlockEl);
        return;
      }
      if (node.nodeType !== 1) return;

      const tag = (node.tagName || "").toUpperCase();
      if (IGNORED_TAGS.has(tag)) return;
      if (node.hasAttribute && (node.hasAttribute("data-holograph") || node.hasAttribute("data-git-holograph"))) return;
      if (tag === "BR") {
        buf += " ";
        return;
      }

      const isBlock = BLOCK_TAGS.has(tag);
      if (isBlock) {
        flush();
        const kids = node.childNodes || [];
        for (let i = 0; i < kids.length; i++) {
          walk(kids[i], node);
        }
        flush();
      } else {
        const kids = node.childNodes || [];
        for (let i = 0; i < kids.length; i++) {
          walk(kids[i], activeBlockEl);
        }
      }
    }

    walk(rootNode, null);
    flush();
    return blocks;
  }

  async function leafHash(blockText) {
    const textBytes = utf8Encoder.encode(blockText);
    const data = new Uint8Array(1 + textBytes.length);
    data[0] = 0x00;
    data.set(textBytes, 1);
    return sha256Bytes(data);
  }

  async function nodeHash(leftBytes, rightBytes) {
    const data = new Uint8Array(1 + 32 + 32);
    data[0] = 0x01;
    data.set(leftBytes, 1);
    data.set(rightBytes, 33);
    return sha256Bytes(data);
  }

  async function merkleTreeHash(leaves) {
    const n = leaves.length;
    if (n === 0) return sha256Bytes(new Uint8Array(0));
    if (n === 1) return leaves[0];
    let k = 1;
    while ((k << 1) < n) k <<= 1;
    const left = await merkleTreeHash(leaves.slice(0, k));
    const right = await merkleTreeHash(leaves.slice(k));
    return nodeHash(left, right);
  }

  async function digestBlocks(blockStrings) {
    const joined = blockStrings.join("\n");
    const canonicalSha256 = toHex(await sha256Bytes(utf8Encoder.encode(joined)));
    const leaves = [];
    const blockHashes = [];
    for (let i = 0; i < blockStrings.length; i++) {
      const lh = await leafHash(blockStrings[i]);
      leaves.push(lh);
      blockHashes.push(toHex(lh));
    }
    const merkleRoot = toHex(await merkleTreeHash(leaves));
    return {
      blocks: blockStrings,
      canonical_sha256: canonicalSha256,
      merkle_root: merkleRoot,
      block_hashes: blockHashes
    };
  }

  function signingPreimage(fields) {
    const df = fields.drand_first != null ? String(fields.drand_first) : "none";
    const dl = fields.drand_last != null ? String(fields.drand_last) : "none";
    return (
      "holograph-sign-v1\n" +
      "raw=" + fields.raw_sha256 + "\n" +
      "norm=" + NORM_VERSION + "\n" +
      "canonical=" + fields.canonical_sha256 + "\n" +
      "merkle=" + fields.merkle_root + "\n" +
      "blocks=" + fields.block_count + "\n" +
      "chain=" + fields.chain_hash + "\n" +
      "drand_first=" + df + "\n" +
      "drand_last=" + dl + "\n" +
      "sealed=" + fields.sealed_utc
    );
  }

  async function computePubkeyId(pubkeyEd25519B64) {
    const raw = b64ToBytes(pubkeyEd25519B64);
    if (raw.length !== 32) throw new Error("Ed25519 pubkey must be 32 bytes");
    return "sha256:" + toHex(await sha256Bytes(raw));
  }

  async function verifyEd25519Proof(proof) {
    try {
      const pubRaw = b64ToBytes(proof.author.pubkey_ed25519);
      if (pubRaw.length !== 32) {
        return { sig_ok: false, pubkey_id_ok: false, merkle_ok: false, drand_monotonic: false };
      }
      const computedId = "sha256:" + toHex(await sha256Bytes(pubRaw));
      const pubkeyIdOk = computedId === proof.author.pubkey_id;

      const bh = (proof.content && proof.content.block_hashes) || [];
      const leaves = bh.map(fromHex);
      const recomputedMerkle = toHex(await merkleTreeHash(leaves));
      const merkleOk = bh.length === proof.content.block_count && recomputedMerkle === proof.content.merkle_root;

      const cps = (proof.process && proof.process.checkpoints) || [];
      const lastChain = cps.length ? cps[cps.length - 1].chain_hash : "";
      let drandFirst = null;
      let drandFirstRand = null;
      let drandLast = null;
      let drandLastRand = null;
      let drandMonotonic = true;
      let checkpointsOrdered = true;
      let prevSeq = null;
      let prevTs = null;
      const sealedMs = proof.process && proof.process.sealed_utc ? Date.parse(proof.process.sealed_utc) : NaN;
      let tsaStructOk = true;
      let anchoredCount = 0;
      for (const cp of cps) {
        if (prevSeq !== null && cp.seq <= prevSeq) checkpointsOrdered = false;
        prevSeq = cp.seq;
        if (cp.ts_utc) {
          const ms = Date.parse(cp.ts_utc);
          if (!Number.isNaN(ms)) {
            if (prevTs !== null && ms < prevTs) checkpointsOrdered = false;
            if (!Number.isNaN(sealedMs) && ms > sealedMs + 5000) checkpointsOrdered = false;
            prevTs = ms;
          }
        }
        let hasAnchor = false;
        if (cp.drand_round != null) {
          hasAnchor = true;
          if (drandLast != null && cp.drand_round < drandLast) drandMonotonic = false;
          if (drandFirst == null) {
            drandFirst = cp.drand_round;
            drandFirstRand = cp.drand_randomness || "";
          }
          drandLast = cp.drand_round;
          drandLastRand = cp.drand_randomness || "";
        }
        if (cp.rfc3161_tsr_b64) {
          hasAnchor = true;
          try {
            const der = b64ToBytes(cp.rfc3161_tsr_b64);
            if (der.length < 200 || der[0] !== 0x30) tsaStructOk = false;
          } catch {
            tsaStructOk = false;
          }
        }
        if (hasAnchor) anchoredCount++;
      }

      const preimage = signingPreimage({
        raw_sha256: proof.content.raw_sha256,
        canonical_sha256: proof.content.canonical_sha256,
        merkle_root: proof.content.merkle_root,
        block_count: proof.content.block_count,
        chain_hash: lastChain,
        drand_first: drandFirst,
        drand_last: drandLast,
        sealed_utc: proof.process.sealed_utc
      });

      let sigOk = false;
      let ed25519Unsupported = false;
      try {
        const key = await getSubtle().importKey(
          "raw",
          pubRaw,
          { name: "Ed25519" },
          false,
          ["verify"]
        );
        const sigBytes = b64ToBytes(proof.signature.sig_b64);
        sigOk = await getSubtle().verify(
          { name: "Ed25519" },
          key,
          sigBytes,
          utf8Encoder.encode(preimage)
        );
      } catch (err) {
        if (err && (err.name === "NotSupportedError" || String(err).includes("Unrecognized algorithm"))) {
          ed25519Unsupported = true;
        }
      }
      return {
        sig_ok: sigOk,
        ed25519_unsupported: ed25519Unsupported,
        pubkey_id_ok: pubkeyIdOk,
        computed_pubkey_id: computedId,
        merkle_ok: merkleOk,
        drand_monotonic: drandMonotonic,
        checkpoints_ordered: checkpointsOrdered,
        tsa_struct_ok: tsaStructOk,
        drand_first: drandFirst,
        drand_first_rand: drandFirstRand,
        drand_last: drandLast,
        drand_last_rand: drandLastRand,
        anchored_count: anchoredCount,
        total_checkpoints: cps.length
      };
    } catch {
      return { sig_ok: false, ed25519_unsupported: false, pubkey_id_ok: false, merkle_ok: false, drand_monotonic: false, checkpoints_ordered: false };
    }
  }

  function formatSpan(secs) {
    const s = Math.max(0, Math.round(secs || 0));
    if (s >= 3600) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
    if (s >= 60) return `${Math.floor(s / 60)}m`;
    return `${s}s`;
  }

  async function verifyDrandOnline(cryptoRes, customFetch) {
    const fetchFn = customFetch || (typeof fetch === "function" ? fetch : null);
    if (!fetchFn || cryptoRes.drand_first == null) return null;
    const toCheck = [[cryptoRes.drand_first, cryptoRes.drand_first_rand]];
    if (cryptoRes.drand_last != null && cryptoRes.drand_last !== cryptoRes.drand_first) {
      toCheck.push([cryptoRes.drand_last, cryptoRes.drand_last_rand]);
    }
    try {
      for (const [round, expectedRand] of toCheck) {
        const resp = await fetchFn(`https://api.drand.sh/public/${round}`);
        if (!resp.ok) return false;
        const data = await resp.json();
        if (data.round !== round || data.randomness !== expectedRand) return false;
      }
      return true;
    } catch {
      return null; // offline or unreachable
    }
  }

  function analyzeProcess(proof, cryptoRes, drandVerified) {
    const cps = (proof.process && proof.process.checkpoints) || [];
    const total = cps.length;
    const anchored = cryptoRes.anchored_count || 0;

    if (drandVerified === false || cryptoRes.tsa_struct_ok === false || cryptoRes.checkpoints_ordered === false) {
      return { pill: "Forged Time Anchor", singleShot: false, bulkInsert: false, timeForged: true };
    }

    // Derive UTC span from signed drand_first..drand_last (30s period) rather than unsigned elapsed_secs
    const drandSpanSecs = (cryptoRes.drand_first != null && cryptoRes.drand_last != null && cryptoRes.drand_last >= cryptoRes.drand_first)
      ? (cryptoRes.drand_last - cryptoRes.drand_first) * 30
      : null;

    let derivedOfflineSecs = (proof.process && proof.process.elapsed_secs) || 0;
    if (cps.length >= 2 && cps[0].ts_utc && cps[cps.length - 1].ts_utc) {
      const t0 = Date.parse(cps[0].ts_utc);
      const t1 = Date.parse(cps[cps.length - 1].ts_utc);
      if (!Number.isNaN(t0) && !Number.isNaN(t1)) {
        derivedOfflineSecs = Math.max(0, Math.round((t1 - t0) / 1000));
      }
    }
    const effectiveElapsed = drandSpanSecs != null ? drandSpanSecs : derivedOfflineSecs;

    const singleShot = total <= 1 || (total <= 2 && effectiveElapsed < 10 && anchored === 0);
    const totalAdded = cps.reduce((acc, c) => acc + (c.delta_added || 0), 0);
    const maxLaterAdd = cps.slice(1).reduce((m, c) => Math.max(m, c.delta_added || 0), 0);
    const bulkInsert = !singleShot && totalAdded >= 200 && maxLaterAdd > totalAdded * 0.6;

    const spanStr = formatSpan(effectiveElapsed);
    let pill;
    if (singleShot) {
      pill = `Single-shot · ${spanStr}`;
    } else if (!anchored) {
      pill = `Offline · ${spanStr} (${total} saves${bulkInsert ? ", bulk insert" : ""})`;
    } else if (cryptoRes.drand_first != null && drandVerified === null) {
      pill = `UTC Claim · ${spanStr} (unverified offline)`;
    } else {
      const notes = [`${total} saves`];
      if (anchored < total) notes.push("offline gap");
      if (bulkInsert) notes.push("bulk insert");
      pill = `UTC Sandwich · ${spanStr} (${notes.join(", ")})`;
    }
    return { pill, singleShot, bulkInsert, timeForged: false };
  }

  /**
   * Graceful verification degradation:
   * 1. Exact raw_sha256 match (when rawText provided)
   * 2. Canonical Match via Holograph-Norm-v1
   * 3. Partial Match (X/Y paragraphs) via Holograph-Merkle-v1 leaf set + modified element list
   */
  async function verifyDocument(proof, opts) {
    const o = opts || {};
    const cryptoRes = await verifyEd25519Proof(proof);
    const cryptoOk = !!(cryptoRes.sig_ok && cryptoRes.pubkey_id_ok && cryptoRes.merkle_ok && cryptoRes.drand_monotonic && cryptoRes.checkpoints_ordered);

    let contentLevel = "verified_proof";
    let contentPill = "Proof Intact";
    let matchedBlocks = proof.content.block_count || 0;
    let totalBlocks = proof.content.block_count || 0;
    const modifiedElements = [];
    const modifiedIndices = [];

    let rawMatched = false;
    if (typeof o.rawText === "string") {
      const rawHash = await sha256Hex(o.rawText);
      if (rawHash === proof.content.raw_sha256) {
        rawMatched = true;
        contentLevel = "exact";
        contentPill = "Exact Bytes";
      }
    }

    if (!rawMatched && (o.domRoot || Array.isArray(o.blocks) || typeof o.rawText === "string")) {
      const domBlocks = o.domRoot
        ? extractBlocksFromDom(o.domRoot)
        : Array.isArray(o.blocks)
          ? o.blocks.map((t) => ({ text: normalizeBlock(t), element: null })).filter((b) => b.text.length > 0)
          : extractBlocksFromMarkdown(o.rawText).map((t) => ({ text: t, element: null }));
      const digest = await digestBlocks(domBlocks.map((b) => b.text));

      if (digest.canonical_sha256 === proof.content.canonical_sha256) {
        contentLevel = "canonical";
        contentPill = "Canonical Match";
        matchedBlocks = totalBlocks;
      } else {
        const proofSet = new Set(proof.content.block_hashes || []);
        const domSet = new Set(digest.block_hashes);
        matchedBlocks = (proof.content.block_hashes || []).filter((h) => domSet.has(h)).length;
        for (let i = 0; i < digest.block_hashes.length; i++) {
          if (!proofSet.has(digest.block_hashes[i])) {
            modifiedIndices.push(i);
            if (domBlocks[i] && domBlocks[i].element) {
              modifiedElements.push(domBlocks[i].element);
            }
          }
        }
        if (matchedBlocks > 0) {
          contentLevel = "partial";
          contentPill = `Partial Match (${matchedBlocks}/${totalBlocks} paragraphs)`;
        } else {
          contentLevel = "mismatch";
          contentPill = "Content Mismatch";
        }
      }
    }

    const drandVerified = o.checkDrand === false
      ? true
      : await verifyDrandOnline(cryptoRes, o.fetch);
    const proc = analyzeProcess(proof, cryptoRes, drandVerified);
    const timePill = proc.pill;

    let verifiedDomain = null;
    if (cryptoOk && proof.author && proof.author.domain && o.checkDomain !== false && typeof fetch === "function") {
      try {
        const cleanDom = String(proof.author.domain).trim().replace(/^https?:\/\//, "").replace(/\/+$/, "");
        const r = await fetch(`https://${cleanDom}/.well-known/holograph.json`);
        if (r.ok) {
          const wk = await r.json();
          if (wk.pubkey_ed25519 === proof.author.pubkey_ed25519 && wk.pubkey_id === cryptoRes.computed_pubkey_id) {
            verifiedDomain = cleanDom;
          }
        }
      } catch {}
    }

    const identityPill = cryptoRes.ed25519_unsupported
      ? "Unsupported Browser (Ed25519)"
      : !cryptoOk
        ? "Invalid Signature"
        : (verifiedDomain ? `Signed by ${verifiedDomain}` : "Ed25519 Author Key");

    return {
      ok: cryptoOk && !proc.timeForged && (contentLevel === "exact" || contentLevel === "canonical" || contentLevel === "verified_proof"),
      crypto_ok: cryptoOk,
      drand_verified: drandVerified,
      time_forged: proc.timeForged,
      content_level: contentLevel,
      content_pill: contentPill,
      time_pill: timePill,
      single_shot: proc.singleShot,
      bulk_insert: proc.bulkInsert,
      identity_pill: identityPill,
      verified_domain: verifiedDomain,
      matched_blocks: matchedBlocks,
      total_blocks: totalBlocks,
      modified_indices: modifiedIndices,
      modified_elements: modifiedElements,
      crypto: cryptoRes
    };
  }

  function parseProofText(txt) {
    const trimmed = (txt || "").trim();
    if (trimmed.startsWith("{")) {
      return { rawText: null, proof: JSON.parse(trimmed) };
    }
    const lfMarker = `\n\n---\n<!-- ${SPEC}\n`;
    const crlfMarker = `\r\n\r\n---\r\n<!-- ${SPEC}\r\n`;
    let idx = txt.indexOf(lfMarker);
    let mLen = lfMarker.length;
    if (idx === -1) {
      idx = txt.indexOf(crlfMarker);
      mLen = crlfMarker.length;
    }
    if (idx !== -1) {
      const rawText = txt.slice(0, idx);
      const rest = txt.slice(idx + mLen);
      const jsonStr = rest.split("\r\n-->")[0].split("\n-->")[0].trim();
      return { rawText, proof: JSON.parse(jsonStr) };
    }
    return { rawText: txt, proof: null };
  }

  function parseHashVerifierParams(hashStr) {
    const h = (hashStr || "").replace(/^#/, "");
    if (!h) return null;
    const params = new URLSearchParams(h);
    const article = params.get("article");
    const proof = params.get("proof");
    if (!article && !proof) return null;
    return { article, proof };
  }

  function drawCheckpointSeismograph(canvas, hostEl, checkpoints) {
    const cs = getComputedStyle(hostEl);
    const cBg = cs.getPropertyValue("--bg").trim() || "#111111";
    const cRule = cs.getPropertyValue("--rule").trim() || cs.getPropertyValue("--border").trim() || "#333333";
    const cInk = cs.getPropertyValue("--ink").trim() || "#eeeeee";
    const cMuted = cs.getPropertyValue("--ink-2").trim() || "#888888";

    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    const mid = h / 2;
    ctx.fillStyle = cBg;
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = cRule;
    ctx.beginPath();
    ctx.moveTo(0, mid);
    ctx.lineTo(w, mid);
    ctx.stroke();

    const cps = checkpoints || [];
    if (!cps.length) return;

    const times = cps.map((c, idx) => (c.ts_utc ? Date.parse(c.ts_utc) : idx * 60000));
    const tMin = Math.min(...times);
    const tMax = Math.max(...times);
    const span = Math.max(tMax - tMin, 1);
    const maxDelta = Math.max(
      10,
      ...cps.map((c) => Math.max(c.delta_added || 0, c.delta_removed || 0))
    );

    for (let i = 0; i < cps.length; i++) {
      const cp = cps[i];
      const frac = cps.length === 1 ? 0.5 : (tMax > tMin ? (times[i] - tMin) / span : i / (cps.length - 1));
      const x = 8 + frac * (w - 16);
      const addH = Math.max(3, Math.round(((cp.delta_added || 0) / maxDelta) * (mid - 4)));
      const remH = cp.delta_removed ? Math.max(3, Math.round((cp.delta_removed / maxDelta) * (mid - 4))) : 0;

      // Upward bar for additions
      ctx.strokeStyle = cInk;
      ctx.lineWidth = (cp.drand_round || cp.rfc3161_tsr_b64) ? 2 : 1;
      ctx.beginPath();
      ctx.moveTo(x, mid);
      ctx.lineTo(x, mid - addH);
      ctx.stroke();

      // Downward bar for deletions/revisions
      if (remH > 0) {
        ctx.strokeStyle = cMuted;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, mid);
        ctx.lineTo(x, mid + remH);
        ctx.stroke();
      }

      // Square marker at top for UTC/drand anchored checkpoint
      if (cp.drand_round || cp.rfc3161_tsr_b64) {
        ctx.fillStyle = cInk;
        ctx.fillRect(x - 2, 2, 4, 4);
      }
    }
  }

  function highlightModifiedDomElements(elements) {
    for (const el of elements) {
      if (!el || !el.style) continue;
      el.setAttribute("data-holograph-modified", "true");
      el.style.borderLeft = "3px solid currentColor";
      el.style.paddingLeft = "10px";
      el.style.opacity = "0.85";
      el.title = "Modified after sealing (not present in signed Holograph-Merkle-v1 tree)";
    }
  }

  async function renderWidget(host, proof, opts) {
    const res = await verifyDocument(proof, opts);
    if (res.modified_elements.length && (opts && opts.highlightModified !== false)) {
      highlightModifiedDomElements(res.modified_elements);
    }

    const shadow = host.shadowRoot || host.attachShadow({ mode: "open" });
    const authorName = (proof.author && proof.author.name) || "author";
    const shortId = (res.crypto.computed_pubkey_id || "").replace("sha256:", "").slice(0, 16);
    const cps = (proof.process && proof.process.checkpoints) || [];
    const drandInfo = res.crypto.drand_first != null
      ? (res.crypto.drand_last && res.crypto.drand_last !== res.crypto.drand_first
          ? `drand#${res.crypto.drand_first}..${res.crypto.drand_last}`
          : `drand#${res.crypto.drand_first}`)
      : "";

    shadow.innerHTML = `
      <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: "Helvetica Neue", Helvetica, Arial, sans-serif; border-radius: 0; }
        .box { background: var(--surface, #181818); color: var(--ink, #eeeeee); border: 1px solid var(--border, #333333); padding: 12px 14px; display: flex; flex-direction: column; gap: 10px; }
        .box.warn { border-width: 2px; border-color: var(--ink, #eeeeee); }
        .pills { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
        .pill { font-size: 11px; padding: 2px 7px; border: 1px solid var(--border, #333333); background: var(--bg, #111111); color: var(--ink, #eeeeee); }
        .pill.strong { font-weight: 600; border-color: var(--ink, #eeeeee); }
        .spec-link { margin-left: auto; font-size: 11px; color: var(--ink-2, #888888); text-decoration: none; }
        .spec-link:hover { color: var(--ink, #eeeeee); text-decoration: underline; }
        .meta { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; font-size: 11px; color: var(--ink-2, #888888); }
        .meta strong { color: var(--ink, #eeeeee); font-weight: 500; }
        canvas { width: 100%; height: 42px; background: var(--bg, #111111); border: 1px solid var(--rule, #333333); display: block; }
      </style>
      <div class="box${res.ok ? "" : " warn"}">
        <div class="pills">
          <span class="pill strong">${escapeHtml(res.content_pill)}</span>
          <span class="pill${res.single_shot || res.bulk_insert || res.time_forged ? " strong" : ""}">${escapeHtml(res.time_pill)}</span>
          <span class="pill">${escapeHtml(res.identity_pill)}</span>
          <a class="spec-link" href="https://open-holograph.github.io/seal/" target="_blank" rel="noopener">holograph-proof-v1</a>
        </div>
        <canvas width="640" height="42"></canvas>
        <div class="meta">
          <span><strong>${escapeHtml(authorName)}</strong> · ${escapeHtml(shortId)} · ${cps.length} checkpoints · ${Number(proof.content.block_count) || 0} paragraphs</span>
          <span>${drandInfo ? escapeHtml(drandInfo) + " · " : ""}${escapeHtml(proof.process.sealed_utc)}</span>
        </div>
      </div>
    `;

    const canvas = shadow.querySelector("canvas");
    const redraw = () => drawCheckpointSeismograph(canvas, host, cps);
    redraw();
    if (typeof MutationObserver !== "undefined" && typeof document !== "undefined") {
      new MutationObserver(redraw).observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["data-theme"]
      });
    }
    if (typeof window !== "undefined" && window.matchMedia) {
      window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", redraw);
    }
    return res;
  }

  function findEmbeddedProofComment() {
    if (typeof document === "undefined") return null;
    const walker = document.createTreeWalker(document, NodeFilter.SHOW_COMMENT);
    let node;
    while ((node = walker.nextNode())) {
      const val = (node.nodeValue || "").trim();
      if (val.startsWith(SPEC)) {
        return JSON.parse(val.slice(SPEC.length).trim());
      }
    }
    return null;
  }

  async function initBrowser() {
    if (typeof document === "undefined") return;

    // 1. Explicit [data-holograph] (or legacy [data-git-holograph]) hosts
    const hosts = Array.from(document.querySelectorAll("[data-holograph], [data-git-holograph]"));
    for (const host of hosts) {
      const src = host.getAttribute("data-holograph") || host.getAttribute("data-git-holograph");
      const targetSel = host.getAttribute("data-target");
      const domRoot = targetSel ? document.querySelector(targetSel) : document.querySelector("article");
      let rawText = null;
      let proof = null;
      if (src) {
        const txt = await fetch(src).then((r) => r.text());
        const parsed = parseProofText(txt);
        rawText = parsed.rawText;
        proof = parsed.proof;
      } else {
        proof = findEmbeddedProofComment();
      }
      if (proof) {
        await renderWidget(host, proof, { rawText, domRoot });
      }
    }

    // 2. Auto-discovery via <link rel="holograph-proof" href="...">
    if (hosts.length === 0) {
      const linkEl = document.querySelector('link[rel="holograph-proof"][href]');
      if (linkEl) {
        try {
          const txt = await fetch(linkEl.getAttribute("href")).then((r) => r.text());
          const parsed = parseProofText(txt);
          if (parsed.proof) {
            const article = document.querySelector("article") || document.querySelector("main") || document.body;
            const host = document.createElement("div");
            host.setAttribute("data-holograph", "");
            host.style.marginTop = "24px";
            article.insertAdjacentElement("afterend", host);
            await renderWidget(host, parsed.proof, { rawText: parsed.rawText, domRoot: article });
          }
        } catch (e) {
          console.error("holograph auto-discovery failed:", e);
        }
      }
    }

    // 3. Static verifier URL hash mode: #article=<url>&proof=<url>
    const verifierHost = document.querySelector("[data-holograph-verifier]");
    if (verifierHost && !verifierHost.hasAttribute("data-holograph-manual") && typeof location !== "undefined") {
      const params = parseHashVerifierParams(location.hash);
      if (params && params.proof) {
        try {
          const proofTxt = await fetch(params.proof).then((r) => {
            if (!r.ok) throw new Error(`Proof HTTP ${r.status}`);
            return r.text();
          });
          const parsed = parseProofText(proofTxt);
          let domRoot = null;
          let articleCorsBlocked = false;
          if (params.article) {
            try {
              const artHtml = await fetch(params.article).then((r) => {
                if (!r.ok) throw new Error(`Article HTTP ${r.status}`);
                return r.text();
              });
              const doc = new DOMParser().parseFromString(artHtml, "text/html");
              domRoot = doc.querySelector("article") || doc.body;
            } catch {
              articleCorsBlocked = true;
            }
          }
          if (parsed.proof) {
            const widgetBox = document.createElement("div");
            verifierHost.innerHTML = "";
            verifierHost.appendChild(widgetBox);
            await renderWidget(widgetBox, parsed.proof, {
              rawText: domRoot ? null : parsed.rawText,
              domRoot,
              highlightModified: false
            });
            if (articleCorsBlocked) {
              const note = document.createElement("div");
              note.style.cssText = "margin-top:12px;border:1px solid #d4d4d4;padding:12px;font-family:inherit;font-size:12px;";
              note.innerHTML =
                `<div style="margin-bottom:8px;font-weight:500;">Article host blocked browser fetch (CORS). Paste the published text below to verify paragraphs against this proof:</div>` +
                `<textarea style="width:100%;min-height:110px;border:1px solid #d4d4d4;padding:8px;font:inherit;box-sizing:border-box;" placeholder="Paste article text here..."></textarea>`;
              const ta = note.querySelector("textarea");
              ta.addEventListener("input", () => {
                const val = ta.value;
                renderWidget(widgetBox, parsed.proof, {
                  rawText: val.trim() ? val : parsed.rawText,
                  highlightModified: false
                });
              });
              verifierHost.appendChild(note);
            }
          }
        } catch (e) {
          verifierHost.textContent = "Unable to fetch remote proof (check CORS or upload directly).";
        }
      }
    }
  }

  const HolographCore = {
    SPEC,
    NORM_VERSION,
    SIGN_PREIMAGE_VERSION,
    normalizeBlock,
    stripYamlFrontmatter,
    extractBlocksFromMarkdown,
    extractBlocksFromDom,
    escapeHtml,
    leafHash,
    nodeHash,
    merkleTreeHash,
    digestBlocks,
    signingPreimage,
    computePubkeyId,
    verifyEd25519Proof,
    verifyDocument,
    parseProofText,
    parseHashVerifierParams,
    drawCheckpointSeismograph,
    highlightModifiedDomElements,
    renderWidget,
    sha256Hex,
    sha256Bytes,
    toHex,
    fromHex,
    b64ToBytes,
    bytesToB64
  };

  root.HolographCore = HolographCore;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = HolographCore;
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", initBrowser);
    } else {
      initBrowser();
    }
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
