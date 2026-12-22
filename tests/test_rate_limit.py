"""Per-client rate limit for the cost-bearing endpoints (no network needed)."""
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

from signcounter.config import load_settings  # noqa: E402
from signcounter.http_app import RateLimiter, create_server, forwarded_client_address  # noqa: E402


class ForwardedClientAddressTests(unittest.TestCase):
    """X-Forwarded-For is only read when trusted proxy hops are configured."""

    def test_zero_hops_ignores_the_header(self):
        self.assertIsNone(forwarded_client_address("203.0.113.7", 0))
        self.assertIsNone(forwarded_client_address("203.0.113.7, 10.0.0.1", 0))
        self.assertIsNone(forwarded_client_address("203.0.113.7", -1))

    def test_one_hop_uses_the_right_most_entry_only(self):
        self.assertEqual(forwarded_client_address("203.0.113.7", 1), "203.0.113.7")
        self.assertEqual(forwarded_client_address("198.51.100.1, 203.0.113.7", 1), "203.0.113.7")
        self.assertEqual(forwarded_client_address("198.51.100.1, 198.51.100.2, 203.0.113.7", 1), "203.0.113.7")

    def test_two_hops_uses_the_second_entry_from_the_right(self):
        self.assertEqual(forwarded_client_address("198.51.100.1, 203.0.113.7, 10.0.0.1", 2), "203.0.113.7")
        self.assertIsNone(forwarded_client_address("203.0.113.7", 2))

    def test_malformed_or_forged_entries_return_none(self):
        self.assertIsNone(forwarded_client_address("not-an-ip", 1))
        self.assertIsNone(forwarded_client_address("198.51.100.1, not-an-ip", 1))
        self.assertIsNone(forwarded_client_address("", 1))
        self.assertIsNone(forwarded_client_address(None, 1))
        self.assertIsNone(forwarded_client_address("[2001:db8::1", 1))

    def test_ports_and_ipv6_are_normalised(self):
        self.assertEqual(forwarded_client_address("203.0.113.7:5353", 1), "203.0.113.7")
        self.assertEqual(forwarded_client_address("[2001:db8::1]:443", 1), "2001:db8::1")
        self.assertEqual(forwarded_client_address("[2001:db8::1]", 1), "2001:db8::1")
        self.assertEqual(forwarded_client_address("2001:0db8:0000::1", 1), "2001:db8::1")


class RateLimiterTests(unittest.TestCase):
    def test_allows_up_to_the_limit_then_reports_retry_after(self):
        limiter = RateLimiter(2)
        self.assertEqual(limiter.check("a", now=100.0), (True, 0))
        self.assertEqual(limiter.check("a", now=101.0), (True, 0))
        allowed, retry_after = limiter.check("a", now=110.0)
        self.assertFalse(allowed)
        self.assertEqual(retry_after, 50)  # oldest hit (100.0) leaves the 60 s window at 160.0

    def test_window_slides_and_frees_the_oldest_hit(self):
        limiter = RateLimiter(2)
        limiter.check("a", now=0.0)
        limiter.check("a", now=10.0)
        self.assertFalse(limiter.check("a", now=59.0)[0])
        self.assertTrue(limiter.check("a", now=60.5)[0])
        self.assertFalse(limiter.check("a", now=61.0)[0])
        self.assertTrue(limiter.check("a", now=71.0)[0])

    def test_clients_are_counted_separately(self):
        limiter = RateLimiter(1)
        self.assertTrue(limiter.check("a", now=5.0)[0])
        self.assertFalse(limiter.check("a", now=6.0)[0])
        self.assertTrue(limiter.check("b", now=6.0)[0])

    def test_zero_limit_disables_limiting(self):
        limiter = RateLimiter(0)
        for _ in range(50):
            self.assertEqual(limiter.check("a"), (True, 0))

    def test_client_table_is_bounded(self):
        limiter = RateLimiter(5)
        limiter.MAX_CLIENTS = 2
        limiter.check("a", now=0.0)
        limiter.check("b", now=1.0)
        limiter.check("c", now=2.0)
        self.assertLessEqual(len(limiter._hits), 2)
        # Stale clients are dropped first, so a fresh client still gets through.
        limiter.check("d", now=500.0)
        self.assertEqual(set(limiter._hits), {"d"})

    def test_saturated_table_drops_the_least_recently_used_bucket(self):
        limiter = RateLimiter(5)
        limiter.MAX_CLIENTS = 2
        limiter.check("a", now=0.0)
        limiter.check("b", now=1.0)
        limiter.check("a", now=2.0)  # "a" is the most recently active again
        limiter.check("c", now=3.0)  # table full, nothing expired → "b" goes
        self.assertEqual(set(limiter._hits), {"a", "c"})
        self.assertLessEqual(len(limiter._hits), 2)

    def test_expired_buckets_are_cleared_before_any_active_bucket(self):
        limiter = RateLimiter(5)
        limiter.MAX_CLIENTS = 2
        limiter.check("old", now=0.0)  # expires at 60.0
        limiter.check("live", now=100.0)
        limiter.check("new", now=101.0)  # cutoff 41.0 → "old" is stale
        self.assertEqual(set(limiter._hits), {"live", "new"})


class _ServerCase:
    server = None
    port = 0
    ENV: dict = {"SIGNCOUNTER_DEMO_DELAY_MS": "0", "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "2"}
    ADAPTER = None

    @classmethod
    def setUpClass(cls):
        settings = load_settings(dict(cls.ENV))
        cls.server = create_server("127.0.0.1", 0, settings=settings, adapter=cls.ADAPTER, quiet=True)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        # Every test method starts with a fresh per-minute budget.
        self.server.limiter = RateLimiter(self.server.settings.rate_limit_per_min)

    def request(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None,
                port: int | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            parsed = json.loads(raw.decode("utf-8")) if "application/json" in resp_headers.get("content-type", "") else None
            return resp.status, resp_headers, parsed
        finally:
            conn.close()

    def translate(self, clip_id: str = "clip-1", headers: dict | None = None):
        body = json.dumps({"clip_id": clip_id, "model": "iris.5.glance"}).encode("utf-8")
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(headers or {})
        return self.request("POST", "/api/translate", body=body, headers=hdrs)

    def generate(self, headers: dict | None = None):
        body = json.dumps({"text": "Please repeat slowly."}).encode("utf-8")
        hdrs = {"Content-Type": "application/json"}
        hdrs.update(headers or {})
        return self.request("POST", "/api/generate", body=body, headers=hdrs)


class ServerLimitTests(_ServerCase, unittest.TestCase):
    """One trusted proxy hop: the right-most forwarded entry is the client."""

    ENV = {
        "SIGNCOUNTER_DEMO_DELAY_MS": "0",
        "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "2",
        "SIGNCOUNTER_TRUST_PROXY_HOPS": "1",
    }

    def test_third_request_is_429_with_retry_after_and_json_error(self):
        client = {"X-Forwarded-For": "198.51.100.20, 203.0.113.20"}
        self.assertEqual(self.translate(headers=client)[0], 200)
        self.assertEqual(self.translate(headers=client)[0], 200)
        status, headers, data = self.translate(headers=client)
        self.assertEqual(status, 429)
        self.assertEqual(data["ok"], False)
        self.assertEqual(data["error"]["code"], "rate_limited")
        self.assertIn("wait", data["error"]["message"].lower())
        self.assertIn("per minute", data["error"]["hint"])
        self.assertIn("The demo allows", data["error"]["hint"])
        self.assertGreaterEqual(int(headers["retry-after"]), 1)
        self.assertLessEqual(int(headers["retry-after"]), 60)
        self.assertEqual(headers.get("cache-control"), "no-store")

    def test_generate_shares_the_same_budget(self):
        client = {"X-Forwarded-For": "203.0.113.1"}
        self.assertEqual(self.translate(headers=client)[0], 200)
        self.assertEqual(self.generate(headers=client)[0], 200)
        self.assertEqual(self.generate(headers=client)[0], 429)

    def test_health_config_and_summary_are_never_rate_limited(self):
        client = {"X-Forwarded-For": "203.0.113.2"}
        self.assertEqual(self.translate(headers=client)[0], 200)
        self.assertEqual(self.translate(headers=client)[0], 200)
        self.assertEqual(self.translate(headers=client)[0], 429)
        self.assertEqual(self.request("GET", "/api/health")[0], 200)
        self.assertEqual(self.request("GET", "/api/config")[0], 200)
        summary = json.dumps({"entries": [], "visit_id": "SC-20261222-RATE", "checked_ids": []}).encode("utf-8")
        status, _, _ = self.request(
            "POST", "/api/summary", body=summary,
            headers={"Content-Type": "application/json", "X-Forwarded-For": "203.0.113.2"},
        )
        self.assertEqual(status, 200)

    def test_forwarded_client_address_gets_its_own_bucket(self):
        first = {"X-Forwarded-For": "198.51.100.9, 203.0.113.3"}
        second = {"X-Forwarded-For": "198.51.100.9, 203.0.113.4"}
        for _ in range(2):
            self.assertEqual(self.translate(headers=first)[0], 200)
        self.assertEqual(self.translate(headers=first)[0], 429)
        self.assertEqual(self.translate(headers=second)[0], 200)

    def test_spoofed_left_forwarded_value_cannot_create_a_new_bucket(self):
        # The caller-supplied left entries change per request; the proxy-appended
        # right entry (the real client) is the only one that counts.
        for i in range(2):
            headers = {"X-Forwarded-For": f"198.51.100.{i + 30}, 203.0.113.30"}
            self.assertEqual(self.translate(headers=headers)[0], 200)
        for i in range(2):
            headers = {"X-Forwarded-For": f"198.51.100.{i + 40}, 203.0.113.30"}
            self.assertEqual(self.translate(headers=headers)[0], 429)


class UntrustedProxyTests(_ServerCase, unittest.TestCase):
    """Default settings: no trusted hops, so X-Forwarded-For is ignored entirely."""

    ENV = {"SIGNCOUNTER_DEMO_DELAY_MS": "0", "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "2"}

    def test_spoofed_forwarded_header_cannot_bypass_the_limit(self):
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "198.51.100.1"})[0], 200)
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "198.51.100.2"})[0], 200)
        for i in range(3, 10):
            status, _, data = self.translate(headers={"X-Forwarded-For": f"198.51.100.{i}"})
            self.assertEqual(status, 429)
            self.assertEqual(data["error"]["code"], "rate_limited")

    def test_malformed_forwarded_header_falls_back_to_the_socket_address(self):
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "not-an-ip"})[0], 200)
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "garbage"})[0], 200)
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "203.0.113.99"})[0], 429)


class TwoHopProxyTests(_ServerCase, unittest.TestCase):
    """Two trusted proxies: the second forwarded entry from the right is the client."""

    ENV = {
        "SIGNCOUNTER_DEMO_DELAY_MS": "0",
        "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "2",
        "SIGNCOUNTER_TRUST_PROXY_HOPS": "2",
    }

    def test_second_entry_from_the_right_is_the_client(self):
        first = {"X-Forwarded-For": "198.51.100.1, 203.0.113.50, 10.0.0.1"}
        spoofed_again = {"X-Forwarded-For": "198.51.100.2, 203.0.113.50, 10.0.0.1"}
        other_client = {"X-Forwarded-For": "198.51.100.1, 203.0.113.51, 10.0.0.1"}
        self.assertEqual(self.translate(headers=first)[0], 200)
        self.assertEqual(self.translate(headers=spoofed_again)[0], 200)
        self.assertEqual(self.translate(headers=first)[0], 429)
        self.assertEqual(self.translate(headers=other_client)[0], 200)

    def test_chain_shorter_than_the_trusted_hops_uses_the_socket_address(self):
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "203.0.113.60"})[0], 200)
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "203.0.113.61"})[0], 200)
        self.assertEqual(self.translate(headers={"X-Forwarded-For": "203.0.113.62"})[0], 429)


class _CountingAdapter:
    """Stub adapter whose calls are counted, so budget spend is visible."""

    def __init__(self, mode: str = "demo") -> None:
        self.mode = mode
        self.calls: list[tuple] = []

    def translate_sample(self, clip, model=None):
        self.calls.append(("translate_sample", clip.get("id")))
        return {
            "id": "stub_job",
            "text": "Stub caption.",
            "confidence": 0.9,
            "confidence_level": "high",
            "model_alias": model or "iris.5.glance",
            "model": model or "iris.5.glance",
            "processing_ms": 1,
            "simulated": self.mode != "live",
        }

    def translate_file(self, data, filename="clip.mp4", content_type="video/mp4", model=None, **kwargs):
        self.calls.append(("translate_file", filename))
        return {
            "id": "stub_job",
            "text": "Stub caption.",
            "confidence": 0.9,
            "confidence_level": "high",
            "model_alias": model or "iris.5.glance",
            "model": model or "iris.5.glance",
            "processing_ms": 1,
            "simulated": self.mode != "live",
        }

    def generate(self, text, avatar=None):
        self.calls.append(("generate", text))
        return {
            "id": "stub_gen",
            "text": text,
            "model": "stub-avatar",
            "avatar": "stub-avatar",
            "video_url": None,
            "duration_sec": 1.0,
            "segments": [],
            "processing_ms": 1,
            "simulated": self.mode != "live",
        }


class ValidationDoesNotConsumeTests(_ServerCase, unittest.TestCase):
    """Rejected requests (400/404/413/415) must not spend the per-minute budget."""

    ENV = {"SIGNCOUNTER_DEMO_DELAY_MS": "0", "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "2"}
    ADAPTER = _CountingAdapter()

    def test_rejected_requests_do_not_spend_budget_or_call_the_adapter(self):
        adapter = self.ADAPTER
        adapter.calls.clear()
        json_headers = {"Content-Type": "application/json"}

        bad_requests = [
            ("POST", "/api/translate", b"{not json", json_headers, 400),
            ("POST", "/api/translate", json.dumps({"model": "iris.5.glance"}).encode(), json_headers, 400),
            ("POST", "/api/translate", json.dumps({"clip_id": 5}).encode(), json_headers, 400),
            ("POST", "/api/translate", json.dumps({"clip_id": "clip-999"}).encode(), json_headers, 404),
            ("POST", "/api/translate", json.dumps({"clip_id": "clip-1", "model": "gpt-4o"}).encode(), json_headers, 400),
            ("POST", "/api/translate", b"hello", {"Content-Type": "text/plain"}, 415),
            ("POST", "/api/generate", json.dumps({"text": "   "}).encode(), json_headers, 400),
            ("POST", "/api/generate", json.dumps({"text": 123}).encode(), json_headers, 400),
            ("POST", "/api/generate", json.dumps({"text": "x" * 501}).encode(), json_headers, 400),
        ]
        boundary = "----SignCounterRateBoundary"
        bad_multipart = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"note\"\r\n\r\nhi\r\n--{boundary}--\r\n"
        ).encode()
        bad_requests.append(
            ("POST", "/api/translate", bad_multipart,
             {"Content-Type": f"multipart/form-data; boundary={boundary}"}, 400)
        )
        for method, path, body, headers, expected in bad_requests:
            with self.subTest(path=path, expected=expected, body=body[:40]):
                status, _, _ = self.request(method, path, body=body, headers=headers)
                self.assertEqual(status, expected)
        self.assertEqual(adapter.calls, [])

        # The full 2-request budget is still available.
        self.assertEqual(self.translate()[0], 200)
        self.assertEqual(self.generate()[0], 200)
        self.assertEqual(len(adapter.calls), 2)
        # Once spent, the next valid request is refused and never reaches the adapter.
        status, _, data = self.translate()
        self.assertEqual(status, 429)
        self.assertEqual(data["error"]["code"], "rate_limited")
        self.assertEqual(len(adapter.calls), 2)


class LiveHintTests(_ServerCase, unittest.TestCase):
    """The 429 hint names the mode that is actually running."""

    ENV = {
        "SIGNSPEAK_API_KEY": "s8k_sk_unit_test_dummy",
        "SIGNCOUNTER_DEMO_DELAY_MS": "0",
        "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "1",
    }
    ADAPTER = _CountingAdapter(mode="live")

    def test_live_mode_hint_does_not_say_demo(self):
        self.assertEqual(self.translate()[0], 200)
        status, headers, data = self.translate()
        self.assertEqual(status, 429)
        hint = data["error"]["hint"]
        self.assertIn("Live mode allows 1", hint)
        self.assertIn("per minute", hint)
        self.assertNotIn("demo", hint.lower())
        self.assertGreaterEqual(int(headers["retry-after"]), 1)


class LimitDisabledServerTests(_ServerCase, unittest.TestCase):
    ENV = {"SIGNCOUNTER_DEMO_DELAY_MS": "0", "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "0"}

    def test_zero_setting_turns_the_limit_off(self):
        for _ in range(6):
            self.assertEqual(self.translate(headers={"X-Forwarded-For": "203.0.113.9"})[0], 200)


if __name__ == "__main__":
    unittest.main()
