"""Clean adapter layer for Sign-Speak (IRIS 5).

Two interchangeable adapters behind one small interface:

* ``DemoAdapter``          — offline, deterministic, simulated results
                             (default when SIGNSPEAK_API_KEY is not set).
* ``LiveSignSpeakAdapter`` — real REST calls to Sign-Speak API v1:
      POST /files              (purpose part sent before the file part)
      GET  /files/{id}         (wait for "ready")
      POST /sign/translations  (iris.5.glance | iris.5.gaze, sign_language=ase)
      GET  /sign/translations/{id}
      GET  /avatars            (pick an available signing avatar)
      POST /sign/generations   (text -> signing avatar video, model slg.3.md)
      GET  /sign/generations/{id}
      DELETE /files/{id}       (best-effort cleanup of the uploaded clip)

The live adapter refuses to send any request without an API key:
``LiveSignSpeakAdapter`` raises ``AdapterNotConfigured`` in ``__init__`` and
``_request`` re-checks the key before touching the transport.
"""
from __future__ import annotations

import json
import random
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from . import __version__
from .config import (
    ALLOWED_TRANSLATION_MODELS,
    APP_NAME,
    CONFIDENCE_HIGH,
    CONFIDENCE_MEDIUM,
    DEFAULT_BASE_URL,
    DEFAULT_SLG_MODEL,
    DEFAULT_TRANSLATION_MODEL,
    LANGUAGE,
    MAX_TEXT_CHARS,
    SIGN_LANGUAGE,
    Settings,
)
from .content import DEMO_SAMPLE_CLIPS


# Retry policy (Sign-Speak API docs: Errors -> Retrying)
# Retry only transient responses: 429 rate_limited, 500 internal_error and 503
# overloaded (plus gateway 502/504). Every other 4xx is a caller error and is
# never retried. A 429 quota_exceeded is also not retried: Sign-Speak sends no
# Retry-After for it because waiting cannot free quota.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_HTTP_RETRIES = 2  # 1 initial attempt + up to 2 retries
RETRY_BASE_DELAY_S = 0.5  # exponential backoff: 0.5 s, 1 s, ...
RETRY_MAX_DELAY_S = 10.0  # longest wait (also the Retry-After cap) for one retry


def parse_retry_after(headers: dict[str, str] | None) -> float | None:
    """Seconds from a Retry-After header (integer or decimal seconds), else None."""
    if not headers:
        return None
    raw: Any = None
    for key, value in headers.items():
        if str(key).lower() == "retry-after":
            raw = value
            break
    if raw is None:
        return None
    try:
        seconds = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds < 0:  # NaN or negative
        return None
    return seconds


def parse_error_code(body: bytes | str | None) -> str | None:
    """Return Sign-Speak ``error.code`` from a JSON error body, or None."""
    if not body:
        return None
    try:
        text = body.decode("utf-8", "ignore") if isinstance(body, (bytes, bytearray)) else str(body)
        payload = json.loads(text)
        err = payload.get("error") if isinstance(payload, dict) else None
        code = err.get("code") if isinstance(err, dict) else None
        return str(code) if code else None
    except Exception:
        return None


# Errors
class AdapterError(Exception):
    """A failure that maps onto an HTTP JSON error for the browser."""

    def __init__(
        self,
        code: str,
        message: str,
        status: int = 502,
        *,
        hint: str | None = None,
        upstream_status: int | None = None,
        upstream_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.hint = hint
        self.upstream_status = upstream_status
        self.upstream_code = upstream_code

    def to_dict(self) -> dict:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        return err


class AdapterNotConfigured(AdapterError):
    def __init__(self, message: str) -> None:
        super().__init__(
            "live_not_configured",
            message,
            503,
            hint="Set SIGNSPEAK_API_KEY on the server to enable Live Sign-Speak mode, "
            "or keep using DEMO PREVIEW.",
        )


class AdapterInputError(AdapterError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, 400)


# Helpers
def confidence_level(score: float | None) -> str:
    if score is None:
        return "unknown"
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "unknown"
    if value >= CONFIDENCE_HIGH:
        return "high"
    if value >= CONFIDENCE_MEDIUM:
        return "medium"
    return "low"


def resolve_model(model: str | None) -> str:
    candidate = (model or DEFAULT_TRANSLATION_MODEL).strip()
    if candidate not in ALLOWED_TRANSLATION_MODELS:
        raise AdapterInputError(
            "invalid_model",
            "Unknown recognition model. Choose iris.5.glance or iris.5.gaze.",
        )
    return candidate


def validate_text(text: Any) -> str:
    if not isinstance(text, str):
        raise AdapterInputError("invalid_text", "Message must be text.")
    cleaned = text.strip()
    if not cleaned:
        raise AdapterInputError("invalid_text", "Type or tap a message first.")
    if len(cleaned) > MAX_TEXT_CHARS:
        raise AdapterInputError(
            "text_too_long",
            f"Message is too long ({len(cleaned)} characters). Keep it under {MAX_TEXT_CHARS}.",
        )
    return cleaned


def estimate_signing_segments(text: str, words_per_second: float = 2.4) -> tuple[list[dict], float]:
    """Split a staff message into timed segments for the simulated avatar."""
    words = re.findall(r"[A-Za-z0-9'’\-]+|[^\sA-Za-z0-9]", text)
    # rebuild readable chunks: group punctuation with the previous word
    tokens: list[str] = []
    for w in words:
        if re.fullmatch(r"[^\sA-Za-z0-9]", w) and tokens:
            tokens[-1] += w
        else:
            tokens.append(w)

    chunks: list[str] = []
    current: list[str] = []
    for token in tokens:
        current.append(token)
        ends_clause = bool(re.search(r"[.,!?;:]$", token))
        if len(current) >= 3 or ends_clause:
            chunks.append(" ".join(current))
            current = []
    if current:
        chunks.append(" ".join(current))
    if not chunks:
        chunks = [text]

    segments: list[dict] = []
    t = 0.0
    for chunk in chunks:
        n_words = max(1, len(re.findall(r"[A-Za-z0-9'’\-]+", chunk)))
        dur = max(0.55, n_words / words_per_second + 0.18)
        segments.append({"start": round(t, 2), "end": round(t + dur, 2), "text": chunk})
        t += dur + 0.12
    return segments, round(segments[-1]["end"], 2)


# Demo adapter
class DemoAdapter:
    """Offline simulation so the kiosk always works without an API key."""

    mode = "demo"

    def __init__(self, delay_ms: int = 700) -> None:
        self._delay_s = max(0.0, min(5.0, delay_ms / 1000.0))
        self._lock = threading.Lock()
        self._upload_cursor = 0

    def _wait(self) -> None:
        if self._delay_s > 0:
            time.sleep(self._delay_s)

    def _clip_result(self, clip: dict, model_id: str, started: float, input_info: dict) -> dict:
        confidence = float(clip.get("demo_confidence", 0.9))
        return {
            "id": f"demo_tr_{uuid.uuid4().hex[:10]}",
            "text": clip["demo_text"],
            "confidence": confidence,
            "confidence_level": confidence_level(confidence),
            "segments": [dict(s) for s in clip.get("demo_segments", [])],
            "model": model_id,
            "model_alias": model_id,
            "sign_language": SIGN_LANGUAGE,
            "language": LANGUAGE,
            "usage_seconds": float(clip.get("duration_sec", 0.0)),
            "processing_ms": int((time.perf_counter() - started) * 1000),
            "simulated": True,
            "input": input_info,
        }

    def translate_sample(self, clip: dict, model: str | None = None) -> dict:
        model_id = resolve_model(model)
        started = time.perf_counter()
        self._wait()
        return self._clip_result(
            clip,
            model_id,
            started,
            {
                "kind": "sample",
                "label": clip["title"],
                "clip_id": clip["id"],
                "bytes": int(clip.get("size_bytes", 0)),
            },
        )

    def translate_file(
        self,
        data: bytes,
        filename: str = "clip.mp4",
        content_type: str = "video/mp4",
        model: str | None = None,
        hint: str | None = None,
        samples: tuple[dict, ...] | None = None,
    ) -> dict:
        """Simulate recognition for an uploaded / recorded clip.

        A deterministic rotation through the demo scripts lets every upload in
        a session land on a different scripted transcript (including the
        low-confidence one). File bytes never leave this process.
        """
        model_id = resolve_model(model)
        if not data:
            raise AdapterInputError("empty_file", "The video file is empty.")
        pool = tuple(samples) if samples else DEMO_SAMPLE_CLIPS
        with self._lock:
            clip = pool[self._upload_cursor % len(pool)]
            self._upload_cursor += 1

        started = time.perf_counter()
        self._wait()
        return self._clip_result(
            clip,
            model_id,
            started,
            {
                "kind": "upload",
                "label": filename or "Uploaded clip",
                "content_type": content_type or "video/mp4",
                "bytes": len(data),
            },
        )

    def generate(self, text: str, avatar: str | None = None) -> dict:
        cleaned = validate_text(text)
        started = time.perf_counter()
        self._wait()
        segments, duration = estimate_signing_segments(cleaned)
        return {
            "id": f"demo_gen_{uuid.uuid4().hex[:10]}",
            "text": cleaned,
            "model": "demo-signing-avatar",
            "avatar": "demo-avatar",
            "video_url": None,
            "duration_sec": duration,
            "segments": segments,
            "processing_ms": int((time.perf_counter() - started) * 1000),
            "simulated": True,
        }


# Live Sign-Speak adapter
@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


Transport = Callable[[str, str, dict[str, str], bytes | None, float], HttpResponse]


def urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> HttpResponse:
    """Default transport: stdlib urllib only (no third-party dependencies)."""
    request = urllib.request.Request(url, data=body, method=method)
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310 (https enforced)
            raw_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(status=resp.status, headers=raw_headers, body=resp.read())
    except urllib.error.HTTPError as exc:  # non-2xx — hand back to caller
        raw = b""
        try:
            raw = exc.read()
        except Exception:  # pragma: no cover - defensive
            pass
        raw_headers = {}
        try:
            raw_headers = {k.lower(): v for k, v in exc.headers.items()}
        except Exception:  # pragma: no cover - defensive
            pass
        return HttpResponse(status=exc.code, headers=raw_headers, body=raw)


def build_upload_multipart(
    filename: str, content_type: str, data: bytes, boundary: str | None = None
) -> tuple[bytes, str]:
    """Multipart body for POST /files — the ``purpose`` part goes FIRST."""
    boundary = boundary or f"----SignCounterBoundary{uuid.uuid4().hex}"
    safe_name = re.sub(r'["\r\n]', "", filename or "sign.mp4") or "sign.mp4"
    safe_type = content_type if re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", content_type or "") else "video/mp4"
    chunks = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\ninput\r\n'.encode("utf-8"),
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
            f"Content-Type: {safe_type}\r\n\r\n"
        ).encode("utf-8"),
        data,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class LiveSignSpeakAdapter:
    """Real Sign-Speak API v1 adapter. Requires an explicit API key."""

    mode = "live"

    PREFERRED_AVATARS = ("v2-subject-1", "v2-subject-2", "v2-subject-3", "default-female", "default-male")

    def __init__(
        self,
        api_key: str | None,
        base_url: str = DEFAULT_BASE_URL,
        slg_model: str = DEFAULT_SLG_MODEL,
        timeout_s: float = 45.0,
        *,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        poll_interval_s: float = 2.0,
        file_wait_s: float = 30.0,
        job_wait_s: float = 180.0,
        max_retries: int = MAX_HTTP_RETRIES,
        retry_base_delay_s: float = RETRY_BASE_DELAY_S,
        retry_max_delay_s: float = RETRY_MAX_DELAY_S,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise AdapterNotConfigured(
                "Sign-Speak API key is missing. External Sign-Speak requests are blocked; "
                "SignCounter stays in DEMO PREVIEW mode."
            )
        base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        if not (base.startswith("https://") or base.startswith("http://127.0.0.1") or base.startswith("http://localhost")):
            raise AdapterNotConfigured(
                "SIGNSPEAK_BASE_URL must use https:// so the API key is never sent in clear text."
            )
        self._api_key: str = api_key.strip()
        self._base_url = base
        self._slg_model = (slg_model or DEFAULT_SLG_MODEL).strip()
        self._timeout = timeout_s
        self._transport: Transport = transport or urllib_transport
        self._sleep = sleep
        self._clock = clock
        self._poll_interval = max(0.0, poll_interval_s)
        self._file_wait = max(0.0, file_wait_s)
        self._job_wait = max(0.0, job_wait_s)
        self._max_retries = max(0, min(5, int(max_retries)))
        self._retry_base_delay = max(0.0, float(retry_base_delay_s))
        self._retry_max_delay = max(0.0, float(retry_max_delay_s))
        self._jitter: Callable[[], float] = jitter or random.random
        self._avatar: str | None = None
        self._lock = threading.Lock()

    # Low level requests
    @property
    def base_url(self) -> str:
        return self._base_url

    def _retry_delay(self, response: HttpResponse, attempt: int) -> float | None:
        """Seconds to wait before retrying ``response``, or None to stop and raise.

        Only transient upstream statuses are retried. ``Retry-After`` is
        respected (wait at least that long); when the server asks for longer
        than the wait cap, the error is surfaced instead of retrying early.
        Backoff is exponential with jitter on top: base * 2**attempt * (1 + u),
        u in [0, 1).
        """
        if response.status not in RETRYABLE_STATUSES:
            return None
        if response.status == 429 and parse_error_code(response.body) == "quota_exceeded":
            return None
        retry_after = parse_retry_after(response.headers)
        if retry_after is not None and retry_after > self._retry_max_delay:
            return None
        backoff = self._retry_base_delay * (2 ** attempt)
        try:
            jitter = min(1.0, max(0.0, float(self._jitter())))
        except Exception:  # pragma: no cover - defensive
            jitter = 0.0
        delay = backoff * (1.0 + jitter)
        if retry_after is not None:
            delay = max(delay, retry_after)
        return min(delay, self._retry_max_delay)

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> HttpResponse:
        # Never send an unauthenticated request to Sign-Speak.
        if not self._api_key:
            raise AdapterNotConfigured(
                "Sign-Speak API key is missing. External Sign-Speak requests are blocked."
            )
        url = f"{self._base_url}{path}"
        request_headers = {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": f"{APP_NAME}/{__version__}",
            "Accept": "application/json",
        }
        if idempotency_key:
            request_headers["Idempotency-Key"] = idempotency_key
        if headers:
            request_headers.update(headers)
        body = data
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        # Attempts reuse the same headers (including the same Idempotency-Key)
        # and the same body bytes, so a retried create returns the first job
        # instead of creating and billing a second one.
        attempt = 0
        while True:
            try:
                response = self._transport(method, url, request_headers, body, self._timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise AdapterError(
                    "signspeak_unreachable",
                    "Could not reach the Sign-Speak API. Check the server's network connection and try again.",
                    502,
                ) from exc
            if 200 <= response.status < 300:
                return response
            if attempt < self._max_retries:
                delay = self._retry_delay(response, attempt)
                if delay is not None:
                    self._sleep(delay)
                    attempt += 1
                    continue
            raise self._error_from_response(response)

    def _error_from_response(self, response: HttpResponse) -> AdapterError:
        code = "request_failed"
        message = ""
        try:
            payload = json.loads(response.body.decode("utf-8"))
            err = payload.get("error") or {}
            code = str(err.get("code") or code)
            message = str(err.get("message") or "")
        except Exception:
            message = response.body.decode("utf-8", "ignore")[:200].strip()
        status = response.status
        if status in (401, 403):
            return AdapterError(
                "signspeak_auth",
                f"Sign-Speak API rejected the API key ({code}). Check SIGNSPEAK_API_KEY and that the key is active.",
                502,
                hint="Use a secret key (s8k_sk_...) from client.sign-speak.com with API access enabled.",
                upstream_status=status,
                upstream_code=code,
            )
        if status == 402:
            return AdapterError(
                "signspeak_credits",
                f"Sign-Speak credits are not available ({code}). Add credits in the Sign-Speak dashboard.",
                502,
                upstream_status=status,
                upstream_code=code,
            )
        if status == 429:
            return AdapterError(
                "signspeak_rate_limit",
                f"Sign-Speak rate or quota limit reached ({code}). Wait a moment and try again.",
                429,
                hint="See GET /usage in the Sign-Speak dashboard for quota.",
                upstream_status=status,
                upstream_code=code,
            )
        if status in (413, 422):
            return AdapterError(
                f"signspeak_{code}",
                f"Sign-Speak could not use this input: {message or code}.",
                422,
                upstream_status=status,
                upstream_code=code,
            )
        if status in (400, 409):
            return AdapterError(
                f"signspeak_{code}",
                f"Sign-Speak API: {message or code}.",
                422,
                upstream_status=status,
                upstream_code=code,
            )
        if status == 404:
            return AdapterError(
                "signspeak_not_found",
                "The Sign-Speak job could not be found for this API key. It may have expired — try again.",
                502,
                upstream_status=status,
                upstream_code=code,
            )
        return AdapterError(
            "signspeak_unavailable",
            f"Sign-Speak API is temporarily unavailable (HTTP {status}). Try again in a moment.",
            503,
            upstream_status=status,
            upstream_code=code,
        )

    @staticmethod
    def _parse_json(response: HttpResponse, context: str) -> dict:
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except Exception as exc:
            raise AdapterError(
                "signspeak_bad_response",
                f"Sign-Speak returned an unreadable response while {context}.",
                502,
            ) from exc
        if not isinstance(payload, dict):
            raise AdapterError(
                "signspeak_bad_response",
                f"Sign-Speak returned an unexpected response while {context}.",
                502,
            )
        return payload

    def _poll_until_terminal(self, path: str, max_wait_s: float, what: str) -> dict:
        deadline = self._clock() + max_wait_s
        while True:
            response = self._request("GET", path)
            record = self._parse_json(response, f"waiting for {what}")
            status = record.get("status")
            if status == "completed":
                return record
            if status in ("failed", "canceled"):
                error = record.get("error") or {}
                detail = error.get("message") or error.get("code") or status
                raise AdapterError(
                    "signspeak_job_failed",
                    f"Sign-Speak could not finish the {what}: {detail}.",
                    502,
                    upstream_code=error.get("code"),
                )
            if self._clock() >= deadline:
                raise AdapterError(
                    "signspeak_timeout",
                    f"Sign-Speak took too long to finish the {what}. Please try again.",
                    504,
                )
            self._sleep(self._poll_interval)

    # Files
    def _upload_file(self, data: bytes, filename: str, content_type: str) -> dict:
        body, multipart_type = build_upload_multipart(filename, content_type, data)
        response = self._request(
            "POST",
            "/files",
            data=body,
            headers={"Content-Type": multipart_type},
        )
        record = self._parse_json(response, "uploading the video")
        file_id = record.get("id")
        if not file_id:
            raise AdapterError("signspeak_bad_response", "Sign-Speak did not return a file id.", 502)
        if record.get("status") == "ready":
            return record
        if record.get("status") == "rejected":
            detail = (record.get("error") or {}).get("message") or "the video format was not accepted"
            raise AdapterError("file_rejected", f"Sign-Speak could not accept this video: {detail}.", 422)
        deadline = self._clock() + self._file_wait
        while True:
            check = self._request("GET", f"/files/{file_id}")
            record = self._parse_json(check, "checking the uploaded video")
            status = record.get("status")
            if status == "ready":
                return record
            if status == "rejected":
                detail = (record.get("error") or {}).get("message") or "the video format was not accepted"
                raise AdapterError("file_rejected", f"Sign-Speak could not accept this video: {detail}.", 422)
            if self._clock() >= deadline:
                raise AdapterError(
                    "signspeak_timeout",
                    "Sign-Speak is still processing the uploaded video. Please try again.",
                    504,
                )
            self._sleep(self._poll_interval)

    def _delete_file_best_effort(self, file_id: str) -> None:
        try:
            self._request("DELETE", f"/files/{file_id}")
        except Exception:
            pass

    # Translations
    def translate_file(
        self,
        data: bytes,
        filename: str = "clip.mp4",
        content_type: str = "video/mp4",
        model: str | None = None,
        hint: str | None = None,
        samples: tuple[dict, ...] | None = None,
    ) -> dict:
        model_id = resolve_model(model)
        if not data:
            raise AdapterInputError("empty_file", "The video file is empty.")
        started = time.perf_counter()
        file_record = self._upload_file(data, filename, content_type)
        file_id = file_record["id"]
        duration = file_record.get("duration_sec")
        try:
            request_body: dict[str, Any] = {
                "model": model_id,
                "input": {"file_id": file_id},
                "response_format": "json",
                "sign_language": SIGN_LANGUAGE,
                "language": LANGUAGE,
                "metadata": {"app": APP_NAME, "surface": "kiosk"},
            }
            if hint:
                request_body["hint"] = hint
            # One Idempotency-Key per logical create; _request reuses it (and the
            # same body) on every retry so Sign-Speak cannot bill a second job.
            response = self._request(
                "POST",
                "/sign/translations",
                json_body=request_body,
                idempotency_key=str(uuid.uuid4()),
            )
            job = self._parse_json(response, "starting the translation")
            job_id = job.get("id")
            if not job_id:
                raise AdapterError("signspeak_bad_response", "Sign-Speak did not return a translation id.", 502)
            record = self._poll_until_terminal(f"/sign/translations/{job_id}", self._job_wait, "translation")
        finally:
            self._delete_file_best_effort(file_id)

        final_model = record.get("model") or model_id
        confidence = record.get("confidence")
        try:
            confidence = float(confidence) if confidence is not None else None
        except (TypeError, ValueError):
            confidence = None
        usage = record.get("usage") or {}
        segments = [
            {
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": str(seg.get("text", "")),
            }
            for seg in (record.get("segments") or [])
            if isinstance(seg, dict)
        ]
        return {
            "id": job_id,
            "text": (record.get("text") or "").strip(),
            "confidence": confidence,
            "confidence_level": confidence_level(confidence),
            "segments": segments,
            "model": final_model,
            "model_alias": model_id,
            "sign_language": record.get("sign_language") or SIGN_LANGUAGE,
            "language": record.get("language") or LANGUAGE,
            "usage_seconds": usage.get("input_seconds", duration),
            "processing_ms": int((time.perf_counter() - started) * 1000),
            "simulated": False,
            "input": {
                "kind": "upload",
                "label": filename or "Uploaded clip",
                "content_type": content_type or "video/mp4",
                "bytes": len(data),
                "duration_sec": duration,
            },
        }

    # Avatar generations
    def _resolve_avatar(self, explicit: str | None = None) -> str:
        if explicit and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", explicit):
            return explicit
        with self._lock:
            if self._avatar:
                return self._avatar
        response = self._request("GET", "/avatars")
        payload = self._parse_json(response, "listing avatars")
        items = payload.get("data") or []
        available = [str(a.get("id")) for a in items if isinstance(a, dict) and a.get("id")]
        chosen = None
        for preferred in self.PREFERRED_AVATARS:
            if preferred in available:
                chosen = preferred
                break
        if not chosen:
            chosen = available[0] if available else "default-female"
        with self._lock:
            self._avatar = chosen
        return chosen

    def generate(self, text: str, avatar: str | None = None) -> dict:
        cleaned = validate_text(text)
        started = time.perf_counter()
        avatar_id = self._resolve_avatar(avatar)
        request_body: dict[str, Any] = {
            "model": self._slg_model,
            "input": {"text": cleaned},
            "avatar": avatar_id,
            "size": "720p",
            "metadata": {"app": APP_NAME, "surface": "kiosk"},
        }
        if avatar_id.startswith("v2-"):
            request_body["background"] = "solid"
            request_body["background_color"] = "#0B0B0F"
        # One Idempotency-Key per logical create; _request reuses it on retries.
        response = self._request(
            "POST",
            "/sign/generations",
            json_body=request_body,
            idempotency_key=str(uuid.uuid4()),
        )
        job = self._parse_json(response, "starting the avatar generation")
        job_id = job.get("id")
        if not job_id:
            raise AdapterError("signspeak_bad_response", "Sign-Speak did not return a generation id.", 502)
        record = self._poll_until_terminal(f"/sign/generations/{job_id}", self._job_wait, "avatar generation")
        output = record.get("output") or {}
        video_url = output.get("url")
        if not video_url:
            raise AdapterError("signspeak_bad_response", "Sign-Speak finished without a video URL.", 502)
        usage = record.get("usage") or {}
        segments = [
            {
                "start": float(seg.get("start", 0.0)),
                "end": float(seg.get("end", 0.0)),
                "text": str(seg.get("text", "")),
            }
            for seg in (record.get("segments") or [])
            if isinstance(seg, dict)
        ]
        _, estimate = estimate_signing_segments(cleaned)
        duration = output.get("duration_sec") or usage.get("input_seconds") or estimate
        return {
            "id": job_id,
            "text": cleaned,
            "model": record.get("model") or self._slg_model,
            "avatar": record.get("avatar") or avatar_id,
            "video_url": video_url,
            "duration_sec": float(duration),
            "segments": segments,
            "processing_ms": int((time.perf_counter() - started) * 1000),
            "simulated": False,
        }


def create_adapter(settings: Settings) -> DemoAdapter | LiveSignSpeakAdapter:
    """Factory: Live when SIGNSPEAK_API_KEY is configured, Demo otherwise."""
    if settings.live:
        return LiveSignSpeakAdapter(
            settings.api_key,
            base_url=settings.base_url,
            slg_model=settings.slg_model,
            timeout_s=settings.request_timeout_s,
        )
    return DemoAdapter(delay_ms=settings.demo_delay_ms)
