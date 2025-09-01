#!/usr/bin/env python3
"""
Site Scraper for Redesign
-------------------------
Crawls a website (respecting robots.txt), extracts headers, main content, footers, metadata,
images, CSS colors & fonts, and writes a structured dataset you can use as input for
Figma Make AI. Optimized for static sites; see playwright_scraper.mjs for JS-heavy sites.

Usage:
  python site_scraper.py --url https://example.com --out ./out --max-pages 150 --delay 0.5
"""

import os
import re
import json
import time
import queue
import argparse
import hashlib
import mimetypes
from urllib.parse import urljoin, urlparse, urldefrag
import tldextract
import requests
from bs4 import BeautifulSoup, NavigableString, Comment
import tinycss2
import urllib.robotparser as robotparser

DEFAULT_UA = "RedesignScraper/1.0 (+https://example.com; for redesign & audit)"
ALLOWED_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
ASSET_EXT_BLOCKLIST = {".pdf", ".zip", ".mp4", ".webm", ".mp3", ".wav", ".avi", ".mov"}

def slugify(url):
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    if not path:
        return "index"
    path = re.sub(r"[^a-zA-Z0-9/_-]+", "-", path)
    path = path.strip("-").replace("/", "_")
    if not path:
        path = "page"
    return path[:120]

def is_same_reg_domain(u1, u2):
    e1 = tldextract.extract(u1)
    e2 = tldextract.extract(u2)
    return (e1.domain, e1.suffix) == (e2.domain, e2.suffix)

def clean_url(u):
    # Drop fragments, normalize
    u, _frag = urldefrag(u)
    return u

def is_probably_html(resp):
    ctype = resp.headers.get("Content-Type", "").lower().split(";")[0].strip()
    if not ctype:
        # Some servers omit; best-effort sniff
        return resp.text.lstrip().startswith("<")
    return ctype in ALLOWED_CONTENT_TYPES

def visible_text_nodes(element):
    blacklist = {'style', 'script', 'head', 'title', 'meta', '[document]', 'noscript', 'svg'}
    for desc in element.descendants:
        if isinstance(desc, NavigableString):
            parent_name = desc.parent.name if desc.parent else ""
            if parent_name not in blacklist and not isinstance(desc, Comment):
                text = str(desc).strip()
                if text:
                    yield text

def extract_section_html(soup, selector_candidates):
    for sel in selector_candidates:
        node = soup.select_one(sel)
        if node:
            return str(node)
    return ""

def parse_css_colors_and_fonts(css_bytes):
    colors = set()
    fonts = set()

    def add_color(token):
        # tinycss2 tokens: HashToken (#fff/ #ffffff), FunctionToken for rgb/hsl
        if token.type == "hash":
            colors.add("#" + token.value.lower())
        elif token.type == "function":
            fname = token.name.lower()
            if fname in ("rgb", "rgba", "hsl", "hsla"):
                # Reconstruct function text
                args = "".join(t.serialize() for t in token.arguments)
                colors.add(f"{fname}({args})")

    rules = tinycss2.parse_stylesheet_bytes(css_bytes, skip_whitespace=True, skip_comments=True)
    for rule in rules:
        if rule.type != "qualified-rule":
            continue
        # declarations are contained in block
        try:
            decls = tinycss2.parse_declaration_list(rule.content, skip_whitespace=True, skip_comments=True)
        except Exception:
            continue
        for d in decls:
            if d.type != "declaration":
                continue
            name = d.name.lower().strip()
            # font-family
            if name == "font-family":
                family = "".join(t.serialize() for t in d.value).strip()
                # Normalize quotes and split on commas
                fams = [re.sub(r"^['\"]|['\"]$", "", p.strip()) for p in family.split(",")]
                for fam in fams:
                    if fam:
                        fonts.add(fam)
            # colors
            if name in ("color", "background", "background-color", "border-color", "outline-color", "fill", "stroke"):
                for t in d.value:
                    add_color(t)

            # custom properties could hold colors too: --brand, etc.
            if name.startswith("--"):
                for t in d.value:
                    if getattr(t, "type", None) in ("hash", "function"):
                        add_color(t)

    # Keep only first 48 to stay concise
    return sorted(colors)[:48], sorted(fonts)[:24]

def download(url, session, timeout=20):
    try:
        resp = session.get(url, timeout=timeout, allow_redirects=True)
        resp.raise_for_status()
        return resp
    except Exception as e:
        return None

def extract_page(url, html, base_url):
    soup = BeautifulSoup(html, "lxml")

    # Meta
    title = (soup.title.string or "").strip() if soup.title else ""
    meta_desc = ""
    md = soup.find("meta", attrs={"name": "description"})
    if md and md.get("content"):
        meta_desc = md["content"].strip()
    og_title = soup.find("meta", property="og:title")
    og_desc = soup.find("meta", property="og:description")

    # Sections (best-effort)
    header_html = extract_section_html(soup, ["header", "[role=banner]", "body > div:has(nav):nth-of-type(1)"])
    footer_html = extract_section_html(soup, ["footer", "[role=contentinfo]"])
    main_html = extract_section_html(soup, ["main", "article", "[role=main]", "body"])

    # Navs & headings
    navs = [str(n) for n in soup.find_all("nav")]
    h1 = [h.get_text(strip=True) for h in soup.find_all("h1")]
    h2 = [h.get_text(strip=True) for h in soup.find_all("h2")]

    # Buttons (common patterns)
    buttons = []
    for el in soup.select("a, button"):
        classes = " ".join(el.get("class", []))
        if ("btn" in classes) or ("button" in classes) or (el.name == "button"):
            label = el.get_text(strip=True)
            href = el.get("href")
            buttons.append({"label": label, "href": urljoin(base_url, href) if href else None, "classes": classes})

    # Images
    images = []
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("srcset", "").split(" ")[0]
        if not src:
            continue
        abs_src = urljoin(base_url, src)
        alt = (img.get("alt") or "").strip()
        images.append({"src": abs_src, "alt": alt})

    # Links (internal/external)
    internal_links, external_links = set(), set()
    for a in soup.find_all("a"):
        href = a.get("href")
        if not href or href.startswith("mailto:") or href.startswith("tel:") or href.startswith("javascript:"):
            continue
        abs_href = urljoin(base_url, href)
        if is_same_reg_domain(abs_href, base_url):
            internal_links.add(clean_url(abs_href))
        else:
            external_links.add(clean_url(abs_href))

    # JSON-LD
    json_ld_blocks = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            json_ld_blocks.append(json.loads(s.string))
        except Exception:
            # Skip malformed
            pass

    # Visible text from MAIN-ish content for copy audit
    main_node = soup.select_one("main, article, [role=main]") or soup.body
    copy_text = "\n".join(visible_text_nodes(main_node)) if main_node else ""

    # Stylesheets
    stylesheets = []
    for link in soup.find_all("link", rel=lambda v: v and "stylesheet" in v):
        href = link.get("href")
        if not href:
            continue
        stylesheets.append(urljoin(base_url, href))

    return {
        "url": url,
        "title": title,
        "meta_description": meta_desc,
        "og_title": og_title.get("content", "").strip() if og_title else "",
        "og_description": og_desc.get("content", "").strip() if og_desc else "",
        "header_html": header_html,
        "main_html": main_html,
        "footer_html": footer_html,
        "navs_html": navs,
        "headings": {"h1": h1, "h2": h2},
        "buttons": buttons,
        "images": images,
        "internal_links": sorted(internal_links),
        "external_links": sorted(external_links),
        "json_ld": json_ld_blocks,
        "stylesheets": stylesheets,
        "copy_text": copy_text,
    }

def ensure_dir(p):
    os.makedirs(p, exist_ok=True)

def save_binary(path, content):
    ensure_dir(os.path.dirname(path))
    with open(path, "wb") as f:
        f.write(content)

def save_text(path, content):
    ensure_dir(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="Root URL to crawl, e.g. https://example.com")
    ap.add_argument("--out", default="./out", help="Output directory")
    ap.add_argument("--max-pages", type=int, default=200, help="Maximum pages to crawl")
    ap.add_argument("--delay", type=float, default=0.5, help="Delay between requests (seconds)")
    ap.add_argument("--same-domain", action="store_true", help="Restrict crawl to same registrable domain")
    ap.add_argument("--download-assets", action="store_true", help="Download images and CSS to ./assets")
    args = ap.parse_args()

    root_url = args.url.rstrip("/")
    out_dir = args.out
    ensure_dir(out_dir)
    pages_dir = os.path.join(out_dir, "pages")
    ensure_dir(pages_dir)
    assets_dir = os.path.join(out_dir, "assets")
    ensure_dir(assets_dir)

    session = requests.Session()
    session.headers.update({"User-Agent": DEFAULT_UA})

    # robots.txt
    rp = robotparser.RobotFileParser()
    parsed = urlparse(root_url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        rp.set_url(robots_url)
        rp.read()
    except Exception:
        pass

    crawled = set()
    to_crawl = queue.Queue()
    to_crawl.put(root_url)
    all_pages = []
    all_colors, all_fonts = set(), set()
    site_styles_downloaded = set()

    while not to_crawl.empty() and len(crawled) < args.max_pages:
        url = to_crawl.get()
        url = clean_url(url)
        if url in crawled:
            continue
        # robots check
        try:
            if not rp.can_fetch(DEFAULT_UA, url):
                print(f"[robots] Skipping {url}")
                continue
        except Exception:
            pass

        print(f"[fetch] {url}")
        resp = download(url, session)
        if resp is None:
            continue

        if not is_probably_html(resp):
            # Skip non-HTML
            continue

        # Extract page
        page = extract_page(url, resp.text, base_url=url)
        all_pages.append(page)
        crawled.add(url)

        # Save raw HTML snapshot (for reference)
        slug = slugify(url)
        save_text(os.path.join(pages_dir, f"{slug}.html"), resp.text)

        # Save page JSON
        save_text(os.path.join(pages_dir, f"{slug}.json"), json.dumps(page, ensure_ascii=False, indent=2))

        # Enqueue internal links
        for link in page["internal_links"]:
            if link in crawled:
                continue
            if args.same_domain and not is_same_reg_domain(link, root_url):
                continue
            # Skip file-like endpoints
            ext = os.path.splitext(urlparse(link).path)[1].lower()
            if ext in ASSET_EXT_BLOCKLIST:
                continue
            to_crawl.put(link)

        # Optionally download assets & extract design tokens from CSS
        if args.download_assets:
            for img in page["images"]:
                src = img["src"]
                try:
                    r = session.get(src, timeout=20)
                    r.raise_for_status()
                except Exception:
                    continue
                ext = os.path.splitext(urlparse(src).path)[1]
                if not ext:
                    # Guess by content-type
                    ext = mimetypes.guess_extension(r.headers.get("Content-Type", "")) or ".bin"
                h = hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]
                asset_path = os.path.join(assets_dir, f"img_{h}{ext}")
                save_binary(asset_path, r.content)

            for css_url in page["stylesheets"]:
                if css_url in site_styles_downloaded:
                    continue
                try:
                    r = session.get(css_url, timeout=20)
                    r.raise_for_status()
                    css_bytes = r.content
                    # Save CSS
                    h = hashlib.sha256(css_url.encode("utf-8")).hexdigest()[:12]
                    css_path = os.path.join(assets_dir, f"style_{h}.css")
                    save_binary(css_path, css_bytes)
                    # Parse tokens
                    colors, fonts = parse_css_colors_and_fonts(css_bytes)
                    all_colors.update(colors)
                    all_fonts.update(fonts)
                    site_styles_downloaded.add(css_url)
                except Exception:
                    continue

        time.sleep(max(0.0, args.delay))

    # Persist site map & summary
    site_map = {
        "root": root_url,
        "page_count": len(all_pages),
        "pages": [{"url": p["url"], "title": p["title"], "h1": p["headings"]["h1"]} for p in all_pages]
    }
    save_text(os.path.join(out_dir, "site_map.json"), json.dumps(site_map, ensure_ascii=False, indent=2))

    # Design brief (Markdown) to feed into Figma Make AI
    brief_lines = [
        f"# Redesign Design Brief for {root_url}",
        "",
        "## Overview",
        f"- Total pages scraped: **{len(all_pages)}**",
        "- Goal: Modernize layout, improve clarity and hierarchy, retain core content and IA.",
        "",
        "## Global Tokens (from CSS)",
        f"- **Colors ({len(all_colors)}):** " + (", ".join(sorted(all_colors)) if all_colors else "_none detected (enable --download-assets)_"),
        f"- **Fonts ({len(all_fonts)}):** " + (", ".join(sorted(all_fonts)) if all_fonts else "_none detected (enable --download-assets)_"),
        "",
        "## Information Architecture (top-level)",
    ]
    # top-level nav guesses: from root page only
    if all_pages:
        root_navs = all_pages[0].get("navs_html", [])
        if root_navs:
            brief_lines.append("Extracted <nav> HTML from the homepage (first page crawled):")
            brief_lines.append("")
            brief_lines.append("```html")
            brief_lines.append((root_navs[0][:8000]))  # cap for brevity
            brief_lines.append("```")
            brief_lines.append("")
    brief_lines.append("## Page Inventory")
    for p in all_pages[:50]:  # cap to keep file readable
        brief_lines.append(f"- **{p['title'] or p['url']}** — {p['url']}")
        if p["headings"]["h1"]:
            brief_lines.append(f"  - H1: {', '.join(p['headings']['h1'][:3])}")
        if p["headings"]["h2"]:
            brief_lines.append(f"  - H2: {', '.join(p['headings']['h2'][:5])}")
    brief_lines.append("")
    brief_lines.append("## Content Notes")
    brief_lines.append("- Copy blocks and structure are available per page in `out/pages/*.json` under `copy_text`, `header_html`, `main_html`, and `footer_html`.")
    brief_lines.append("- Buttons and CTAs are listed under `buttons`.")
    brief_lines.append("- Images (with alt text) under `images`.")
    save_text(os.path.join(out_dir, "design_brief.md"), "\n".join(brief_lines))

    # Prompt template for Figma Make AI
    prompt = f"""
You are Figma Make AI. Create a modern, responsive redesign for **{root_url}**.

### Goals
- Clean, contemporary visual language; accessible color contrast; clear hierarchy.
- Keep information architecture similar; improve scannability and whitespace.
- Mobile-first, then desktop.

### Inputs
- Use the attached dataset:
  - `site_map.json` for page inventory.
  - `pages/*.json` for header, main content, footer, buttons, images, and copy text.
  - `design_brief.md` for a high-level summary.
- Design tokens (if present): colors and fonts listed in `design_brief.md`.

### Requirements
- Build a homepage, a generic content page, and a contact page.
- Include a sticky header with simplified nav, clear primary CTA.
- Hero section with bold H1 and supporting copy.
- Modular sections (features, testimonials, grid/list of items), consistent spacing scale.
- Footer with slim IA, legal links, and contact/Social.

### Deliverables
- A Figma frame for mobile (390×844) and desktop (1440×1024).
- Autolayout, constraints, and reusable components (Button, Card, Nav, Footer).
- Use color tokens and font stacks inferred from the dataset (or propose modern defaults if missing).
"""
    save_text(os.path.join(out_dir, "figma_make_prompt_template.md"), prompt.strip())

    print("\nDone. Outputs written to:", out_dir)
    print("Next steps:")
    print("1) Create a virtualenv and install requirements.txt")
    print("2) Run the scraper with your target URL.")
    print("3) Upload `design_brief.md` + the `out/` folder (or paste relevant JSON) into Figma Make AI as context/prompt.")

if __name__ == "__main__":
    main()
