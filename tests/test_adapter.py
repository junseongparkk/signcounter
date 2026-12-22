"""Unit tests for the SignCounter adapter layer (Demo + Live Sign-Speak)."""
from __future__ import annotations

import itertools
import json
import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter import __version__  # noqa: E402
from signcounter.adapter import (  # noqa: E402
    AdapterError,
    AdapterInputError,
    AdapterNotConfigured,
    DemoAdapter,
    HttpResponse,
    LiveSignSpeakAdapter,
    build_upload_multipart,
    confidence_level,
    create_adapter,
    estimate_signing_segments,
    resolve_model,
    validate_text,
)
from signcounter.config import (  # noqa: E402
    CONFIDENCE_HIGH,
    CONFIDENCE_MEDIUM,
    MAX_TEXT_CHARS,
    load_settings,
)
from signcounter.content import DEMO_SAMPLE_CLIPS  # noqa: E402

FAKE_KEY = "s8k_sk_unit_test_key_should_never_leak_123"
BASE = "https://api.sign-speak.test/v1"


class FakeSignSpeak:
    """Scripted fake transport for the Sign-Speak REST API."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.routes: dict[tuple[str, str], list] = {}

    def route(self, method: str, path: str, *responses) -> "FakeSignSpeak":
        self.routes[(method, path)] = list(responses)
        return self

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(BASE, "")
        self.calls.append({"method": method, "url": url, "path": path, "headers": dict(headers), "body": body, "timeout": timeout})
        key = (method, path)
        if key not in self.routes:
            raise AssertionError(f"unexpected Sign-Speak call: {method} {path}")
        queue = self.routes[key]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(item):
            item = item(self.calls[-1])
        if isinstance(item, Exception):
            raise item
        status, payload = item
        if isinstance(payload, bytes):
            raw = payload
        elif isinstance(payload, str):
            raw = payload.encode()
        else:
            raw = json.dumps(payload).encode()
        return HttpResponse(status=status, headers={"content-type": "application/json"}, body=raw)

    def paths(self, method: str | None = None) -> list[str]:
        return [f"{c['method']} {c['path']}" for c in self.calls if method is None or c["method"] == method]


def make_live(api: FakeSignSpeak, **kwargs) -> LiveSignSpeakAdapter:
    clock_state = {"t": 0.0}

    def sleep(seconds: float) -> None:
        clock_state["t"] += seconds

    defaults = dict(
        transport=api,
        sleep=sleep,
        clock=lambda: clock_state["t"],
        poll_interval_s=1.0,
        file_wait_s=20.0,
        job_wait_s=60.0,
        timeout_s=10.0,
    )
    defaults.update(kwargs)
    return LiveSignSpeakAdapter(FAKE_KEY, base_url=BASE, **defaults)


def script_translation(api: FakeSignSpeak, *, status: str = "completed") -> None:
    api.route("POST", "/files", (201, {"id": "file_1", "object": "file", "status": "processing", "bytes": 10, "purpose": "input", "created_at": 1}))
    api.route(
        "GET",
        "/files/file_1",
        (200, {"id": "file_1", "status": "processing"}),
        (200, {"id": "file_1", "status": "ready", "mime_type": "video/mp4", "duration_sec": 3.37}),
    )
    api.route("POST", "/sign/translations", (202, {"id": "slrtx_1", "object": "sign.translation", "status": "queued", "model": "iris.5.glance"}))
    if status == "completed":
        api.route(
            "GET",
            "/sign/translations/slrtx_1",
            (200, {"id": "slrtx_1", "status": "in_progress"}),
            (
                200,
                {
                    "id": "slrtx_1",
                    "object": "sign.translation",
                    "status": "completed",
                    "model": "iris.5.glance-2026-12-01",
                    "sign_language": "ase",
                    "language": "en",
                    "text": "  Hey, I'm confused. Can you help me?  ",
                    "confidence": 0.91,
                    "segments": [
                        {"id": "seg_1", "start": 0.0, "end": 1.2, "text": "Hey,"},
                        {"id": "seg_2", "start": 1.2, "end": 3.1, "text": "I'm confused. Can you help me?"},
                    ],
                    "usage": {"input_seconds": 3.37},
                },
            ),
        )
    elif status == "failed":
        api.route(
            "GET",
            "/sign/translations/slrtx_1",
            (200, {"id": "slrtx_1", "status": "failed", "error": {"type": "api_error", "code": "internal_error", "message": "Decoder crashed"}}),
        )
    api.route("DELETE", "/files/file_1", (204, b""))


# Pure helpers
class HelperTests(unittest.TestCase):
    def test_confidence_level_thresholds(self):
        self.assertEqual(confidence_level(1.0), "high")
        self.assertEqual(confidence_level(CONFIDENCE_HIGH), "high")
        self.assertEqual(confidence_level(CONFIDENCE_HIGH - 0.001), "medium")
        self.assertEqual(confidence_level(CONFIDENCE_MEDIUM), "medium")
        self.assertEqual(confidence_level(CONFIDENCE_MEDIUM - 0.001), "low")
        self.assertEqual(confidence_level(0.0), "low")
        self.assertEqual(confidence_level(None), "unknown")
        self.assertEqual(confidence_level("not-a-number"), "unknown")  # type: ignore[arg-type]

    def test_resolve_model(self):
        self.assertEqual(resolve_model(None), "iris.5.glance")
        self.assertEqual(resolve_model("iris.5.gaze"), "iris.5.gaze")
        with self.assertRaises(AdapterInputError) as ctx:
            resolve_model("gpt-4o")
        self.assertEqual(ctx.exception.code, "invalid_model")
        self.assertEqual(ctx.exception.status, 400)

    def test_validate_text(self):
        self.assertEqual(validate_text("  Hello  "), "Hello")
        for bad in ("", "   ", None, 123, ["hi"]):
            with self.assertRaises(AdapterInputError) as ctx:
                validate_text(bad)
            self.assertEqual(ctx.exception.code, "invalid_text")
        with self.assertRaises(AdapterInputError) as ctx:
            validate_text("a" * (MAX_TEXT_CHARS + 1))
        self.assertEqual(ctx.exception.code, "text_too_long")

    def test_estimate_signing_segments_are_ordered_and_cover_text(self):
        segments, duration = estimate_signing_segments("Take one tablet with food, twice a day.")
        self.assertGreaterEqual(len(segments), 2)
        self.assertEqual(segments[0]["start"], 0.0)
        for prev, nxt in zip(segments, segments[1:]):
            self.assertLessEqual(prev["end"], nxt["start"])
        self.assertAlmostEqual(segments[-1]["end"], duration, places=2)
        joined = " ".join(s["text"] for s in segments)
        for word in ("Take", "tablet", "food", "twice", "day."):
            self.assertIn(word, joined)

    def test_upload_multipart_puts_purpose_before_file(self):
        body, content_type = build_upload_multipart('my "clip"\r\n.mp4', "video/mp4", b"DATA", boundary="BOUND")
        self.assertEqual(content_type, "multipart/form-data; boundary=BOUND")
        purpose_at = body.index(b'name="purpose"')
        file_at = body.index(b'name="file"')
        self.assertLess(purpose_at, file_at, "purpose part must be sent before the file part")
        self.assertIn(b"input", body[purpose_at:file_at])
        self.assertIn(b'filename="my clip.mp4"\r\nContent-Type: video/mp4\r\n\r\nDATA\r\n', body)
        filename_value = body.split(b'filename="', 1)[1].split(b'"', 1)[0]
        self.assertNotIn(b"\r", filename_value)
        self.assertNotIn(b"\n", filename_value)
        self.assertTrue(body.endswith(b"--BOUND--\r\n"))

    def test_upload_multipart_falls_back_to_safe_content_type(self):
        body, _ = build_upload_multipart("clip.mp4", "not a mime type\r\nX: y", b"DATA", boundary="B")
        self.assertIn(b"Content-Type: video/mp4\r\n", body)


# Demo adapter
class DemoAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = DemoAdapter(delay_ms=0)

    def test_translate_sample_high_confidence(self):
        clip = DEMO_SAMPLE_CLIPS[0]
        result = self.adapter.translate_sample(clip, "iris.5.glance")
        self.assertTrue(result["id"].startswith("demo_tr_"))
        self.assertEqual(result["text"], "Hey, I'm confused. Can you help me?")
        self.assertAlmostEqual(result["confidence"], 0.93)
        self.assertEqual(result["confidence_level"], "high")
        self.assertTrue(result["simulated"])
        self.assertEqual(result["sign_language"], "ase")
        self.assertEqual(result["language"], "en")
        self.assertEqual(result["model_alias"], "iris.5.glance")
        self.assertEqual(len(result["segments"]), 3)
        self.assertEqual(result["input"]["kind"], "sample")
        json.dumps(result)  # JSON serialisable

    def test_translate_sample_low_confidence(self):
        clip = DEMO_SAMPLE_CLIPS[3]
        result = self.adapter.translate_sample(clip, "iris.5.gaze")
        self.assertEqual(result["confidence_level"], "low")
        self.assertLess(result["confidence"], CONFIDENCE_MEDIUM)
        self.assertEqual(result["model_alias"], "iris.5.gaze")

    def test_translate_sample_rejects_unknown_model(self):
        with self.assertRaises(AdapterInputError):
            self.adapter.translate_sample(DEMO_SAMPLE_CLIPS[0], "iris.5.does-not-exist")

    def test_translate_file_rotates_through_demo_scripts(self):
        texts = []
        for i in range(5):
            result = self.adapter.translate_file(f"bytes-{i}".encode(), filename=f"clip-{i}.mp4", content_type="video/mp4")
            texts.append(result["text"])
            self.assertTrue(result["simulated"])
            self.assertEqual(result["input"]["kind"], "upload")
            self.assertEqual(result["input"]["label"], f"clip-{i}.mp4")
            self.assertEqual(result["input"]["bytes"], len(f"bytes-{i}"))
        expected = [c["demo_text"] for c in DEMO_SAMPLE_CLIPS]
        self.assertEqual(texts[:4], expected)
        self.assertEqual(texts[4], expected[0])
        levels = {self.adapter.translate_file(b"x", "a.mp4")["confidence_level"] for _ in range(4)}
        self.assertIn("low", levels)

    def test_translate_file_rejects_empty_payload(self):
        with self.assertRaises(AdapterInputError) as ctx:
            self.adapter.translate_file(b"", filename="empty.mp4")
        self.assertEqual(ctx.exception.code, "empty_file")

    def test_generate_returns_simulated_avatar(self):
        result = self.adapter.generate("  Take one tablet with food.  ")
        self.assertEqual(result["text"], "Take one tablet with food.")
        self.assertTrue(result["simulated"])
        self.assertIsNone(result["video_url"])
        self.assertEqual(result["model"], "demo-signing-avatar")
        self.assertGreater(result["duration_sec"], 0.5)
        self.assertGreaterEqual(len(result["segments"]), 1)
        self.assertEqual(result["segments"][0]["start"], 0.0)

    def test_generate_validates_text(self):
        with self.assertRaises(AdapterInputError):
            self.adapter.generate("   ")
        with self.assertRaises(AdapterInputError):
            self.adapter.generate("x" * (MAX_TEXT_CHARS + 1))


# Live adapter — configuration and key guard
class LiveAdapterConfigTests(unittest.TestCase):
    def test_missing_key_blocks_construction(self):
        for bad in (None, "", "   "):
            with self.assertRaises(AdapterNotConfigured) as ctx:
                LiveSignSpeakAdapter(bad, base_url=BASE)
            self.assertEqual(ctx.exception.code, "live_not_configured")
            self.assertEqual(ctx.exception.status, 503)
            self.assertIn("DEMO PREVIEW", ctx.exception.message)

    def test_non_https_base_url_is_rejected(self):
        with self.assertRaises(AdapterNotConfigured):
            LiveSignSpeakAdapter(FAKE_KEY, base_url="http://api.sign-speak.com/v1")
        # localhost http is allowed for local test servers
        adapter = LiveSignSpeakAdapter(FAKE_KEY, base_url="http://127.0.0.1:9000/v1")
        self.assertEqual(adapter.base_url, "http://127.0.0.1:9000/v1")

    def test_request_guard_never_calls_transport_without_key(self):
        called = []

        def transport(*args):
            called.append(args)
            return HttpResponse(200, {}, b"{}")

        adapter = LiveSignSpeakAdapter(FAKE_KEY, base_url=BASE, transport=transport)
        adapter._api_key = ""  # simulate a key that disappeared after construction
        with self.assertRaises(AdapterNotConfigured):
            adapter._request("GET", "/avatars")
        self.assertEqual(called, [], "no outbound request may be sent without a key")

    def test_factory_selects_demo_without_key_and_live_with_key(self):
        demo_settings = load_settings({"SIGNSPEAK_API_KEY": "", "SIGNCOUNTER_DEMO_DELAY_MS": "0"})
        self.assertFalse(demo_settings.live)
        self.assertIsInstance(create_adapter(demo_settings), DemoAdapter)

        # live requested but no key -> still Demo, flagged as blocked
        blocked = load_settings({"SIGNCOUNTER_MODE": "live", "SIGNCOUNTER_DEMO_DELAY_MS": "0"})
        self.assertTrue(blocked.live_blocked)
        self.assertIsInstance(create_adapter(blocked), DemoAdapter)

        live_settings = load_settings({"SIGNSPEAK_API_KEY": FAKE_KEY})
        self.assertTrue(live_settings.live)
        adapter = create_adapter(live_settings)
        self.assertIsInstance(adapter, LiveSignSpeakAdapter)
        self.assertEqual(adapter.base_url, "https://api.sign-speak.com/v1")


# Live adapter — REST calls against scripted transport
class LiveAdapterTranslationTests(unittest.TestCase):
    def test_translate_file_full_rest_flow(self):
        api = FakeSignSpeak()
        script_translation(api)
        adapter = make_live(api)

        result = adapter.translate_file(b"fake-mp4-bytes", filename="clip-1.mp4", content_type="video/mp4", model="iris.5.glance")

        # Result normalisation
        self.assertEqual(result["id"], "slrtx_1")
        self.assertEqual(result["text"], "Hey, I'm confused. Can you help me?")
        self.assertAlmostEqual(result["confidence"], 0.91)
        self.assertEqual(result["confidence_level"], "high")
        self.assertFalse(result["simulated"])
        self.assertEqual(result["model"], "iris.5.glance-2026-12-01")
        self.assertEqual(result["model_alias"], "iris.5.glance")
        self.assertEqual(result["sign_language"], "ase")
        self.assertEqual(result["language"], "en")
        self.assertAlmostEqual(result["usage_seconds"], 3.37)
        self.assertEqual(len(result["segments"]), 2)
        self.assertEqual(result["segments"][0]["start"], 0.0)
        self.assertEqual(result["input"]["label"], "clip-1.mp4")
        self.assertNotIn(FAKE_KEY, json.dumps(result))

        # Call order: upload -> poll file -> create translation -> poll -> cleanup
        self.assertEqual(
            api.paths(),
            [
                "POST /files",
                "GET /files/file_1",
                "GET /files/file_1",
                "POST /sign/translations",
                "GET /sign/translations/slrtx_1",
                "GET /sign/translations/slrtx_1",
                "DELETE /files/file_1",
            ],
        )

        # Auth header on every request
        for call in api.calls:
            self.assertEqual(call["headers"]["Authorization"], f"Bearer {FAKE_KEY}")
            self.assertEqual(call["headers"]["User-Agent"], f"SignCounter/{__version__}")

        # Upload is multipart with purpose before file
        upload = api.calls[0]
        self.assertIn("multipart/form-data; boundary=", upload["headers"]["Content-Type"])
        body = upload["body"]
        self.assertLess(body.index(b'name="purpose"'), body.index(b'name="file"'))
        self.assertIn(b"fake-mp4-bytes", body)

        # Translation request body & idempotency key
        create = next(c for c in api.calls if c["method"] == "POST" and c["path"] == "/sign/translations")
        self.assertRegex(create["headers"]["Idempotency-Key"], r"^[0-9a-f-]{36}$")
        payload = json.loads(create["body"].decode())
        self.assertEqual(payload["model"], "iris.5.glance")
        self.assertEqual(payload["input"], {"file_id": "file_1"})
        self.assertEqual(payload["response_format"], "json")
        self.assertEqual(payload["sign_language"], "ase")
        self.assertEqual(payload["language"], "en")
        self.assertEqual(payload["metadata"]["app"], "SignCounter")

    def test_translate_passes_gaze_model(self):
        api = FakeSignSpeak()
        script_translation(api)
        adapter = make_live(api)
        adapter.translate_file(b"bytes", "clip.mp4", "video/mp4", model="iris.5.gaze")
        create = next(c for c in api.calls if c["path"] == "/sign/translations")
        self.assertEqual(json.loads(create["body"].decode())["model"], "iris.5.gaze")

    def test_invalid_model_never_touches_network(self):
        api = FakeSignSpeak()
        adapter = make_live(api)
        with self.assertRaises(AdapterInputError):
            adapter.translate_file(b"bytes", "clip.mp4", "video/mp4", model="whisper-1")
        self.assertEqual(api.calls, [])

    def test_failed_translation_raises_and_still_deletes_file(self):
        api = FakeSignSpeak()
        script_translation(api, status="failed")
        adapter = make_live(api)
        with self.assertRaises(AdapterError) as ctx:
            adapter.translate_file(b"bytes", "clip.mp4")
        self.assertEqual(ctx.exception.code, "signspeak_job_failed")
        self.assertIn("Decoder crashed", ctx.exception.message)
        self.assertIn("DELETE /files/file_1", api.paths())

    def test_rejected_upload(self):
        api = FakeSignSpeak()
        api.route("POST", "/files", (201, {"id": "file_bad", "status": "processing"}))
        api.route("GET", "/files/file_bad", (200, {"id": "file_bad", "status": "rejected", "error": {"message": "not a supported video"}}))
        adapter = make_live(api)
        with self.assertRaises(AdapterError) as ctx:
            adapter.translate_file(b"bytes", "notes.txt", "text/plain")
        self.assertEqual(ctx.exception.code, "file_rejected")
        self.assertEqual(ctx.exception.status, 422)
        self.assertIn("not a supported video", ctx.exception.message)

    def test_auth_error_is_friendly_and_never_echoes_key(self):
        api = FakeSignSpeak()
        api.route("POST", "/files", (401, {"error": {"type": "authentication_error", "code": "invalid_api_key", "message": "bad key"}, "request_id": "req_1"}))
        adapter = make_live(api)
        with self.assertRaises(AdapterError) as ctx:
            adapter.translate_file(b"bytes", "clip.mp4")
        self.assertEqual(ctx.exception.code, "signspeak_auth")
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("SIGNSPEAK_API_KEY", ctx.exception.message)
        self.assertIn("invalid_api_key", ctx.exception.message)
        self.assertNotIn(FAKE_KEY, ctx.exception.message)
        self.assertNotIn(FAKE_KEY, json.dumps(ctx.exception.to_dict()))

    def test_rate_limit_error(self):
        api = FakeSignSpeak()
        api.route("POST", "/files", (429, {"error": {"code": "rate_limited", "message": "slow down"}}))
        adapter = make_live(api)
        with self.assertRaises(AdapterError) as ctx:
            adapter.translate_file(b"bytes", "clip.mp4")
        self.assertEqual(ctx.exception.code, "signspeak_rate_limit")
        self.assertEqual(ctx.exception.status, 429)

    def test_network_error_maps_to_unreachable(self):
        import urllib.error

        api = FakeSignSpeak()
        api.route("POST", "/files", urllib.error.URLError("dns failure"))
        adapter = make_live(api)
        with self.assertRaises(AdapterError) as ctx:
            adapter.translate_file(b"bytes", "clip.mp4")
        self.assertEqual(ctx.exception.code, "signspeak_unreachable")
        self.assertEqual(ctx.exception.status, 502)

    def test_polling_timeout(self):
        api = FakeSignSpeak()
        api.route("POST", "/files", (201, {"id": "file_1", "status": "processing"}))
        api.route("GET", "/files/file_1", (200, {"id": "file_1", "status": "processing"}))
        ticks = itertools.count(0, 10)

        adapter = LiveSignSpeakAdapter(
            FAKE_KEY,
            base_url=BASE,
            transport=api,
            sleep=lambda s: None,
            clock=lambda: next(ticks),
            poll_interval_s=1.0,
            file_wait_s=5.0,
        )
        with self.assertRaises(AdapterError) as ctx:
            adapter.translate_file(b"bytes", "clip.mp4")
        self.assertEqual(ctx.exception.code, "signspeak_timeout")
        self.assertEqual(ctx.exception.status, 504)


class LiveAdapterGenerationTests(unittest.TestCase):
    def _api(self, avatars=None):
        api = FakeSignSpeak()
        api.route("GET", "/avatars", (200, {"data": avatars if avatars is not None else [{"id": "default-male"}, {"id": "v2-subject-1"}]}))
        api.route("POST", "/sign/generations", (202, {"id": "slggen_1", "object": "sign.generation", "status": "queued", "model": "slg.3.md"}))
        api.route(
            "GET",
            "/sign/generations/slggen_1",
            (200, {"id": "slggen_1", "status": "in_progress"}),
            (
                200,
                {
                    "id": "slggen_1",
                    "object": "sign.generation",
                    "status": "completed",
                    "model": "slg.3.md",
                    "avatar": "v2-subject-1",
                    "output": {
                        "file_id": "file_out",
                        "url": "https://files.sign-speak.example/out.mp4?sig=abc",
                        "expires_at": 1800000000,
                        "mime_type": "video/mp4",
                        "duration_sec": 2.8,
                    },
                    "segments": [{"id": "seg_1", "start": 0.0, "end": 2.8, "text": "Take one tablet with food."}],
                    "usage": {"input_seconds": 2.8},
                },
            ),
        )
        return api

    def test_generate_picks_preferred_v2_avatar_and_returns_video_url(self):
        api = self._api()
        adapter = make_live(api)
        result = adapter.generate("  Take one tablet with food.  ")

        self.assertEqual(result["id"], "slggen_1")
        self.assertEqual(result["text"], "Take one tablet with food.")
        self.assertEqual(result["video_url"], "https://files.sign-speak.example/out.mp4?sig=abc")
        self.assertEqual(result["avatar"], "v2-subject-1")
        self.assertEqual(result["model"], "slg.3.md")
        self.assertAlmostEqual(result["duration_sec"], 2.8)
        self.assertFalse(result["simulated"])
        self.assertEqual(len(result["segments"]), 1)

        create = next(c for c in api.calls if c["path"] == "/sign/generations")
        payload = json.loads(create["body"].decode())
        self.assertEqual(payload["model"], "slg.3.md")
        self.assertEqual(payload["input"], {"text": "Take one tablet with food."})
        self.assertEqual(payload["avatar"], "v2-subject-1")
        self.assertEqual(payload["size"], "720p")
        self.assertEqual(payload["background"], "solid")
        self.assertEqual(payload["background_color"], "#0B0B0F")
        self.assertIn("Idempotency-Key", create["headers"])
        for call in api.calls:
            self.assertEqual(call["headers"]["Authorization"], f"Bearer {FAKE_KEY}")

    def test_avatar_list_is_cached_and_non_v2_keeps_original_background(self):
        api = self._api(avatars=[{"id": "default-female"}])
        adapter = make_live(api)
        adapter.generate("Hello")
        # second call reuses the cached avatar list
        api.route("GET", "/sign/generations/slggen_1", (200, {"id": "slggen_1", "status": "completed", "model": "slg.3.md", "avatar": "default-female", "output": {"file_id": "f", "url": "https://x.example/v.mp4", "expires_at": 1}, "usage": {"input_seconds": 1.0}}))
        adapter.generate("Hello again")
        self.assertEqual(api.paths("GET").count("GET /avatars"), 1)
        create = next(c for c in api.calls if c["path"] == "/sign/generations")
        payload = json.loads(create["body"].decode())
        self.assertEqual(payload["avatar"], "default-female")
        self.assertNotIn("background", payload)

    def test_generate_validates_text_before_network(self):
        api = self._api()
        adapter = make_live(api)
        with self.assertRaises(AdapterInputError):
            adapter.generate("   ")
        with self.assertRaises(AdapterInputError):
            adapter.generate("x" * (MAX_TEXT_CHARS + 1))
        self.assertEqual(api.calls, [])

    def test_generate_bad_response_without_output(self):
        api = FakeSignSpeak()
        api.route("GET", "/avatars", (200, {"data": [{"id": "default-male"}]}))
        api.route("POST", "/sign/generations", (202, {"id": "slggen_2", "status": "queued"}))
        api.route("GET", "/sign/generations/slggen_2", (200, {"id": "slggen_2", "status": "completed", "output": None}))
        adapter = make_live(api)
        with self.assertRaises(AdapterError) as ctx:
            adapter.generate("Hello")
        self.assertEqual(ctx.exception.code, "signspeak_bad_response")


if __name__ == "__main__":
    unittest.main()
