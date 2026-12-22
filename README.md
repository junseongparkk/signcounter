# SignCounter — Two-way ASL ↔ English counter kiosk

**The IRIS 5 Hackathon submission** · Built with the Sign-Speak API (IRIS 5 recognition + signing avatar) · v2.7.1

SignCounter turns any clinic or pharmacy counter into a two-way interpreter. A Deaf patient signs in ASL; the counter shows a large, high-contrast English caption. Staff tap a quick phrase or type a reply; the patient reads a large caption card while a signing avatar (live mode) signs it back. The whole visit becomes a printable summary with a medication & care checklist.

- **No build step, no third-party runtime dependencies**: Python standard library server + static HTML/CSS/JS.
- **DEMO PREVIEW** works 100% offline (default); recognition and avatar results are simulated on the device.
- **LIVE · Sign-Speak** turns on automatically when `SIGNSPEAK_API_KEY` is set. Same UI, real Sign-Speak REST calls.
- **Privacy by design**: the visit transcript lives only in the browser tab, the server never stores visits, and in live mode the uploaded clip is deleted from Sign-Speak right after the translation finishes.

---

## 1. Quick start

```bash
python3 server.py
# open http://localhost:8000
```

Requires Python 3.10+ (tested on 3.12). Nothing to install.

| Variable | Default | Meaning |
|---|---|---|
| `SIGNSPEAK_API_KEY` | *(unset)* | Live mode secret key (`s8k_sk_...`). **Unset → DEMO PREVIEW** and every external call is blocked. |
| `SIGNSPEAK_BASE_URL` | `https://api.sign-speak.com/v1` | Sign-Speak v1 base URL (must be `https://`). |
| `SIGNSPEAK_SLG_MODEL` | `slg.3.md` | Signing-avatar generation model alias. |
| `PORT` / `HOST` | `8000` / `0.0.0.0` | Listen address (`PORT` is respected for free hosting). |
| `SIGNCOUNTER_MODE` | *(unset)* | Set to `live` to assert live mode. If the key is missing, the server stays in DEMO PREVIEW and shows an "external requests blocked" notice. |
| `SIGNCOUNTER_DEMO_DELAY_MS` | `700` | Simulated latency in Demo Preview (0–5000 ms). |
| `SIGNCOUNTER_HTTP_TIMEOUT_S` | `45` | Outbound Sign-Speak request timeout. |
| `SIGNCOUNTER_RATE_LIMIT_PER_MIN` | `120` demo · `30` live | Per-client budget per minute for `/api/translate` and `/api/generate` (both can spend Sign-Speak credits). `0` turns the limit off. |
| `SIGNCOUNTER_TRUST_PROXY_HOPS` | `0` | Number of trusted reverse-proxy hops in front of the app. `0` ignores `X-Forwarded-For` and keys the limit on the socket address; set `1` behind a single hosting proxy (e.g. Render) so the right-most, proxy-appended address is used. Client-supplied left-hand entries are never trusted. |

A `.env` file next to `server.py` is read on start (real environment variables win). Copy `.env.example` to `.env` and paste a key to try live mode.

### Enabling Live Sign-Speak API mode

1. Get a secret key (`s8k_sk_...`) from `client.sign-speak.com` (sign in with the same email used for the hackathon registration to receive the $100 credit).
2. `export SIGNSPEAK_API_KEY="s8k_sk_..."` (or put it in `.env`) and restart the server.
3. The badge changes to **LIVE · Sign-Speak**; sample clips, uploads and camera recordings now go to the real API.

If live mode is requested without a key, `LiveSignSpeakAdapter` refuses to be constructed and checks the key again before any request, so an unauthenticated request never leaves the process. The UI keeps working in DEMO PREVIEW and explains why.

### Free hosting (one step)

The server binds `0.0.0.0:$PORT` and has zero runtime dependencies, so it deploys as-is:

- **Render / Railway / Fly.io / Koyeb**: start command `python3 server.py`, set `SIGNSPEAK_API_KEY`, done.
- **Google Cloud Run**: `gcloud run deploy signcounter --source . --set-env-vars SIGNSPEAK_API_KEY=...`
- **Docker**: `docker build -t signcounter . && docker run -p 8000:8000 -e SIGNSPEAK_API_KEY=... signcounter`
- Any VPS with systemd: `ExecStart=/usr/bin/python3 /opt/signcounter/server.py`

Keep the deployment up until **2027-01-05** (judging period) as required by the hackathon rules.

---

## 2. What the kiosk does

### ① Patient signs → English caption

- **Sample ASL clips** (4 one-tap cards), **upload video**, or **Record sign** (camera via `getUserMedia` + `MediaRecorder`, max 15 s, kiosk clip limit 50 MB).
- Recognition model switch: **Glance** (`iris.5.glance`, balanced default) or **Gaze** (`iris.5.gaze`, most accurate on longer signing).
- Result: a huge caption (`clamp(28px → 41px)`, weight 800), confidence badge, model chip, processing time, and the Sign-Speak **job id chip** (`slrtx_...` in live mode).
- **Relative confidence score**: Sign-Speak's score is relative, not a calibrated probability, so the UI shows `High confidence · Score 93/100 (relative)` (or `Medium` / `Low`) instead of a percentage. Buckets: High ≥ 75, Medium ≥ 60, Low < 60 (product defaults, not validated clinical thresholds).
- On **Low**, a red callout appears with a one-click **"Please repeat slowly"** button that logs the repeat request, speaks it (only if the staff member switched TTS on), shows slow-signing guidance to the patient, and focuses the record button. An **"Also sign it for the patient"** switch is **ON by default for every Low caption**: checking the switch makes no API call, and tapping **Please repeat slowly** sends `Please repeat slowly.` to `POST /api/generate` so the patient sees the request signed by the avatar (live: `slg.3.md` video; Demo Preview: simulated avatar). Staff can switch it off to keep the repeat request text-only. New visit restores the default.
- **Optional text-to-speech, OFF by default**: the browser's built-in Web Speech API can read the caption aloud for staff, but a public queue should not read health details aloud, so the staff member must switch it on explicitly (audio is generated on the device, nothing is sent anywhere). The toggle is disabled automatically if the browser has no speech voices.
- **Wait copy**: the first-translation busy box and the Gaze offer/busy states state their wait up front. Live mode says `about 15–25 s in our live tests` (the recorded range of the live runs below, 14.5 s to 23.6 s); Demo Preview says `DEMO PREVIEW — simulated on this device`. A separate `#patientBusyEta` line carries the ETA during a Gaze re-check. One set of helpers (`isLiveMode()`, `firstTranslateEtaLine()`, `gazeBusyLine()`, `gazeOfferHintLine()`) is the single source of this copy.
- **Offline banner**: when the browser goes offline or a request cannot reach the server, an inline `role="alert"` banner (`#offlineNotice`) explains that the visit stays in this browser tab, and the mode badge switches to `OFFLINE`. The banner clears on the `online` event or the next successful `/api/*` response (toast `Back online — SignCounter can reach the server again.`); if the app booted offline, `/api/config` is reloaded on recovery.
- **One-tap Try again**: a failed capture (network error, HTTP 500/503) keeps the previous caption and shows the error note with a **Try again** button (`#patientRetryBtn`) that re-runs the same sample, upload or recording. It ignores taps while a request is already in flight.
- **Rate-limit message**: when a device uses up its per-minute budget, `/api/translate` and `/api/generate` answer `429` with `Retry-After` and `error.code = "rate_limited"`; the error note shows the wait ("Please wait N seconds and try again.") with the same one-tap **Try again** button. The hint names the running mode (Demo Preview or Live). Only a validated request that reaches the translator spends budget — rejected requests (400/404/413/415) never do.
- **Leave guard**: `beforeunload` asks for confirmation only when the visit has at least one turn (an empty visit reloads without a prompt; New visit clears it).

**Live Glance vs Gaze check** (2026-12-21, Sign-Speak API, two bundled clips):

| Clip | Glance (`iris.5.glance`, default) | Gaze (`iris.5.gaze`) | Cost |
|---|---|---|---|
| `clip-1`: "Hey, I'm confused. Can you help me?" (3.37 s) | `"Hey, I'm confused."` · 64/100 Medium · 17.1 s · 0.028 credits | `"Hey, I'm confused. Can you help me?"` (full sentence restored) · 58/100 Low → repeat callout · 14.5 s · 0.067 credits | Gaze 2.4× |
| `clip-4`: "My phone is dead…" (4.0 s) | Full sentence ("…before leaving.") · 99/100 High · 21.3 s · 0.033 credits | Full sentence ("…before I leave.") · 98/100 High · 15.5 s · 0.080 credits | Gaze 2.4× |

On `clip-1`, Gaze restored the missing clause but its relative score fell below the 60 Medium cutoff (58/100 → Low), so the "Please repeat slowly" callout appears; on `clip-4` both stayed High. This is a two-clip check (3.4 s and 4.0 s), not a latency or accuracy benchmark. Gaze costs 2.4× per second (1.2 vs 0.5 credits/min), and Glance remains the default.

#### Smart Escalate: Glance → 1-Tap Gaze

Every clip starts on Glance (0.5 credits/min). When the relative score is below 75/100 (Medium or Low), a one-tap **Re-check with Gaze (higher detail · 2.4×)** button re-runs the same clip on `iris.5.gaze` (1.2 credits/min); the first caption stays on screen while it runs. Both captions are then shown side by side with word-level differences (added words underlined, removed words struck through), segment counts, processing time and both job ids. If the re-check is still Low (<60/100), the low-confidence callout switches to **Still low confidence after Gaze — please repeat slowly** and turns on the signed "Please repeat slowly." avatar prompt automatically. High-confidence results never trigger a re-check, and each capture can be re-checked only once. In DEMO PREVIEW, re-checking bundled samples uses the two measured Gaze pairs (`app.js` table) so the flow works offline.

- **Accessible completion announcements**: a global `role="status" aria-live="polite"` region (`#escalateAnnounce`, visually hidden, outside every collapsible card) announces the Gaze completion result and the still-low state, because the offer card (and its inline status line) is hidden once a re-check finishes.
- **One clear action in the Low state**: while the Gaze offer is on screen, **Re-check with Gaze** is the only filled accent primary button (60 px, 800 weight) and **Please repeat slowly** is a quieter outline-danger secondary button (48 px, 700 weight, `--danger-text` on `--danger-tint`, AAA 7:1). After a still-low re-check (no offer card left), **Please repeat slowly** switches to the single filled red primary action.
- **Double-checked provenance in the printable summary**: any turn that went through a Gaze re-check carries a **Double-checked with Gaze (×2.4)** badge and **both job ids** (`Glance job …` first pass and `Gaze job …` re-check) in the summary dialog, the black-on-white print PDF, the copied text and the JSON export (`double_checked`, `gaze_recheck_badge`, `glance_job_id`, `gaze_job_id`, `job_ids`). The `/api/summary` backend is unchanged; the browser adds this provenance from the visit state it already holds.
- **Phone offer CTA**: inside the ≤420 px layout the offer card hides its decorative icon so **Re-check with Gaze (higher detail · 2.4×)** spans the card at 16 px with balanced wrapping, a 56 px touch target and a 14 px gap to the status note. Desktop and tablet layouts are unchanged.

**Live end-to-end click-through** (2026-12-21, bundled `clip-1`, live Sign-Speak API, one run from the clip card to the avatar video):

| Step | What the kiosk showed | Sign-Speak job id |
|---|---|---|
| 1 · Glance (default) | `"Hey, I'm confused."` · **Medium · Score 64/100 (relative)** · 16.9 s → the **Re-check with Gaze** card appears with its cost estimate (`Gaze · 2.4× cost · ≈ 0.067 credits ($0.017) for this 3.4 s clip`) | `slrtx_df8138226f0544b5aed815e1f36dad3f` |
| 2 · Tap **Re-check with Gaze** | `"Hey, I'm confused. Can you help me?"` · **Low · Score 58/100 (relative)** · 23.6 s → two-column compare card: **`Re-check: 4 words recovered`** (`Can you help me?` added, 2 segments); the card notes why the relative score can fall even when the words improve | `slrtx_c2b983a6621e4815a05487dc361623f4` |
| 3 · Still Low | Callout becomes **Still low confidence after Gaze — please repeat slowly**; the signed-avatar switch turns on by itself and the avatar video renders **"Please repeat slowly."** (`slg.3.md`, avatar `v2-subject-1`, 1.725 s, 628×512 MP4) | `slggen_511371cad510481eb5156cd0e6036d9d` |

Total for the run: 3 API calls, 1 Glance (0.028 credits) + 1 Gaze re-check (0.067 credits) + 1 avatar (0.046 credits) = **0.141 credits ($0.035)**; both uploaded clips were deleted by the app right after use (`GET /v1/files` → 0). On `clip-4` Glance scored 99/100 High in the two-clip check above, so no re-check is offered there (the High path that hides the offer is covered by the automated Demo Preview QA). Two short clips, single runs: a functional proof, not a latency or accuracy benchmark.

### ② Staff replies → signing avatar + patient caption

- **8 one-tap quick phrases** for clinic & pharmacy counters: wait time / prescription ready, how to take medication, allergy check, insurance card + photo ID, doctor wait time, next appointment, refill, date of birth + pharmacy. Tap = sign immediately.
- **Free-text composer** (500 characters, `Ctrl/⌘ + Enter` to send).
- Result: a **signing avatar stage** plus a large, high-contrast **patient caption card** (mint accent bar, 41 px) and the Sign-Speak **job id chip** (`slggen_...` in live mode). In live mode a `<video>` plays the Sign-Speak avatar video (`POST /sign/generations`). In Demo Preview a simulated signing avatar animates and is clearly labelled `Simulated avatar · DEMO PREVIEW`.
- **Signing avatar wording**: the staff panel subtitle and the avatar video's accessible label say **signing avatar**, because `slg.3.md` signs English word order. After a Gaze re-check the model note reads `This caption used Gaze · the next capture starts on Glance`.
- **Long replies stay one card**: captions over 110 characters step down to the long size (30 px desktop, 22 px phone) and over 240 to the compact size (24 px desktop, 18 px phone) through `data-fit="long"` / `"xlong"` on the caption element; short captions and quick phrases keep the full 41 px display size.
- **Sticky counter mirror (portrait tablet / phone)**: below 1080 px the panels stack in one column, so a sticky bar at the top of the counter keeps the latest turn in view while either side scrolls. It shows the latest patient caption or the staff reply *shown to the patient* (with a highlight flash), plus one-tap **↑ Patient signs** / **↓ Staff reply** jump buttons. Long replies are clamped to two lines with an ellipsis in the bar (`line-clamp`), so the sticky strip stays small and the caption card below keeps the full text.

### ③ Visit summary (print · copy · JSON)

- Dialog with a **conversation timeline** (numbered turns, speaker, time, relative confidence score, Sign-Speak job id) and a **medication & care checklist**.
- **Gaze re-check provenance**: a turn that was re-checked with Gaze shows a **Double-checked with Gaze (×2.4)** badge plus both **Glance job** and **Gaze job** ids in the dialog, the print PDF, the copied text and the JSON export (`double_checked`, `gaze_recheck_badge`, `glance_job_id`, `gaze_job_id`, `job_ids`).
- Checklist items are extracted from the conversation (Allergy, Medication instructions, Pickup/refill, Wait time, Next appointment, Check-in identity/insurance, Safety symptoms) and topped up with standard medication-safety checks. Checkboxes are interactive.
- **Speaker / intent aware**: only the *patient's* statements can create a confirmed allergy or symptom item. A staff **question** such as "Do you have any allergies to medicine?" becomes an open item (`Allergy question asked — the patient's answer is not recorded yet`, source `asked`) while the standard `Confirm allergies before dispensing or treatment` check stays in the list; staff **safety advice** such as "call us if you feel dizzy" is recorded as a note (`not a patient-reported symptom`), never as a reported symptom.
- **Print**: dedicated `@media print` stylesheet (clean black-on-white A4, app chrome hidden).
- **Copy text**: plain-text summary (clipboard API with legacy fallback).
- **Export JSON**: `signcounter-visit-SC-YYYYMMDD-XXXX.json`.
- Nothing is stored on a server: the timeline is built from the browser's in-memory turns by a stateless endpoint.

### ④ Accessibility & UX

- **WCAG 2.1 AAA contrast** for every text pair in both themes (≥ 7:1; tested automatically from `static/tokens.css`).
- **Dark / Light theme toggle** (dark stage by default, follows OS preference on first visit, remembers the choice).
- **Touch targets ≥ 44 × 44 px** (primary actions 60 px tall), verified in QA on all viewports.
- **Keyboard operable end-to-end**: skip link, visible 3 px focus ring, native buttons/inputs/textarea, native `<dialog>` with focus trap + `Esc`.
- **Focus stays on the control that started the request**: a browser drops focus to `<body>` when the focused control is disabled, so each request remembers its clip / upload / record button, quick phrase or composer and focuses it again when the busy state ends (a typed reply returns to the composer). A flow that moves focus on purpose (the Gaze comparison heading, the record button after a repeat request) keeps its target. Playwright QA covers the clip, composer, quick phrase, upload and record paths.
- **`aria-live="polite"`** regions on both caption areas, `role="status"` toast, a global hidden `role="status" aria-live="polite"` announcement region (`#escalateAnnounce`) for Smart Escalate completion / still-low updates that sit outside hidden cards, `role="alert"` error notes, semantic landmarks, one `<h1>`, labelled controls.
- **Action hierarchy in the Low state**: one filled accent primary button (**Re-check with Gaze**) and one quieter outline-danger secondary (**Please repeat slowly**) while the offer card is visible; after a still-low re-check the repeat button becomes the single filled red primary action.
- **Responsive**: two-column counter on desktop/tablet landscape → single column on tablet portrait/mobile with the sticky counter mirror bar → single-column quick phrases and 2-column clip grid on phones (390 px verified). On phones the visit-summary sheet uses almost the full viewport height, keeps a **compact action bar** (one row of 44 px buttons), and scrolls its timeline + checklist inside its own body with a **28 px bottom cushion and soft fade**, so the footer never covers the last checklist card.
- `prefers-reduced-motion` respected (signing animation stops).

---

## 3. Architecture: clean adapter layer

```
Browser (static/index.html + app.js + styles.css + tokens.css)
   │  fetch /api/config · /api/translate · /api/generate · /api/summary
   ▼
server.py  →  signcounter/http_app.py   stdlib ThreadingHTTPServer
                 ├── static files (CSP, Range requests, no path traversal)
                 ├── validation, limits (50 MB upload, 500 chars, 1 MB JSON)
                 ├── signcounter/summary.py   stateless Visit Summary builder
                 └── signcounter/adapter.py   ← ONE interface, TWO adapters
                         ├── DemoAdapter            (offline, simulated, default)
                         └── LiveSignSpeakAdapter   (real REST, needs SIGNSPEAK_API_KEY)
```

### Sign-Speak API usage (v1, `https://api.sign-speak.com/v1`)

| Step | Endpoint | Notes |
|---|---|---|
| Upload | `POST /files` | `multipart/form-data`; **`purpose=input` part is sent before the `file` part** (API requirement), then `GET /files/{id}` until `ready`. |
| Sign → text | `POST /sign/translations` | `{model: "iris.5.glance" \| "iris.5.gaze", input: {file_id}, response_format: "json", sign_language: "ase", language: "en", metadata: {app: "SignCounter"}}` + `Idempotency-Key`. Polls `GET /sign/translations/{id}` until terminal. `iris.5.gaze` is used for the one-tap re-check (the same `/api/translate` route with `model: "iris.5.gaze"`). |
| Cleanup | `DELETE /files/{id}` | Best-effort delete right after the translation finishes (or fails) so the clip is not kept. |
| Text → sign | `GET /avatars` → `POST /sign/generations` | Picks an available avatar (prefers `v2-subject-1..3` with a solid `#0B0B0F` backdrop, else `default-female/male`), `{model: "slg.3.md", input: {text}, avatar, size: "720p"}` + `Idempotency-Key`; polls `GET /sign/generations/{id}`; plays the returned short-lived `output.url`. |

**Retry policy**: `429 rate_limited`, `500`, `502`, `503` and `504` responses on any Sign-Speak request (creates and polls) are retried up to twice with exponential backoff (`0.5 × 2^n` s, jitter 0–100%, capped at 10 s). A `Retry-After` header is respected as the minimum wait, and a `Retry-After` above 10 s is not retried early. Other 4xx responses (including `429 quota_exceeded` and `422 idempotency_key_reused`) and network errors are not retried. Create calls send one `Idempotency-Key` per logical request and reuse it with the identical body across retries, so a retried create cannot make a second billed job.

**Error mapping**: `401/403 → signspeak_auth` (friendly "check SIGNSPEAK_API_KEY", never echoes the key), `402 → signspeak_credits`, `429 → signspeak_rate_limit`, `413/422 → signspeak_<code>`, `5xx → signspeak_unavailable (503)`, network errors → `signspeak_unreachable`, polling timeout → `signspeak_timeout (504)`.

**Confidence**: Sign-Speak returns one relative score per request (geometric mean of segment scores, **not** a calibrated probability). SignCounter buckets it (≥ .75 high, ≥ .60 medium, else low) and displays it as `Score 64/100 (relative)` in the badge, timeline, summary JSON and text export.

### HTTP API (SignCounter)

| Method & path | Purpose |
|---|---|
| `GET /api/health` | `{ok, app, version, mode}` |
| `GET /api/config` | mode/badge/notice, models, quick phrases, sample metadata, limits (never the key) |
| `POST /api/translate` | `application/json {clip_id, model}` **or** `multipart/form-data` (`model`, `file` video ≤ 50 MB) → `{ok, mode, simulated, notice, result}` (429 + `Retry-After` over the per-minute budget) |
| `POST /api/generate` | `{text}` (1–500 chars) → avatar reply `{result: {text, video_url, duration_sec, segments, simulated}}` (429 + `Retry-After` over the per-minute budget) |
| `POST /api/summary` | `{entries[], visit_id, checked_ids[]}` → stateless summary `{timeline (with job_id), checklist, notes, text, privacy}` |

**Security**: strict CSP (`default-src 'self'`, no inline script/style), `nosniff`, `DENY` framing, `no-referrer`, camera/mic limited to self, JSON errors without stack traces, static path traversal blocked, upload/JSON size limits, `no-store` on API responses. A per-client sliding-window limit (30 requests per minute in live mode, 120 in Demo Preview) guards `/api/translate` and `/api/generate` with `429` + `Retry-After`. The bucket key is the socket address by default; behind a hosting proxy, set `SIGNCOUNTER_TRUST_PROXY_HOPS=1` so the right-most, proxy-appended `X-Forwarded-For` entry is used instead — left-hand entries are client-supplied and can be forged, and a malformed entry falls back to the socket address. The client table is bounded at 2,048 buckets: expired buckets are pruned first, then the least recently active bucket is dropped (never FIFO eviction of an active one). Rejected requests (400/404/413/415) never spend budget; only a validated request that reaches the translator does. `/api/health`, `/api/config` and `/api/summary` are never limited.

---

## 4. Tests

```bash
python3 -m unittest discover -s tests -v          # 137 unit / integration tests, stdlib only (all passing)
```

- `tests/test_adapter.py`: Demo adapter, multipart `purpose`-first rule, full live flow against a scripted fake Sign-Speak transport (call order, headers, Idempotency-Key, payloads, cleanup, errors, polling timeout), **no-key guard** (zero outbound calls), key never leaked.
- `tests/test_summary.py`: timeline, confidence buckets, checklist extraction rules, clinical false-positive regressions (staff allergy question / staff safety advice), job id passthrough, checked state, notes, text export, statelessness.
- `tests/test_server.py`: every endpoint, status codes, error shapes, multipart upload, 413 limits, 405s, static + Range requests, 404s, path traversal, security headers, CSP, demo/live/live-blocked config.
- `tests/test_retry_policy.py`: retry policy against a scripted fake transport (20 tests, no network, no key): 429/500/502/503/504 timing, `Retry-After` honoured and capped, `quota_exceeded` and non-retryable 4xx never retried, the 2-retry cap, and the same `Idempotency-Key` + body bytes reused across retries of both create endpoints while separate calls mint fresh keys.
- `tests/test_rate_limit.py`: the per-client sliding-window limiter (allow → deny with `Retry-After`, window slide, per-client isolation, zero disables limiting, bounded client table, least-recently-used eviction, expired-bucket pruning) and the server path (the request after the budget is `429 rate_limited` with `Retry-After`, `/api/generate` shares the budget, health/config/summary are never limited). `X-Forwarded-For` is ignored unless `SIGNCOUNTER_TRUST_PROXY_HOPS` is set, and then only the hop counted from the right is used: spoofed left-hand entries cannot bypass the limit or create a new bucket, two-hop chains resolve the second entry from the right, malformed entries fall back to the socket address. Validation errors (400/404/413/415) do not spend budget and never call the adapter; the 429 hint names the running mode (Demo vs Live).
- `tests/test_contrast_static.py`: WCAG AAA contrast math from tokens, no external URLs / inline scripts, required accessibility markup, quick phrases and bundled sample clips, stdlib-only imports, no server-side persistence.
- `tests/test_config.py`: single version source, settings defaults and environment parsing (clamping, live flags, URL/model normalisation).
- `tests/test_regression_guards.py`: browser regression checks (headless Chromium against an in-process DEMO server; skipped when Playwright is unavailable): a repeated *Try again* activation is ignored while a translation request is in flight, and the phone breakpoint block adds no colour literals while its offer CTA layout applies on a small screen.

### Playwright visual & interaction QA

```bash
# One-time setup on any machine:
pip install playwright && playwright install chromium
# Run:
python3 scripts/visual_qa.py
```

It starts the app in Demo Preview on a random port, drives Chromium through the whole flow (sample clips, model switch, low-confidence repeat with the signed avatar, quick phrases, typed reply, summary checkbox/copy/JSON/print PDF, keyboard-only run, light theme, camera recording with a fake media device, video upload) on **desktop 1440×900, tablet 834×1112 portrait, tablet 1194×834 landscape and mobile 390×844 @2x**. It also runs dedicated passes for **Smart Escalate** (High hides the offer, Low shows the exact Gaze button, DEMO re-check comparison card, stubbed still-Low avatar repeat, stubbed error retry, New visit cancelling an in-flight re-check, a failed new capture hiding the previous capture's offer, global live-region announcements, Low-state button hierarchy, printable summary / JSON / print-PDF Gaze badge with both job ids, and the phone offer + comparison card), **trust & resilience** (stubbed live-config wait copy, the Gaze model note, the offline banner and OFFLINE badge, one-tap Try again after a network error and an HTTP 500, the turn-only `beforeunload` guard, and the offline/retry flows on a phone), **phone offer CTA** on 390×844 @2x and 360×740 @2x (the CTA wraps to at most 2 lines, spans the card, stays ≥56 px tall at 16 px with balanced wrapping, is not clipped, clears the status note by ≥12 px, and still starts the one-tap Gaze re-check; capture 25 scrolls the offer headline cleanly below the sticky counter mirror bar), and **first-Low ASL-first default** (the signed-repeat switch is ON by default for a Low caption, ON alone makes zero `/api/generate` calls, opt-out keeps the repeat text-only, New visit restores the default, and one tap requests the avatar exactly once), and **keyboard focus return + long caption fit** (clip, composer and quick-phrase requests return focus to the control that started them; the keyboard upload path returns focus to the upload button and the keyboard record path returns focus to the record button; a 152-character reply steps to the long size, a 425-character reply to the compact size, a later short reply returns to the full size, on desktop and phone; on the phone the sticky mirror bar stays clamped to two lines with an ellipsis while the caption card keeps the full 425-character text). Any console error, page error, failed network request, HTTP ≥ 400, horizontal overflow or touch target below 44 px fails the run. Results land in `screenshots/qa_report.json`; verified run: **411/411 checks passed**.

Generated artifacts in `screenshots/`: `01_desktop_dark_home.png`, `02_desktop_dark_caption_high_confidence.png`, `03_desktop_dark_low_confidence.png`, `03b_desktop_dark_repeat_avatar.png`, `04_desktop_dark_staff_avatar.png`, `05_desktop_dark_visit_summary.png`, `06_desktop_light_flow.png`, `07_desktop_light_summary.png`, `08_desktop_camera_recorded.png`, `09_tablet_portrait_dark_flow.png`, `10_tablet_landscape_dark_flow.png`, `11_mobile_dark_home.png`, `12_mobile_dark_flow.png`, `13_mobile_dark_summary.png`, `13b_mobile_dark_summary_top.png`, `14_visit_summary_print.pdf`, `15a_desktop_dark_escalate_offer.png`, `15_desktop_dark_gaze_compare.png`, `15c_desktop_dark_summary_gaze_badge.png`, `16_desktop_dark_still_low_repeat.png`, `17a_mobile_dark_escalate_offer.png`, `17b_mobile_dark_gaze_compare.png`, `18a_tablet_portrait_dark_escalate_offer.png`, `18b_tablet_portrait_dark_gaze_compare.png`, `18c_tablet_portrait_dark_still_low_repeat.png`, `19_visit_summary_gaze_print.pdf`, `20_desktop_dark_livecopy_offer_stub.png`, `21_desktop_dark_livecopy_gaze_busy_stub.png`, `22_desktop_dark_offline_banner.png`, `23_mobile_dark_offline_banner.png`, `24_mobile_dark_offline_retry.png`, `25_mobile_dark_escalate_cta.png`, `26_desktop_dark_long_reply_fit.png`, `27_desktop_dark_xlong_reply_fit.png`, `28_mobile_dark_long_reply_fit.png`, `visit_summary_sample.json`, `visit_summary_gaze_sample.json`, `qa_report.json`.

> Note: tearing down a local `blob:` video preview makes Chromium emit an internal `net::ERR_ABORTED` requestfailed event; QA counts that separately as benign media cleanup. Real HTTP/HTTPS failures and every console/page error fail the run.

---

## 5. Project layout

```
. (repository root)
├── server.py                 # entrypoint (python3 server.py)
├── signcounter/
│   ├── config.py             # env settings, models, thresholds, limits
│   ├── content.py            # 8 quick phrases + 4 bundled sample clips (+ demo scripts)
│   ├── adapter.py            # DemoAdapter + LiveSignSpeakAdapter + errors
│   ├── summary.py            # stateless visit summary builder
│   └── http_app.py           # stdlib HTTP server, routing, static, CSP, multipart
├── static/
│   ├── index.html            # semantic kiosk UI
│   ├── tokens.css            # WCAG AAA design tokens (dark + light)
│   ├── styles.css            # layout, components, responsive, print, reduced-motion
│   ├── app.js                # state, flow, camera, TTS, summary dialog
│   ├── favicon.svg
│   └── samples/              # clip-1..4 (.mp4 .webm .jpg), Sign-Speak official SDK samples
├── tests/                    # unittest suite
├── scripts/visual_qa.py      # Playwright screenshots + QA report
├── screenshots/              # generated by scripts/visual_qa.py
├── Dockerfile · requirements.txt · .env.example · .gitignore · LICENSE
└── README.md
```

## 6. Attribution & limits

- **Sample clips**: Sign-Speak's official *SDK sentences* sample videos (published in Sign-Speak's "Sample Sentences" documentation so developers can integrate without prior ASL knowledge), bundled with attribution in the UI footer. They show an adult signing everyday phrases; they are used only as demo/integration inputs.
- **Icons**: icon path data in `static/index.html` is adapted from Feather (MIT, © Cole Bemis) and Lucide (ISC, © Lucide Contributors).
- Sign-Speak's EULA gives Sign-Speak a broad licence to uploaded content: do not upload other people's ASL videos without consent. Use the bundled official samples or recordings you have permission to use.
- The kiosk is a communication aid, not a medical device. Low-confidence captions are flagged so the patient can repeat; staff remain responsible for clinical decisions.
- The two-column two-way view is designed for landscape tablets and desktops; portrait tablets and phones stack the panels and keep the latest turn visible in the sticky counter mirror bar.
- The signing avatar is Sign-Speak's `slg.3.md` English-to-signing avatar video; it is a communication aid and may not match grammatical ASL.
- **Live verification status (2026-12-21)**: the Smart Escalate live click path (the **Re-check with Gaze** button and the automatic `"Please repeat slowly."` signed avatar) has been exercised end-to-end against the Sign-Speak API (Glance 64/100 Medium → Gaze 58/100 Low, 4 words recovered → avatar 1.725 s; 3 calls, 0.141 credits ≈ $0.035; see the table in §2). Covered by the automated Demo Preview QA or API-level checks only: the re-check error/retry branch, the High-score path in the live UI, camera/WebM uploads, and longer clips.
- Language support follows Sign-Speak v1 today: ASL (`ase`) → English (`en`).
