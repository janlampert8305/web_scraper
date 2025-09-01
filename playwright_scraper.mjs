// Playwright-based renderer for JS-heavy sites
// Usage:
//   1) npm i playwright
//   2) node playwright_scraper.mjs https://example.com ./out 15
//
// Produces: rendered HTML snapshots and full-page PNG screenshots.
// You can combine these with the Python extractor if needed.

import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import { chromium } from "playwright";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

function ensureDir(p) { fs.mkdirSync(p, { recursive: true }); }

function slugify(url) {
  const u = new URL(url);
  let s = u.pathname.replace(/[^a-zA-Z0-9/_-]+/g, "-").replace(/\//g, "_");
  if (!s || s === "_") s = "index";
  return s.slice(0, 120);
}

async function crawl(root, outDir, maxPages = 30) {
  ensureDir(outDir);
  const pagesDir = path.join(outDir, "rendered");
  ensureDir(pagesDir);

  const seen = new Set();
  const q = [root];
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });

  while (q.length && seen.size < maxPages) {
    const url = q.shift();
    if (seen.has(url)) continue;
    seen.add(url);

    const page = await context.newPage();
    try {
      console.log("[render]", url);
      await page.goto(url, { waitUntil: "networkidle", timeout: 45000 });

      // Grab HTML after hydration
      const html = await page.content();
      const slug = slugify(url);
      fs.writeFileSync(path.join(pagesDir, `${slug}.html`), html, "utf8");

      // Screenshot
      await page.screenshot({ path: path.join(pagesDir, `${slug}.png`), fullPage: true });

      // Enqueue internal links
      const links = await page.$$eval("a[href]", as => as.map(a => a.href));
      for (const href of links) {
        try {
          const u = new URL(href);
          if (u.origin === new URL(root).origin) {
            // same origin
            q.push(u.toString().split("#")[0]);
          }
        } catch {}
      }

    } catch (e) {
      console.warn("[error]", url, e.message);
    } finally {
      await page.close();
    }
  }

  await context.close();
  await browser.close();
  console.log("Done.");
}

const [,, root, outDir = "./out", maxPages = "30"] = process.argv;
if (!root) {
  console.log("Usage: node playwright_scraper.mjs <root_url> [out_dir] [max_pages]");
  process.exit(1);
}
crawl(root, outDir, parseInt(maxPages, 10));
