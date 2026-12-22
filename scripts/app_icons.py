"""Draw the icons of the app for phones from static/icon.svg. Needs Chrome, see docs/development.md.

FLOW_TEST_CHROME=$(which chromium) uv run python scripts/app_icons.py
"""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "src" / "flow" / "server" / "static"
ICON = (STATIC / "icon.svg").read_text()
WAVES = ICON[ICON.index("<path") : ICON.index("</svg>")]

# name: size, and what to draw. Phones cut the full ones to their own shape, so these have no
# corners and leave room. The badge is the outline in Android's status bar.
FULL = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-5 -5 42 42">'
    f'<rect x="-5" y="-5" width="42" height="42" fill="#0c6a63"/>{WAVES}</svg>'
)
BADGE = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="2 2 28 28">{WAVES}</svg>'
ICONS = {
    "192": (192, ICON), "512": (512, ICON), "180": (180, FULL), "full-512": (512, FULL),
    "badge": (96, BADGE),
}  # fmt: skip

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=os.environ.get("FLOW_TEST_CHROME"))
    for name, (size, svg) in ICONS.items():
        page = browser.new_page(viewport={"width": size, "height": size})
        style = "<style>*{margin:0}svg{display:block;width:100vw;height:100vh}</style>"
        page.set_content(style + svg)
        page.screenshot(path=STATIC / "icons" / f"{name}.png", omit_background=True)
    browser.close()
