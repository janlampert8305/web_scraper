# Website Redesign Scraper (Starter Kit)

This kit helps you **scrape headers, content, footers, metadata, images, and CSS tokens** from a site you own (or have permission to reuse) and turn it into a **structured design brief** for **Figma Make AI**.

> ⚠️ **Respect robots.txt, the site's Terms of Service, and copyright.** Only scrape content you own or are allowed to reuse.

---

## 1) Quick Start (Python, static sites)
```bash
python3 -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Crawl your site (same registrable domain, polite delay, download assets & parse design tokens)
python site_scraper.py --url https://YOUR-SITE.com --out ./out --max-pages 150 --delay 0.5 --same-domain --download-assets
```

Outputs go to `./out`:
- `pages/*.json` — per-page header/main/footer HTML, copy, links, buttons, images, meta
- `pages/*.html` — raw HTML snapshots (reference)
- `site_map.json` — light inventory
- `design_brief.md` — summary + tokens (colors, fonts)
- `assets/*` — downloaded images & CSS (optional)

Use `design_brief.md` + relevant `pages/*.json` content as context for Figma Make AI.

---

## 2) JS-Heavy sites (Node + Playwright)
If content renders via JavaScript, render first:

```bash
npm i playwright
node playwright_scraper.mjs https://YOUR-SITE.com ./out 30
```

This writes **rendered HTML** + **full-page screenshots** to `./out/rendered`.  
You can then point the Python script to those files to extract sections if needed (advanced).

---

## 3) Feeding Figma Make AI
- Open Figma → Make Design with AI ("Make").
- Paste the contents of `figma_make_prompt_template.md` as your prompt.
- Attach or paste snippets from `design_brief.md`, `site_map.json`, and relevant `pages/*.json` (e.g., homepage JSON for the hero & nav).
- Ask it to produce **mobile + desktop** frames, **Auto Layout**, and reusable components.

**Tip:** If tokens were not detected, instruct Make AI to propose a modern palette (WCAG AA) and a robust font stack (e.g., Inter, Roboto, or the site's original fonts if licensed).

---

## 4) Legal & Ethical Notes
- Honor `robots.txt` and TOS.
- Avoid sending copyrighted copy verbatim to third-party services unless you own it or have permission.
- You can instruct Figma to *rephrase* copy while keeping structure and intent.

---

## 5) Common Flags
- `--max-pages`: hard limit for crawl size.
- `--delay`: be polite; 0.5–1.5s typical.
- `--same-domain`: keeps crawl on the same registrable domain (example.com).

---

## 6) Extending
- Detect components by classnames (e.g., `.hero`, `.btn`).
- Parse CSS variables (`--color-brand`) to build a token sheet.
- Add Lighthouse/axe-core audits for performance & a11y (optional).

Enjoy ✨
