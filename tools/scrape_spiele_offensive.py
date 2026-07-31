from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

START_URL = "https://www.spiele-offensive.de/Kat/Sonderangebote.html"
OUT = Path("output")
OUT.mkdir(exist_ok=True)


def clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def num(s: str | None):
    if not s:
        return None
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def accept_cookies(page):
    for pattern in [r"Alle akzeptieren", r"Akzeptieren", r"Zustimmen", r"Einverstanden", r"Accept all"]:
        try:
            loc = page.get_by_role("button", name=re.compile(pattern, re.I))
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=3000)
                page.wait_for_timeout(800)
                return
        except Exception:
            pass


def get_expected_count(page):
    text = clean(page.locator("body").inner_text())
    for pat in [r"(\d[\d.]*)\s+Artikel\s+gefunden", r"(\d[\d.]*)\s+Artikel"]:
        m = re.search(pat, text, re.I)
        if m:
            return int(m.group(1).replace(".", ""))
    return None


def choose_100(page):
    # Directly use the site's own 100-items link if present.
    candidates = page.locator("a,button,option,input")
    for i in range(min(candidates.count(), 1500)):
        node = candidates.nth(i)
        try:
            txt = clean(node.inner_text()) if node.evaluate("e => e.tagName !== 'INPUT'") else clean(node.get_attribute("value"))
            if txt != "100":
                continue
            around = clean(node.evaluate("e => e.parentElement ? e.parentElement.innerText : ''"))
            if not re.search(r"Artikel|Seite|anzeigen", around, re.I):
                continue
            tag = node.evaluate("e => e.tagName")
            if tag == "OPTION":
                node.locator("xpath=..").select_option("100")
            else:
                node.click(timeout=5000)
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(1200)
            return True
        except Exception:
            continue
    return False


def extract(page):
    return page.evaluate(r"""
    () => {
      const clean = s => (s || '').replace(/\s+/g, ' ').trim();
      const money = /(?:^|\s)(\d{1,5}(?:[.,]\d{2}))\s*€/g;
      const pctRe = /(?:-|−)\s*(\d{1,3}(?:[.,]\d+)?)\s*%|(\d{1,3}(?:[.,]\d+)?)\s*%\s*(?:Rabatt|günstiger)/i;
      const links = [...document.querySelectorAll('a[href*="/Spiel/"]')];
      const rows = [];
      const seen = new Set();

      for (const a of links) {
        const url = new URL(a.getAttribute('href'), location.href).href.split('#')[0];
        if (seen.has(url)) continue;

        let box = a;
        let selected = null;
        for (let depth = 0; depth < 10 && box; depth++, box = box.parentElement) {
          const t = clean(box.innerText);
          if (t.length >= 20 && t.length <= 2500 && /€/.test(t)) {
            selected = box;
            if (/\d+\s*%|statt|UVP|nur/i.test(t)) break;
          }
        }
        if (!selected) continue;
        const text = clean(selected.innerText);

        const nameCandidates = [
          clean(a.getAttribute('title')),
          clean(a.innerText),
          clean(selected.querySelector('h1,h2,h3,h4,h5,strong,b')?.innerText),
          clean(selected.querySelector('img')?.getAttribute('alt')),
        ].filter(x => x && x.length >= 2 && x.length <= 300);
        if (!nameCandidates.length) continue;
        let name = nameCandidates.sort((x,y) => y.length - x.length)[0];

        const prices = [...text.matchAll(money)].map(m => ({raw:m[0], value:m[1], index:m.index}));
        if (!prices.length) continue;

        let sale = null;
        const saleMatch = text.match(/(?:nur|jetzt|Aktionspreis|Sonderpreis)\s*:?[\s]*([0-9.]+,[0-9]{2})\s*€/i);
        if (saleMatch) sale = saleMatch[1];
        if (!sale) sale = prices[prices.length - 1].value;

        let old = null;
        const oldMatch = text.match(/(?:statt|UVP|bisher)\s*:?[\s]*([0-9.]+,[0-9]{2})\s*€/i);
        if (oldMatch) old = oldMatch[1];
        if (!old && prices.length >= 2) old = prices[0].value;

        const pm = text.match(pctRe);
        const discount = pm ? (pm[1] || pm[2]) : null;

        seen.add(url);
        rows.push({name, url, sale_price:sale, old_price:old, discount, text});
      }
      return rows;
    }
    """)


def next_page(page, page_no):
    # Follow a numbered pagination link in the same browser context.
    target = page_no + 1
    selectors = [
        page.get_by_role("link", name=re.compile(rf"^\s*{target}\s*$")),
        page.locator(f'a[href*="sse={target-1}"]'),
        page.locator(f'a[href*="seite={target}"]'),
    ]
    for loc in selectors:
        try:
            if loc.count():
                node = loc.first
                href = node.get_attribute("href")
                if href:
                    page.goto(urljoin(page.url, href), wait_until="domcontentloaded", timeout=60000)
                else:
                    node.click(timeout=5000)
                    page.wait_for_load_state("domcontentloaded")
                page.wait_for_timeout(1200)
                return True
        except Exception:
            pass

    for label in [r"nächste", r"weiter", r"next", r">>", r">"]:
        try:
            loc = page.get_by_role("link", name=re.compile(label, re.I))
            if loc.count():
                href = loc.first.get_attribute("href")
                if href:
                    page.goto(urljoin(page.url, href), wait_until="domcontentloaded", timeout=60000)
                else:
                    loc.first.click(timeout=5000)
                    page.wait_for_load_state("domcontentloaded")
                page.wait_for_timeout(1200)
                return True
        except Exception:
            pass
    return False


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context(
            locale="de-DE",
            viewport={"width": 1440, "height": 1200},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
        )
        page = context.new_page()
        page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
        accept_cookies(page)
        choose_100(page)

        expected = get_expected_count(page)
        print("Expected:", expected)
        all_rows = {}
        page_no = 1
        visited_urls = set()

        while page_no <= 20:
            if page.url in visited_urls:
                print("Repeated page URL, stopping:", page.url)
                break
            visited_urls.add(page.url)
            page.screenshot(path=str(OUT / f"page_{page_no}.png"), full_page=True)
            (OUT / f"page_{page_no}.html").write_text(page.content(), encoding="utf-8")

            rows = extract(page)
            before = len(all_rows)
            for row in rows:
                sale = num(row.get("sale_price"))
                old = num(row.get("old_price"))
                discount = num(row.get("discount"))
                if discount is None and sale is not None and old and old > sale:
                    discount = round((1 - sale / old) * 100, 1)
                all_rows[row["url"]] = {
                    "name": clean(row.get("name")),
                    "url": row["url"],
                    "sale_price": sale,
                    "old_price": old,
                    "discount": discount,
                    "source_page": page_no,
                }
            print(f"Page {page_no}: extracted {len(rows)}, added {len(all_rows)-before}, total {len(all_rows)}, url={page.url}")

            if expected and len(all_rows) >= expected:
                break
            if not next_page(page, page_no):
                print("No next-page link found")
                break
            page_no += 1

        context.storage_state(path=str(OUT / "storage_state.json"))
        browser.close()

    rows = sorted(all_rows.values(), key=lambda x: (x["source_page"], x["name"].casefold()))
    (OUT / "offers.json").write_text(json.dumps({"expected": expected, "count": len(rows), "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / "offers.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Назва", "Посилання", "Ціна зі знижкою, €", "Початкова ціна, €", "Знижка, %", "Сторінка"])
        for r in rows:
            w.writerow([
                r["name"], r["url"],
                "" if r["sale_price"] is None else str(r["sale_price"]).replace(".", ","),
                "" if r["old_price"] is None else str(r["old_price"]).replace(".", ","),
                "" if r["discount"] is None else str(r["discount"]).replace(".", ","),
                r["source_page"],
            ])

    print(f"FINAL expected={expected} collected={len(rows)}")
    if expected and len(rows) < expected:
        sys.exit(4)


if __name__ == "__main__":
    main()
