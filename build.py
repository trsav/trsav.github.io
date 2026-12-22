#!/usr/bin/env python3
"""
Quarto-free static site generator for sav.phd (trsav.github.io).
Supports .qmd, .md, and git-holograph .proof.md posts, generates docs/,
index.html, index.xml (RSS), and /verify/ (client-side .proof.md verifier).
"""

import datetime
import html
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import markdown
import yaml

ROOT = Path(__file__).resolve().parent
POSTS_DIR = ROOT / "posts"
DOCS_DIR = ROOT / "docs"
SITE_URL = "https://sav.phd"
SITE_TITLE = "sav.phd"
PROOF_SPEC = "proof-of-composition/0.2-pq"


def parse_frontmatter(raw: str) -> Tuple[Dict[str, Any], str]:
    if raw.startswith("---\n"):
        parts = raw.split("\n---\n", 1)
        if len(parts) == 2:
            fm = yaml.safe_load(parts[0][4:]) or {}
            return fm, parts[1]
    return {}, raw


def parse_date(val: Any) -> datetime.date:
    if isinstance(val, datetime.date):
        return val
    s = str(val or "").strip().strip('"').strip("'")
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return datetime.date(1970, 1, 1)


def extract_proof_comment(body: str) -> Tuple[str, Optional[str]]:
    marker = f"\n\n---\n<!-- {PROOF_SPEC}\n"
    if marker in body:
        text_part, rest = body.split(marker, 1)
        comment_body = rest.split("\n-->", 1)[0].strip()
        return text_part, f"<!-- {PROOF_SPEC}\n{comment_body}\n-->"
    return body, None


def render_md(body: str) -> str:
    # 1. Convert Quarto ::: {layout-ncol=N} blocks into CSS tile grids
    def repl_layout(m):
        ncol = m.group(1)
        inner = m.group(2).strip()
        inner_html = markdown.markdown(
            re.sub(r"(\!\[[^\]]*\]\([^)]+\))\{[^}]+\}", r"\1", inner),
            extensions=["fenced_code", "tables", "sane_lists"],
        )
        return f'\n<div class="tile-grid" style="grid-template-columns: repeat({ncol}, 1fr);">\n{inner_html}\n</div>\n'

    cleaned = re.sub(
        r":::\s*\{[^}]*layout-ncol=(\d+)[^}]*\}\s*\n(.*?)\n:::",
        repl_layout,
        body,
        flags=re.DOTALL,
    )

    # 2. Convert Quarto ::: column-margin / ::: {.column-margin} blocks into right-margin asides
    def repl_margin(m):
        inner = m.group(1).strip()
        inner_html = markdown.markdown(
            re.sub(r"(\!\[[^\]]*\]\([^)]+\))\{[^}]+\}", r"\1", inner),
            extensions=["fenced_code", "tables", "sane_lists", "smarty"],
        )
        return f'\n<aside class="sidenote margin-block">\n{inner_html}\n</aside>\n'

    cleaned = re.sub(
        r":::\s*\{?\.?column-margin\}?\s*\n(.*?)\n:::",
        repl_margin,
        cleaned,
        flags=re.DOTALL,
    )

    # 3. Convert ::: {.cleanbox} blocks
    def repl_cleanbox(m):
        inner_html = markdown.markdown(m.group(1).strip(), extensions=["sane_lists", "smarty"])
        return f'\n<div class="cleanbox">\n{inner_html}\n</div>\n'

    cleaned = re.sub(
        r":::\s*\{\.cleanbox\}\s*\n(.*?)\n:::",
        repl_cleanbox,
        cleaned,
        flags=re.DOTALL,
    )

    # 4. Convert Pandoc inline footnotes ^[text] (supporting nested [links](url)) into right-margin sidenotes
    inline_fn_counter = [0]

    def repl_inline_fn(m):
        inline_fn_counter[0] += 1
        num = inline_fn_counter[0]
        note_html = markdown.markdown(m.group(1).strip(), extensions=["smarty"])
        note_html = re.sub(r"^<p>(.*)</p>$", r"\1", note_html.strip(), flags=re.DOTALL)
        return f'<sup class="fn-num">{num}</sup><span class="sidenote"><span class="sidenote-num">{num}</span> {note_html}</span>'

    cleaned = re.sub(r"\^\[((?:[^\[\]]|\[[^\]]*\])*)\]", repl_inline_fn, cleaned)

    # 5. Strip remaining Quarto div fences & image attribute blocks
    cleaned = re.sub(r"^:::+.*$", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\)\s*\{[^}]*width=[^}]*\}", ")", cleaned)
    rendered = markdown.markdown(
        cleaned,
        extensions=["fenced_code", "tables", "footnotes", "sane_lists", "smarty"],
    )

    # Move footnotes into right-margin sidenotes
    fn_map: Dict[str, str] = {}
    fn_block = re.search(r'<div class="footnote">.*?</div>', rendered, flags=re.DOTALL)
    if fn_block:
        for m in re.finditer(r'<li id="fn:([^"]+)">(.*?)</li>', fn_block.group(0), flags=re.DOTALL):
            fid = m.group(1)
            ftxt = re.sub(r'<a class="footnote-backref"[^>]*>.*?</a>', "", m.group(2)).strip()
            ftxt = re.sub(r"^<p>(.*)</p>$", r"\1", ftxt, flags=re.DOTALL).strip()
            fn_map[fid] = ftxt
        rendered = rendered[: fn_block.start()] + rendered[fn_block.end() :]

    if fn_map:
        def repl_ref(m):
            fid = m.group(1)
            num = m.group(2)
            note = fn_map.get(fid, "")
            return f'<sup class="fn-num">{num}</sup><span class="sidenote"><span class="sidenote-num">{num}</span> {note}</span>'

        rendered = re.sub(
            r'<sup id="fnref:([^"]+)"><a class="footnote-ref"[^>]*>(\d+)</a></sup>',
            repl_ref,
            rendered,
        )
    return rendered


def page_shell(title: str, body_html: str, extra_head: str = "") -> str:
    full_title = f"{title} — {SITE_TITLE}" if title else SITE_TITLE
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{html.escape(full_title)}</title>
  <link rel="icon" href="/favicon.ico">
  <link rel="alternate" type="application/rss+xml" title="{SITE_TITLE}" href="/index.xml">
  <style>
    :root {{
      --bg: #f5f5f5;
      --surface: #ffffff;
      --surface-alt: #f5f5f5;
      --border: #d4d4d4;
      --rule: #d4d4d4;
      --ink: #111111;
      --ink-2: #666666;
      --ink-3: #666666;
    }}
    :root[data-theme="dark"] {{
      --bg: #111111;
      --surface: #191919;
      --surface-alt: #111111;
      --border: #333333;
      --rule: #333333;
      --ink: #eeeeee;
      --ink-2: #888888;
      --ink-3: #888888;
    }}
    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme="light"]) {{
        --bg: #111111;
        --surface: #191919;
        --surface-alt: #111111;
        --border: #333333;
        --rule: #333333;
        --ink: #eeeeee;
        --ink-2: #888888;
        --ink-3: #888888;
      }}
    }}
    * {{ box-sizing: border-box; border-radius: 0; }}
    body {{
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: "Helvetica Neue", Helvetica, Arial, -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 15px;
      line-height: 1.65;
      -webkit-font-smoothing: antialiased;
    }}
    header {{
      max-width: 980px;
      margin: 0 auto;
      padding: 18px 24px;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      border-left: 1px solid var(--border);
      border-right: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: baseline;
    }}
    header a {{ color: var(--ink); text-decoration: none; }}
    .brand {{ font-weight: 600; font-size: 16px; letter-spacing: -0.02em; }}
    nav {{ display: flex; gap: 16px; align-items: center; font-size: 12px; }}
    nav a {{ color: var(--ink-2); }}
    nav a:hover {{ color: var(--ink); text-decoration: underline; }}
    .theme-btn {{
      background: var(--surface-alt);
      color: var(--ink-2);
      border: 1px solid var(--border);
      padding: 2px 7px;
      font-size: 11px;
      cursor: pointer;
      font-family: inherit;
    }}
    .theme-btn:hover {{ color: var(--ink); border-color: var(--ink); }}
    main {{
      max-width: 980px;
      margin: 0 auto 48px auto;
      padding: 32px 300px 64px 24px;
      background: var(--surface);
      border-left: 1px solid var(--border);
      border-right: 1px solid var(--border);
      border-bottom: 1px solid var(--border);
      position: relative;
    }}
    h1 {{ font-size: 24px; font-weight: 500; line-height: 1.25; margin: 0 0 6px 0; letter-spacing: -0.02em; }}
    h2 {{ font-size: 17px; font-weight: 500; margin: 28px 0 10px 0; padding-top: 12px; border-top: 1px solid var(--rule); }}
    h3 {{ font-size: 15px; font-weight: 500; margin: 20px 0 8px 0; }}
    .subtitle {{ color: var(--ink-2); font-size: 15px; margin: 0 0 6px 0; }}
    .meta {{ color: var(--ink-3); font-size: 12px; margin: 0 0 24px 0; padding-bottom: 14px; border-bottom: 1px solid var(--rule); }}
    a {{ color: var(--ink); text-underline-offset: 2px; }}
    img {{ max-width: 100%; height: auto; display: block; margin: 16px auto; border: 1px solid var(--rule); }}
    .tile-grid {{
      display: grid;
      gap: 10px;
      margin: 18px 0;
      align-items: start;
    }}
    .tile-grid p {{ margin: 0; }}
    .tile-grid img {{ margin: 0; width: 100%; height: auto; }}
    pre {{ background: var(--surface-alt); border: 1px solid var(--border); padding: 10px 12px; overflow-x: auto; font-size: 12.5px; }}
    code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.88em; }}
    blockquote {{ border-left: 2px solid var(--ink); margin: 16px 0; padding: 2px 0 2px 14px; color: var(--ink-2); }}
    .fn-num {{ font-size: 10px; font-weight: 600; color: var(--ink-2); margin-left: 1px; }}
    .sidenote {{
      float: right;
      clear: right;
      margin-right: -276px;
      width: 248px;
      margin-top: 2px;
      margin-bottom: 12px;
      font-size: 12px;
      line-height: 1.45;
      color: var(--ink-2);
      border-left: 1px solid var(--border);
      padding-left: 10px;
    }}
    .sidenote-num {{ font-weight: 600; color: var(--ink); margin-right: 4px; }}
    .margin-block img {{ margin: 0 0 6px 0; }}
    .margin-block p {{ margin: 0; }}
    .cleanbox {{ background: var(--surface-alt); border: 1px solid var(--border); padding: 12px 14px; margin: 20px 0; font-size: 13.5px; color: var(--ink-2); }}
    .cleanbox p {{ margin: 0; }}
    .post-list {{ list-style: none; padding: 0; margin: 0; }}
    .post-list li {{
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 16px;
      padding: 9px 0;
      border-bottom: 1px solid var(--rule);
    }}
    .post-list a {{ text-decoration: none; font-weight: 500; }}
    .post-list a:hover {{ text-decoration: underline; }}
    .post-date {{ color: var(--ink-3); font-size: 12px; white-space: nowrap; font-variant-numeric: tabular-nums; }}
    .holograph-wrap {{ margin-top: 32px; }}
    @media (max-width: 860px) {{
      main {{ padding: 24px 18px 48px 18px; }}
      .sidenote {{
        float: none;
        display: block;
        width: auto;
        margin: 8px 0 12px 0;
        background: var(--surface-alt);
        padding: 8px 10px;
      }}
    }}
  </style>
  {extra_head}
</head>
<body>
  <header>
    <a class="brand" href="/">{SITE_TITLE}</a>
    <nav>
      <a href="/">Writing</a>
      <a href="/verify/">Verify</a>
      <a href="/index.xml">RSS</a>
      <button id="themeBtn" class="theme-btn" title="Cycle theme: System / Light / Dark">System</button>
    </nav>
  </header>
  <main>
    {body_html}
  </main>
  <script>
    (function() {{
      const modes = ["System", "Light", "Dark"];
      const btn = document.getElementById("themeBtn");
      function apply(m) {{
        const lower = m.toLowerCase();
        if (lower === "system") document.documentElement.removeAttribute("data-theme");
        else document.documentElement.setAttribute("data-theme", lower);
        btn.textContent = m;
        localStorage.setItem("sav-theme", m);
      }}
      const saved = localStorage.getItem("sav-theme") || "System";
      const norm = modes.find(x => x.toLowerCase() === saved.toLowerCase()) || "System";
      apply(norm);
      btn.addEventListener("click", () => {{
        const cur = btn.textContent;
        apply(modes[(modes.indexOf(cur) + 1) % modes.length]);
      }});
    }})();
  </script>
</body>
</html>
"""


def build_verify_page() -> str:
    body = """
    <h1>Verify</h1>
    <p class="subtitle" style="margin-bottom:20px;">Runs client-side. Files can be generated using <a href="https://github.com/trsav/git-holograph">git-holograph</a>, encoding proof-of-work for written text.</p>

    <div id="dropzone" style="border:1px solid var(--ink);background:var(--surface-alt);padding:24px 20px;text-align:center;cursor:pointer;margin-bottom:12px;">
      <div style="font-size:13px;font-weight:500;color:var(--ink);margin-bottom:4px;">Drop a .proof.md file here, or click to select</div>
      <div id="status" style="font-size:12px;color:var(--ink-2);">Verifies ECDSA-P256 signature and SHA-256 text hash</div>
      <input id="fileInput" type="file" accept=".md,.txt" style="display:none" />
    </div>

    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:6px;font-size:12px;">
      <input id="fpInput" type="text" placeholder="Optional: paste author fingerprint (e.g. 71b2-c021-6f5b-2f88)" style="flex:1;min-width:220px;background:var(--surface);color:var(--ink);border:1px solid var(--border);padding:5px 8px;font-size:12px;font-family:inherit;outline:none;" />
      <button id="keyUploadBtn" class="theme-btn" style="padding:5px 10px;font-size:12px;">Load key .json</button>
      <input id="keyFileInput" type="file" accept=".json" style="display:none" />
    </div>
    <div style="font-size:11px;color:var(--ink-2);margin-bottom:16px;">Authors get their fingerprint or <code>.json</code> key via the <strong>Key</strong> button in <code>git holograph serve</code> (or <code>git holograph pubkey</code>), for both software and hardware keys.</div>

    <div id="identityBadge" style="display:none;font-size:12px;padding:8px 12px;border:1px solid var(--border);background:var(--surface-alt);color:var(--ink);margin-bottom:16px;"></div>
    <div id="widgetHost" style="margin-bottom:24px;"></div>
    <article id="preview" style="white-space:pre-wrap;font-size:15px;line-height:1.65;border-top:1px solid var(--rule);padding-top:20px;display:none;"></article>

    <script>
      const SPEC = "proof-of-composition/0.2-pq";
      const dz = document.getElementById("dropzone");
      const fi = document.getElementById("fileInput");
      const fpInput = document.getElementById("fpInput");
      const keyBtn = document.getElementById("keyUploadBtn");
      const keyFi = document.getElementById("keyFileInput");
      const statusEl = document.getElementById("status");
      const badgeEl = document.getElementById("identityBadge");
      const hostEl = document.getElementById("widgetHost");
      const previewEl = document.getElementById("preview");

      let siteIdentity = null;
      let customIdentity = null;
      let lastColophon = null;
      let lastComputedFp = "";

      function b64ToBytes(b64) {
        const bin = atob(b64);
        const arr = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
        return arr;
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

      function keysMatch(colophon, keyObj, computedFp) {
        if (!keyObj || !keyObj.pubkey) return false;
        const pkMatch = (keyObj.pubkey || "").trim() === (colophon.pubkey || "").trim();
        const pqMatch = !keyObj.pq_pubkey || keyObj.pq_pubkey === colophon.pq_pubkey;
        const fpMatch = !keyObj.fingerprint || keyObj.fingerprint === computedFp;
        return pkMatch && pqMatch && fpMatch;
      }

      fetch("/.well-known/git-holograph.json").then(r => r.ok ? r.json() : null).then(d => { siteIdentity = d; updateIdentityBadge(); }).catch(() => {});

      function updateIdentityBadge() {
        if (!lastColophon || !lastComputedFp) { badgeEl.style.display = "none"; return; }
        const fp = lastComputedFp;
        const manualFp = fpInput.value.trim().replace(/^fp:/i, "");
        badgeEl.style.display = "block";
        if (lastColophon.fingerprint && lastColophon.fingerprint !== fp) {
          badgeEl.innerHTML = `<strong>× Spoofed fingerprint:</strong> proof claims <code>fp:${lastColophon.fingerprint}</code>, actual signing key hashes to <code>fp:${fp}</code>.`;
          return;
        }
        if (customIdentity && customIdentity.pubkey) {
          if (keysMatch(lastColophon, customIdentity, fp)) {
            badgeEl.innerHTML = `<strong>■ Identity matched:</strong> <code>fp:${fp}</code> matches uploaded key (${customIdentity.author || "author"}, full key match).`;
          } else {
            badgeEl.innerHTML = `<strong>× Key mismatch:</strong> signed by <code>fp:${fp}</code>, does not match uploaded key.`;
          }
        } else if (manualFp) {
          if (fp === manualFp) {
            badgeEl.innerHTML = `<strong>■ Fingerprint matched:</strong> <code>fp:${fp}</code>.`;
          } else {
            badgeEl.innerHTML = `<strong>× Fingerprint mismatch:</strong> signed by <code>fp:${fp}</code>, expected <code>fp:${manualFp}</code>.`;
          }
        } else if (siteIdentity && keysMatch(lastColophon, siteIdentity, fp)) {
          badgeEl.innerHTML = `<strong>■ Identity matched:</strong> <code>fp:${fp}</code> matches <code>sav.phd/.well-known/git-holograph.json</code> (${siteIdentity.author}).`;
        } else {
          badgeEl.innerHTML = `<strong>□ Unverified author:</strong> signed by <code>fp:${fp}</code> - paste a fingerprint or load an author's <code>.json</code> key to verify identity.`;
        }
      }

      fpInput.addEventListener("input", () => { customIdentity = null; updateIdentityBadge(); });
      keyBtn.addEventListener("click", () => keyFi.click());
      keyFi.addEventListener("change", async (e) => {
        const f = e.target.files[0];
        if (!f) return;
        try {
          customIdentity = JSON.parse(await f.text());
          fpInput.value = customIdentity.fingerprint || "";
          keyBtn.textContent = `Key: ${f.name}`;
          updateIdentityBadge();
        } catch {
          alert("Invalid key JSON file");
        }
      });

      dz.addEventListener("click", () => fi.click());
      dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.style.opacity = "0.8"; });
      dz.addEventListener("dragleave", () => { dz.style.opacity = "1"; });
      dz.addEventListener("drop", (e) => {
        e.preventDefault();
        dz.style.opacity = "1";
        if (e.dataTransfer.files[0]) handleFile(e.dataTransfer.files[0]);
      });
      fi.addEventListener("change", (e) => {
        if (e.target.files[0]) handleFile(e.target.files[0]);
      });

      async function handleFile(f) {
        const content = await f.text();
        const marker = `\\n\\n---\\n<!-- ${SPEC}\\n`;
        hostEl.innerHTML = "";
        badgeEl.style.display = "none";
        previewEl.style.display = "block";
        lastColophon = null;
        lastComputedFp = "";

        if (!content.includes(marker)) {
          statusEl.textContent = `${f.name} - no git-holograph proof block found`;
          previewEl.textContent = content;
          return;
        }
        const [textPart, rest] = content.split(marker);
        lastColophon = JSON.parse(rest.split("\\n-->")[0].trim());
        lastComputedFp = await computeFingerprint(lastColophon.pubkey, lastColophon.pq_pubkey);
        statusEl.textContent = `Loaded ${f.name}`;
        previewEl.textContent = textPart;
        updateIdentityBadge();

        const blobUrl = URL.createObjectURL(new Blob([content], { type: "text/markdown" }));
        hostEl.innerHTML = `<div data-git-holograph="${blobUrl}"></div>`;
        const s = document.createElement("script");
        s.src = "/assets/git-holograph-widget.js?t=" + Date.now();
        document.body.appendChild(s);
      }
    </script>
    """
    return page_shell("Verify", body)


def build_rss(posts: List[Dict[str, Any]]) -> str:
    items = []
    for p in posts:
        link = f"{SITE_URL}/posts/{p['slug']}/"
        pub = p["date"].strftime("%a, %d %b %Y 00:00:00 GMT")
        items.append(
            f"  <item>\n"
            f"    <title>{html.escape(p['title'])}</title>\n"
            f"    <link>{link}</link>\n"
            f"    <guid>{link}</guid>\n"
            f"    <pubDate>{pub}</pubDate>\n"
            f"  </item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "<channel>\n"
        f"  <title>{SITE_TITLE}</title>\n"
        f"  <link>{SITE_URL}</link>\n"
        f"  <description>{SITE_TITLE}</description>\n"
        + "\n".join(items)
        + "\n</channel>\n</rss>\n"
    )


def main():
    if DOCS_DIR.exists():
        shutil.rmtree(DOCS_DIR)
    DOCS_DIR.mkdir(parents=True)

    # Copy static root files
    for fname in ("CNAME", ".nojekyll", "favicon.ico", "humans.txt", "robots.txt"):
        src = ROOT / fname
        if src.exists():
            shutil.copy2(src, DOCS_DIR / fname)
    for dname in ("fonts", "assets"):
        src = ROOT / dname
        if src.exists():
            shutil.copytree(src, DOCS_DIR / dname)

    posts: List[Dict[str, Any]] = []
    mathjax_head = (
        '<script>window.MathJax={tex:{inlineMath:[["$","$"],["\\\\(","\\\\)"]]}};</script>'
        '<script defer src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-chtml.js"></script>'
    )

    for post_dir in sorted(POSTS_DIR.iterdir()):
        if not post_dir.is_dir():
            continue
        src_file = None
        for cand in ("index.proof.md", "index.md", "index.qmd"):
            if (post_dir / cand).exists():
                src_file = post_dir / cand
                break
        if not src_file:
            continue

        raw = src_file.read_text(encoding="utf-8")
        fm, body = parse_frontmatter(raw)
        author = str(fm.get("author", ""))
        if author.startswith("ARCHIVED"):
            continue

        title = str(fm.get("title") or post_dir.name)
        subtitle = str(fm.get("subtitle") or "")
        dt = parse_date(fm.get("date"))
        slug = post_dir.name

        body_clean, proof_comment = extract_proof_comment(body)
        content_html = render_md(body_clean)

        out_dir = DOCS_DIR / "posts" / slug
        out_dir.mkdir(parents=True, exist_ok=True)
        # Copy all post assets (images, mp3, etc.)
        for asset in post_dir.iterdir():
            if asset.is_file() and asset.suffix not in (".qmd", ".md", ".bib") and asset.name != ".DS_Store":
                shutil.copy2(asset, out_dir / asset.name)

        holograph_block = ""
        if proof_comment:
            holograph_block = (
                f'<div class="holograph-wrap">\n{proof_comment}\n'
                f'<div data-git-holograph></div>\n'
                f'<script src="/assets/git-holograph-widget.js"></script>\n</div>'
            )

        sub_html = f'<p class="subtitle">{html.escape(subtitle)}</p>' if subtitle else ""
        date_str = dt.strftime("%Y-%m-%d") if dt.year > 1970 else ""
        post_html = (
            f"<h1>{html.escape(title)}</h1>\n"
            f"{sub_html}\n"
            f'<p class="meta">{date_str}</p>\n'
            f"<article>{content_html}</article>\n"
            f"{holograph_block}"
        )
        (out_dir / "index.html").write_text(
            page_shell(title, post_html, extra_head=mathjax_head),
            encoding="utf-8",
        )
        posts.append({"slug": slug, "title": title, "date": dt})

    posts.sort(key=lambda p: p["date"], reverse=True)

    # Index page
    lis = "\n".join(
        f'<li><a href="/posts/{p["slug"]}/">{html.escape(p["title"])}</a>'
        f'<span class="post-date">{p["date"].strftime("%Y-%m-%d") if p["date"].year > 1970 else ""}</span></li>'
        for p in posts
    )
    (DOCS_DIR / "index.html").write_text(
        page_shell("", f'<ul class="post-list">\n{lis}\n</ul>'),
        encoding="utf-8",
    )

    # RSS feed
    (DOCS_DIR / "index.xml").write_text(build_rss(posts), encoding="utf-8")

    # /verify/ client-side verifier
    verify_dir = DOCS_DIR / "verify"
    verify_dir.mkdir(parents=True, exist_ok=True)
    (verify_dir / "index.html").write_text(build_verify_page(), encoding="utf-8")

    # .well-known/git-holograph.json placeholder if present in root
    wk_src = ROOT / ".well-known" / "git-holograph.json"
    if wk_src.exists():
        wk_dst = DOCS_DIR / ".well-known"
        wk_dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wk_src, wk_dst / "git-holograph.json")

    print(f"Built {len(posts)} posts into {DOCS_DIR} (Quarto-free!)")


if __name__ == "__main__":
    main()
