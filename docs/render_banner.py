"""Render docs/hero-banner.html to docs/hero-banner.png.

Run from the repository root:

    python docs/render_banner.py

Needs Playwright (`pip install playwright && playwright install chromium`);
falls back to the machine's own Chrome if the bundled Chromium is missing.
Output is 2400x840 (1200x420 CSS px at 2x), sharp at README width on a
high-DPI screen.
"""
from pathlib import Path

from playwright.sync_api import sync_playwright

DOCS = Path(__file__).parent
WIDTH, HEIGHT, SCALE = 1200, 420, 2


def main() -> None:
    src = (DOCS / "hero-banner.html").resolve()
    out = DOCS / "hero-banner.png"
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception:
            browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(
            viewport={"width": WIDTH, "height": HEIGHT},
            device_scale_factor=SCALE,
        )
        page.goto(src.as_uri())
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out))
        browser.close()
    print(f"Wrote {out} ({WIDTH * SCALE}x{HEIGHT * SCALE})")


if __name__ == "__main__":
    main()
