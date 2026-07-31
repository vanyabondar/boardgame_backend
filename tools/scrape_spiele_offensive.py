from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

OUT = Path("output")
OUT.mkdir(exist_ok=True)
BASE = "https://www.spiele-offensive.de"
PAGE_URL = (
    BASE + "/index.php?cmd=kategorieseite&suchwort=%20&anz=100&order=3&ls=3"
    "&sse={sse}&vf=0&verf=0&pf=0&sonder=1&kat=1&bn=%20&hr=1"
)


def clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def accept_cookies(page):
    for label in ["Alle akzeptieren", "Akzeptieren", "Zustimmen", "Einverstanden", "Accept all"]:
        try:
            loc = page.get_by_role("button", name=re.compile(label, re.I))
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=3000)
                page.wait_for_timeout(700)
                return
        except Exception:
            pass


def expected_count(page) -> int | None:
    text = clean(page.locator("body").inner_text())
    m = re.search(r"(\d[\d.]*)\s+Artikel\s+gefunden", text, re.I)
    return int(m.group(1).replace(".", "")) if m else None


def parse_page(page, page_no: int):
    raw = page.evaluate(r"""
    () => [...document.querySelectorAll('li.ala')].map(li => {
      const a = li.querySelector('a[href*="/Spiel/"]');
      if (!a) return null;
      const font = a.querySelector('font');
      return {
        name: (font?.innerText || a.getAttribute('title') || '').replace(/\s+/g, ' ').trim(),
        href: a.getAttribute('href'),
        text: (li.innerText || '').replace(/\s+/g, ' ').trim(),
        onclick: a.getAttribute('onclick') || ''
      };
    }).filter(Boolean)
    """)
    rows = []
    for item in raw:
        name = clean(item["name"])
        if not name:
            m = re.search(r"`([^`]+)`", item["onclick"])
            name = clean(m.group(1)) if m else ""
        text = clean(item["text"])
        pm = re.search(r"\bnur\s+(?:(\d{1,5})\s*,\s*(\d{2})|(\d{1,5}))\s*€", text, re.I)
        if not pm:
            raise RuntimeError(f"Price not found: {name}: {text}")
        price = float(f"{pm.group(1)}.{pm.group(2)}") if pm.group(1) else float(pm.group(3))
        dm = re.search(r"(?:^|\s)[-−]\s*(\d{1,3}(?:[.,]\d+)?)\s*%", text)
        discount = float(dm.group(1).replace(",", ".")) if dm else None
        rows.append({
            "name": name,
            "url": urljoin(BASE, item["href"]).split("#")[0],
            "sale_price": price,
            "discount": discount,
            "source_page": page_no,
        })
    return rows


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context(
            locale="de-DE",
            viewport={"width": 1440, "height": 1200},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
        )
        page = context.new_page()
        all_rows = {}
        expected = None

        for sse in range(20):
            page.goto(PAGE_URL.format(sse=sse), wait_until="domcontentloaded", timeout=60000)
            if sse == 0:
                accept_cookies(page)
                page.reload(wait_until="domcontentloaded")
                expected = expected_count(page)
                print("Expected:", expected)
            rows = parse_page(page, sse + 1)
            print(f"Page {sse+1}: cards={len(rows)} url={page.url}")
            page.screenshot(path=str(OUT / f"page_{sse+1}.png"), full_page=True)
            (OUT / f"page_{sse+1}.html").write_text(page.content(), encoding="utf-8")
            for row in rows:
                if row["url"] in all_rows:
                    raise RuntimeError(f"Duplicate URL in stable order: {row['url']}")
                all_rows[row["url"]] = row
            if expected is not None and len(all_rows) >= expected:
                break
            if not rows:
                break

        context.storage_state(path=str(OUT / "storage_state.json"))
        browser.close()

    rows = list(all_rows.values())
    result = {"expected": expected, "count": len(rows), "rows": rows}
    (OUT / "offers.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / "offers.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Назва", "Посилання", "Ціна зі знижкою, €", "Знижка, %", "Сторінка"])
        for r in rows:
            w.writerow([
                r["name"], r["url"], str(r["sale_price"]).replace(".", ","),
                "" if r["discount"] is None else str(r["discount"]).replace(".", ","),
                r["source_page"],
            ])

    missing_discount = sum(r["discount"] is None for r in rows)
    print(f"FINAL expected={expected} collected={len(rows)} missing_discount={missing_discount}")
    if expected is None or len(rows) != expected:
        sys.exit(4)


if __name__ == "__main__":
    main()
