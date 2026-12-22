"""Static guardrails: WCAG AAA colour math, CSP-safe markup, accessibility markup, stdlib-only server."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

STATIC = APP_DIR / "static"
PACKAGE = APP_DIR / "signcounter"


# WCAG relative luminance / contrast
def _luminance(hex_color: str) -> float:
    value = hex_color.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    r, g, b = (int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))

    def linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)


def contrast_ratio(fg: str, bg: str) -> float:
    a, b = _luminance(fg), _luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def parse_theme_tokens(css: str) -> dict[str, dict[str, str]]:
    tokens_css = (STATIC / "tokens.css").read_text(encoding="utf-8") if css is None else css
    themes: dict[str, dict[str, str]] = {}
    for theme in ("dark", "light"):
        if theme == "dark":
            pattern = re.compile(r":root,\s*\[data-theme=\"dark\"\]\s*\{(.*?)\}", re.S)
        else:
            pattern = re.compile(r"\[data-theme=\"light\"\]\s*\{(.*?)\}", re.S)
        match = pattern.search(tokens_css)
        assert match, f"theme block not found: {theme}"
        body = match.group(1)
        pairs = dict(re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", body))
        themes[theme] = {k: v.strip() for k, v in pairs.items()}
    return themes


# Every text pair used in styles.css, checked against WCAG 2.1 AAA (7:1 normal text).
TEXT_PAIRS = [
    ("--text", "--bg"),
    ("--text", "--surface"),
    ("--text", "--surface-2"),
    ("--text", "--surface-3"),
    ("--text-2", "--bg"),
    ("--text-2", "--surface"),
    ("--text-2", "--surface-2"),
    ("--text-2", "--surface-3"),
    ("--text-3", "--bg"),  # --text-3 is only used on --bg / --surface
    ("--text-3", "--surface"),
    ("--blue", "--surface"),
    ("--blue", "--surface-2"),
    ("--blue-tint-text", "--blue-tint"),
    ("--staff-tint-text", "--staff-tint"),
    ("--mint", "--surface"),
    ("--mint", "--surface-2"),
    ("--accent-ink", "--accent"),
    ("--accent-ink", "--accent-hover"),
    ("--danger-text", "--danger-tint"),
    ("--badge-high-text", "--badge-high-bg"),
    ("--badge-medium-text", "--badge-medium-bg"),
    ("--badge-low-text", "--badge-low-bg"),
]

# White text on danger buttons (WCAG AAA normal text too: >= 7:1).
LITERAL_PAIRS = [
    ("#FFFFFF", "--danger-fill"),
]

# Non-text contrast (focus indicator, WCAG 2.1 AA 3:1 minimum; we exceed AAA).
NON_TEXT_PAIRS = [
    ("--focus", "--bg"),
    ("--focus", "--surface"),
    ("--focus", "--surface-2"),
    ("--focus", "--surface-3"),
]


class ContrastTests(unittest.TestCase):
    def test_dark_theme_text_pairs_are_aaa(self):
        tokens = parse_theme_tokens(None)["dark"]
        for fg, bg in TEXT_PAIRS:
            ratio = contrast_ratio(tokens[fg], tokens[bg])
            self.assertGreaterEqual(ratio, 7.0, f"dark {fg} on {bg} = {ratio:.2f} (< 7.0)")
        for fg, bg in LITERAL_PAIRS:
            ratio = contrast_ratio(fg, tokens[bg])
            self.assertGreaterEqual(ratio, 7.0, f"dark {fg} on {bg} = {ratio:.2f} (< 7.0)")

    def test_light_theme_text_pairs_are_aaa(self):
        tokens = parse_theme_tokens(None)["light"]
        for fg, bg in TEXT_PAIRS:
            ratio = contrast_ratio(tokens[fg], tokens[bg])
            self.assertGreaterEqual(ratio, 7.0, f"light {fg} on {bg} = {ratio:.2f} (< 7.0)")
        for fg, bg in LITERAL_PAIRS:
            ratio = contrast_ratio(fg, tokens[bg])
            self.assertGreaterEqual(ratio, 7.0, f"light {fg} on {bg} = {ratio:.2f} (< 7.0)")

    def test_focus_ring_contrast_both_themes(self):
        themes = parse_theme_tokens(None)
        for theme, tokens in themes.items():
            for fg, bg in NON_TEXT_PAIRS:
                ratio = contrast_ratio(tokens[fg], tokens[bg])
                self.assertGreaterEqual(ratio, 3.0, f"{theme} {fg} on {bg} = {ratio:.2f} (< 3.0)")

    def test_every_text_and_badge_token_is_verified_somewhere(self):
        # Guard against typos: the pairs we test must exist in both themes.
        themes = parse_theme_tokens(None)
        for theme, tokens in themes.items():
            for fg, bg in TEXT_PAIRS + NON_TEXT_PAIRS:
                self.assertIn(fg, tokens, f"{theme}: {fg} missing from tokens.css")
                self.assertIn(bg, tokens, f"{theme}: {bg} missing from tokens.css")


# Markup and packaging guardrails
class StaticGuardrailTests(unittest.TestCase):
    def test_accessibility_and_privacy_markup(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        css = (STATIC / "styles.css").read_text(encoding="utf-8")
        # TTS must default to OFF (no auto-reading of health details in a public queue).
        self.assertNotRegex(html, r'id="ttsToggle"[^>]*\bchecked\b')
        self.assertIn("Off by default", html)
        # Sign-Speak job ids are shown in UI chips.
        self.assertIn('id="patientJobChip"', html)
        self.assertIn('id="staffJobChip"', html)
        # Signed repeat request (toggle) + sticky counter mirror for narrow screens.
        self.assertIn('id="repeatSignToggle"', html)
        self.assertIn('id="repeatSign"', html)
        self.assertIn('id="mirrorBar"', html)
        self.assertIn("position: sticky", css)
        self.assertIn("mirror-bar", css)

    def test_no_external_urls_in_browser_assets(self):
        allowed = ("http://www.w3.org/2000/svg",)
        for name in ("index.html", "styles.css", "tokens.css", "app.js", "favicon.svg"):
            text = (STATIC / name).read_text(encoding="utf-8")
            for url in re.findall(r"https?://[^\s\"'<>)]+", text):
                self.assertIn(url, allowed, f"external URL in {name}: {url}")
            self.assertNotIn("@import", text, f"@import not allowed in {name}")
            self.assertNotIn("<script src=\"http", text)

    def test_no_inline_scripts_or_handlers_in_index(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>", "inline <script> blocked by CSP")
        self.assertNotRegex(html, r"\son[a-z]+\s*=", "inline event handlers blocked by CSP")
        self.assertNotIn(' style="', html, "inline style attributes blocked by CSP")
        self.assertNotIn("javascript:", html)
        # only our own scripts / stylesheets
        for ref in re.findall(r'(?:src|href)="([^"]+)"', html):
            self.assertTrue(
                ref.startswith("#") or ref.startswith("/") or ref.startswith("data:"), f"unexpected reference: {ref}"
            )

    def test_required_accessibility_markup(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        css = (STATIC / "styles.css").read_text(encoding="utf-8")
        self.assertIn('lang="en"', html)
        self.assertIn('name="viewport"', html)
        self.assertIn('data-theme="dark"', html)
        self.assertIn("Skip to counter", html)
        self.assertIn('id="patientCaption"', html)
        self.assertIn('id="staffCaption"', html)
        self.assertGreaterEqual(html.count('aria-live="polite"'), 3)  # 2 captions + toast
        self.assertIn('role="status"', html)
        self.assertIn('role="alert"', html)
        self.assertIn("<dialog", html)
        self.assertIn("-webkit-backdrop-filter", css)  # supported styling present
        self.assertIn(":focus-visible", css)
        self.assertIn("outline: 3px solid var(--focus)", css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("@media print", css)
        for breakpoint in ("1080px", "720px", "420px"):
            self.assertIn(f"max-width: {breakpoint}", css)

    def test_stdlib_only_no_server_side_visit_storage(self):
        for path in list(PACKAGE.glob("*.py")) + [APP_DIR / "server.py"]:
            text = path.read_text(encoding="utf-8")
            for banned in ("import requests", "import flask", "from flask", "import fastapi", "import sqlite3", "import redis", "import boto3"):
                self.assertNotIn(banned, text, f"{path.name}: {banned}")
            for writer in ("write_text(", "write_bytes(", '.open("w"', ".open('w'", "open(path, 'w'"):
                self.assertNotIn(writer, text, f"{path.name} must not persist data ({writer})")
        # no database / storage imports in the package
        allowed_third_party = ("playwright",)
        for path in [APP_DIR / "scripts" / "visual_qa.py"]:
            text = path.read_text(encoding="utf-8")
            self.assertTrue(any(pkg in text for pkg in allowed_third_party))

    def test_quick_phrases_and_samples_cover_counter_use(self):
        from signcounter.content import DEMO_SAMPLE_CLIPS, QUICK_PHRASES
        from signcounter.summary import build_summary

        self.assertGreaterEqual(len(QUICK_PHRASES), 8)
        self.assertEqual(len({p["id"] for p in QUICK_PHRASES}), len(QUICK_PHRASES))
        joined = " ".join(p["text"] for p in QUICK_PHRASES).lower()
        for topic in ("tablet", "allerg", "insurance", "minutes", "appointment", "refill"):
            self.assertIn(topic, joined)
        for clip in DEMO_SAMPLE_CLIPS:
            self.assertTrue((APP_DIR / "static" / clip["file"]).is_file(), clip["file"])
            self.assertTrue((APP_DIR / "static" / clip["poster"].lstrip("/")).is_file(), clip["poster"])
        summary = build_summary([])
        self.assertEqual(
            [item["id"] for item in summary["checklist"]],
            ["std-allergy", "std-instructions", "std-questions"],
        )
        self.assertIn("browser tab", summary["privacy"])

    def test_readme_mentions_run_modes_and_endpoints(self):
        readme = (APP_DIR / "README.md").read_text(encoding="utf-8")
        for needle in ("python3 server.py", "SIGNSPEAK_API_KEY", "DEMO PREVIEW", "LIVE", "IRIS 5", "/sign/translations", "/sign/generations", "visual_qa.py", "unittest"):
            self.assertIn(needle, readme, f"README missing {needle}")


if __name__ == "__main__":
    unittest.main()
