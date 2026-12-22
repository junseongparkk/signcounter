"""Stdlib HTTP server for SignCounter (static frontend + small JSON API)."""
from __future__ import annotations

import ipaddress
import json
import math
import mimetypes
import re
import sys
import threading
import time
import traceback
from collections import OrderedDict, deque
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .adapter import AdapterError, AdapterInputError, create_adapter, resolve_model
from .config import (
    APP_NAME,
    APP_VERSION,
    CONFIDENCE_HIGH,
    CONFIDENCE_MEDIUM,
    DEFAULT_TRANSLATION_MODEL,
    LANGUAGE,
    MAX_JSON_BYTES,
    MAX_TEXT_CHARS,
    MAX_UPLOAD_BYTES,
    SIGN_LANGUAGE,
    TAGLINE,
    TRANSLATION_MODELS,
    Settings,
    load_settings,
)
from .content import (
    SAMPLE_ATTRIBUTION,
    get_sample,
    public_quick_phrases,
    public_samples,
)
from .summary import build_summary

APP_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = APP_DIR / "static"

MAX_MULTIPART_OVERHEAD = 1 * 1024 * 1024

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".txt": "text/plain; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob: https:; "
        "style-src 'self'; script-src 'self'; connect-src 'self'; font-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(self), microphone=(self), geolocation=(), payment=()",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
}

DEMO_NOTICE = (
    "DEMO PREVIEW — captions and avatar replies are simulated on this device. "
    "No audio or video leaves your browser."
)
LIVE_BLOCKED_NOTICE = (
    "Live mode was requested but SIGNSPEAK_API_KEY is not set, so external Sign-Speak "
    "requests are blocked. Running DEMO PREVIEW instead."
)
LIVE_NOTICE = (
    "LIVE · Sign-Speak API — clips are sent to Sign-Speak for translation and are not "
    "stored by SignCounter."
)


def mode_notice(settings: Settings) -> str:
    if settings.live:
        return LIVE_NOTICE
    if settings.live_blocked:
        return LIVE_BLOCKED_NOTICE
    return DEMO_NOTICE


class HttpError(Exception):
    def __init__(self, status: int, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        return err


@dataclass
class MultipartPart:
    name: str
    data: bytes
    filename: str | None = None
    content_type: str | None = None

    @property
    def text(self) -> str:
        return self.data.decode("utf-8", "replace").strip()


def parse_multipart(content_type: str, body: bytes) -> dict[str, MultipartPart]:
    """Minimal multipart/form-data parser using the stdlib email package."""
    ctype = content_type or ""
    if "multipart/form-data" not in ctype.lower() or "boundary=" not in ctype.lower():
        raise HttpError(400, "invalid_multipart", "Expected multipart/form-data with a boundary.")
    header_blob = b"Content-Type: " + ctype.encode("latin-1", "replace") + b"\r\nMIME-Version: 1.0\r\n\r\n"
    try:
        message = BytesParser(policy=policy.default).parsebytes(header_blob + body)
        if not message.is_multipart():
            raise HttpError(400, "invalid_multipart", "Could not read the multipart body.")
        parts: dict[str, MultipartPart] = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                payload = b""
            parts[str(name)] = MultipartPart(
                name=str(name),
                data=payload,
                filename=part.get_filename(),
                content_type=part.get_content_type(),
            )
        return parts
    except HttpError:
        raise
    except Exception as exc:
        raise HttpError(400, "invalid_multipart", "Could not read the multipart body.") from exc


def forwarded_client_address(header: str | None, trust_hops: int) -> str | None:
    """Return the trusted client address from ``X-Forwarded-For``, or ``None``.

    With ``trust_hops`` trusted proxies in front of the app, each proxy appends
    the address it saw to the right of the header. The client address is the
    ``trust_hops``-th entry counted from the right; anything further left was
    supplied by the caller and is never trusted. ``trust_hops <= 0`` disables
    the header completely. The result is normalised with the stdlib
    ``ipaddress`` parser, so a forged or malformed entry falls back to the
    socket address.
    """
    if trust_hops <= 0 or not header:
        return None
    entries = [part.strip() for part in header.split(",") if part.strip()]
    if len(entries) < trust_hops:
        return None
    candidate = entries[-trust_hops]
    if candidate.startswith("["):
        end = candidate.find("]")
        if end == -1:
            return None
        host = candidate[1:end]
    elif candidate.count(":") == 1:
        host = candidate.split(":", 1)[0]
    else:
        host = candidate
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    return str(address)[:64]


class RateLimiter:
    """Per-client sliding-window limit for the endpoints that can spend Sign-Speak credits.

    ``per_minute == 0`` disables limiting. A rejected request is told how many
    seconds remain until the oldest request in its window ages out. The client
    table is bounded: expired buckets are pruned first and, when the table is
    still full, the least recently active bucket is dropped (never a bucket
    that is being used right now).
    """

    WINDOW_S = 60.0
    MAX_CLIENTS = 2048

    def __init__(self, per_minute: int) -> None:
        self.per_minute = max(0, int(per_minute))
        self._hits: "OrderedDict[str, deque[float]]" = OrderedDict()
        self._lock = threading.Lock()

    def check(self, client_key: str, now: float | None = None) -> tuple[bool, int]:
        if self.per_minute <= 0:
            return True, 0
        now = time.monotonic() if now is None else now
        cutoff = now - self.WINDOW_S
        with self._lock:
            hits = self._hits.get(client_key)
            if hits is None:
                if len(self._hits) >= self.MAX_CLIENTS:
                    self._prune(cutoff)
                    if len(self._hits) >= self.MAX_CLIENTS:
                        # Least recently active bucket goes first, not FIFO order.
                        self._hits.popitem(last=False)
                hits = deque()
                self._hits[client_key] = hits
            else:
                self._hits.move_to_end(client_key)
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.per_minute:
                retry_after = max(1, math.ceil(self.WINDOW_S - (now - hits[0])))
                return False, retry_after
            hits.append(now)
            return True, 0

    def _prune(self, cutoff: float) -> None:
        stale = [key for key, hits in self._hits.items() if not hits or hits[-1] <= cutoff]
        for key in stale:
            del self._hits[key]


class SignCounterServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        settings: Settings,
        adapter: Any,
        static_dir: Path,
        quiet: bool = False,
    ) -> None:
        super().__init__(address, SignCounterHandler)
        self.settings = settings
        self.adapter = adapter
        self.static_dir = Path(static_dir).resolve()
        self.quiet = quiet
        self.limiter = RateLimiter(settings.rate_limit_per_min)


class SignCounterHandler(BaseHTTPRequestHandler):
    server_version = f"SignCounter/{APP_VERSION}"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    server: SignCounterServer

    # Plumbing
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if self.server.quiet:
            return
        sys.stderr.write("[SignCounter] %s - %s\n" % (self.address_string(), format % args))

    def _start_response(
        self,
        status: int,
        content_type: str,
        length: int,
        *,
        extra_headers: dict[str, str] | None = None,
        cache_control: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()

    def _write_body(self, body: bytes, head_only: bool = False) -> None:
        if head_only or not body:
            return
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
        cache_control: str | None = None,
        head_only: bool = False,
    ) -> None:
        self._start_response(status, content_type, len(body), extra_headers=extra_headers, cache_control=cache_control)
        self._write_body(body, head_only)

    def _send_json(self, status: int, payload: dict, *, extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
            cache_control="no-store",
        )

    def _send_error_json(self, status: int, error: dict, *, extra_headers: dict[str, str] | None = None) -> None:
        self._send_json(status, {"ok": False, "error": error}, extra_headers=extra_headers)

    def _dispatch(self, fn) -> None:
        try:
            fn()
        except HttpError as exc:
            self._send_error_json(exc.status, exc.to_dict())
        except AdapterError as exc:
            self._send_error_json(exc.status, exc.to_dict())
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # pragma: no cover - defensive
            if not self.server.quiet:
                traceback.print_exc()
            try:
                self._send_error_json(
                    500, {"code": "internal_error", "message": "Something went wrong on the server."}
                )
            except Exception:
                pass

    # GET / HEAD
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch(self._handle_get)

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch(lambda: self._handle_get(head_only=True))

    def _handle_get(self, head_only: bool = False) -> None:
        path = urlsplit(self.path).path
        if path == "/api/health":
            self._send_json(
                200,
                {"ok": True, "app": APP_NAME, "version": APP_VERSION, "mode": self.server.settings.mode},
            )
            return
        if path == "/api/config":
            self._send_json(200, self._config_payload())
            return
        if path in ("/api/translate", "/api/generate", "/api/summary"):
            self._send_error_json(
                405,
                {"code": "method_not_allowed", "message": "Use POST for this endpoint."},
                extra_headers={"Allow": "POST"},
            )
            return
        if path.startswith("/api/"):
            self._send_error_json(404, {"code": "not_found", "message": "Unknown API endpoint."})
            return
        self._serve_static(path, head_only=head_only)

    def _config_payload(self) -> dict:
        settings = self.server.settings
        return {
            "ok": True,
            "app": {"name": APP_NAME, "version": APP_VERSION, "tagline": TAGLINE},
            "mode": settings.mode,
            "live": settings.live,
            "demo": not settings.live,
            "live_blocked": settings.live_blocked,
            "badge": "LIVE · Sign-Speak" if settings.live else "DEMO PREVIEW",
            "notice": mode_notice(settings),
            "sign_language": SIGN_LANGUAGE,
            "language": LANGUAGE,
            "translation_models": [dict(m) for m in TRANSLATION_MODELS],
            "default_model": DEFAULT_TRANSLATION_MODEL,
            "slg_model": settings.slg_model if settings.live else "demo-signing-avatar",
            "api_base_url": settings.base_url,
            "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "max_text_chars": MAX_TEXT_CHARS,
            "quick_phrases": public_quick_phrases(),
            "samples": public_samples(),
            "confidence_thresholds": {"high": CONFIDENCE_HIGH, "medium": CONFIDENCE_MEDIUM},
            "sample_attribution": SAMPLE_ATTRIBUTION,
            "key_configured": settings.live,
        }

    def _serve_static(self, raw_path: str, head_only: bool = False) -> None:
        path = unquote(raw_path)
        if "\x00" in path:
            raise HttpError(400, "invalid_path", "Invalid path.")
        if path == "/":
            path = "/index.html"
        static_dir = self.server.static_dir
        relative = path.lstrip("/")
        candidate = (static_dir / relative).resolve()
        if candidate != static_dir and static_dir not in candidate.parents:
            raise HttpError(404, "not_found", "Not found.")
        if not candidate.is_file():
            raise HttpError(404, "not_found", "Not found.")
        suffix = candidate.suffix.lower()
        content_type = CONTENT_TYPES.get(suffix) or mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        cache = "no-cache" if suffix in {".html", ".css", ".js", ".svg", ".json"} else "public, max-age=3600"
        size = candidate.stat().st_size

        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        extra: dict[str, str] = {"Accept-Ranges": "bytes"}
        if range_header and size > 0:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match or (match.group(1) == "" and match.group(2) == ""):
                self._send_bytes(
                    416,
                    b"",
                    "application/octet-stream",
                    extra_headers={"Content-Range": f"bytes */{size}"},
                    head_only=head_only,
                )
                return
            if match.group(1) == "":
                length = int(match.group(2))
                start = max(0, size - length)
                end = size - 1
            else:
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
            if start > end or start >= size:
                self._send_bytes(
                    416,
                    b"",
                    "application/octet-stream",
                    extra_headers={"Content-Range": f"bytes */{size}"},
                    head_only=head_only,
                )
                return
            end = min(end, size - 1)
            status = 206
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"

        length = end - start + 1 if size > 0 else 0
        with candidate.open("rb") as handle:
            if start:
                handle.seek(start)
            data = handle.read(length) if length else b""

        self._start_response(status, content_type, len(data), extra_headers=extra, cache_control=cache)
        self._write_body(data, head_only)

    # POST
    def do_POST(self) -> None:  # noqa: N802
        self._dispatch(self._handle_post)

    def _handle_post(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/translate":
            self._handle_translate()
        elif path == "/api/generate":
            self._handle_generate()
        elif path == "/api/summary":
            self._handle_summary()
        elif path in ("/api/health", "/api/config"):
            self._send_error_json(
                405,
                {"code": "method_not_allowed", "message": "Use GET for this endpoint."},
                extra_headers={"Allow": "GET"},
            )
        else:
            self._send_error_json(404, {"code": "not_found", "message": "Unknown API endpoint."})

    def _rate_limit_gate(self) -> bool:
        """Spend one rate-limit token after the request has been validated.

        Only /api/translate and /api/generate call this, right before the
        adapter runs. Requests rejected earlier (400/404/413/415) never spend
        budget. When the device is over its budget the 429 response is sent
        here and False is returned.
        """
        allowed, retry_after = self.server.limiter.check(self._client_key())
        if allowed:
            return True
        settings = self.server.settings
        limit = settings.rate_limit_per_min
        if settings.live:
            hint = f"Live mode allows {limit} translations and avatar replies per minute."
        else:
            hint = f"The demo allows {limit} translations and avatar replies per minute."
        self.close_connection = True
        self._send_error_json(
            429,
            {
                "code": "rate_limited",
                "message": f"Too many requests from this device. Please wait {retry_after} seconds and try again.",
                "hint": hint,
            },
            extra_headers={"Retry-After": str(retry_after)},
        )
        return False

    def _client_key(self) -> str:
        # The socket address is always the safe default. X-Forwarded-For is only
        # consulted when the deployment declares trusted proxy hops
        # (SIGNCOUNTER_TRUST_PROXY_HOPS), and then only the hop counted from the
        # right is used — the entries on the left are client-supplied and can be
        # forged. The key is only a bucket name, never an access decision.
        hops = self.server.settings.trust_proxy_hops
        forwarded = forwarded_client_address(self.headers.get("X-Forwarded-For"), hops)
        if forwarded:
            return forwarded
        return str(self.client_address[0])

    def _content_type(self) -> str:
        return (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()

    def _read_body(self, limit: int) -> bytes:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise HttpError(411, "length_required", "Content-Length header is required.")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise HttpError(400, "invalid_content_length", "Content-Length must be a number.") from exc
        if length < 0:
            raise HttpError(400, "invalid_content_length", "Content-Length must not be negative.")
        if length > limit:
            self.close_connection = True
            raise HttpError(
                413,
                "payload_too_large",
                f"Request body is too large. Limit is {max(1, limit // (1024 * 1024))} MB.",
            )
        return self.rfile.read(length) if length else b""

    def _read_json(self, limit: int = MAX_JSON_BYTES) -> dict:
        if self._content_type() != "application/json":
            raise HttpError(415, "unsupported_media_type", "Send application/json.")
        raw = self._read_body(limit)
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except Exception as exc:
            raise HttpError(400, "invalid_json", "Request body is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise HttpError(400, "invalid_json", "Request body must be a JSON object.")
        return data

    def _mode_fields(self) -> dict:
        settings = self.server.settings
        demo = not settings.live
        return {
            "mode": settings.mode,
            "simulated": demo,
            "notice": mode_notice(settings),
        }

    @staticmethod
    def _model_id(model: Any) -> str:
        if model is not None and not isinstance(model, str):
            raise AdapterInputError(
                "invalid_model", "Unknown recognition model. Choose iris.5.glance or iris.5.gaze."
            )
        return resolve_model(model or None)

    def _prepare_translate(self):
        """Validate a translate request and return a callable that performs it.

        Everything that can fail with 400/404/413/415 is checked here, before
        the rate-limit token is spent.
        """
        adapter = self.server.adapter
        content_type = self._content_type()

        if content_type == "multipart/form-data":
            raw = self._read_body(MAX_UPLOAD_BYTES + MAX_MULTIPART_OVERHEAD)
            parts = parse_multipart(self.headers.get("Content-Type") or "", raw)
            file_part = parts.get("file")
            if file_part is None or not file_part.filename:
                raise HttpError(400, "missing_file", "Attach a video file in the 'file' field.")
            if not file_part.data:
                raise HttpError(400, "empty_file", "The uploaded video file is empty.")
            if len(file_part.data) > MAX_UPLOAD_BYTES:
                raise HttpError(
                    413,
                    "payload_too_large",
                    f"Video is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
                )
            filename = Path(file_part.filename.replace("\\", "/")).name or "clip.mp4"
            upload_type = file_part.content_type or "video/mp4"
            if upload_type == "application/octet-stream":
                upload_type = mimetypes.guess_type(filename)[0] or "video/mp4"
            model = self._model_id(parts["model"].text if "model" in parts else None)
            data = file_part.data

            def run_upload() -> dict:
                return adapter.translate_file(
                    data=data,
                    filename=filename,
                    content_type=upload_type,
                    model=model,
                )

            return run_upload

        if content_type == "application/json":
            body = self._read_json()
            clip_id = body.get("clip_id")
            model = body.get("model")
            if not isinstance(clip_id, str) or not clip_id:
                raise HttpError(400, "missing_clip_id", "JSON requests need a clip_id.")
            clip = get_sample(clip_id)
            if clip is None:
                raise HttpError(404, "unknown_sample", "Unknown sample clip.")
            model = self._model_id(model)
            if adapter.mode == "demo":
                return lambda: adapter.translate_sample(clip, model=model)
            # Live mode: upload the bundled official sample clip for real recognition.
            sample_path = (self.server.static_dir / clip["file"]).resolve()
            if self.server.static_dir not in sample_path.parents or not sample_path.is_file():
                raise HttpError(404, "unknown_sample", "Sample clip file is unavailable.")
            return lambda: adapter.translate_file(
                data=sample_path.read_bytes(),
                filename=sample_path.name,
                content_type=clip["mime"],
                model=model,
            )

        raise HttpError(
            415,
            "unsupported_media_type",
            "Send multipart/form-data with a video file, or application/json with clip_id.",
        )

    def _handle_translate(self) -> None:
        run = self._prepare_translate()
        if not self._rate_limit_gate():
            return
        result = run()
        payload = {"ok": True, **self._mode_fields(), "result": result}
        self._send_json(200, payload)

    def _handle_generate(self) -> None:
        adapter = self.server.adapter
        body = self._read_json()
        text = body.get("text")
        avatar = body.get("avatar") if isinstance(body.get("avatar"), str) else None
        if text is None:
            raise AdapterInputError("invalid_text", "Message must be text.")
        if not isinstance(text, str):
            raise AdapterInputError("invalid_text", "Message must be text.")
        if not text.strip():
            raise AdapterInputError("invalid_text", "Type or tap a message first.")
        if len(text.strip()) > MAX_TEXT_CHARS:
            raise AdapterInputError(
                "text_too_long", f"Message is too long. Keep it under {MAX_TEXT_CHARS} characters."
            )
        if not self._rate_limit_gate():
            return
        result = adapter.generate(text.strip(), avatar=avatar or None)
        payload = {"ok": True, **self._mode_fields(), "result": result}
        self._send_json(200, payload)

    def _handle_summary(self) -> None:
        body = self._read_json()
        entries = body.get("entries")
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise HttpError(400, "invalid_entries", "entries must be a list of conversation turns.")
        if len(entries) > 200:
            raise HttpError(400, "invalid_entries", "Too many entries for one summary (max 200).")
        visit_id = body.get("visit_id") if isinstance(body.get("visit_id"), str) else None
        checked_ids = body.get("checked_ids") if isinstance(body.get("checked_ids"), list) else []
        summary = build_summary(
            entries,
            visit_id=visit_id,
            mode=self.server.settings.mode,
            checked_ids=checked_ids,
        )
        self._send_json(200, {"ok": True, "summary": summary})

    # Unsupported methods -> JSON 405 with security headers.
    def do_PUT(self) -> None:  # noqa: N802
        self._send_error_json(405, {"code": "method_not_allowed", "message": "Method not allowed."})

    def do_DELETE(self) -> None:  # noqa: N802
        self._send_error_json(405, {"code": "method_not_allowed", "message": "Method not allowed."})

    def do_PATCH(self) -> None:  # noqa: N802
        self._send_error_json(405, {"code": "method_not_allowed", "message": "Method not allowed."})


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    settings: Settings | None = None,
    adapter: Any | None = None,
    static_dir: Path | None = None,
    quiet: bool = False,
) -> SignCounterServer:
    settings = settings or load_settings()
    if adapter is None:
        adapter = create_adapter(settings)
    return SignCounterServer(
        (host, port),
        settings=settings,
        adapter=adapter,
        static_dir=static_dir or STATIC_DIR,
        quiet=quiet,
    )
