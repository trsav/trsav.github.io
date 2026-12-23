#!/usr/bin/env python3
"""
Quarto-free static site generator for sav.phd (trsav.github.io).
Supports .qmd, .md, and holograph .proof.md posts, generates docs/,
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
PROOF_SPEC = "holograph-proof-v1"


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
    /* Shared Braun/Vitsoe instrument primitives for /seal/ and /verify/ */
    .tool-sub {{ color: var(--ink-2); font-size: 15px; margin: 0 0 20px 0; }}
    .tool-stack {{ display: flex; flex-direction: column; gap: 16px; }}
    .tool-box {{ border: 1px solid var(--border); background: var(--surface); display: flex; flex-direction: column; }}
    .tool-bar {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 8px 12px; border-bottom: 1px solid var(--border); background: var(--surface-alt); font-size: 12px; }}
    .tool-bar-title {{ font-weight: 500; color: var(--ink); }}
    .tool-bar-meta {{ font-size: 12px; color: var(--ink-2); }}
    .tool-row {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
    .tool-body {{ padding: 16px; display: flex; flex-direction: column; gap: 12px; }}
    .tool-input {{ flex: 1; min-width: 180px; background: var(--surface); color: var(--ink); border: 1px solid var(--border); padding: 5px 8px; font-size: 12px; font-family: inherit; outline: none; }}
    .tool-input:focus {{ border-color: var(--ink); }}
    .tool-btn {{ background: var(--surface); color: var(--ink); border: 1px solid var(--border); padding: 4px 10px; font-size: 12px; cursor: pointer; text-decoration: none; font-family: inherit; }}
    .tool-btn:hover {{ background: var(--surface-alt); border-color: var(--ink); }}
    .tool-btn.primary {{ background: var(--ink); color: var(--surface); border-color: var(--ink); font-weight: 500; }}
    .tool-btn.primary:hover {{ opacity: 0.85; }}
    .tool-btn:disabled {{ opacity: 0.4; cursor: default; }}
    .tool-note {{ font-size: 12px; color: var(--ink-2); padding: 8px 12px; border-top: 1px solid var(--border); background: var(--surface-alt); }}
    .tool-drop {{ border: 1px solid var(--ink); background: var(--surface-alt); padding: 20px 16px; text-align: center; cursor: pointer; }}
    .tool-drop:hover {{ background: var(--surface); }}
    .tool-steps {{ display: grid; grid-template-columns: repeat(4, 1fr); border: 1px solid var(--border); background: var(--surface); }}
    .tool-step {{ padding: 12px; border-right: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px; }}
    .tool-step:last-child {{ border-right: none; }}
    .tool-step-head {{ display: flex; justify-content: space-between; align-items: center; font-size: 12px; font-weight: 500; color: var(--ink); }}
    .tool-step-arrow {{ color: var(--ink-2); font-weight: 400; }}
    .tool-step p {{ margin: 0; font-size: 12px; line-height: 1.45; color: var(--ink-2); }}
    @media (max-width: 640px) {{
      .tool-steps {{ grid-template-columns: repeat(2, 1fr); }}
      .tool-step {{ border-bottom: 1px solid var(--border); }}
      .tool-step:nth-child(2n) {{ border-right: none; }}
      .tool-step:nth-last-child(-n+2) {{ border-bottom: none; }}
    }}
    .tool-textarea {{ width: 100%; min-height: 92px; border: none; background: var(--surface); color: var(--ink); padding: 16px; font-size: 15px; line-height: 1.65; resize: vertical; outline: none; display: block; font-family: inherit; }}
    .tool-canvas {{ width: 100%; height: 36px; background: var(--surface); border: 1px solid var(--border); display: block; }}
    .tool-pub {{ padding: 16px; font-size: 15px; line-height: 1.65; outline: none; display: flex; flex-direction: column; gap: 12px; }}
    .tool-pub h1 {{ font-size: 19px; font-weight: 500; line-height: 1.3; margin: 0; }}
    .tool-pub h2 {{ font-size: 16px; font-weight: 500; margin: 0; padding: 0; border: none; }}
    .tool-pub p {{ margin: 0; }}
    .tool-pub blockquote {{ border-left: 2px solid var(--ink); padding-left: 12px; color: var(--ink-2); margin: 0; }}
    details.tool-inspect {{ border: 1px solid var(--border); background: var(--surface); font-size: 12px; }}
    details.tool-inspect summary {{ padding: 8px 12px; cursor: pointer; list-style: none; display: flex; justify-content: space-between; align-items: center; color: var(--ink-2); }}
    details.tool-inspect summary::-webkit-details-marker {{ display: none; }}
    details.tool-inspect summary strong {{ color: var(--ink); font-weight: 500; }}
    details.tool-inspect[open] summary {{ border-bottom: 1px solid var(--border); }}
    .tool-leaves {{ padding: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: var(--ink-2); display: flex; flex-direction: column; gap: 6px; }}
    .tool-leaf-row {{ display: flex; gap: 12px; align-items: baseline; }}
    .tool-leaf-hash {{ color: var(--ink); flex-shrink: 0; }}
    .tool-leaf-text {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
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
      <a href="https://open-holograph.github.io/seal/">Seal</a>
      <a href="https://open-holograph.github.io/verify/">Verify</a>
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


HOLOGRAPH_DIAGRAM_SVG = """<div class="tool-steps" role="list" aria-label="How holograph works">
        <div class="tool-step" role="listitem">
          <div class="tool-step-head"><span>1. Write</span><span class="tool-step-arrow" aria-hidden="true">→</span></div>
          <p>Tracks your progress as you save, without keeping deleted words or messy drafts.</p>
        </div>
        <div class="tool-step" role="listitem">
          <div class="tool-step-head"><span>2. Timestamp</span><span class="tool-step-arrow" aria-hidden="true">→</span></div>
          <p>Checks public internet clocks so the time spent writing cannot be backdated.</p>
        </div>
        <div class="tool-step" role="listitem">
          <div class="tool-step-head"><span>3. Seal</span><span class="tool-step-arrow" aria-hidden="true">→</span></div>
          <p>Signs each paragraph so the proof survives normal blog formatting.</p>
        </div>
        <div class="tool-step" role="listitem">
          <div class="tool-step-head"><span>4. Verify</span></div>
          <p>Any reader can check the author, time spent, and edited lines in their browser.</p>
        </div>
      </div>"""


def build_verify_page() -> str:
    body = f"""
    <h1>Verify</h1>
    <p class="tool-sub">Runs client-side with WebCrypto (SHA-256 + Ed25519). Create a proof on <a href="/seal/">Seal</a> or with <a href="https://github.com/open-holograph/holograph">holograph</a>.</p>

    <div class="tool-stack">
      {HOLOGRAPH_DIAGRAM_SVG}

      <div id="dropzone" class="tool-drop">""" + """
        <div style="font-size:15px;font-weight:500;color:var(--ink);margin-bottom:4px;">Drop a .proof.md or .json file here</div>
        <div id="status" style="font-size:12px;color:var(--ink-2);">Verifies Ed25519 signature, Holograph-Norm-v1 digest, and RFC 6962 paragraph Merkle tree</div>
        <input id="fileInput" type="file" accept=".md,.txt,.json" style="display:none" />
      </div>

      <section class="tool-box">
        <div class="tool-bar">
          <span class="tool-bar-title">Verify by URL</span>
          <button id="verifyUrlBtn" class="tool-btn primary">Verify</button>
        </div>
        <div class="tool-body">
          <div class="tool-row">
            <input id="proofUrlInput" class="tool-input" type="url" placeholder="Proof URL (https://.../essay.proof.md or .json)" />
            <input id="articleUrlInput" class="tool-input" type="url" placeholder="Optional: Published Article URL" />
          </div>
        </div>
      </section>

      <section class="tool-box">
        <div class="tool-bar">
          <span class="tool-bar-title">Author Identity</span>
          <button id="keyUploadBtn" class="tool-btn">Load key .json</button>
          <input id="keyFileInput" type="file" accept=".json" style="display:none" />
        </div>
        <div class="tool-body">
          <input id="fpInput" class="tool-input" type="text" placeholder="Optional: paste author pubkey_id (sha256:...)" />
        </div>
        <div class="tool-note">Keys are published at <code>/.well-known/holograph.json</code> or exported via <code>holograph pubkey</code>.</div>
      </section>

      <div id="identityBadge" class="tool-note" style="display:none;border:1px solid var(--border);color:var(--ink);"></div>
      <section id="pasteBox" class="tool-box" style="display:none;">
        <div class="tool-bar">
          <span class="tool-bar-title">Paste Published Text</span>
          <span id="pasteNote" class="tool-bar-meta">Verify paragraphs against loaded proof</span>
        </div>
        <textarea id="pasteInput" class="tool-textarea" spellcheck="false" placeholder="Paste the published article text here to verify Canonical Match or Partial Match..."></textarea>
      </section>
      <div id="widgetHost" data-holograph-verifier data-holograph-manual></div>
      <article id="preview" style="white-space:pre-wrap;font-size:15px;line-height:1.65;border-top:1px solid var(--rule);padding-top:16px;display:none;"></article>
    </div>

    <script src="/assets/holograph-widget.js"></script>
    <script>
      const Core = window.HolographCore;
      const proofUrlInput = document.getElementById("proofUrlInput");
      const articleUrlInput = document.getElementById("articleUrlInput");
      const verifyUrlBtn = document.getElementById("verifyUrlBtn");
      const dz = document.getElementById("dropzone");
      const fi = document.getElementById("fileInput");
      const fpInput = document.getElementById("fpInput");
      const keyBtn = document.getElementById("keyUploadBtn");
      const keyFi = document.getElementById("keyFileInput");
      const statusEl = document.getElementById("status");
      const badgeEl = document.getElementById("identityBadge");
      const pasteBoxEl = document.getElementById("pasteBox");
      const pasteNoteEl = document.getElementById("pasteNote");
      const pasteInputEl = document.getElementById("pasteInput");
      const hostEl = document.getElementById("widgetHost");
      const previewEl = document.getElementById("preview");

      let siteIdentity = null;
      let customIdentity = null;
      let lastProof = null;
      let lastRawText = null;
      let lastComputedId = "";

      fetch("/.well-known/holograph.json").then(r => r.ok ? r.json() : null).then(d => { siteIdentity = d; updateIdentityBadge(); }).catch(() => {});

      function keyMatches(proof, keyObj, computedId) {
        if (!keyObj || !keyObj.pubkey_ed25519) return false;
        return keyObj.pubkey_ed25519 === proof.author.pubkey_ed25519 && keyObj.pubkey_id === computedId;
      }

      function updateIdentityBadge() {
        if (!lastProof || !lastComputedId) { badgeEl.style.display = "none"; return; }
        const esc = Core.escapeHtml;
        const id = lastComputedId;
        const shortId = id.replace("sha256:", "").slice(0, 16);
        const manual = fpInput.value.trim();
        badgeEl.style.display = "block";
        if (lastProof.author.pubkey_id !== id) {
          badgeEl.innerHTML = `<strong>× Spoofed pubkey_id:</strong> proof claims <code>${esc(lastProof.author.pubkey_id)}</code>, actual Ed25519 key hashes to <code>${esc(id)}</code>.`;
          return;
        }
        if (customIdentity && customIdentity.pubkey_ed25519) {
          badgeEl.innerHTML = keyMatches(lastProof, customIdentity, id)
            ? `<strong>■ Identity matched:</strong> <code>${esc(shortId)}</code> matches uploaded Ed25519 key (${esc(customIdentity.name || "author")}).`
            : `<strong>× Key mismatch:</strong> signed by <code>${esc(shortId)}</code>, does not match uploaded key.`;
        } else if (manual) {
          const clean = manual.replace(/^sha256:/i, "");
          const ok = id === manual || id.replace("sha256:", "").startsWith(clean);
          badgeEl.innerHTML = ok
            ? `<strong>■ Key ID matched:</strong> <code>${esc(shortId)}</code>.`
            : `<strong>× Key ID mismatch:</strong> signed by <code>${esc(shortId)}</code>, expected <code>${esc(manual)}</code>.`;
        } else if (siteIdentity && keyMatches(lastProof, siteIdentity, id)) {
          badgeEl.innerHTML = `<strong>■ Identity matched:</strong> <code>${esc(shortId)}</code> matches <code>sav.phd/.well-known/holograph.json</code> (${esc(siteIdentity.name || "author")}).`;
        } else {
          badgeEl.innerHTML = `<strong>□ Author key:</strong> Ed25519 <code>${esc(shortId)}</code> - paste a pubkey_id or load an author's <code>.json</code> key to verify identity.`;
        }
      }

      async function verifyRemoteUrls(pUrl, aUrl) {
        statusEl.textContent = "Fetching remote proof...";
        pasteBoxEl.style.display = "none";
        pasteInputEl.value = "";
        previewEl.style.display = "none";
        try {
          const proofTxt = await fetch(pUrl).then(r => { if (!r.ok) throw new Error(`Proof HTTP ${r.status}`); return r.text(); });
          const parsed = Core.parseProofText(proofTxt);
          if (!parsed.proof) throw new Error("No holograph-proof-v1 block found");
          lastProof = parsed.proof;
          lastRawText = parsed.rawText;
          lastComputedId = await Core.computePubkeyId(lastProof.author.pubkey_ed25519);
          let domRoot = null;
          let articleCorsBlocked = false;
          if (aUrl) {
            try {
              const artHtml = await fetch(aUrl).then(r => { if (!r.ok) throw new Error(`Article HTTP ${r.status}`); return r.text(); });
              const doc = new DOMParser().parseFromString(artHtml, "text/html");
              domRoot = doc.querySelector("article") || doc.body;
            } catch {
              articleCorsBlocked = true;
            }
          }
          updateIdentityBadge();
          hostEl.innerHTML = "";
          await Core.renderWidget(hostEl, lastProof, { rawText: domRoot ? null : lastRawText, domRoot, highlightModified: false });
          if (articleCorsBlocked) {
            pasteNoteEl.textContent = "Article host blocked browser CORS fetch";
            pasteBoxEl.style.display = "flex";
            statusEl.textContent = "Proof verified. Article host blocked CORS fetch: paste the article text below to verify paragraphs.";
          } else if (lastRawText === null && !domRoot) {
            pasteNoteEl.textContent = "Detached proof loaded (no article text embedded)";
            pasteBoxEl.style.display = "flex";
            statusEl.textContent = "Detached proof verified. Optionally paste article text below to verify paragraphs.";
          } else {
            statusEl.textContent = "Verified remote proof.";
          }
        } catch (e) {
          statusEl.textContent = "Proof fetch failed (" + e.message + "). Some hosts block browser CORS; download the .proof.md and drop it above.";
        }
      }

      pasteInputEl.addEventListener("input", async () => {
        if (!lastProof) return;
        const txt = pasteInputEl.value;
        await Core.renderWidget(hostEl, lastProof, {
          rawText: txt.trim() ? txt : lastRawText,
          highlightModified: false
        });
      });

      verifyUrlBtn.addEventListener("click", async () => {
        const pUrl = proofUrlInput.value.trim();
        const aUrl = articleUrlInput.value.trim();
        if (!pUrl) { alert("Enter a .proof.md or .json proof URL."); return; }
        const params = new URLSearchParams();
        if (aUrl) params.set("article", aUrl);
        params.set("proof", pUrl);
        location.hash = params.toString();
        await verifyRemoteUrls(pUrl, aUrl);
      });

      // Pre-fill URL inputs and auto-verify when opened via #article=...&proof=...
      const initHash = Core.parseHashVerifierParams(location.hash);
      if (initHash) {
        if (initHash.proof) proofUrlInput.value = initHash.proof;
        if (initHash.article) articleUrlInput.value = initHash.article;
        if (initHash.proof) verifyRemoteUrls(initHash.proof, initHash.article || "");
      }

      fpInput.addEventListener("input", () => { customIdentity = null; updateIdentityBadge(); });
      keyBtn.addEventListener("click", () => keyFi.click());
      keyFi.addEventListener("change", async (e) => {
        const f = e.target.files[0];
        if (!f) return;
        try {
          customIdentity = JSON.parse(await f.text());
          fpInput.value = customIdentity.pubkey_id || "";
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
        const parsed = Core.parseProofText(content);
        hostEl.innerHTML = "";
        badgeEl.style.display = "none";
        lastProof = null;
        lastComputedId = "";

        if (!parsed.proof) {
          statusEl.textContent = `${f.name} - no holograph-proof-v1 block found`;
          previewEl.style.display = "block";
          previewEl.textContent = content;
          return;
        }
        lastProof = parsed.proof;
        lastRawText = parsed.rawText;
        lastComputedId = await Core.computePubkeyId(lastProof.author.pubkey_ed25519);
        statusEl.textContent = `Loaded ${f.name}`;
        if (parsed.rawText !== null) {
          pasteBoxEl.style.display = "none";
          previewEl.style.display = "block";
          previewEl.textContent = parsed.rawText;
        } else {
          previewEl.style.display = "none";
          pasteNoteEl.textContent = "Detached proof loaded (no article text embedded)";
          pasteInputEl.value = "";
          pasteBoxEl.style.display = "flex";
        }
        updateIdentityBadge();
        await Core.renderWidget(hostEl, lastProof, { rawText: parsed.rawText, highlightModified: false });
      }
    </script>
    """
    return page_shell("Verify", body)


def build_seal_page() -> str:
    body = f"""
    <h1>Seal</h1>
    <p class="tool-sub">Runs client-side with WebCrypto (Ed25519). Draft below, seal to <code>.proof.md</code>, or inspect proofs on <a href="/verify/">Verify</a>.</p>

    <div class="tool-stack">
      {HOLOGRAPH_DIAGRAM_SVG}

      <section class="tool-box">
        <div class="tool-bar">
          <span class="tool-bar-title">1. Draft</span>
          <div class="tool-row">
            <button id="clearDraftBtn" class="tool-btn">Clear</button>
            <a id="exportBtn" class="tool-btn" style="display:none" download="draft.proof.md">Export .proof.md</a>
            <button id="sealBtn" class="tool-btn primary">Seal</button>
          </div>
        </div>
        <textarea id="draft" class="tool-textarea" spellcheck="false">Edit a word below to test paragraph verification.</textarea>""" + """
        <div class="tool-body" style="border-top:1px solid var(--border);background:var(--surface-alt);padding:10px 12px;gap:6px;">
          <div style="display:flex;justify-content:space-between;font-size:12px;color:var(--ink-2);">
            <span>Save cadence</span>
            <span id="cpCount">1 checkpoint</span>
          </div>
          <canvas id="seismo" class="tool-canvas" width="632" height="36"></canvas>
        </div>
      </section>

      <section class="tool-box">
        <div class="tool-bar">
          <span class="tool-bar-title">2. Published HTML</span>
          <div class="tool-row">
            <span class="tool-bar-meta">Smart quotes &amp; em-dash</span>
            <button id="resetPubBtn" class="tool-btn">Reset</button>
          </div>
        </div>
        <article id="pubArticle" class="tool-pub" contenteditable="true" spellcheck="false"></article>
        <div class="tool-body" style="border-top:1px solid var(--border);background:var(--surface-alt);padding:12px;">
          <div id="widgetHost"></div>
        </div>
        <div class="tool-note">Edit a word above to see <strong>Partial Match</strong>. Clear Draft, paste text, and seal to see <strong>Single-shot</strong>.</div>
      </section>

      <details class="tool-inspect">
        <summary>
          <span><strong>Paragraph Merkle Tree</strong> (Holograph-Merkle-v1)</span>
          <span id="merkleRoot">merkle: ...</span>
        </summary>
        <div id="leafList" class="tool-leaves"></div>
      </details>
    </div>

    <script src="/assets/holograph-widget.js"></script>
    <script>
      const Core = window.HolographCore;
      const draftEl = document.getElementById("draft");
      const pubArticleEl = document.getElementById("pubArticle");
      const clearDraftBtn = document.getElementById("clearDraftBtn");
      const sealBtn = document.getElementById("sealBtn");
      const exportBtn = document.getElementById("exportBtn");
      const resetPubBtn = document.getElementById("resetPubBtn");
      const leafListEl = document.getElementById("leafList");
      const merkleRootEl = document.getElementById("merkleRoot");
      const cpCountEl = document.getElementById("cpCount");
      const seismoCanvas = document.getElementById("seismo");
      const widgetHost = document.getElementById("widgetHost");

      let checkpoints = [];
      let lastLen = draftEl.value.length;
      let pauseTimer = null;
      let currentProof = null;
      let currentKeyPair = null;

      function markdownToBlocks(md) {
        return Core.extractBlocksFromMarkdown(md).map((norm) => ({ norm }));
      }

      function markdownToSmartHtml(md) {
        const clean = Core.stripYamlFrontmatter(md);
        const chunks = clean.replace(/\\r\\n/g, "\\n").split(/\\n\\s*\\n/);
        return chunks.map((chunk) => {
          const t = chunk.trim();
          if (!t) return "";
          const fmt = Core.escapeHtml(t)
            .replace(/ - /g, " \\u2014 ")
            .replace(/&quot;([^&]+)&quot;/g, "\\u201c$1\\u201d")
            .replace(/&#39;/g, "\\u2019");
          if (fmt.startsWith("# ")) return `<h1>${fmt.slice(2)}</h1>`;
          if (fmt.startsWith("## ")) return `<h2>${fmt.slice(3)}</h2>`;
          if (fmt.startsWith("&gt; ")) return `<blockquote><p>${fmt.slice(5)}</p></blockquote>`;
          return `<p>${fmt}</p>`;
        }).join("\\n");
      }

      async function recordCheckpoint() {
        const text = draftEl.value;
        const curLen = text.length;
        const textHash = await Core.sha256Hex(text);
        if (checkpoints.length && checkpoints[checkpoints.length - 1].text_hash === textHash) return;
        const added = checkpoints.length === 0 ? curLen : Math.max(0, curLen - lastLen);
        const removed = checkpoints.length === 0 ? 0 : Math.max(0, lastLen - curLen);
        lastLen = curLen;

        const prevHash = checkpoints.length ? checkpoints[checkpoints.length - 1].chain_hash : "genesis";
        const tsMs = Date.now();
        const chainHash = await Core.sha256Hex(`${prevHash}\\n${textHash}\\n${tsMs}\\n`);
        checkpoints.push({
          seq: checkpoints.length,
          chain_hash: chainHash,
          text_hash: textHash,
          ts_utc: new Date(tsMs).toISOString().replace(/\\.\\d+Z$/, "Z"),
          delta_added: added,
          delta_removed: removed
        });
        cpCountEl.textContent = `${checkpoints.length} checkpoint${checkpoints.length === 1 ? "" : "s"}`;
        Core.drawCheckpointSeismograph(seismoCanvas, document.documentElement, checkpoints);
      }

      async function updateLiveMerkle() {
        const blocks = markdownToBlocks(draftEl.value);
        const digest = await Core.digestBlocks(blocks.map((b) => b.norm));
        merkleRootEl.textContent = `${blocks.length} blocks · ${digest.merkle_root.slice(0, 14)}`;
        leafListEl.innerHTML = blocks.map((b, i) => `
          <div class="tool-leaf-row">
            <span class="tool-leaf-hash">[${i}] ${digest.block_hashes[i].slice(0, 14)}</span>
            <span class="tool-leaf-text">${Core.escapeHtml(b.norm)}</span>
          </div>
        `).join("");
        return digest;
      }

      async function verifyPublishedPane() {
        if (!currentProof) return;
        pubArticleEl.querySelectorAll("[data-holograph-modified]").forEach((el) => {
          el.removeAttribute("data-holograph-modified");
          el.style.borderLeft = "";
          el.style.paddingLeft = "";
          el.style.opacity = "";
          el.title = "";
        });
        await Core.renderWidget(widgetHost, currentProof, { domRoot: pubArticleEl, highlightModified: true });
      }

      async function sealDraft() {
        sealBtn.disabled = true;
        try {
          await recordCheckpoint();
          if (!currentKeyPair) {
            currentKeyPair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
          }
          const pubRaw = new Uint8Array(await crypto.subtle.exportKey("raw", currentKeyPair.publicKey));
          const pubB64 = Core.bytesToB64(pubRaw);
          const pubId = await Core.computePubkeyId(pubB64);

          const rawText = draftEl.value;
          const rawSha = await Core.sha256Hex(rawText);
          const digest = await updateLiveMerkle();
          const startedUtc = checkpoints[0].ts_utc;
          const sealedUtc = new Date().toISOString().replace(/\\.\\d+Z$/, "Z");
          const elapsedSecs = Math.max(0, Math.round((Date.parse(sealedUtc) - Date.parse(startedUtc)) / 1000));
          const finalChain = checkpoints[checkpoints.length - 1].chain_hash;

          const preimage = Core.signingPreimage({
            raw_sha256: rawSha,
            canonical_sha256: digest.canonical_sha256,
            merkle_root: digest.merkle_root,
            block_count: digest.block_hashes.length,
            chain_hash: finalChain,
            drand_first: null,
            drand_last: null,
            sealed_utc: sealedUtc
          });
          const sigBuf = await crypto.subtle.sign(
            { name: "Ed25519" },
            currentKeyPair.privateKey,
            new TextEncoder().encode(preimage)
          );
          const sigB64 = Core.bytesToB64(new Uint8Array(sigBuf));

          currentProof = {
            spec: Core.SPEC,
            author: { name: "author", pubkey_id: pubId, pubkey_ed25519: pubB64 },
            content: {
              norm_version: Core.NORM_VERSION,
              raw_sha256: rawSha,
              canonical_sha256: digest.canonical_sha256,
              merkle_root: digest.merkle_root,
              block_count: digest.block_hashes.length,
              block_hashes: digest.block_hashes
            },
            process: {
              started_utc: startedUtc,
              sealed_utc: sealedUtc,
              elapsed_secs: elapsedSecs,
              checkpoints: checkpoints.map(({ text_hash, ...cp }) => cp)
            },
            signature: {
              alg: "Ed25519",
              signed_preimage_version: Core.SIGN_PREIMAGE_VERSION,
              sig_b64: sigB64
            }
          };

          const proofMd = `${rawText}\\n\\n---\\n<!-- ${Core.SPEC}\\n${JSON.stringify(currentProof, null, 2)}\\n-->\\n`;
          exportBtn.href = URL.createObjectURL(new Blob([proofMd], { type: "text/markdown" }));
          exportBtn.style.display = "inline-block";

          pubArticleEl.innerHTML = markdownToSmartHtml(rawText);
          await verifyPublishedPane();
        } catch (e) {
          widgetHost.innerHTML = `<div style="font-size:12px;color:var(--ink-2)">WebCrypto Ed25519 requires a modern browser over HTTPS (${Core.escapeHtml(e.message)}).</div>`;
        } finally {
          sealBtn.disabled = false;
        }
      }

      draftEl.addEventListener("input", () => {
        updateLiveMerkle();
        clearTimeout(pauseTimer);
        pauseTimer = setTimeout(recordCheckpoint, 900);
      });
      clearDraftBtn.addEventListener("click", () => {
        clearTimeout(pauseTimer);
        draftEl.value = "";
        checkpoints = [];
        lastLen = 0;
        cpCountEl.textContent = "0 checkpoints";
        Core.drawCheckpointSeismograph(seismoCanvas, document.documentElement, checkpoints);
        updateLiveMerkle();
        draftEl.focus();
      });
      pubArticleEl.addEventListener("input", verifyPublishedPane);
      sealBtn.addEventListener("click", sealDraft);
      resetPubBtn.addEventListener("click", () => {
        pubArticleEl.innerHTML = markdownToSmartHtml(draftEl.value);
        verifyPublishedPane();
      });
      new MutationObserver(() => {
        Core.drawCheckpointSeismograph(seismoCanvas, document.documentElement, checkpoints);
      }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

      sealDraft();
    </script>
    """
    return page_shell("Seal", body)


def build_rss(posts: List[Dict[str, Any]]) -> str:
    items = []
    for p in posts:
        link = f"{SITE_URL}/posts/{p['slug']}/"
        pub = p["date"].strftime("%a, %d %b %Y 00:00:00 GMT")
        proof_link = (
            f'    <atom:link rel="holograph-proof" type="text/markdown" href="{SITE_URL}/posts/{p["slug"]}/index.proof.md" />\n'
            if p.get("has_proof")
            else ""
        )
        items.append(
            f"  <item>\n"
            f"    <title>{html.escape(p['title'])}</title>\n"
            f"    <link>{link}</link>\n"
            f"    <guid>{link}</guid>\n"
            f"    <pubDate>{pub}</pubDate>\n"
            f"{proof_link}"
            f"  </item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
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
        proof_head_link = ""
        if proof_comment:
            shutil.copy2(src_file, out_dir / "index.proof.md")
            proof_head_link = f'<link rel="holograph-proof" href="/posts/{slug}/index.proof.md">\n'
            holograph_block = (
                f'<div class="holograph-wrap">\n{proof_comment}\n'
                f'<div data-holograph></div>\n'
                f'<script src="/assets/holograph-widget.js"></script>\n</div>'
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
            page_shell(title, post_html, extra_head=proof_head_link + mathjax_head),
            encoding="utf-8",
        )
        posts.append({"slug": slug, "title": title, "date": dt, "has_proof": bool(proof_comment)})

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

    def redirect_page(title: str, dest: str) -> str:
        return (
            f'<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">'
            f'<title>{title} - sav.phd</title>'
            f'<meta http-equiv="refresh" content="0; url={dest}">'
            f'<link rel="canonical" href="{dest}">'
            f'<script>location.replace("{dest}" + location.search + location.hash);</script>'
            f'</head><body><p>Redirecting to <a href="{dest}">{dest}</a>.</p></body></html>\n'
        )

    # /verify/ redirect to open-holograph.github.io/verify/ (preserves #proof=... hash)
    verify_dir = DOCS_DIR / "verify"
    verify_dir.mkdir(parents=True, exist_ok=True)
    (verify_dir / "index.html").write_text(
        redirect_page("Verify", "https://open-holograph.github.io/verify/"),
        encoding="utf-8",
    )

    # /seal/ redirect to open-holograph.github.io/seal/
    seal_dir = DOCS_DIR / "seal"
    seal_dir.mkdir(parents=True, exist_ok=True)
    (seal_dir / "index.html").write_text(
        redirect_page("Seal", "https://open-holograph.github.io/seal/"),
        encoding="utf-8",
    )

    # Copy all .well-known identity files (holograph.json, etc.)
    wk_dir = ROOT / ".well-known"
    if wk_dir.exists():
        wk_dst = DOCS_DIR / ".well-known"
        wk_dst.mkdir(parents=True, exist_ok=True)
        for f in wk_dir.iterdir():
            if f.is_file():
                shutil.copy2(f, wk_dst / f.name)

    print(f"Built {len(posts)} posts into {DOCS_DIR} (Quarto-free!)")


if __name__ == "__main__":
    main()
