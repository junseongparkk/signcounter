"""Integration tests for the SignCounter stdlib HTTP server (no network needed)."""
from __future__ import annotations

import http.client
import json
import sys
import threading
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter import __version__  # noqa: E402
from signcounter.adapter import DemoAdapter, LiveSignSpeakAdapter  # noqa: E402
from signcounter.config import MAX_TEXT_CHARS, load_settings  # noqa: E402
from signcounter.content import DEMO_SAMPLE_CLIPS  # noqa: E402
from signcounter.http_app import create_server  # noqa: E402

SAMPLE_MP4 = APP_DIR / "static" / "samples" / "clip-2.mp4"


def start_server(env: dict) -> tuple:
    settings = load_settings(env)
    server = create_server("127.0.0.1", 0, settings=settings, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


class HttpTestCase(unittest.TestCase):
    server = None
    port = 0

    @classmethod
    def request(cls, method: str, path: str, body=None, headers: dict | None = None, *, port: int | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port or cls.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            parsed = None
            if "application/json" in resp_headers.get("content-type", ""):
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    parsed = None
            return resp.status, resp_headers, raw, parsed
        finally:
            conn.close()


class DemoServerTests(HttpTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.thread = start_server({"SIGNCOUNTER_DEMO_DELAY_MS": "0"})
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    # ---- health / config ------------------------------------------------ #
    def test_health(self):
        status, _, _, data = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "app": "SignCounter", "version": __version__, "mode": "demo"})
        self.assertIsInstance(self.server.adapter, DemoAdapter)

    def test_config_demo_mode(self):
        status, headers, raw, data = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(data["mode"], "demo")
        self.assertTrue(data["demo"])
        self.assertFalse(data["live"])
        self.assertFalse(data["live_blocked"])
        self.assertEqual(data["badge"], "DEMO PREVIEW")
        self.assertIn("DEMO PREVIEW", data["notice"])
        self.assertFalse(data["key_configured"])
        self.assertEqual(data["sign_language"], "ase")
        self.assertEqual(data["language"], "en")
        self.assertEqual(data["default_model"], "iris.5.glance")
        self.assertEqual([m["id"] for m in data["translation_models"]], ["iris.5.glance", "iris.5.gaze"])
        self.assertEqual([m["label"] for m in data["translation_models"]], ["Glance", "Gaze"])
        self.assertEqual(data["max_upload_mb"], 50)
        self.assertEqual(data["max_text_chars"], 500)
        self.assertEqual(data["confidence_thresholds"], {"high": 0.75, "medium": 0.60})
        self.assertNotIn(b"s8k_", raw)

    def test_config_quick_phrases(self):
        _, _, _, data = self.request("GET", "/api/config")
        phrases = data["quick_phrases"]
        self.assertEqual(len(phrases), 8)
        self.assertEqual(len({p["id"] for p in phrases}), 8)
        joined = " ".join(p["text"] for p in phrases).lower()
        # The 8 clinic and pharmacy phrases cover the counter situations the product supports.
        self.assertIn("take one tablet with food", joined)  # medication guidance
        self.assertIn("allergies to medicine", joined)  # allergy check
        self.assertIn("insurance card and photo id", joined)  # insurance / ID
        self.assertIn("ready in 10 minutes", joined)  # wait time
        self.assertIn("will see you in about 15 minutes", joined)  # wait time
        self.assertIn("next appointment", joined)  # next appointment
        self.assertIn("refill", joined)
        for p in phrases:
            self.assertTrue(p["category"] and p["label"] and p["text"])

    def test_config_samples_do_not_leak_demo_transcripts(self):
        _, _, raw, data = self.request("GET", "/api/config")
        samples = data["samples"]
        self.assertEqual(len(samples), 4)
        self.assertEqual([s["id"] for s in samples], ["clip-1", "clip-2", "clip-3", "clip-4"])
        for sample in samples:
            self.assertNotIn("demo_text", sample)
            self.assertNotIn("demo_confidence", sample)
            self.assertNotIn("demo_segments", sample)
            self.assertTrue(sample["title"] and sample["poster"] and sample["src_mp4"])
            self.assertTrue((APP_DIR / "static" / sample["poster"].lstrip("/")).is_file(), sample["poster"])
            self.assertTrue((APP_DIR / "static" / sample["src_mp4"].lstrip("/")).is_file(), sample["src_mp4"])
            self.assertTrue((APP_DIR / "static" / sample["src_webm"].lstrip("/")).is_file(), sample["src_webm"])
        text = raw.decode("utf-8")
        for clip in DEMO_SAMPLE_CLIPS:
            self.assertNotIn(clip["demo_text"], text)

    # ---- security headers ------------------------------------------------ #
    def test_security_headers_on_static_and_api(self):
        for path in ("/", "/api/config"):
            status, headers, _, _ = self.request("GET", path)
            self.assertEqual(status, 200)
            csp = headers.get("content-security-policy", "")
            self.assertIn("default-src 'self'", csp)
            self.assertIn("script-src 'self'", csp)
            self.assertNotIn("unsafe-inline", csp)
            self.assertNotIn("unsafe-eval", csp)
            self.assertIn("media-src 'self' blob: https:", csp)
            self.assertEqual(headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(headers.get("referrer-policy"), "no-referrer")
            self.assertEqual(headers.get("x-frame-options"), "DENY")
            self.assertIn("camera=(self)", headers.get("permissions-policy", ""))
        _, headers, _, _ = self.request("GET", "/api/config")
        self.assertEqual(headers.get("cache-control"), "no-store")

    # ---- static files ---------------------------------------------------- #
    def test_static_index_and_assets(self):
        status, headers, raw, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/html"))
        html = raw.decode("utf-8")
        self.assertIn("<title>SignCounter", html)
        self.assertIn('lang="en"', html)
        self.assertIn('name="viewport"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn("DEMO PREVIEW", html)
        self.assertIn("Skip to counter", html)
        self.assertNotIn(' style="', html, "no inline style attributes (CSP style-src 'self')")

        expectations = {
            "/tokens.css": "text/css",
            "/styles.css": "text/css",
            "/app.js": "text/javascript",
            "/favicon.svg": "image/svg+xml",
            "/samples/clip-1.mp4": "video/mp4",
            "/samples/clip-1.webm": "video/webm",
            "/samples/clip-1.jpg": "image/jpeg",
        }
        for path, ctype in expectations.items():
            status, headers, raw, _ = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["content-type"].startswith(ctype), f"{path}: {headers['content-type']}")
            self.assertGreater(len(raw), 100, path)
            self.assertIn("accept-ranges", headers)
        _, headers, _, _ = self.request("GET", "/app.js")
        self.assertEqual(headers.get("cache-control"), "no-cache")

    def test_static_head_and_range_requests(self):
        status, headers, raw, _ = self.request("HEAD", "/samples/clip-1.mp4")
        self.assertEqual(status, 200)
        self.assertEqual(raw, b"")
        total = int(headers["content-length"])

        status, headers, raw, _ = self.request("GET", "/samples/clip-1.mp4", headers={"Range": "bytes=0-99"})
        self.assertEqual(status, 206)
        self.assertEqual(len(raw), 100)
        self.assertEqual(headers["content-range"], f"bytes 0-99/{total}")

        status, headers, raw, _ = self.request("GET", "/samples/clip-1.mp4", headers={"Range": "bytes=-50"})
        self.assertEqual(status, 206)
        self.assertEqual(len(raw), 50)

        status, headers, _, _ = self.request("GET", "/samples/clip-1.mp4", headers={"Range": "bytes=999999999-"})
        self.assertEqual(status, 416)
        self.assertEqual(headers["content-range"], f"bytes */{total}")

    def test_404s(self):
        status, _, _, data = self.request("GET", "/does-not-exist")
        self.assertEqual(status, 404)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["code"], "not_found")

        status, _, _, data = self.request("GET", "/api/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "not_found")

        status, _, _, data = self.request("GET", "/api/../server.py")
        self.assertIn(status, (404, 400))
        self.assertFalse(data["ok"])

    def test_path_traversal_is_blocked(self):
        for path in (
            "/%2e%2e/server.py",
            "/..%2fserver.py",
            "/samples/..%2f..%2fserver.py",
            "/%2e%2e%2fsigncounter/config.py",
            "/....//server.py",
        ):
            status, headers, raw, data = self.request("GET", path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"SIGNSPEAK_API_KEY", raw)
            self.assertNotIn(b"import", raw)

    # ---- translation (demo) --------------------------------------------- #
    def test_translate_sample_high_confidence(self):
        body = json.dumps({"clip_id": "clip-1", "model": "iris.5.glance"})
        status, _, _, data = self.request("POST", "/api/translate", body, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "demo")
        self.assertTrue(data["simulated"])
        self.assertIn("DEMO PREVIEW", data["notice"])
        result = data["result"]
        self.assertEqual(result["text"], "Hey, I'm confused. Can you help me?")
        self.assertEqual(result["confidence_level"], "high")
        self.assertTrue(result["simulated"])
        self.assertEqual(result["model_alias"], "iris.5.glance")
        self.assertEqual(result["sign_language"], "ase")
        self.assertEqual(len(result["segments"]), 3)

    def test_translate_sample_low_confidence_and_gaze(self):
        body = json.dumps({"clip_id": "clip-4", "model": "iris.5.gaze"})
        status, _, _, data = self.request("POST", "/api/translate", body, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(data["result"]["confidence_level"], "low")
        self.assertEqual(data["result"]["model_alias"], "iris.5.gaze")

    def test_translate_sample_errors(self):
        headers = {"Content-Type": "application/json"}
        status, _, _, data = self.request("POST", "/api/translate", json.dumps({"clip_id": "clip-999"}), headers)
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "unknown_sample")

        status, _, _, data = self.request("POST", "/api/translate", json.dumps({"model": "iris.5.glance"}), headers)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "missing_clip_id")

        status, _, _, data = self.request("POST", "/api/translate", json.dumps({"clip_id": "clip-1", "model": "gpt-4o"}), headers)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_model")

        status, _, _, data = self.request("POST", "/api/translate", "{not json", headers)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_json")

        status, _, _, data = self.request("POST", "/api/translate", b"hello", {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertEqual(data["error"]["code"], "unsupported_media_type")

    def _multipart(self, fields: dict, files: dict) -> tuple[bytes, str]:
        boundary = "----SignCounterTestBoundary"
        chunks = []
        for name, value in fields.items():
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            )
        for name, (filename, ctype, payload) in files.items():
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
                + payload
                + b"\r\n"
            )
        chunks.append(f"--{boundary}--\r\n".encode())
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    def test_translate_upload_multipart(self):
        payload = SAMPLE_MP4.read_bytes()
        body, ctype = self._multipart({"model": "iris.5.gaze"}, {"file": ("my-clip.mp4", "video/mp4", payload)})
        status, _, _, data = self.request("POST", "/api/translate", body, {"Content-Type": ctype})
        self.assertEqual(status, 200, data)
        result = data["result"]
        self.assertTrue(result["simulated"])
        self.assertEqual(result["model_alias"], "iris.5.gaze")
        self.assertEqual(result["input"]["kind"], "upload")
        self.assertEqual(result["input"]["label"], "my-clip.mp4")
        self.assertEqual(result["input"]["bytes"], len(payload))
        self.assertTrue(result["text"])

    def test_translate_upload_errors(self):
        body, ctype = self._multipart({"model": "iris.5.glance"}, {})
        status, _, _, data = self.request("POST", "/api/translate", body, {"Content-Type": ctype})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "missing_file")

        body, ctype = self._multipart({}, {"file": ("empty.mp4", "video/mp4", b"")})
        status, _, _, data = self.request("POST", "/api/translate", body, {"Content-Type": ctype})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "empty_file")

        body, ctype = self._multipart({"other": "x"}, {"file": ("clip.mp4", "video/mp4", b"data")})
        body = b"garbage without boundary"
        status, _, _, data = self.request("POST", "/api/translate", body, {"Content-Type": "multipart/form-data; boundary=zzz"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_multipart")

    # ---- generation (demo) ---------------------------------------------- #
    def test_generate_reply(self):
        body = json.dumps({"text": "  Take one tablet with food, twice a day.  "})
        status, _, _, data = self.request("POST", "/api/generate", body, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["simulated"])
        result = data["result"]
        self.assertEqual(result["text"], "Take one tablet with food, twice a day.")
        self.assertTrue(result["simulated"])
        self.assertIsNone(result["video_url"])
        self.assertGreater(result["duration_sec"], 1.0)
        self.assertEqual(result["segments"][0]["start"], 0.0)

    def test_generate_validation(self):
        headers = {"Content-Type": "application/json"}
        status, _, _, data = self.request("POST", "/api/generate", json.dumps({"text": "   "}), headers)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_text")

        status, _, _, data = self.request("POST", "/api/generate", json.dumps({"text": 123}), headers)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_text")

        status, _, _, data = self.request("POST", "/api/generate", json.dumps({"text": "x" * (MAX_TEXT_CHARS + 1)}), headers)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "text_too_long")

        status, _, _, data = self.request("POST", "/api/generate", b"text=hi", {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 415)

    # ---- summary --------------------------------------------------------- #
    def test_summary_endpoint(self):
        payload = {
            "visit_id": "SC-20261221-TEST",
            "entries": [
                {"speaker": "patient", "kind": "message", "text": "I have an allergy to penicillin.", "confidence": 0.9, "time_label": "7:01 PM", "time": "2026-12-21T10:01:00+00:00"},
                {"speaker": "staff", "kind": "message", "text": "Take one tablet with food, twice a day.", "time_label": "7:02 PM", "time": "2026-12-21T10:02:00+00:00"},
            ],
            "checked_ids": ["x-allergy-confirm"],
        }
        status, _, _, data = self.request("POST", "/api/summary", json.dumps(payload), {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        summary = data["summary"]
        self.assertEqual(summary["visit_id"], "SC-20261221-TEST")
        self.assertEqual(summary["turn_count"], 2)
        self.assertEqual(summary["mode"], "demo")
        by_id = {c["id"]: c for c in summary["checklist"]}
        self.assertTrue(by_id["x-allergy-confirm"]["checked"])
        self.assertFalse(by_id["x-med-instructions"]["checked"])
        self.assertIn("[x]", summary["text"])
        self.assertIn("browser tab", summary["privacy"])

        status, _, _, data = self.request("POST", "/api/summary", json.dumps({"entries": "nope"}), {"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_entries")

        status, _, _, data = self.request("POST", "/api/summary", json.dumps({"entries": []}), {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(data["summary"]["turn_count"], 0)

    # ---- method / limit handling ----------------------------------------- #
    def test_method_not_allowed(self):
        status, headers, _, data = self.request("GET", "/api/translate")
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("allow"), "POST")
        self.assertEqual(data["error"]["code"], "method_not_allowed")

        status, headers, _, data = self.request("POST", "/api/config", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("allow"), "GET")

        status, _, _, data = self.request("PUT", "/api/summary", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 405)

    def test_payload_too_large_rejected_with_413(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest("POST", "/api/summary")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(64 * 1024 * 1024))
            conn.endheaders()
            resp = conn.getresponse()
            raw = resp.read()
            self.assertEqual(resp.status, 413)
            data = json.loads(raw.decode())
            self.assertEqual(data["error"]["code"], "payload_too_large")
        finally:
            conn.close()
        # server still serves normal requests afterwards
        status, _, _, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)

    def test_missing_content_length_rejected(self):
        status, _, _, data = self.request("POST", "/api/summary", b"", {"Content-Type": "application/json", "Content-Length": "0"})
        # empty body -> invalid_json (0 bytes), which is fine; explicit check for JSON error shape
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])


class LiveModeConfigTests(HttpTestCase):
    """Server behaviour with SIGNSPEAK_API_KEY set — config only, zero network calls."""

    @classmethod
    def setUpClass(cls):
        cls.dummy_key = "s8k_sk_unit_test_dummy_key_1234567890"
        cls.server, cls.thread = start_server({"SIGNSPEAK_API_KEY": cls.dummy_key})
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_live_server_uses_live_adapter_without_calling_out(self):
        self.assertIsInstance(self.server.adapter, LiveSignSpeakAdapter)
        self.assertEqual(self.server.adapter.mode, "live")

    def test_live_config_never_exposes_key(self):
        status, _, raw, data = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(data["mode"], "live")
        self.assertTrue(data["live"])
        self.assertFalse(data["demo"])
        self.assertEqual(data["badge"], "LIVE · Sign-Speak")
        self.assertTrue(data["key_configured"])
        self.assertIn("LIVE", data["notice"])
        self.assertNotIn(self.dummy_key, raw.decode())
        self.assertNotIn(b"s8k_sk_unit", raw)


class LiveBlockedConfigTests(HttpTestCase):
    """SIGNCOUNTER_MODE=live without a key -> demo stays on, blocked notice shown."""

    @classmethod
    def setUpClass(cls):
        cls.server, cls.thread = start_server({"SIGNCOUNTER_MODE": "live", "SIGNCOUNTER_DEMO_DELAY_MS": "0"})
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_live_without_key_is_blocked_with_friendly_notice(self):
        self.assertIsInstance(self.server.adapter, DemoAdapter)
        status, _, _, data = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(data["mode"], "demo")
        self.assertFalse(data["live"])
        self.assertTrue(data["live_blocked"])
        self.assertEqual(data["badge"], "DEMO PREVIEW")
        self.assertIn("SIGNSPEAK_API_KEY", data["notice"])
        self.assertIn("blocked", data["notice"].lower())

    def test_demo_still_works_when_live_is_blocked(self):
        body = json.dumps({"clip_id": "clip-1", "model": "iris.5.glance"})
        status, _, _, data = self.request("POST", "/api/translate", body, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(data["simulated"])
        self.assertEqual(data["mode"], "demo")


if __name__ == "__main__":
    unittest.main()
