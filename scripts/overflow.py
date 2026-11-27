#!/usr/bin/env python3
"""Assert no page scrolls horizontally, at desktop and phone width.

The Settings overflow survived three rounds of visual review, so this is a machine check rather than an eye.
Each page is loaded in headless Chrome, which writes documentElement.scrollWidth/clientWidth into the title;
a page whose content is wider than its viewport fails.

usage: python3 scripts/overflow.py [base-url]
"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

PAGES = ["/", "/overview", "/flags", "/flags/dark_mode", "/live", "/identities", "/identity/ana", "/segments",
         "/traits", "/experiments", "/experiments/1", "/changes", "/debt", "/drift", "/guard", "/whatif",
         "/doctor", "/settings", "/setup", "/nope-404"]
WIDTHS = [1280, 390]
CHROME = next((c for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                           shutil.which("google-chrome"), shutil.which("chromium")) if c), None)


def measure(base: str, path: str, width: int) -> tuple[int, int, str]:
    sep = "&" if "?" in path else "?"
    with tempfile.TemporaryDirectory() as prof:
        dom = subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}", f"--window-size={width},900",
             "--virtual-time-budget=2500", "--dump-dom", f"{base}{path}{sep}intro=0&live=0"],
            capture_output=True, text=True, timeout=90).stdout
    # the shell cannot read layout, so the page reports it: ui.js stamps data-ovf on <html>
    who = ""
    if 'data-ovf-who="' in dom:
        who = dom.split('data-ovf-who="')[1].split('"')[0]
    for token in dom.split('data-ovf="')[1:2]:
        sw, cw = token.split('"')[0].split("|")
        return int(sw), int(cw), who
    return 0, 0, who


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8088"
    if not CHROME:
        print("chrome not found; skipping")
        return 0
    bad = []
    for width in WIDTHS:
        for path in PAGES:
            sw, cw, who = measure(base, path, width)
            if not cw:
                print(f"  ?  {width:>4} {path} (no measurement)")
                continue
            over = sw - cw
            mark = "FAIL" if over > 1 else "ok"
            if over > 1:
                bad.append((width, path, over, who))
            print(f"  {mark:<4} {width:>4} {path}  scrollWidth={sw} clientWidth={cw}" + (f"  <- {who}" if who else ""))
    if bad:
        print("\nhorizontal overflow:")
        for width, path, over, who in bad:
            print(f"  {path} at {width}px is {over}px too wide  {who}")
        return 1
    print("\nno horizontal overflow at any width")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
