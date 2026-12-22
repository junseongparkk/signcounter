#!/usr/bin/env python3
"""SignCounter — two-way ASL ↔ English counter kiosk.

Run:
    python3 server.py                 # http://localhost:8000 (DEMO PREVIEW by default)
    PORT=8080 python3 server.py       # free-hosting friendly (binds 0.0.0.0)

Environment:
    SIGNSPEAK_API_KEY     Live Sign-Speak API key (s8k_sk_...). Missing -> DEMO PREVIEW.
    SIGNSPEAK_BASE_URL    default https://api.sign-speak.com/v1
    SIGNSPEAK_SLG_MODEL   default slg.3.md
    PORT / HOST           listen address (default 0.0.0.0:8000)
    SIGNCOUNTER_MODE=live Extra guard: if set without a key, live stays blocked with a notice.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter.config import APP_VERSION, load_settings  # noqa: E402
from signcounter.http_app import create_server  # noqa: E402


def load_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE pairs from .env without overriding real env vars."""
    if not path.is_file():
        return
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    load_dotenv(APP_DIR / ".env")
    parser = argparse.ArgumentParser(description="SignCounter kiosk server")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"), help="Bind host (default 0.0.0.0)")
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("PORT", "8000")), help="Bind port (default 8000)"
    )
    parser.add_argument("--quiet", action="store_true", help="Silence request logs")
    args = parser.parse_args(argv)

    settings = load_settings()
    try:
        server = create_server(args.host, args.port, settings=settings, quiet=args.quiet)
    except OSError as exc:
        sys.stderr.write(f"SignCounter could not start on {args.host}:{args.port} — {exc}\n")
        return 1

    if settings.live:
        mode_line = f"LIVE · Sign-Speak API ({settings.base_url})"
    elif settings.live_blocked:
        mode_line = "DEMO PREVIEW — live mode was requested but SIGNSPEAK_API_KEY is missing; external calls blocked"
    else:
        mode_line = "DEMO PREVIEW — simulated on this device (set SIGNSPEAK_API_KEY for live Sign-Speak API)"

    display_host = "localhost" if args.host in ("0.0.0.0", "127.0.0.1", "::") else args.host
    print(f"SignCounter {APP_VERSION} — http://{display_host}:{args.port}")
    print(f"Mode: {mode_line}")
    print("Press Ctrl+C to stop.")
    sys.stdout.flush()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping SignCounter.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
