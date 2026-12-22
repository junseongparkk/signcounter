"""Runtime configuration tests: version source, defaults and env parsing."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter import __version__  # noqa: E402
from signcounter.config import (  # noqa: E402
    APP_VERSION,
    DEFAULT_BASE_URL,
    DEFAULT_RATE_LIMIT_DEMO,
    DEFAULT_RATE_LIMIT_LIVE,
    DEFAULT_SLG_MODEL,
    DEFAULT_TRUST_PROXY_HOPS,
    MAX_RATE_LIMIT_PER_MIN,
    MAX_TRUST_PROXY_HOPS,
    load_settings,
)


class VersionTests(unittest.TestCase):
    def test_version_is_defined_once(self):
        # __init__.__version__ is the single source; config exports it as APP_VERSION.
        self.assertEqual(APP_VERSION, __version__)
        parts = __version__.split(".")
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(part.isdigit() for part in parts), __version__)


class SettingsTests(unittest.TestCase):
    def test_defaults_without_environment(self):
        settings = load_settings({})
        self.assertIsNone(settings.api_key)
        self.assertFalse(settings.live)
        self.assertEqual(settings.mode, "demo")
        self.assertFalse(settings.live_blocked)
        self.assertEqual(settings.base_url, DEFAULT_BASE_URL)
        self.assertEqual(settings.slg_model, DEFAULT_SLG_MODEL)
        self.assertEqual(settings.demo_delay_ms, 700)
        self.assertEqual(settings.request_timeout_s, 45.0)
        self.assertEqual(settings.rate_limit_per_min, DEFAULT_RATE_LIMIT_DEMO)
        self.assertEqual(settings.trust_proxy_hops, DEFAULT_TRUST_PROXY_HOPS)
        self.assertEqual(settings.trust_proxy_hops, 0)

    def test_api_key_switches_to_live_and_trims_whitespace(self):
        settings = load_settings({"SIGNSPEAK_API_KEY": "  s8k_sk_unit_test_dummy  "})
        self.assertEqual(settings.api_key, "s8k_sk_unit_test_dummy")
        self.assertTrue(settings.live)
        self.assertEqual(settings.mode, "live")
        self.assertFalse(settings.live_blocked)
        self.assertEqual(settings.rate_limit_per_min, DEFAULT_RATE_LIMIT_LIVE)

    def test_live_requested_without_key_is_flagged(self):
        for env in ({"SIGNCOUNTER_MODE": "live"}, {"SIGNCOUNTER_MODE": " API "}, {"SIGNCOUNTER_LIVE": "true"}):
            with self.subTest(env=env):
                settings = load_settings(env)
                self.assertFalse(settings.live)
                self.assertTrue(settings.live_requested)
                self.assertTrue(settings.live_blocked)
                self.assertEqual(settings.mode, "demo")

    def test_numeric_overrides_are_clamped_and_invalid_values_fall_back(self):
        self.assertEqual(load_settings({"SIGNCOUNTER_DEMO_DELAY_MS": "99999"}).demo_delay_ms, 5000)
        self.assertEqual(load_settings({"SIGNCOUNTER_DEMO_DELAY_MS": "-10"}).demo_delay_ms, 0)
        self.assertEqual(load_settings({"SIGNCOUNTER_DEMO_DELAY_MS": "abc"}).demo_delay_ms, 700)
        self.assertEqual(load_settings({"SIGNCOUNTER_HTTP_TIMEOUT_S": "1"}).request_timeout_s, 5.0)
        self.assertEqual(load_settings({"SIGNCOUNTER_HTTP_TIMEOUT_S": "999"}).request_timeout_s, 120.0)
        self.assertEqual(load_settings({"SIGNCOUNTER_HTTP_TIMEOUT_S": "nope"}).request_timeout_s, 45.0)

    def test_rate_limit_override_is_clamped_and_invalid_values_fall_back(self):
        self.assertEqual(load_settings({"SIGNCOUNTER_RATE_LIMIT_PER_MIN": "5"}).rate_limit_per_min, 5)
        self.assertEqual(load_settings({"SIGNCOUNTER_RATE_LIMIT_PER_MIN": "0"}).rate_limit_per_min, 0)
        self.assertEqual(
            load_settings({"SIGNCOUNTER_RATE_LIMIT_PER_MIN": "99999"}).rate_limit_per_min,
            MAX_RATE_LIMIT_PER_MIN,
        )
        self.assertEqual(
            load_settings({"SIGNCOUNTER_RATE_LIMIT_PER_MIN": "abc"}).rate_limit_per_min,
            DEFAULT_RATE_LIMIT_DEMO,
        )
        self.assertEqual(
            load_settings({"SIGNSPEAK_API_KEY": "s8k_sk_unit_test_dummy", "SIGNCOUNTER_RATE_LIMIT_PER_MIN": "x"}).rate_limit_per_min,
            DEFAULT_RATE_LIMIT_LIVE,
        )

    def test_trust_proxy_hops_is_clamped_and_invalid_values_fall_back_to_zero(self):
        self.assertEqual(load_settings({"SIGNCOUNTER_TRUST_PROXY_HOPS": "1"}).trust_proxy_hops, 1)
        self.assertEqual(load_settings({"SIGNCOUNTER_TRUST_PROXY_HOPS": " 2 "}).trust_proxy_hops, 2)
        self.assertEqual(
            load_settings({"SIGNCOUNTER_TRUST_PROXY_HOPS": "999"}).trust_proxy_hops,
            MAX_TRUST_PROXY_HOPS,
        )
        self.assertEqual(load_settings({"SIGNCOUNTER_TRUST_PROXY_HOPS": "-3"}).trust_proxy_hops, 0)
        self.assertEqual(load_settings({"SIGNCOUNTER_TRUST_PROXY_HOPS": "abc"}).trust_proxy_hops, 0)
        self.assertEqual(load_settings({"SIGNCOUNTER_TRUST_PROXY_HOPS": ""}).trust_proxy_hops, 0)

    def test_base_url_and_model_overrides_are_normalised(self):
        settings = load_settings(
            {
                "SIGNSPEAK_BASE_URL": "https://api.example.test/v1/",
                "SIGNSPEAK_SLG_MODEL": " slg.3.md ",
            }
        )
        self.assertEqual(settings.base_url, "https://api.example.test/v1")
        self.assertEqual(settings.slg_model, "slg.3.md")


if __name__ == "__main__":
    unittest.main()
