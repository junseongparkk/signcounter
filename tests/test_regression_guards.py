"""Browser checks for two interaction and layout guards.

Both tests drive the shipped page in headless Chromium against an in-process
DEMO server:

* Try again is ignored while a translation request is still in flight, so a
  repeated activation cannot send a second request.
* The phone breakpoint block (max-width: 420px) introduces no colour literals;
  it only reuses the existing theme tokens, and its offer CTA layout is applied
  on a small screen.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter.config import load_settings  # noqa: E402
from signcounter.http_app import create_server  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - browser checks skip without Playwright
    sync_playwright = None

COLOR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(")
COLOR_PROPERTY_HINTS = ("color", "background", "border", "outline", "shadow", "fill", "stroke")


def _prepare_browser_env() -> None:
    """Point Playwright at a locally installed browser bundle when present."""
    for parent in Path(__file__).resolve().parents:
        browsers = parent / ".pw-browsers"
        if browsers.is_dir() and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers)
        libs = parent / ".libs" / "usr" / "lib" / "x86_64-linux-gnu"
        if libs.is_dir() and "LD_LIBRARY_PATH" not in os.environ:
            os.environ["LD_LIBRARY_PATH"] = str(libs)


def wait_until(fn, timeout: float = 10.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = fn()
            if last:
                return last
        except Exception:  # noqa: BLE001 - poll while the page settles
            last = None
        time.sleep(interval)
    return last


class ClickAndPhoneGuardTests(unittest.TestCase):
    server = None
    browser = None
    pw = None
    base_url = ""

    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("playwright is not installed")
        _prepare_browser_env()
        settings = load_settings({"SIGNCOUNTER_DEMO_DELAY_MS": "0"})
        cls.server = create_server("127.0.0.1", 0, settings=settings, quiet=True)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001 - browser binary not installed
            cls.pw.stop()
            cls.pw = None
            cls.server.shutdown()
            cls.server.server_close()
            cls.server = None
            raise unittest.SkipTest(f"Chromium is not available for the browser guard checks: {exc}")

    @classmethod
    def tearDownClass(cls):
        if cls.browser is not None:
            cls.browser.close()
        if cls.pw is not None:
            cls.pw.stop()
        if cls.server is not None:
            cls.server.shutdown()
            cls.server.server_close()

    def test_try_again_is_ignored_while_a_translation_is_in_flight(self):
        context = self.browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page = context.new_page()
        page.on("dialog", lambda d: d.accept())
        translate_calls: list[str] = []
        held: list = []

        def handle_translate(route):
            translate_calls.append(route.request.url)
            if len(translate_calls) == 1:
                route.fulfill(
                    status=500,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "ok": False,
                            "error": {
                                "code": "signspeak_unavailable",
                                "message": "Sign-Speak is temporarily unavailable. Please try again in a moment.",
                            },
                        }
                    ),
                )
            elif len(translate_calls) == 2:
                held.append(route)  # keep the retried request in flight
            else:
                route.continue_()

        page.route("**/api/translate", handle_translate)
        page.goto(self.base_url + "/", wait_until="networkidle")
        self.assertTrue(wait_until(lambda: page.locator("#clipList .clip").count() == 4))

        page.locator("#clipList .clip").nth(0).click()
        self.assertTrue(wait_until(lambda: page.locator("#patientRetryBtn").get_attribute("hidden") is None))
        self.assertEqual(len(translate_calls), 1)

        # The first real click on Try again starts the request that will be held in flight.
        page.locator("#patientRetryBtn").click()
        self.assertTrue(wait_until(lambda: len(held) == 1, timeout=6.0), "the retried request should be in flight")
        self.assertEqual(len(translate_calls), 2)
        self.assertEqual(page.locator("#patientStage").get_attribute("aria-busy"), "true")

        # Duplicate activations that arrive while that request is in flight are ignored.
        page.evaluate(
            """() => {
              const btn = document.getElementById('patientRetryBtn');
              for (let i = 0; i < 3; i++) btn.dispatchEvent(new MouseEvent('click', { bubbles: true }));
            }"""
        )
        page.wait_for_timeout(400)
        self.assertEqual(len(translate_calls), 2, "an in-flight retry must not send another request")

        held.pop().continue_()
        self.assertTrue(
            wait_until(lambda: page.locator('#patientStage[data-state="result"]').count() == 1, timeout=6.0)
        )
        self.assertEqual(page.locator("#timelineList .timeline__item").count(), 1)
        self.assertEqual(page.locator("#patientStage").get_attribute("aria-busy"), "false")
        context.close()

    def test_phone_breakpoint_block_adds_no_new_colors(self):
        context = self.browser.new_context(
            viewport={"width": 400, "height": 800},
            device_scale_factor=2,
            is_mobile=True,
            has_touch=True,
            color_scheme="dark",
        )
        page = context.new_page()
        page.goto(self.base_url + "/", wait_until="networkidle")
        self.assertTrue(wait_until(lambda: page.locator("#clipList .clip").count() == 4))

        block = page.evaluate(
            """() => {
              const found = { mediaFound: false, declarations: [] };
              for (const sheet of document.styleSheets) {
                let rules;
                try { rules = sheet.cssRules; } catch (e) { continue; }
                for (const rule of rules) {
                  if (rule.type === CSSRule.MEDIA_RULE && /max-width:\\s*420px/.test(rule.conditionText)) {
                    found.mediaFound = true;
                    for (const inner of rule.cssRules) {
                      const style = inner.style;
                      for (let i = 0; i < style.length; i++) {
                        found.declarations.push([inner.selectorText, style[i], style.getPropertyValue(style[i]).trim()]);
                      }
                    }
                  }
                }
              }
              return found;
            }"""
        )
        self.assertTrue(block["mediaFound"], "the 420px media block should be loaded")
        self.assertGreater(len(block["declarations"]), 0)
        for selector, prop, value in block["declarations"]:
            if any(hint in prop.lower() for hint in COLOR_PROPERTY_HINTS):
                self.assertNotRegex(value, COLOR_LITERAL, f"{selector} {prop}: {value}")

        # The layout rules from that block are in effect on a small screen.
        page.locator("#clipList .clip").nth(3).tap()
        self.assertTrue(
            wait_until(
                lambda: page.locator('#patientStage[data-state="result"]').count() == 1
                and "phone" in page.locator("#patientCaption").inner_text().lower()
                and page.locator("#escalateCard").get_attribute("hidden") is None
            )
        )
        page.wait_for_timeout(50)
        # The primary button fades its background over 0.15 s when the offer card
        # appears; wait for that transition to settle instead of racing a fixed sleep.
        accent_hex = page.evaluate(
            "() => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim().toUpperCase()"
        )
        wait_until(
            lambda: page.evaluate(
                """(target) => {
                  const m = String(getComputedStyle(document.getElementById('escalateBtn')).backgroundColor).match(/\\d+/g);
                  if (!m || m.length < 3) return false;
                  const hex = '#' + m.slice(0, 3).map((n) => Number(n).toString(16).padStart(2, '0')).join('').toUpperCase();
                  return hex === target;
                }""",
                accent_hex,
            ),
            timeout=2.0,
        )
        metrics = page.evaluate(
            """() => {
              const hex = (rgb) => {
                const m = String(rgb).match(/\\d+/g);
                if (!m || m.length < 3) return String(rgb);
                return '#' + m.slice(0, 3).map((n) => Number(n).toString(16).padStart(2, '0')).join('').toUpperCase();
              };
              const btn = document.getElementById('escalateBtn');
              const label = document.getElementById('escalateBtnLabel');
              const icon = document.querySelector('#escalateCard .escalate-card__icon');
              const card = document.getElementById('escalateCard');
              const cs = getComputedStyle(btn);
              const root = getComputedStyle(document.documentElement);
              return {
                iconDisplay: icon ? getComputedStyle(icon).display : null,
                fontSize: parseFloat(cs.fontSize),
                textWrap: cs.textWrap || getComputedStyle(label).textWrap,
                minHeight: parseFloat(cs.minHeight),
                btnWidth: Math.round(btn.getBoundingClientRect().width),
                cardWidth: Math.round(card.getBoundingClientRect().width),
                colorHex: hex(cs.color),
                bgHex: hex(cs.backgroundColor),
                accent: root.getPropertyValue('--accent').trim().toUpperCase(),
                accentInk: root.getPropertyValue('--accent-ink').trim().toUpperCase(),
              };
            }"""
        )
        self.assertEqual(metrics["iconDisplay"], "none")
        self.assertEqual(metrics["fontSize"], 16)
        self.assertEqual(metrics["textWrap"], "balance")
        self.assertGreaterEqual(metrics["minHeight"], 56)
        self.assertLessEqual(metrics["btnWidth"], metrics["cardWidth"])
        self.assertEqual(metrics["colorHex"], metrics["accentInk"])
        self.assertEqual(metrics["bgHex"], metrics["accent"])
        context.close()


if __name__ == "__main__":
    unittest.main()
