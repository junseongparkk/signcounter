"""Adapter retry policy and Idempotency-Key reuse tests.

Every HTTP exchange here is an in-process scripted fake transport: no network,
no API key, no credits. The scripted queue is consumed one response per call,
so an unexpected extra call (an unwanted retry) fails the test immediately.
"""
from __future__ import annotations

import json
import sys
import unittest
import urllib.error
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter.adapter import (  # noqa: E402
    MAX_HTTP_RETRIES,
    RETRY_BASE_DELAY_S,
    RETRY_MAX_DELAY_S,
    RETRYABLE_STATUSES,
    AdapterError,
    HttpResponse,
    LiveSignSpeakAdapter,
    parse_error_code,
    parse_retry_after,
)

FAKE_KEY = "fake-unit-test-key-not-a-secret"
BASE = "https://api.sign-speak.test/v1"

COMPLETED_TRANSLATION = {
    "id": "slrtx_1",
    "object": "sign.translation",
    "status": "completed",
    "model": "iris.5.glance-2026-12-01",
    "sign_language": "ase",
    "language": "en",
    "text": "  Hello there.  ",
    "confidence": 0.91,
    "segments": [{"id": "seg_1", "start": 0.0, "end": 1.2, "text": "Hello there."}],
    "usage": {"input_seconds": 3.4},
}

COMPLETED_GENERATION = {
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
        "duration_sec": 2.4,
    },
    "usage": {"input_seconds": 2.4},
}


class ScriptedHttp:
    """Per-(method, path) response queue for the fake transport.

    Each queue item is either an Exception instance (raised) or a tuple
    ``(status, payload)`` / ``(status, payload, headers)``. Running out of
    scripted responses raises AssertionError — that is how an extra retry gets
    caught. GET poll queues can hold a single terminal response repeated.
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.queues: dict[tuple[str, str], list] = {}

    def add(self, method: str, path: str, *items) -> "ScriptedHttp":
        self.queues.setdefault((method, path), []).extend(items)
        return self

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace(BASE, "")
        self.calls.append(
            {
                "method": method,
                "path": path,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        queue = self.queues.get((method, path))
        if not queue:
            raise AssertionError(f"unexpected call (or unwanted retry): {method} {path}")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(item) and not isinstance(item, type):
            item = item(self.calls[-1])
        if isinstance(item, Exception):
            raise item
        status, payload = item[0], item[1]
        extra_headers = item[2] if len(item) > 2 else {}
        if isinstance(payload, bytes):
            raw = payload
        elif isinstance(payload, str):
            raw = payload.encode()
        else:
            raw = json.dumps(payload).encode()
        merged = {"content-type": "application/json"}
        merged.update({str(k).lower(): str(v) for k, v in extra_headers.items()})
        return HttpResponse(status=status, headers=merged, body=raw)

    def calls_to(self, method: str, path: str) -> list[dict]:
        return [c for c in self.calls if c["method"] == method and c["path"] == path]

    def paths(self) -> list[str]:
        return [f"{c['method']} {c['path']}" for c in self.calls]


def make_adapter(http: ScriptedHttp, *, sleeps: list | None = None, jitter: float = 0.0, **kwargs):
    """Live adapter wired to the scripted transport with a recording sleep()."""
    sleeps = [] if sleeps is None else sleeps
    clock = {"t": 0.0}

    def sleep(seconds: float) -> None:
        sleeps.append(round(seconds, 6))
        clock["t"] += seconds

    params = dict(
        transport=http,
        sleep=sleep,
        clock=lambda: clock["t"],
        poll_interval_s=1.0,
        file_wait_s=20.0,
        job_wait_s=60.0,
        timeout_s=10.0,
        jitter=lambda: jitter,
    )
    params.update(kwargs)
    return LiveSignSpeakAdapter(FAKE_KEY, base_url=BASE, **params), sleeps


def error_body(code: str, message: str = "test error") -> dict:
    return {"error": {"type": "api_error", "code": code, "message": message}, "request_id": "req_test"}


def script_translation_create_flow(http: ScriptedHttp, create_items) -> None:
    """POST /files -> ready -> POST /sign/translations (scripted) -> completed poll -> DELETE."""
    http.add("POST", "/files", (201, {"id": "file_1", "status": "processing"}))
    http.add("GET", "/files/file_1", (200, {"id": "file_1", "status": "ready", "duration_sec": 3.4}))
    http.add("POST", "/sign/translations", *create_items)
    http.add("GET", "/sign/translations/slrtx_1", (200, COMPLETED_TRANSLATION))
    http.add("DELETE", "/files/file_1", (204, b""))


def script_generation_create_flow(http: ScriptedHttp, create_items) -> None:
    http.add("GET", "/avatars", (200, {"data": [{"id": "v2-subject-1"}]}))
    http.add("POST", "/sign/generations", *create_items)
    http.add("GET", "/sign/generations/slggen_1", (200, COMPLETED_GENERATION))


# Pure helpers and policy constants
class RetryPolicyHelperTests(unittest.TestCase):
    def test_policy_constants_match_documented_retry_policy(self):
        self.assertEqual(MAX_HTTP_RETRIES, 2)
        self.assertEqual(RETRYABLE_STATUSES, frozenset({429, 500, 502, 503, 504}))
        self.assertEqual(RETRY_BASE_DELAY_S, 0.5)
        self.assertEqual(RETRY_MAX_DELAY_S, 10.0)

    def test_parse_retry_after_reads_seconds_case_insensitively(self):
        self.assertEqual(parse_retry_after({"Retry-After": "2"}), 2.0)
        self.assertEqual(parse_retry_after({"retry-after": "1.5"}), 1.5)
        self.assertEqual(parse_retry_after({"RETRY-AFTER": " 0 "}), 0.0)
        self.assertIsNone(parse_retry_after({"retry-after": "-3"}))
        self.assertIsNone(parse_retry_after({"retry-after": "NaN"}))
        self.assertIsNone(parse_retry_after({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        self.assertIsNone(parse_retry_after({"content-type": "application/json"}))
        self.assertIsNone(parse_retry_after(None))

    def test_parse_error_code_reads_signspeak_error_code(self):
        self.assertEqual(parse_error_code(json.dumps(error_body("quota_exceeded")).encode()), "quota_exceeded")
        self.assertEqual(parse_error_code(json.dumps(error_body("rate_limited"))), "rate_limited")
        self.assertIsNone(parse_error_code(b"not json"))
        self.assertIsNone(parse_error_code(b"[]"))
        self.assertIsNone(parse_error_code(b'{"error": {}}'))
        self.assertIsNone(parse_error_code(b""))
        self.assertIsNone(parse_error_code(None))


# Retry timing: 429 / 5xx only, Retry-After respected, exponential backoff + jitter
class RetryTimingTests(unittest.TestCase):
    def test_429_honours_retry_after_and_then_succeeds(self):
        http = ScriptedHttp()
        http.add(
            "GET",
            "/avatars",
            (429, error_body("rate_limited"), {"Retry-After": "2"}),
            (200, {"data": []}),
        )
        adapter, sleeps = make_adapter(http)

        response = adapter._request("GET", "/avatars")

        self.assertEqual(response.status, 200)
        self.assertEqual(http.paths(), ["GET /avatars", "GET /avatars"])
        self.assertEqual(sleeps, [2.0], "Retry-After (2 s) beats the smaller backoff")

    def test_429_without_retry_after_uses_backoff_with_jitter(self):
        http = ScriptedHttp()
        http.add("GET", "/avatars", (429, error_body("rate_limited")), (200, {"data": []}))
        adapter, sleeps = make_adapter(http, jitter=0.5)

        response = adapter._request("GET", "/avatars")

        self.assertEqual(response.status, 200)
        self.assertEqual(sleeps, [0.75], "0.5 s base backoff * (1 + 0.5 jitter)")
        self.assertEqual(len(http.calls), 2)

    def test_503_retry_after_wins_when_larger_than_backoff(self):
        http = ScriptedHttp()
        http.add(
            "GET",
            "/avatars",
            (503, error_body("overloaded"), {"Retry-After": "1"}),
            (200, {"data": []}),
        )
        adapter, sleeps = make_adapter(http)

        response = adapter._request("GET", "/avatars")

        self.assertEqual(response.status, 200)
        self.assertEqual(sleeps, [1.0], "wait at least Retry-After even when backoff is 0.5 s")

    def test_retry_after_above_cap_surfaces_error_without_retry(self):
        http = ScriptedHttp()
        http.add(
            "GET",
            "/avatars",
            (429, error_body("rate_limited"), {"Retry-After": "30"}),
            (200, {"data": []}),
        )
        adapter, sleeps = make_adapter(http)

        with self.assertRaises(AdapterError) as ctx:
            adapter._request("GET", "/avatars")

        self.assertEqual(ctx.exception.code, "signspeak_rate_limit")
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(len(http.calls), 1, "must not retry early when Retry-After exceeds the cap")
        self.assertEqual(sleeps, [])

    def test_429_quota_exceeded_is_not_retried(self):
        http = ScriptedHttp()
        http.add("GET", "/avatars", (429, error_body("quota_exceeded")), (200, {"data": []}))
        adapter, sleeps = make_adapter(http)

        with self.assertRaises(AdapterError) as ctx:
            adapter._request("GET", "/avatars")

        self.assertEqual(ctx.exception.code, "signspeak_rate_limit")
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(len(http.calls), 1, "quota_exceeded has no Retry-After: waiting cannot help")
        self.assertEqual(sleeps, [])

    def test_transient_statuses_retry_once_then_succeed(self):
        for status in (429, 500, 502, 503, 504):
            with self.subTest(status=status):
                http = ScriptedHttp()
                http.add(
                    "GET",
                    "/avatars",
                    (status, error_body("rate_limited" if status == 429 else "internal_error")),
                    (200, {"data": []}),
                )
                adapter, sleeps = make_adapter(http)

                response = adapter._request("GET", "/avatars")

                self.assertEqual(response.status, 200)
                self.assertEqual(len(http.calls), 2)
                self.assertEqual(sleeps, [0.5])

    def test_retries_are_capped_at_two_and_report_the_last_error(self):
        http = ScriptedHttp()
        http.add(
            "GET",
            "/avatars",
            (503, error_body("overloaded")),
            (503, error_body("overloaded")),
            (503, error_body("overloaded")),
            (200, {"data": []}),  # must never be reached
        )
        adapter, sleeps = make_adapter(http)

        with self.assertRaises(AdapterError) as ctx:
            adapter._request("GET", "/avatars")

        self.assertEqual(ctx.exception.code, "signspeak_unavailable")
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(len(http.calls), 3, "1 initial + 2 retries")
        self.assertEqual(sleeps, [0.5, 1.0], "exponential backoff 0.5 s then 1.0 s (jitter 0)")

    def test_max_retries_zero_disables_retry(self):
        http = ScriptedHttp()
        http.add("GET", "/avatars", (503, error_body("overloaded")), (200, {"data": []}))
        adapter, sleeps = make_adapter(http, max_retries=0)

        with self.assertRaises(AdapterError) as ctx:
            adapter._request("GET", "/avatars")

        self.assertEqual(ctx.exception.code, "signspeak_unavailable")
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(sleeps, [])

    def test_non_retryable_client_errors_never_retry(self):
        cases = [400, 401, 402, 403, 404, 409, 413, 422]
        for status in cases:
            with self.subTest(status=status):
                http = ScriptedHttp()
                http.add("GET", "/avatars", (status, error_body("invalid_parameter")), (200, {"data": []}))
                adapter, sleeps = make_adapter(http)

                with self.assertRaises(AdapterError):
                    adapter._request("GET", "/avatars")

                self.assertEqual(len(http.calls), 1, f"HTTP {status} must not be retried")
                self.assertEqual(sleeps, [])

    def test_unparseable_retry_after_falls_back_to_exponential_backoff(self):
        http = ScriptedHttp()
        http.add(
            "GET",
            "/avatars",
            (503, error_body("overloaded"), {"Retry-After": "later"}),
            (503, error_body("overloaded"), {"Retry-After": "later"}),
            (200, {"data": []}),
        )
        adapter, sleeps = make_adapter(http)

        response = adapter._request("GET", "/avatars")

        self.assertEqual(response.status, 200)
        self.assertEqual(len(http.calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_network_error_is_not_retried(self):
        http = ScriptedHttp()
        http.add("GET", "/avatars", urllib.error.URLError("dns failure"), (200, {"data": []}))
        adapter, sleeps = make_adapter(http)

        with self.assertRaises(AdapterError) as ctx:
            adapter._request("GET", "/avatars")

        self.assertEqual(ctx.exception.code, "signspeak_unreachable")
        self.assertEqual(ctx.exception.status, 502)
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(sleeps, [])


# Idempotency-Key reuse on create retries
class IdempotencyReuseTests(unittest.TestCase):
    UUID_RE = r"^[0-9a-f-]{36}$"

    def test_translation_create_reuses_idempotency_key_and_body_on_retry(self):
        http = ScriptedHttp()
        script_translation_create_flow(
            http,
            [
                (503, error_body("overloaded")),
                (202, {"id": "slrtx_1", "object": "sign.translation", "status": "queued", "model": "iris.5.glance"}),
            ],
        )
        adapter, sleeps = make_adapter(http)

        result = adapter.translate_file(b"fake-mp4-bytes", filename="clip.mp4", content_type="video/mp4", model="iris.5.glance")

        self.assertEqual(result["id"], "slrtx_1")
        self.assertEqual(result["text"], "Hello there.")
        posts = http.calls_to("POST", "/sign/translations")
        self.assertEqual(len(posts), 2, "one retry after the 503")
        key_a = posts[0]["headers"]["Idempotency-Key"]
        key_b = posts[1]["headers"]["Idempotency-Key"]
        self.assertRegex(key_a, self.UUID_RE)
        self.assertEqual(key_a, key_b, "retry must reuse the same Idempotency-Key")
        self.assertEqual(posts[0]["body"], posts[1]["body"], "retry must send the same body bytes")
        self.assertEqual(sleeps, [0.5])

    def test_generation_create_reuses_idempotency_key_on_retry(self):
        http = ScriptedHttp()
        script_generation_create_flow(
            http,
            [
                (500, error_body("internal_error")),
                (202, {"id": "slggen_1", "object": "sign.generation", "status": "queued", "model": "slg.3.md"}),
            ],
        )
        adapter, sleeps = make_adapter(http)

        result = adapter.generate("Take one tablet with food.")

        self.assertEqual(result["id"], "slggen_1")
        self.assertEqual(result["video_url"], "https://files.sign-speak.example/out.mp4?sig=abc")
        posts = http.calls_to("POST", "/sign/generations")
        self.assertEqual(len(posts), 2)
        key_a = posts[0]["headers"]["Idempotency-Key"]
        key_b = posts[1]["headers"]["Idempotency-Key"]
        self.assertRegex(key_a, self.UUID_RE)
        self.assertEqual(key_a, key_b, "retry must reuse the same Idempotency-Key")
        self.assertEqual(posts[0]["body"], posts[1]["body"])
        self.assertEqual(sleeps, [0.5])

    def test_replayed_create_response_still_returns_the_first_job(self):
        http = ScriptedHttp()
        script_translation_create_flow(
            http,
            [
                (503, error_body("overloaded")),
                (
                    202,
                    {"id": "slrtx_1", "object": "sign.translation", "status": "queued", "model": "iris.5.glance"},
                    {"Idempotent-Replayed": "true"},
                ),
            ],
        )
        adapter, _ = make_adapter(http)

        result = adapter.translate_file(b"bytes", filename="clip.mp4")

        self.assertEqual(result["id"], "slrtx_1")
        posts = http.calls_to("POST", "/sign/translations")
        self.assertEqual(posts[0]["headers"]["Idempotency-Key"], posts[1]["headers"]["Idempotency-Key"])

    def test_separate_translate_calls_mint_fresh_idempotency_keys(self):
        keys = []
        for _ in range(2):
            http = ScriptedHttp()
            script_translation_create_flow(
                http,
                [(202, {"id": "slrtx_1", "object": "sign.translation", "status": "queued", "model": "iris.5.glance"})],
            )
            adapter, _ = make_adapter(http)
            adapter.translate_file(b"bytes", filename="clip.mp4")
            keys.append(http.calls_to("POST", "/sign/translations")[0]["headers"]["Idempotency-Key"])
        self.assertNotEqual(keys[0], keys[1], "each logical create gets its own key")
        for key in keys:
            self.assertRegex(key, self.UUID_RE)

    def test_reused_key_from_a_different_body_is_not_retried(self):
        # 422 idempotency_key_reused is a caller error: surface it, never retry.
        http = ScriptedHttp()
        script_translation_create_flow(
            http,
            [
                (422, error_body("idempotency_key_reused")),
                (202, {"id": "slrtx_1", "status": "queued"}),
            ],
        )
        adapter, sleeps = make_adapter(http)

        with self.assertRaises(AdapterError) as ctx:
            adapter.translate_file(b"bytes", filename="clip.mp4")

        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(len(http.calls_to("POST", "/sign/translations")), 1)
        self.assertEqual(sleeps, [])

    def test_polling_get_retries_transient_503_without_failing_the_job(self):
        http = ScriptedHttp()
        http.add("POST", "/files", (201, {"id": "file_1", "status": "processing"}))
        http.add("GET", "/files/file_1", (200, {"id": "file_1", "status": "ready", "duration_sec": 3.4}))
        http.add("POST", "/sign/translations", (202, {"id": "slrtx_1", "object": "sign.translation", "status": "queued"}))
        http.add(
            "GET",
            "/sign/translations/slrtx_1",
            (503, error_body("overloaded")),
            (200, {"id": "slrtx_1", "status": "in_progress"}),
            (200, COMPLETED_TRANSLATION),
        )
        http.add("DELETE", "/files/file_1", (204, b""))
        adapter, sleeps = make_adapter(http)

        result = adapter.translate_file(b"bytes", filename="clip.mp4")

        self.assertEqual(result["text"], "Hello there.")
        polls = http.calls_to("GET", "/sign/translations/slrtx_1")
        self.assertEqual(len(polls), 3, "503 retried, then in_progress, then completed")
        self.assertEqual(len(http.calls_to("POST", "/sign/translations")), 1, "the create itself was not repeated")
        self.assertEqual(sleeps, [0.5, 1.0], "0.5 s retry backoff, then the 1.0 s poll interval")


if __name__ == "__main__":
    unittest.main()
