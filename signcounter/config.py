"""Runtime configuration for SignCounter.

Mode logic
----------
* ``SIGNSPEAK_API_KEY`` set            -> Live mode (real Sign-Speak REST calls).
* ``SIGNSPEAK_API_KEY`` missing        -> Demo Preview mode (offline, simulated).
* ``SIGNCOUNTER_MODE=live`` without key -> still Demo Preview, and the server
  reports a friendly "live requested but key missing" notice. The live adapter
  refuses to send any request without a key (see adapter.py).
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from . import __version__

APP_NAME = "SignCounter"
APP_VERSION = __version__
TAGLINE = "Two-way ASL ↔ English counter for clinics & pharmacies"

# Sign-Speak API v1 (https://docs.sign-speak.com)
DEFAULT_BASE_URL = "https://api.sign-speak.com/v1"
SIGN_LANGUAGE = "ase"
LANGUAGE = "en"

# Recognition models offered in the UI.
TRANSLATION_MODELS = (
    {
        "id": "iris.5.glance",
        "label": "Glance",
        "note": "Balanced speed and accuracy",
    },
    {
        "id": "iris.5.gaze",
        "label": "Gaze",
        "note": "Most accurate on longer signing · slower",
    },
)
DEFAULT_TRANSLATION_MODEL = "iris.5.glance"
ALLOWED_TRANSLATION_MODELS = tuple(m["id"] for m in TRANSLATION_MODELS)

# Signing avatar generation model (documented example alias in the API reference).
DEFAULT_SLG_MODEL = "slg.3.md"

# Confidence thresholds (Sign-Speak confidence is a relative score, not calibrated).
CONFIDENCE_HIGH = 0.75
CONFIDENCE_MEDIUM = 0.60

# Input limits
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB kiosk clip limit
MAX_JSON_BYTES = 1 * 1024 * 1024
MAX_TEXT_CHARS = 500

# Per-client budget for /api/translate and /api/generate (the two routes that can
# spend Sign-Speak credits in live mode). Set 0 to turn the limit off.
DEFAULT_RATE_LIMIT_DEMO = 120
DEFAULT_RATE_LIMIT_LIVE = 30
MAX_RATE_LIMIT_PER_MIN = 600

# Number of trusted reverse-proxy hops in front of the app. 0 (the default)
# ignores X-Forwarded-For completely and keys the rate limit on the socket
# address. Set it to 1 behind a single hosting proxy (e.g. Render) so the
# right-most forwarded address is used instead of the client-supplied left one.
DEFAULT_TRUST_PROXY_HOPS = 0
MAX_TRUST_PROXY_HOPS = 8


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    api_key: str | None
    base_url: str
    slg_model: str
    demo_delay_ms: int
    request_timeout_s: float
    live_requested: bool
    rate_limit_per_min: int
    trust_proxy_hops: int = DEFAULT_TRUST_PROXY_HOPS

    @property
    def live(self) -> bool:
        """True only when a Sign-Speak key is actually configured."""
        return bool(self.api_key)

    @property
    def mode(self) -> str:
        return "live" if self.live else "demo"

    @property
    def live_blocked(self) -> bool:
        """Live mode was requested but no API key is configured."""
        return self.live_requested and not self.live


def load_settings(env: dict | None = None) -> Settings:
    env = os.environ if env is None else env

    api_key = (env.get("SIGNSPEAK_API_KEY") or "").strip() or None
    base_url = (env.get("SIGNSPEAK_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
    slg_model = (env.get("SIGNSPEAK_SLG_MODEL") or DEFAULT_SLG_MODEL).strip()

    try:
        demo_delay_ms = int(env.get("SIGNCOUNTER_DEMO_DELAY_MS", "700"))
    except (TypeError, ValueError):
        demo_delay_ms = 700
    demo_delay_ms = max(0, min(5000, demo_delay_ms))

    try:
        request_timeout_s = float(env.get("SIGNCOUNTER_HTTP_TIMEOUT_S", "45"))
    except (TypeError, ValueError):
        request_timeout_s = 45.0
    request_timeout_s = max(5.0, min(120.0, request_timeout_s))

    mode_env = (env.get("SIGNCOUNTER_MODE") or "").strip().lower()
    live_requested = mode_env in {"live", "api"} or _flag(env.get("SIGNCOUNTER_LIVE"))

    default_rate = DEFAULT_RATE_LIMIT_LIVE if api_key else DEFAULT_RATE_LIMIT_DEMO
    raw_rate = (env.get("SIGNCOUNTER_RATE_LIMIT_PER_MIN") or "").strip()
    if raw_rate:
        try:
            rate_limit_per_min = int(raw_rate)
        except ValueError:
            rate_limit_per_min = default_rate
    else:
        rate_limit_per_min = default_rate
    rate_limit_per_min = max(0, min(MAX_RATE_LIMIT_PER_MIN, rate_limit_per_min))

    raw_hops = (env.get("SIGNCOUNTER_TRUST_PROXY_HOPS") or "").strip()
    if raw_hops:
        try:
            trust_proxy_hops = int(raw_hops)
        except ValueError:
            trust_proxy_hops = DEFAULT_TRUST_PROXY_HOPS
    else:
        trust_proxy_hops = DEFAULT_TRUST_PROXY_HOPS
    trust_proxy_hops = max(0, min(MAX_TRUST_PROXY_HOPS, trust_proxy_hops))

    return Settings(
        api_key=api_key,
        base_url=base_url,
        slg_model=slg_model,
        demo_delay_ms=demo_delay_ms,
        request_timeout_s=request_timeout_s,
        live_requested=live_requested,
        rate_limit_per_min=rate_limit_per_min,
        trust_proxy_hops=trust_proxy_hops,
    )
