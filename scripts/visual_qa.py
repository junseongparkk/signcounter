#!/usr/bin/env python3
"""SignCounter — automated visual, interaction and accessibility QA (Playwright).

What it does
------------
* Starts the SignCounter server in-process in DEMO PREVIEW mode (never needs an API key).
* Drives real Chromium through the full two-way flow: sample clip -> caption ->
  low-confidence repeat request -> staff quick phrase -> avatar reply -> typed reply ->
  visit summary (checkbox, copy, JSON export, print CSS) -> keyboard-only run ->
  light theme -> camera recording -> video upload.
* Captures desktop (1440x900), tablet portrait (834x1112) and landscape (1194x834),
  and mobile (390x844 @2x) screenshots into ``screenshots/``.
* Fails if any console error, page error, failed request or HTTP >= 400 response occurs,
  if a viewport overflows horizontally, or if a touch target is smaller than 44px.

Run (on any machine with Playwright installed):
  pip install playwright && playwright install chromium
  python3 scripts/visual_qa.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter.config import APP_VERSION, load_settings  # noqa: E402
from signcounter.http_app import create_server  # noqa: E402

from playwright.sync_api import sync_playwright  # noqa: E402

SHOTS = APP_DIR / "screenshots"
DEMO_DELAY_MS = "420"
DEMO_SAMPLE_FILE = APP_DIR / "static" / "samples" / "clip-2.mp4"

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" :: {detail}" if detail and not ok else ""))
    if not ok and detail:
        print(f"       {str(detail)[:600]}")
    return bool(ok)


def wait_until(fn, timeout: float = 12.0, interval: float = 0.08):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            value = fn()
            if value:
                return value
            last = value
        except Exception as exc:  # noqa: BLE001 - polling while page settles
            last = exc
        time.sleep(interval)
    return last


def text_of(page, selector: str) -> str:
    try:
        return page.locator(selector).first.inner_text().strip()
    except Exception:
        return ""


def attr(page, selector: str, name: str):
    try:
        return page.locator(selector).first.get_attribute(name)
    except Exception:
        return None


def is_hidden_attr(page, selector: str) -> bool:
    return page.locator(selector).first.get_attribute("hidden") is not None


def prep_shot(page) -> None:
    """Scroll to the top and let any transient toast fade before a full-page capture."""
    try:
        page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass
    wait_until(lambda: "is-visible" not in (attr(page, "#toast", "class") or ""), 4.2)
    page.wait_for_timeout(120)


class Audit:
    """Collects console errors, page errors, failed requests and HTTP errors.

    Chromium emits a `net::ERR_ABORTED` requestfailed event whenever a local
    `blob:` media preview is torn down (New visit / new source). That is normal
    in-memory media cleanup, not a network or app failure, so it is counted
    separately as a benign media teardown. Every real network request failure
    (http/https, any other error) still fails the QA.
    """

    def __init__(self, page, label: str):
        self.label = label
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []
        self.failed: list[str] = []
        self.benign_blob_teardowns: list[str] = []
        self.http_errors: list[str] = []
        page.on("console", lambda m: self.console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: self.page_errors.append(str(e)))
        page.on("requestfailed", self._on_request_failed)
        page.on("response", lambda r: self.http_errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)

    def _on_request_failed(self, request) -> None:
        failure = str(request.failure)
        if request.url.startswith("blob:") and "ERR_ABORTED" in failure:
            self.benign_blob_teardowns.append(request.url)
            return
        self.failed.append(f"{request.method} {request.url} :: {failure}")

    def assert_clean(self) -> None:
        where = f"[{self.label}] "
        check(where + "console errors == 0", len(self.console_errors) == 0, "; ".join(self.console_errors[:3]))
        check(where + "page errors == 0", len(self.page_errors) == 0, "; ".join(self.page_errors[:3]))
        check(where + "failed network requests == 0", len(self.failed) == 0, "; ".join(self.failed[:3]))
        check(where + "HTTP >= 400 responses == 0", len(self.http_errors) == 0, "; ".join(self.http_errors[:3]))
        print(f"  info [{self.label}] benign blob media teardowns: {len(self.benign_blob_teardowns)}")


def overflow_metrics(page) -> dict:
    return page.evaluate(
        "() => ({ scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth,"
        " bodyW: document.body.scrollWidth })"
    )


def check_no_overflow(page, label: str) -> None:
    m = overflow_metrics(page)
    check(f"{label}: no horizontal overflow", m["scrollW"] <= m["innerW"] + 1, json.dumps(m))


def touch_target_report(page) -> dict:
    """Returns visible interactive elements smaller than 44x44 CSS px."""
    return page.evaluate(
        """() => {
        const bad = [];
        const nodes = document.querySelectorAll(
          'button, textarea, select, a[href], input[type="text"], input[type="checkbox"], label.switch, label.check'
        );
        for (const el of nodes) {
          if (el.disabled) continue;
          if (el.classList.contains('sr-only')) continue;
          if (el.closest('[hidden]')) continue;
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) continue;
          const style = getComputedStyle(el);
          if (style.visibility === 'hidden' || style.display === 'none') continue;
          // Native checkbox visuals are 24px but wrapped by a >=48px label.check target.
          if (el.matches('input[type="checkbox"]') && el.closest('label')) continue;
          if (r.height < 44 - 0.5 || r.width < 44 - 0.5) {
            bad.push({ tag: el.tagName, id: el.id, cls: String(el.className).slice(0, 40),
                       text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 30),
                       w: Math.round(r.width), h: Math.round(r.height) });
          }
        }
        return { checked: nodes.length, bad };
      }"""
    )


def check_touch_targets(page, label: str) -> None:
    report = touch_target_report(page)
    check(
        f"{label}: touch targets >= 44x44 ({report['checked']} elements checked)",
        len(report["bad"]) == 0,
        json.dumps(report["bad"][:6]),
    )


def check_a11y(page, label: str) -> None:
    info = page.evaluate(
        """() => {
        const q = (s) => document.querySelector(s);
        return {
          lang: document.documentElement.getAttribute('lang'),
          h1: document.querySelectorAll('h1').length,
          h2: document.querySelectorAll('h2').length,
          patientLive: q('#patientCaption') ? q('#patientCaption').getAttribute('aria-live') : null,
          staffLive: q('#staffCaption') ? q('#staffCaption').getAttribute('aria-live') : null,
          toastRole: q('#toast') ? q('#toast').getAttribute('role') : null,
          landmarks: {
            header: document.querySelectorAll('header.topbar').length,
            main: document.querySelectorAll('main').length,
            footer: document.querySelectorAll('footer').length,
          },
          skip: !!q('.skip-link'),
          unnamedButtons: Array.from(document.querySelectorAll('button')).filter(b => {
            if (b.closest('[hidden]')) return false;
            const r = b.getBoundingClientRect();
            if (!r.width || !r.height) return false;
            const name = (b.innerText || b.getAttribute('aria-label') || '').trim();
            return !name;
          }).length,
          labelledTextarea: !!document.querySelector('label[for="staffInput"]'),
          pressedModels: Array.from(document.querySelectorAll('.segmented__btn')).map(b => b.getAttribute('aria-pressed')),
        };
      }"""
    )
    check(f"{label}: html lang=en", info["lang"] == "en", str(info["lang"]))
    check(f"{label}: one h1 + section h2 headings", info["h1"] == 1 and info["h2"] >= 4, json.dumps(info))
    check(
        f"{label}: aria-live on both caption regions",
        info["patientLive"] == "polite" and info["staffLive"] == "polite",
        json.dumps(info),
    )
    check(f"{label}: toast is role=status", info["toastRole"] == "status", str(info["toastRole"]))
    check(
        f"{label}: header/main/footer landmarks + skip link",
        info["landmarks"]["header"] == 1 and info["landmarks"]["main"] == 1 and info["landmarks"]["footer"] == 1 and info["skip"],
        json.dumps(info["landmarks"]),
    )
    check(f"{label}: every visible button has an accessible name", info["unnamedButtons"] == 0, str(info["unnamedButtons"]))
    check(f"{label}: textarea has a label", info["labelledTextarea"], "")
    check(f"{label}: model buttons expose aria-pressed", info["pressedModels"] == ["true", "false"], json.dumps(info["pressedModels"]))


def run_clip(page, index: int, expect_substring: str, timeout: float = 12.0) -> bool:
    page.locator("#clipList .clip").nth(index).click()
    ok = wait_until(
        lambda: page.locator('#patientStage[data-state="result"]').count() == 1
        and expect_substring.lower() in text_of(page, "#patientCaption").lower(),
        timeout,
    )
    return bool(ok)


def wait_staff_text(page, substring: str, timeout: float = 12.0) -> bool:
    return bool(
        wait_until(
            lambda: page.locator('#staffStage[data-state="result"]').count() == 1
            and substring.lower() in text_of(page, "#staffCaption").lower(),
            timeout,
        )
    )


# Desktop
def run_desktop(browser, base_url: str) -> None:
    print("\n=== DESKTOP 1440x900 (dark) ===")
    context = browser.new_context(
        viewport={"width": 1440, "height": 900},
        color_scheme="dark",
        accept_downloads=True,
    )
    try:
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base_url)
    except Exception:
        pass
    page = context.new_page()
    audit = Audit(page, "desktop")
    page.on("dialog", lambda d: d.accept())

    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    page.wait_for_timeout(250)

    # ---- initial render ------------------------------------------------ #
    check("desktop: title", "SignCounter" in page.title(), page.title())
    check("desktop: mode badge shows DEMO PREVIEW", text_of(page, "#modeBadgeText") == "DEMO PREVIEW", text_of(page, "#modeBadgeText"))
    check("desktop: demo ribbon visible", "DEMO PREVIEW" in text_of(page, "#modeNoticeText"), text_of(page, "#modeNoticeText"))
    check("desktop: 4 sample clips", page.locator("#clipList .clip").count() == 4)
    check("desktop: 8 quick phrases", page.locator("#phraseList .phrase").count() == 8)
    check("desktop: 2 recognition models (Glance/Gaze)", page.locator(".segmented__btn").count() == 2)
    check("desktop: default theme is dark", page.evaluate("document.documentElement.dataset.theme") == "dark")
    check("desktop: theme toggle is a pressed-state button", attr(page, "#themeToggle", "aria-pressed") == "false")
    check("desktop: TTS toggle is OFF by default", page.locator("#ttsToggle").is_checked() is False,
          str(page.locator("#ttsToggle").is_checked()))
    check("desktop: sticky mirror bar is hidden on desktop (two columns visible)", is_hidden_attr(page, "#mirrorBar")
          or page.evaluate("getComputedStyle(document.getElementById('mirrorBar')).display") == "none")
    layout = page.evaluate(
        """() => {
        const p = document.querySelector('.panel--patient').getBoundingClientRect();
        const s = document.querySelector('.panel--staff').getBoundingClientRect();
        return { patientTop: Math.round(p.top), staffTop: Math.round(s.top),
                 patientH: Math.round(p.height), staffH: Math.round(s.height),
                 patientLeft: Math.round(p.left), staffLeft: Math.round(s.left) };
      }"""
    )
    check("desktop: two-column grid with equal-height panels",
          abs(layout["patientTop"] - layout["staffTop"]) <= 2 and abs(layout["patientH"] - layout["staffH"]) <= 2
          and layout["staffLeft"] > layout["patientLeft"], json.dumps(layout))
    check_a11y(page, "desktop")
    check_touch_targets(page, "desktop")
    check_no_overflow(page, "desktop home")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "01_desktop_dark_home.png"), full_page=True)

    # ---- patient clip 1 (Glance, high confidence) ---------------------- #
    check("desktop: clip 1 translates (high confidence)",
          run_clip(page, 0, "Hey, I'm confused"), text_of(page, "#patientCaption"))
    check("desktop: caption is large (>= 28px)",
          float(page.locator("#patientCaption").evaluate("e => parseFloat(getComputedStyle(e).fontSize)")) >= 28)
    check("desktop: high-confidence badge", attr(page, "#patientConfidence", "data-level") == "high"
          and "High confidence" in text_of(page, "#patientConfidence"), text_of(page, "#patientConfidence"))
    check("desktop: confidence wording shows a relative score, no percent probability",
          "Score 93/100 (relative)" in text_of(page, "#patientConfidence")
          and "93%" not in text_of(page, "#patientConfidence"), text_of(page, "#patientConfidence"))
    check("desktop: patient job id chip is shown", not is_hidden_attr(page, "#patientJobChip")
          and text_of(page, "#patientJobChip").startswith("Job demo_tr_"), text_of(page, "#patientJobChip"))
    check("desktop: simulated note shown in Demo Preview", not is_hidden_attr(page, "#patientSimNote"))
    check("desktop: low-confidence callout hidden for high confidence", is_hidden_attr(page, "#lowCallout"))
    check("desktop: model chip shows Glance", "Glance" in text_of(page, "#patientModelChip"), text_of(page, "#patientModelChip"))
    check("desktop: timeline shows 1 turn", page.locator("#timelineList .timeline__item").count() == 1
          and text_of(page, "#turnCount") == "1")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "02_desktop_dark_caption_high_confidence.png"), full_page=True)

    # ---- switch model to Gaze and translate clip 2 --------------------- #
    page.locator('.segmented__btn[data-model="iris.5.gaze"]').click()
    check("desktop: Gaze selected", attr(page, '.segmented__btn[data-model="iris.5.gaze"]', "aria-pressed") == "true")
    check("desktop: clip 2 translates with Gaze", run_clip(page, 1, "I am hungry"), text_of(page, "#patientCaption"))
    check("desktop: model chip shows Gaze", "Gaze" in text_of(page, "#patientModelChip"), text_of(page, "#patientModelChip"))
    page.locator('.segmented__btn[data-model="iris.5.glance"]').click()

    # ---- clip 4 (low confidence) --------------------------------------- #
    check("desktop: clip 4 translates (low confidence)", run_clip(page, 3, "phone"), text_of(page, "#patientCaption"))
    low_visible = wait_until(lambda: not is_hidden_attr(page, "#lowCallout"), 5)
    check("desktop: low-confidence callout shown", bool(low_visible))
    check("desktop: low-confidence badge", attr(page, "#patientConfidence", "data-level") == "low"
          and "Low confidence" in text_of(page, "#patientConfidence")
          and "Score 46/100 (relative)" in text_of(page, "#patientConfidence"), text_of(page, "#patientConfidence"))
    check("desktop: repeat button text", text_of(page, "#repeatBtn") == "Please repeat slowly", text_of(page, "#repeatBtn"))
    # The first Low caption opens with the signed repeat switch ON.
    check("desktop: avatar repeat toggle is ON by default for the first Low (ASL-first)",
          page.locator("#repeatSignToggle").is_checked() is True)
    check("desktop: repeat toggle ON alone starts no signed avatar",
          is_hidden_attr(page, "#repeatSign") and is_hidden_attr(page, "#repeatSignBusy"))
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "03_desktop_dark_low_confidence.png"), full_page=True)

    # ---- one-click repeat request (text + signed avatar by default) ------ #
    page.locator(".low-callout label.switch--compact").click()
    check("desktop: avatar repeat toggle switches off when staff opts out",
          page.locator("#repeatSignToggle").is_checked() is False)
    page.locator(".low-callout label.switch--compact").click()
    check("desktop: avatar repeat toggle switches back on",
          page.locator("#repeatSignToggle").is_checked() is True)
    page.locator("#repeatBtn").click()
    wait_until(lambda: page.locator('.timeline__item[data-kind="prompt"]').count() == 1, 5)
    check("desktop: repeat request logged to timeline",
          page.locator('.timeline__item[data-kind="prompt"]').count() == 1
          and "Please repeat slowly." in text_of(page, ".timeline__item[data-kind=\"prompt\"] .t-text"))
    check("desktop: patient caption switches to slow-repeat guidance",
          "Please sign again, slowly" in text_of(page, "#patientCaption"), text_of(page, "#patientCaption"))
    check("desktop: focus moves to Record sign after repeat request",
          page.evaluate("document.activeElement && document.activeElement.id") == "recordBtn",
          str(page.evaluate("document.activeElement && document.activeElement.id")))
    repeat_ready = wait_until(
        lambda: not is_hidden_attr(page, "#repeatSign")
        and is_hidden_attr(page, "#repeatSignBusy")
        and not is_hidden_attr(page, "#repeatSim"),
        8,
    )
    check("desktop: one-click repeat request also plays the signing avatar", bool(repeat_ready),
          f"hidden={is_hidden_attr(page, '#repeatSign')} busy={is_hidden_attr(page, '#repeatSignBusy')}")
    check("desktop: repeat avatar is labelled simulated in Demo Preview",
          "Simulated avatar" in text_of(page, "#repeatBadge") and "Please repeat slowly" in text_of(page, "#repeatSignNote"),
          text_of(page, "#repeatBadge") + " | " + text_of(page, "#repeatSignNote"))
    check("desktop: repeat prompt timeline entry carries its job id",
          wait_until(lambda: text_of(page, '.timeline__item[data-kind="prompt"] .t-job').startswith("demo_gen_"), 5) is True,
          text_of(page, '.timeline__item[data-kind="prompt"] .t-job'))
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "03b_desktop_dark_repeat_avatar.png"), full_page=True)

    # ---- staff quick phrase -> simulated avatar ------------------------ #
    page.locator('.phrase[data-phrase="take-with-food"]').click()
    check("desktop: quick phrase generates avatar reply", wait_staff_text(page, "Take one tablet with food"), text_of(page, "#staffCaption"))
    check("desktop: avatar stage visible", not is_hidden_attr(page, "#avatarFrame") and not is_hidden_attr(page, "#avatarSim"))
    check("desktop: avatar frame labelled as simulated", "Simulated avatar" in text_of(page, "#avatarBadge"), text_of(page, "#avatarBadge"))
    check("desktop: staff reply simulated note", not is_hidden_attr(page, "#staffSimNote"))
    check("desktop: patient caption card shows the staff message", "Take one tablet with food" in text_of(page, "#staffCaption"))
    check("desktop: staff job id chip is shown", not is_hidden_attr(page, "#staffJobChip")
          and text_of(page, "#staffJobChip").startswith("Job demo_gen_"), text_of(page, "#staffJobChip"))
    check("desktop: timeline now has 5 turns", page.locator("#timelineList .timeline__item").count() == 5,
          str(page.locator("#timelineList .timeline__item").count()))
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "04_desktop_dark_staff_avatar.png"), full_page=True)

    # ---- second phrase + typed reply ----------------------------------- #
    page.locator('.phrase[data-phrase="allergy-check"]').click()
    check("desktop: allergy quick phrase", wait_staff_text(page, "allergies to medicine"), text_of(page, "#staffCaption"))
    typed = "Take this medicine after lunch, and call us if you feel dizzy."
    page.locator("#staffInput").fill(typed)
    check("desktop: character counter updates", text_of(page, "#staffCounter") == f"{len(typed)} / 500", text_of(page, "#staffCounter"))
    page.locator("#signBtn").click()
    check("desktop: typed reply is signed", wait_staff_text(page, "after lunch"), text_of(page, "#staffCaption"))
    check("desktop: timeline has 7 turns", page.locator("#timelineList .timeline__item").count() == 7,
          str(page.locator("#timelineList .timeline__item").count()))

    # ---- visit summary -------------------------------------------------- #
    page.locator("#summaryBtn").click()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is not None, 6)
    check("desktop: summary dialog opens", attr(page, "#summaryDialog", "open") is not None)
    check("desktop: summary timeline has 7 turns", page.locator("#summaryTimeline li").count() == 7,
          str(page.locator("#summaryTimeline li").count()))
    checklist_text = text_of(page, "#summaryChecklist").lower()
    for expected in ["confirm allergies before dispensing", "medication instructions", "allergy question asked", "ask if the patient has questions"]:
        check(f"desktop: checklist derives '{expected}'", expected in checklist_text, checklist_text[:200])
    check("desktop: staff allergy question does NOT become a confirmed allergy item",
          "confirm allergy details" not in checklist_text, checklist_text[:240])
    check("desktop: staff safety advice does NOT become a patient symptom",
          "symptom mentioned" not in checklist_text, checklist_text[:240])
    notes_text = text_of(page, "#summaryNotes").lower()
    check("desktop: low-confidence note present with relative-score wording",
          "low confidence" in notes_text and "relative score 46/100" in notes_text, text_of(page, "#summaryNotes"))
    check("desktop: staff safety advice is noted as not a reported symptom",
          "not a patient-reported symptom" in notes_text, text_of(page, "#summaryNotes"))
    check("desktop: summary timeline shows API job ids",
          "demo_tr_" in text_of(page, "#summaryTimeline") and "demo_gen_" in text_of(page, "#summaryTimeline"),
          text_of(page, "#summaryTimeline")[:240])
    check("desktop: summary meta shows visit id + DEMO PREVIEW",
          "SC-" in text_of(page, "#summaryMeta") and "DEMO PREVIEW" in text_of(page, "#summaryMeta"),
          text_of(page, "#summaryMeta"))
    check_touch_targets(page, "desktop summary")
    page.locator("#summaryChecklist input[type=checkbox]").first.click()
    page.wait_for_timeout(350)
    check("desktop: checklist checkbox toggles done state",
          page.locator("#summaryChecklist .check.is-done").count() == 1)
    page.screenshot(path=str(SHOTS / "05_desktop_dark_visit_summary.png"))

    # copy text
    page.locator("#copySummaryBtn").click()
    page.wait_for_timeout(350)
    toast_text = text_of(page, "#toast").lower()
    copied = ""
    try:
        copied = page.evaluate("navigator.clipboard.readText()")
    except Exception:
        copied = ""
    check("desktop: copy summary text", "copied" in toast_text and ("Visit Summary" in copied or copied == ""),
          f"toast={toast_text!r} clipboard_len={len(copied)}")

    # export JSON
    try:
        with page.expect_download(timeout=8000) as download_info:
            page.locator("#exportJsonBtn").click()
        download = download_info.value
        path = download.path()
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        (SHOTS / "visit_summary_sample.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        check("desktop: JSON export downloads", download.suggested_filename.startswith("signcounter-visit-SC-"), download.suggested_filename)
        check("desktop: JSON export structure",
              payload.get("app") == "SignCounter" and len(payload.get("timeline", [])) == 7
              and len(payload.get("checklist", [])) >= 4 and payload["checklist"][0]["checked"] is True
              and "[x]" in payload.get("text", ""),
              f"timeline={len(payload.get('timeline', []))} checklist={len(payload.get('checklist', []))}")
        check("desktop: JSON export carries job ids on timeline turns",
              str(payload["timeline"][0].get("job_id", "")).startswith("demo_tr_")
              and any(str(t.get("job_id", "")).startswith("demo_gen_") for t in payload["timeline"]),
              str([t.get("job_id") for t in payload["timeline"]]))
        ids = [c["id"] for c in payload.get("checklist", [])]
        check("desktop: JSON checklist flags no false allergy/symptom finding",
              "q-allergy-asked" in ids and "std-allergy" in ids and "x-symptoms" not in ids and "x-allergy-confirm" not in ids,
              str(ids))
        check("desktop: JSON export carries privacy line", "browser tab" in payload.get("privacy", ""), payload.get("privacy", ""))
    except Exception as exc:  # noqa: BLE001
        check("desktop: JSON export downloads", False, str(exc))

    # print CSS + PDF
    page.emulate_media(media="print")
    page.wait_for_timeout(150)
    print_display = page.evaluate(
        "() => ({ topbar: getComputedStyle(document.querySelector('.topbar')).display,"
        " footer: getComputedStyle(document.querySelector('.footer')).display,"
        " actions: getComputedStyle(document.querySelector('.sheet__actions')).display })"
    )
    check("desktop: print CSS hides app chrome + buttons",
          print_display["topbar"] == "none" and print_display["footer"] == "none" and print_display["actions"] == "none",
          json.dumps(print_display))
    pdf_path = SHOTS / "14_visit_summary_print.pdf"
    try:
        page.pdf(path=str(pdf_path), format="A4", print_background=True)
        check("desktop: print PDF generated", pdf_path.exists() and pdf_path.stat().st_size > 4000,
              f"{pdf_path.stat().st_size if pdf_path.exists() else 0} bytes")
    except Exception as exc:  # noqa: BLE001
        check("desktop: print PDF generated", False, str(exc))
    page.emulate_media(media="screen")

    # Escape closes dialog
    page.keyboard.press("Escape")
    wait_until(lambda: attr(page, "#summaryDialog", "open") is None, 4)
    check("desktop: Escape closes summary dialog", attr(page, "#summaryDialog", "open") is None)

    # ---- new visit + keyboard-only run --------------------------------- #
    page.locator("#newVisitBtn").click()
    wait_until(lambda: page.locator("#timelineList .timeline__item").count() == 0, 5)
    check("desktop: New visit clears timeline", page.locator("#timelineList .timeline__item").count() == 0
          and text_of(page, "#turnCount") == "0")
    check("desktop: New visit resets panels",
          page.locator('#patientStage[data-state="empty"]').count() == 1
          and page.locator('#staffStage[data-state="empty"]').count() == 1)

    page.evaluate("document.activeElement && document.activeElement.blur && document.activeElement.blur()")
    reached_clip = False
    for _ in range(30):
        page.keyboard.press("Tab")
        cls = page.evaluate("document.activeElement && document.activeElement.className") or ""
        if "clip" in str(cls).split():
            reached_clip = True
            break
    check("desktop: keyboard Tab reaches a sample clip within 30 stops", reached_clip)
    focus_style = page.evaluate(
        "() => { const s = getComputedStyle(document.activeElement); return { outlineStyle: s.outlineStyle, outlineWidth: s.outlineWidth, outlineColor: s.outlineColor }; }"
    )
    check("desktop: visible 3px focus ring on keyboard focus",
          focus_style["outlineStyle"] == "solid" and focus_style["outlineWidth"] == "3px", json.dumps(focus_style))
    page.keyboard.press("Enter")
    kb_ok = wait_until(lambda: page.locator('#patientStage[data-state="result"]').count() == 1, 10)
    check("desktop: Enter on focused clip translates (keyboard-only)", bool(kb_ok) and len(text_of(page, "#patientCaption")) > 3,
          text_of(page, "#patientCaption"))

    # keyboard: model button + staff composer via keyboard
    page.locator('.segmented__btn[data-model="iris.5.gaze"]').focus()
    page.keyboard.press("Enter")
    check("desktop: keyboard toggles model to Gaze", attr(page, '.segmented__btn[data-model="iris.5.gaze"]', "aria-pressed") == "true")
    page.locator('.segmented__btn[data-model="iris.5.glance"]').focus()
    page.keyboard.press("Enter")
    page.locator("#staffInput").focus()
    page.keyboard.type("Your next appointment is Tuesday at 9 AM.")
    page.keyboard.press("Control+Enter")
    check("desktop: Ctrl+Enter in composer sends reply", wait_staff_text(page, "Tuesday at 9 AM"), text_of(page, "#staffCaption"))

    # ---- light theme screenshots ---------------------------------------- #
    page.locator("#newVisitBtn").click()
    wait_until(lambda: page.locator("#timelineList .timeline__item").count() == 0, 5)
    page.locator("#themeToggle").click()
    check("desktop: theme toggles to light", page.evaluate("document.documentElement.dataset.theme") == "light"
          and attr(page, "#themeToggle", "aria-pressed") == "true")
    check("desktop: light theme clip translates", run_clip(page, 2, "How are you"), text_of(page, "#patientCaption"))
    page.locator('.phrase[data-phrase="rx-ready-10"]').click()
    check("desktop: light theme staff reply", wait_staff_text(page, "ready in 10 minutes"), text_of(page, "#staffCaption"))
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "06_desktop_light_flow.png"), full_page=True)
    page.locator("#summaryBtn").click()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is not None, 6)
    page.wait_for_timeout(200)
    page.screenshot(path=str(SHOTS / "07_desktop_light_summary.png"))
    page.locator("#summaryCloseBtn").click()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is None, 4)
    check("desktop: close button closes summary", attr(page, "#summaryDialog", "open") is None)
    page.locator("#themeToggle").click()
    check("desktop: theme toggles back to dark", page.evaluate("document.documentElement.dataset.theme") == "dark")

    # ---- camera recording (fake media device) --------------------------- #
    page.locator("#newVisitBtn").click()
    wait_until(lambda: page.locator("#timelineList .timeline__item").count() == 0, 5)
    page.locator("#recordBtn").click()
    recording = wait_until(lambda: page.locator("#recordBtn.is-recording").count() == 1, 6)
    if recording:
        page.wait_for_timeout(1300)
        label_during = text_of(page, "#recordLabel")
        check("desktop: camera recording state + timer", "Stop & translate" in label_during, label_during)
        page.locator("#recordBtn").click()
        cam_ok = wait_until(lambda: page.locator('#patientStage[data-state="result"]').count() == 1, 12)
        check("desktop: recorded clip translates", bool(cam_ok) and len(text_of(page, "#patientCaption")) > 3,
              text_of(page, "#patientCaption"))
        check("desktop: recorded clip preview tagged", "recorded-sign" in text_of(page, "#patientPreviewTag"),
              text_of(page, "#patientPreviewTag"))
        prep_shot(page)
        page.screenshot(path=str(SHOTS / "08_desktop_camera_recorded.png"), full_page=True)
    else:
        err = text_of(page, "#patientErrorText")
        check("desktop: camera recording state + timer", False, f"recording did not start: {err}")

    # ---- upload video ---------------------------------------------------- #
    page.locator("#newVisitBtn").click()
    wait_until(lambda: page.locator("#timelineList .timeline__item").count() == 0, 5)
    page.locator("#fileInput").set_input_files(str(DEMO_SAMPLE_FILE))
    up_ok = wait_until(lambda: page.locator('#patientStage[data-state="result"]').count() == 1, 12)
    check("desktop: uploaded video translates", bool(up_ok) and len(text_of(page, "#patientCaption")) > 3,
          text_of(page, "#patientCaption"))
    check("desktop: upload preview tag shows filename", "clip-2.mp4" in text_of(page, "#patientPreviewTag"),
          text_of(page, "#patientPreviewTag"))

    audit.assert_clean()
    context.close()


# Smart Escalate — High hides offer, Low → Gaze compare, still-Low, error retry
def _stub_translate_route(route, payloads: dict) -> None:
    """Fulfil /api/translate with a scripted JSON body chosen by the requested model."""
    body = route.request.post_data or ""
    gaze = '"iris.5.gaze"' in body
    route.fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps(payloads["gaze" if gaze else "glance"]),
    )


def _still_low_payloads() -> dict:
    """Stubbed Medium Glance → Low Gaze pair for the still-low Smart Escalate path."""
    return {
        "glance": {
            "ok": True, "mode": "demo", "simulated": True, "notice": "DEMO PREVIEW",
            "result": {
                "id": "demo_tr_stub_medium",
                "text": "Hey, I'm confused.",
                "confidence": 0.6352,
                "confidence_level": "medium",
                "segments": [{"start": 0.30, "end": 1.2, "text": "Hey, I'm confused."}],
                "model": "iris.5.glance", "model_alias": "iris.5.glance",
                "usage_seconds": 3.367, "processing_ms": 17100, "simulated": True,
                "input": {"kind": "sample", "clip_id": "clip-1"},
            },
        },
        "gaze": {
            "ok": True, "mode": "demo", "simulated": True, "notice": "DEMO PREVIEW",
            "result": {
                "id": "demo_gaze_stub_low",
                "text": "Hey, I'm confused. Can you help me?",
                "confidence": 0.5823483142658843,
                "confidence_level": "low",
                "segments": [
                    {"start": 0.30, "end": 1.2, "text": "Hey, I'm confused."},
                    {"start": 2.033, "end": 2.133, "text": "Can you help me?"},
                ],
                "model": "iris.5.gaze", "model_alias": "iris.5.gaze",
                "usage_seconds": 3.367, "processing_ms": 12000, "simulated": True,
                "input": {"kind": "sample", "clip_id": "clip-1"},
            },
        },
    }


def run_smart_escalate(browser, base_url: str) -> None:
    print("\n=== SMART ESCALATE (DEMO, 1440x900) ===")

    # ---- 1) High confidence hides the offer; 2) Low → Gaze re-check compare card ---- #
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "escalate")
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)

    check("escalate: clip 1 translates (High, Glance)", run_clip(page, 0, "Hey, I'm confused"), text_of(page, "#patientCaption"))
    check("escalate: High-confidence result hides the Gaze offer", is_hidden_attr(page, "#escalateCard"))
    check("escalate: compare card hidden before any re-check", is_hidden_attr(page, "#compareCard"))

    check("escalate: clip 4 translates (Low, Glance)", run_clip(page, 3, "phone"), text_of(page, "#patientCaption"))
    card_shown = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 5)
    check("escalate: Low-confidence result shows the Gaze offer card", bool(card_shown))
    check("escalate: card title for Low", text_of(page, "#escalateTitle") == "Low confidence — try a closer re-check first",
          text_of(page, "#escalateTitle"))
    check("escalate: re-check button label is exact",
          text_of(page, "#escalateBtn") == "Re-check with Gaze (higher detail · 2.4×)", text_of(page, "#escalateBtn"))
    cost = text_of(page, "#escalateCost")
    check("escalate: cost line shows 2.4x and the clip length",
          "2.4×" in cost and "credits" in cost and "4.0 s clip" in cost and "0.080" in cost, cost)
    check("escalate: model note states per-minute prices",
          "0.5 credits/min" in text_of(page, "#modelNote") or "credits/min" in text_of(page, "#modelNote"),
          text_of(page, "#modelNote"))
    # Action hierarchy in the Low state: one filled primary, one quiet secondary
    page.wait_for_timeout(250)  # let the .btn background-color transition settle
    tier = page.evaluate(
        """() => {
          const e = document.getElementById('escalateBtn');
          const r = document.getElementById('repeatBtn');
          const es = getComputedStyle(e); const rs = getComputedStyle(r);
          const visible = (el) => { const b = el.getBoundingClientRect();
            return b.width > 0 && b.height > 0 && !el.closest('[hidden]'); };
          return {
            escalateClass: String(e.className), repeatClass: String(r.className),
            escalateBg: es.backgroundColor, repeatBg: rs.backgroundColor,
            escalateWeight: es.fontWeight, repeatWeight: rs.fontWeight,
            escalateH: Math.round(e.getBoundingClientRect().height),
            repeatH: Math.round(r.getBoundingClientRect().height),
            repeatVisible: visible(r),
            filledRedVisible: ['escalateBtn', 'repeatBtn'].filter((id) => {
              const el = document.getElementById(id);
              if (!el || !visible(el)) return false;
              return getComputedStyle(el).backgroundColor === 'rgb(143, 29, 23)';
            }).length,
          };
        }"""
    )
    check("escalate-offer: Re-check with Gaze is the filled accent primary CTA",
          "btn--primary" in tier["escalateClass"] and "btn--warn" not in tier["escalateClass"]
          and tier["escalateBg"] == "rgb(255, 214, 10)" and int(tier["escalateWeight"]) >= 800
          and tier["escalateH"] >= 56, json.dumps(tier))
    check("escalate-offer: Please repeat slowly is a quieter outline secondary",
          "btn--low-secondary" in tier["repeatClass"] and "btn--warn" not in tier["repeatClass"]
          and tier["repeatBg"] == "rgba(0, 0, 0, 0)"
          and int(tier["repeatWeight"]) < int(tier["escalateWeight"])
          and tier["repeatH"] < tier["escalateH"] and tier["repeatVisible"], json.dumps(tier))
    check("escalate-offer: no second filled red CTA competes in the Low state",
          tier["filledRedVisible"] == 0, json.dumps(tier))
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "15a_desktop_dark_escalate_offer.png"), full_page=True)

    turns_before = page.locator("#timelineList .timeline__item").count()
    patient_turns_before = page.locator('#timelineList .timeline__item[data-speaker="patient"]').count()
    page.locator("#escalateBtn").click()
    compare_shown = wait_until(
        lambda: not is_hidden_attr(page, "#compareCard") and is_hidden_attr(page, "#escalateCard"), 10
    )
    check("escalate: DEMO Gaze re-check shows the compare card and hides the offer", bool(compare_shown))
    check("escalate: compare header is present",
          text_of(page, "#compareTitle") == "Same clip · two recognition models", text_of(page, "#compareTitle"))
    check("escalate: delta reports recovered words",
          "recovered 2 words" in text_of(page, "#compareDelta"), text_of(page, "#compareDelta"))
    cols = page.evaluate(
        """() => { const a = document.querySelector('#compareGlance').getBoundingClientRect();
                    const b = document.querySelector('#compareGaze').getBoundingClientRect();
                    return { sameRow: Math.abs(a.top - b.top) <= 2, right: b.left > a.left }; }"""
    )
    check("escalate: comparison is two columns on desktop", cols["sameRow"] and cols["right"], json.dumps(cols))
    check("escalate: Gaze column highlights the recovered words with .cmp__add",
          page.locator("#compareGazeText .cmp__add").count() == 2 and "charge" in text_of(page, "#compareGazeText"),
          text_of(page, "#compareGazeText"))
    check("escalate: Glance column marks the replaced words with .cmp__del",
          page.locator("#compareGlanceText .cmp__del").count() >= 1 and "My phone is dead." in text_of(page, "#compareGlanceText"),
          text_of(page, "#compareGlanceText"))
    check("escalate: Gaze badge shows High 98/100 (relative)",
          attr(page, "#compareGazeBadge", "data-level") == "high"
          and "High confidence" in text_of(page, "#compareGazeBadge")
          and "Score 98/100 (relative)" in text_of(page, "#compareGazeBadge"),
          text_of(page, "#compareGazeBadge"))
    check("escalate: Glance badge shows Low 46/100 (relative)",
          attr(page, "#compareGlanceBadge", "data-level") == "low"
          and "Score 46/100 (relative)" in text_of(page, "#compareGlanceBadge"),
          text_of(page, "#compareGlanceBadge"))
    check("escalate: compare note explains the Gaze improvement",
          "improved the score" in text_of(page, "#compareNote").lower()
          and "recovered 2 words" in text_of(page, "#compareNote").lower(), text_of(page, "#compareNote"))
    check("escalate: both job ids are visible in the comparison",
          text_of(page, "#compareGlanceJob").startswith("Job demo_tr_")
          and text_of(page, "#compareGazeJob").startswith("Job demo_gaze_"),
          text_of(page, "#compareGlanceJob") + " | " + text_of(page, "#compareGazeJob"))
    check("escalate: main caption updates to the Gaze result (High 98)",
          "before I leave." in text_of(page, "#patientCaption")
          and attr(page, "#patientConfidence", "data-level") == "high"
          and "Score 98/100" in text_of(page, "#patientConfidence"),
          text_of(page, "#patientCaption") + " | " + text_of(page, "#patientConfidence"))
    check("escalate: low callout hidden after Gaze improved the score", is_hidden_attr(page, "#lowCallout"))
    check("escalate: timeline keeps the same number of turns (1 turn per capture)",
          page.locator("#timelineList .timeline__item").count() == turns_before
          and page.locator('#timelineList .timeline__item[data-speaker="patient"]').count() == patient_turns_before,
          f"{turns_before} -> {page.locator('#timelineList .timeline__item').count()}")
    last_patient_text = page.locator('#timelineList .timeline__item[data-speaker="patient"]').last.inner_text()
    check("escalate: timeline turn carries the Re-checked · Gaze ×2.4 chip",
          "Re-checked · Gaze ×2.4" in last_patient_text, last_patient_text[:200])
    check("escalate: timeline turn text is updated to the Gaze caption",
          "before I leave." in last_patient_text, last_patient_text[:200])
    # Global live region outside every hidden card announces the completion
    announce = page.evaluate(
        """() => {
          const el = document.getElementById('escalateAnnounce');
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return {
            text: el.textContent.trim(), role: el.getAttribute('role'),
            live: el.getAttribute('aria-live'), atomic: el.getAttribute('aria-atomic'),
            hiddenAncestor: !!el.closest('[hidden]'), insideCard: !!el.closest('#escalateCard'),
            srOnly: el.classList.contains('sr-only'), w: Math.round(r.width), h: Math.round(r.height),
          };
        }"""
    )
    check("escalate-compare: global live region sits outside every hidden card",
          bool(announce) and announce["role"] == "status" and announce["live"] == "polite"
          and announce["atomic"] == "true" and announce["srOnly"]
          and not announce["hiddenAncestor"] and not announce["insideCard"], json.dumps(announce))
    check("escalate-compare: completion is announced in the live region",
          bool(announce) and "Gaze re-check finished" in announce["text"]
          and "recovered 2 words" in announce["text"] and "98/100 (High)" in announce["text"],
          str(announce["text"] if announce else None))

    # ---- Printable summary + JSON export carry the Gaze badge and both job ids ---- #
    page.locator("#summaryBtn").click()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is not None, 6)
    wait_until(lambda: page.locator("#summaryTimeline li").count() == 1, 4)
    sum_badge = text_of(page, "#summaryTimeline .sum-timeline__item:last-child .t-esc")
    sum_jobs = [t.strip() for t in page.locator("#summaryTimeline .sum-timeline__item").last.locator(".t-job").all_inner_texts()]
    first_turn_esc = page.locator("#summaryTimeline .sum-timeline__item").first.locator(".t-esc").count()
    check("escalate-summary: re-checked turn carries the 'Double-checked with Gaze (×2.4)' badge",
          sum_badge == "Double-checked with Gaze (×2.4)" and first_turn_esc == 0, f"{sum_badge!r} first_turn_esc={first_turn_esc}")
    check("escalate-summary: both Glance and Gaze job ids are recorded on the turn",
          len(sum_jobs) == 2 and sum_jobs[0].startswith("Glance job demo_tr_")
          and sum_jobs[1].startswith("Gaze job demo_gaze_"), json.dumps(sum_jobs))
    check("escalate-summary: turn keeps the Gaze confidence badge",
          "Score 98/100 (relative)" in text_of(page, "#summaryTimeline .sum-timeline__item:last-child"),
          text_of(page, "#summaryTimeline")[-240:])
    page.screenshot(path=str(SHOTS / "15c_desktop_dark_summary_gaze_badge.png"))
    try:
        with page.expect_download(timeout=8000) as dl_info:
            page.locator("#exportJsonBtn").click()
        export = json.loads(Path(dl_info.value.path()).read_text(encoding="utf-8"))
        (SHOTS / "visit_summary_gaze_sample.json").write_text(
            json.dumps(export, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        t0 = export["timeline"][-1]
        check("escalate-summary: only the re-checked turn is marked double_checked in JSON",
              len(export["timeline"]) == 2 and "double_checked" not in export["timeline"][0]
              and "glance_job_id" not in export["timeline"][0],
              json.dumps(list(export["timeline"][0].keys())))
        check("escalate-summary: JSON export marks the turn double_checked with both job ids",
              t0.get("double_checked") is True
              and t0.get("gaze_recheck_badge") == "Double-checked with Gaze (×2.4)"
              and str(t0.get("glance_job_id", "")).startswith("demo_tr_")
              and str(t0.get("gaze_job_id", "")).startswith("demo_gaze_")
              and t0.get("job_ids") == [t0.get("glance_job_id"), t0.get("gaze_job_id")]
              and t0.get("job_id") == t0.get("gaze_job_id"),
              json.dumps({k: t0.get(k) for k in (
                  "job_id", "glance_job_id", "gaze_job_id", "job_ids", "double_checked", "gaze_recheck_badge")}))
        check("escalate-summary: JSON text export records the Gaze re-check + both job ids",
              "Double-checked with Gaze (×2.4)" in export.get("text", "")
              and f"glance job {t0.get('glance_job_id')}" in export.get("text", "")
              and f"gaze job {t0.get('gaze_job_id')}" in export.get("text", ""),
              export.get("text", "")[-300:])
        check(f"escalate-summary: exported JSON reports app version {APP_VERSION}",
              export.get("version") == APP_VERSION, str(export.get("version")))
    except Exception as exc:  # noqa: BLE001
        check("escalate-summary: JSON export downloads", False, str(exc))
    page.emulate_media(media="print")
    page.wait_for_timeout(150)
    print_styles = page.evaluate(
        """() => {
          const box = (el) => { if (!el) return null; const c = getComputedStyle(el); const r = el.getBoundingClientRect();
            return { display: c.display, color: c.color, bg: c.backgroundColor, border: c.borderTopColor,
                     w: Math.round(r.width), h: Math.round(r.height) }; };
          return {
            esc: box(document.querySelector('#summaryTimeline .t-esc')),
            job: box(document.querySelector('#summaryTimeline .t-job')),
            dialog: getComputedStyle(document.querySelector('#summaryDialog')).display,
          };
        }"""
    )
    check("escalate-summary: print CSS keeps the Gaze badge + job ids black-on-white",
          print_styles["dialog"] == "block" and bool(print_styles["esc"]) and bool(print_styles["job"])
          and print_styles["esc"]["color"] == "rgb(0, 0, 0)" and print_styles["esc"]["bg"] == "rgb(255, 255, 255)"
          and print_styles["job"]["color"] == "rgb(0, 0, 0)" and print_styles["job"]["bg"] == "rgb(255, 255, 255)"
          and print_styles["esc"]["w"] > 0 and print_styles["job"]["w"] > 0, json.dumps(print_styles))
    pdf_gaze = SHOTS / "19_visit_summary_gaze_print.pdf"
    try:
        page.pdf(path=str(pdf_gaze), format="A4", print_background=True)
        check("escalate-summary: Gaze re-check print PDF generated",
              pdf_gaze.exists() and pdf_gaze.stat().st_size > 4000,
              f"{pdf_gaze.stat().st_size if pdf_gaze.exists() else 0} bytes")
    except Exception as exc:  # noqa: BLE001
        check("escalate-summary: Gaze re-check print PDF generated", False, str(exc))
    page.emulate_media(media="screen")
    page.keyboard.press("Escape")
    wait_until(lambda: attr(page, "#summaryDialog", "open") is None, 4)
    check("escalate-summary: Escape closes the summary dialog", attr(page, "#summaryDialog", "open") is None)
    check_no_overflow(page, "escalate summary")
    check_touch_targets(page, "escalate summary")
    check_no_overflow(page, "escalate compare")
    check_touch_targets(page, "escalate compare")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "15_desktop_dark_gaze_compare.png"), full_page=True)
    audit.assert_clean()
    context.close()

    # ---- 3) Re-check still Low → still-low callout + auto signed repeat avatar ---- #
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "escalate-still-low")
    page.on("dialog", lambda d: d.accept())
    generate_requests: list[str] = []
    page.on("request", lambda req: generate_requests.append(req.url) if req.url.endswith("/api/generate") else None)
    payloads = _still_low_payloads()
    page.route("**/api/translate", lambda route: _stub_translate_route(route, payloads))
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("escalate-still-low: stubbed Medium Glance result", run_clip(page, 0, "Hey, I'm confused"), text_of(page, "#patientCaption"))
    check("escalate-still-low: Medium badge shows 64/100 (relative)",
          attr(page, "#patientConfidence", "data-level") == "medium"
          and "Score 64/100 (relative)" in text_of(page, "#patientConfidence"), text_of(page, "#patientConfidence"))
    check("escalate-still-low: Medium offer title",
          wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 4)
          and text_of(page, "#escalateTitle") == "Want a closer read on this caption?", text_of(page, "#escalateTitle"))
    page.locator("#escalateBtn").click()
    still_low = wait_until(
        lambda: not is_hidden_attr(page, "#compareCard")
        and text_of(page, "#lowTitle") == "Still low confidence after Gaze — please repeat slowly",
        12,
    )
    check("escalate-still-low: still-Low callout title is promoted", bool(still_low), text_of(page, "#lowTitle"))
    check("escalate-still-low: still-Low body mentions the signing avatar",
          "avatar is signing" in text_of(page, "#lowBody"), text_of(page, "#lowBody"))
    check("escalate-still-low: compare card stays visible next to the still-Low callout",
          not is_hidden_attr(page, "#compareCard") and not is_hidden_attr(page, "#lowCallout"))
    check("escalate-still-low: compare delta + More words, lower score note",
          text_of(page, "#compareDelta") == "Re-check: 4 words recovered"
          and text_of(page, "#compareNote").startswith("More words, lower score:"),
          text_of(page, "#compareDelta") + " | " + text_of(page, "#compareNote")[:80])
    check("escalate-still-low: 4 new words highlighted in the Gaze column",
          page.locator("#compareGazeText .cmp__add").count() == 4, str(page.locator("#compareGazeText .cmp__add").count()))
    check("escalate-still-low: Gaze badge Low 58/100 (relative)",
          attr(page, "#compareGazeBadge", "data-level") == "low"
          and "Score 58/100 (relative)" in text_of(page, "#compareGazeBadge"), text_of(page, "#compareGazeBadge"))
    check("escalate-still-low: main caption shows the Gaze sentence with Low badge",
          "Can you help me?" in text_of(page, "#patientCaption")
          and attr(page, "#patientConfidence", "data-level") == "low",
          text_of(page, "#patientCaption") + " | " + text_of(page, "#patientConfidence"))
    check("escalate-still-low: 'Also sign it for the patient' toggle is switched ON automatically",
          page.locator("#repeatSignToggle").is_checked() is True)
    avatar_ready = wait_until(
        lambda: not is_hidden_attr(page, "#repeatSign")
        and is_hidden_attr(page, "#repeatSignBusy")
        and not is_hidden_attr(page, "#repeatSim"),
        10,
    )
    check("escalate-still-low: signed “Please repeat slowly.” avatar plays automatically", bool(avatar_ready),
          f"repeatSign hidden={is_hidden_attr(page, '#repeatSign')} busy={is_hidden_attr(page, '#repeatSignBusy')}")
    check("escalate-still-low: repeat avatar is the simulated signing figure",
          page.locator("#repeatSim svg").count() == 1 and "Simulated avatar" in text_of(page, "#repeatBadge"),
          text_of(page, "#repeatBadge"))
    check("escalate-still-low: /api/generate called exactly once for the signed repeat",
          len(generate_requests) == 1, str(generate_requests))
    check("escalate-still-low: no extra prompt turn is added by the automatic avatar",
          page.locator("#timelineList .timeline__item").count() == 1, str(page.locator("#timelineList .timeline__item").count()))
    still_patient_text = page.locator('#timelineList .timeline__item[data-speaker="patient"]').inner_text()
    check("escalate-still-low: timeline turn shows Low 58 and the Re-checked chip",
          "Score 58/100 (relative)" in still_patient_text and "Re-checked · Gaze ×2.4" in still_patient_text,
          still_patient_text[:220])
    announce_low = page.evaluate(
        """() => {
          const el = document.getElementById('escalateAnnounce');
          if (!el) return null;
          return { text: el.textContent.trim(), hiddenAncestor: !!el.closest('[hidden]'),
                   insideCard: !!el.closest('#escalateCard') };
        }"""
    )
    check("escalate-still-low: still-low state is announced in the global live region",
          bool(announce_low) and not announce_low["hiddenAncestor"] and not announce_low["insideCard"]
          and "Still low confidence after Gaze" in announce_low["text"]
          and "4 words recovered" in announce_low["text"] and "58/100 (Low)" in announce_low["text"],
          json.dumps(announce_low))
    page.wait_for_timeout(250)  # let the .btn background-color transition settle
    tier_low = page.evaluate(
        """() => {
          const r = document.getElementById('repeatBtn');
          const cs = getComputedStyle(r);
          const visible = (el) => { if (!el || el.closest('[hidden]')) return false;
            const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0; };
          return {
            cardHidden: !!document.getElementById('escalateCard').hidden,
            repeatClass: String(r.className), repeatBg: cs.backgroundColor,
            repeatWeight: cs.fontWeight, repeatH: Math.round(r.getBoundingClientRect().height),
            filledRedVisible: ['escalateBtn', 'repeatBtn'].filter((id) => {
              const el = document.getElementById(id);
              return visible(el) && getComputedStyle(el).backgroundColor === 'rgb(143, 29, 23)';
            }).length,
          };
        }"""
    )
    check("escalate-still-low: after Gaze is still Low, Please repeat slowly becomes the only filled red CTA",
          tier_low["cardHidden"] and "btn--warn" in tier_low["repeatClass"]
          and "btn--low-secondary" not in tier_low["repeatClass"]
          and tier_low["repeatBg"] == "rgb(143, 29, 23)" and int(tier_low["repeatWeight"]) >= 800
          and tier_low["repeatH"] >= 56 and tier_low["filledRedVisible"] == 1, json.dumps(tier_low))
    check_no_overflow(page, "escalate still-low")
    check_touch_targets(page, "escalate still-low")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "16_desktop_dark_still_low_repeat.png"), full_page=True)
    audit.assert_clean()
    context.close()

    # ---- 4) Re-check error keeps the first caption and offers a retry ---- #
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "escalate-error")
    page.on("dialog", lambda d: d.accept())

    def route_error(route):
        body = route.request.post_data or ""
        if '"iris.5.gaze"' in body:
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"ok": False, "error": {"code": "signspeak_unavailable", "message": "Sign-Speak is temporarily unavailable. Please try again in a moment."}}),
            )
        else:
            route.continue_()

    page.route("**/api/translate", route_error)
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("escalate-error: clip 4 translates (Low, Glance)", run_clip(page, 3, "phone"), text_of(page, "#patientCaption"))
    caption_before = text_of(page, "#patientCaption")
    wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 4)
    page.locator("#escalateBtn").click()
    errored = wait_until(lambda: "Gaze re-check failed" in text_of(page, "#escalateStatus"), 10)
    check("escalate-error: failure is reported inside the offer card", bool(errored), text_of(page, "#escalateStatus"))
    status_text = text_of(page, "#escalateStatus")
    check("escalate-error: status keeps the first caption and has no double period",
          "The first caption is still shown." in status_text and ".." not in status_text, status_text)
    check("escalate-error: first caption is unchanged",
          text_of(page, "#patientCaption") == caption_before and "phone" in caption_before,
          text_of(page, "#patientCaption"))
    check("escalate-error: first badge stays Low 46/100",
          attr(page, "#patientConfidence", "data-level") == "low"
          and "Score 46/100 (relative)" in text_of(page, "#patientConfidence"), text_of(page, "#patientConfidence"))
    check("escalate-error: compare card stays hidden", is_hidden_attr(page, "#compareCard"))
    check("escalate-error: button offers a retry",
          text_of(page, "#escalateBtn") == "Try Gaze re-check again" and page.locator("#escalateBtn").is_enabled(),
          text_of(page, "#escalateBtn"))
    retry_focus = wait_until(
        lambda: page.evaluate("() => document.activeElement && document.activeElement.id") == "escalateBtn", 2
    )
    check("escalate-error: focus returns to the retry button", bool(retry_focus),
          str(page.evaluate("() => document.activeElement && (document.activeElement.id || document.activeElement.tagName)")))
    check("escalate-error: the retry offer keeps the filled primary CTA",
          "btn--primary" in (attr(page, "#escalateBtn", "class") or ""),
          str(attr(page, "#escalateBtn", "class")))
    check("escalate-error: Please repeat slowly stays a secondary outline button beside the retry offer",
          "btn--low-secondary" in (attr(page, "#repeatBtn", "class") or ""),
          str(attr(page, "#repeatBtn", "class")))
    check("escalate-error: stage error note + busy spinner stay hidden",
          is_hidden_attr(page, "#patientError") and is_hidden_attr(page, "#patientBusy"))
    check("escalate-error: clip buttons are re-enabled for a new capture",
          page.locator("#clipList .clip").first.is_enabled())
    check("escalate-error: timeline still has one patient turn",
          page.locator("#timelineList .timeline__item").count() == 1
          and "Re-checked" not in page.locator("#timelineList").inner_text(),
          str(page.locator("#timelineList .timeline__item").count()))
    check("escalate-error: no uncaught page errors during the failed re-check", len(audit.page_errors) == 0,
          "; ".join(audit.page_errors[:3]))
    context.close()

    # ---- 5) New visit during an in-flight Gaze re-check cancels it cleanly ---- #
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "escalate-new-visit")
    page.on("dialog", lambda d: d.accept())
    pending: list = []

    def route_hold_gaze(route):
        body = route.request.post_data or ""
        if '"iris.5.gaze"' in body:
            pending.append(route)  # release the re-check response only when the test says so
        else:
            route.continue_()

    page.route("**/api/translate", route_hold_gaze)
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("escalate-new-visit: clip 4 translates (Low, Glance)", run_clip(page, 3, "phone"), text_of(page, "#patientCaption"))
    wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 4)
    page.locator("#escalateBtn").click()
    hold_started = wait_until(lambda: len(pending) == 1 and not is_hidden_attr(page, "#patientBusy"), 6)
    check("escalate-new-visit: Gaze re-check is in flight (busy, controls disabled)", bool(hold_started)
          and page.locator("#clipList .clip").first.is_disabled()
          and page.locator("#recordBtn").is_disabled() and page.locator("#uploadBtn").is_disabled(),
          f"pending={len(pending)} busy_hidden={is_hidden_attr(page, '#patientBusy')}")
    page.locator("#newVisitBtn").click()
    wait_until(lambda: page.locator("#timelineList .timeline__item").count() == 0, 5)
    check("escalate-new-visit: New visit during the re-check re-enables the capture controls",
          page.locator("#clipList .clip").first.is_enabled()
          and page.locator("#recordBtn").is_enabled() and page.locator("#uploadBtn").is_enabled()
          and page.locator('#patientStage[data-state="empty"]').count() == 1
          and is_hidden_attr(page, "#escalateCard") and is_hidden_attr(page, "#compareCard")
          and is_hidden_attr(page, "#patientBusy"))
    if pending:
        pending[0].fulfill(status=200, content_type="application/json", body=json.dumps({
            "ok": True, "mode": "demo", "simulated": True, "notice": "DEMO PREVIEW",
            "result": {
                "id": "demo_gaze_late_0001",
                "text": "My phone is dead. I need to charge it before I leave.",
                "confidence": 0.98, "confidence_level": "high",
                "segments": [{"start": 0.3, "end": 3.9, "text": "My phone is dead. I need to charge it before I leave."}],
                "model": "iris.5.gaze", "model_alias": "iris.5.gaze",
                "usage_seconds": 4.0, "processing_ms": 15500, "simulated": True,
                "input": {"kind": "sample", "clip_id": "clip-4"},
            },
        }))
    page.wait_for_timeout(500)
    check("escalate-new-visit: late Gaze response is ignored after New visit",
          page.locator('#patientStage[data-state="empty"]').count() == 1
          and is_hidden_attr(page, "#compareCard") and is_hidden_attr(page, "#escalateCard")
          and page.locator("#timelineList .timeline__item").count() == 0
          and page.locator("#clipList .clip").first.is_enabled(),
          text_of(page, "#patientCaption"))
    check("escalate-new-visit: a new capture works after the cancelled re-check",
          run_clip(page, 0, "Hey, I'm confused"), text_of(page, "#patientCaption"))
    check("escalate-new-visit: no uncaught page errors after the cancelled re-check",
          len(audit.page_errors) == 0, "; ".join(audit.page_errors[:3]))
    audit.assert_clean()
    context.close()

    # ---- 6) A failed new capture must not revive the previous capture's Gaze offer ---- #
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "escalate-stale-offer")
    page.on("dialog", lambda d: d.accept())

    def route_fail_clip1(route):
        body = route.request.post_data or ""
        if '"clip-1"' in body and '"iris.5.glance"' in body:
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"ok": False, "error": {"code": "signspeak_unavailable",
                                                         "message": "Sign-Speak is temporarily unavailable. Please try again in a moment."}}),
            )
        else:
            route.continue_()

    page.route("**/api/translate", route_fail_clip1)
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("escalate-stale-offer: clip 4 translates (Low, Glance)", run_clip(page, 3, "phone"), text_of(page, "#patientCaption"))
    offer_before = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 4)
    check("escalate-stale-offer: clip 4 shows the Gaze offer", bool(offer_before))
    caption_before = text_of(page, "#patientCaption")
    page.locator("#clipList .clip").nth(0).click()
    errored = wait_until(lambda: not is_hidden_attr(page, "#patientError"), 8)
    check("escalate-stale-offer: failed new capture shows the stage error", bool(errored), text_of(page, "#patientErrorText"))
    check("escalate-stale-offer: previous caption is still shown",
          text_of(page, "#patientCaption") == caption_before, text_of(page, "#patientCaption"))
    check("escalate-stale-offer: previous capture's Gaze offer is hidden after the failed capture",
          is_hidden_attr(page, "#escalateCard") and is_hidden_attr(page, "#compareCard"))
    check("escalate-stale-offer: capture controls are re-enabled after the failure",
          page.locator("#clipList .clip").first.is_enabled() and page.locator("#uploadBtn").is_enabled())
    replayed = run_clip(page, 3, "phone")
    reoffer = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 4)
    check("escalate-stale-offer: a successful capture re-binds the offer to the new result", bool(replayed and reoffer),
          text_of(page, "#patientCaption"))
    check("escalate-stale-offer: no uncaught page errors during the failed capture",
          len(audit.page_errors) == 0, "; ".join(audit.page_errors[:3]))
    context.close()

    # ---- 7) Mobile 390x844: Gaze offer + one-column comparison card ---- #
    print("\n=== SMART ESCALATE — MOBILE 390x844 (@2x) ===")
    context = browser.new_context(
        viewport={"width": 390, "height": 844},
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
        color_scheme="dark",
    )
    page = context.new_page()
    audit = Audit(page, "escalate-mobile")
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    page.locator("#clipList .clip").nth(3).tap()
    low_ok = wait_until(
        lambda: page.locator('#patientStage[data-state="result"]').count() == 1
        and "phone" in text_of(page, "#patientCaption").lower(),
        12,
    )
    check("escalate-mobile: tap clip 4 translates (Low, Glance)", bool(low_ok), text_of(page, "#patientCaption"))
    offer_shown = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 5)
    check("escalate-mobile: Low shows the Gaze offer card on a phone", bool(offer_shown))
    check("escalate-mobile: re-check button label is exact",
          text_of(page, "#escalateBtn") == "Re-check with Gaze (higher detail · 2.4×)", text_of(page, "#escalateBtn"))
    mob_tier = page.evaluate(
        """() => ({ e: String(document.getElementById('escalateBtn').className),
                    r: String(document.getElementById('repeatBtn').className) })"""
    )
    check("escalate-mobile: Re-check is the filled primary CTA and repeat is a secondary outline on a phone",
          "btn--primary" in mob_tier["e"] and "btn--low-secondary" in mob_tier["r"], json.dumps(mob_tier))
    mob_fit = page.evaluate(
        """() => { const b = document.getElementById('escalateBtn'); const c = document.getElementById('escalateCard');
                    const l = document.getElementById('escalateBtnLabel');
                    const bb = b.getBoundingClientRect(); const cb = c.getBoundingClientRect();
                    const lb = l.getBoundingClientRect();
                    return { right: Math.round(bb.right), cardRight: Math.round(cb.right),
                             labelRight: Math.round(lb.right), bw: Math.round(bb.width),
                             bh: Math.round(bb.height), scrollW: b.scrollWidth, clientW: b.clientWidth }; }"""
    )
    check("escalate-mobile: the primary Gaze button wraps inside the offer card without clipping its label",
          mob_fit["right"] <= mob_fit["cardRight"] + 1 and mob_fit["labelRight"] <= mob_fit["cardRight"] + 1
          and mob_fit["scrollW"] <= mob_fit["clientW"] + 1 and mob_fit["bh"] >= 44, json.dumps(mob_fit))
    check_no_overflow(page, "mobile escalate offer")
    check_touch_targets(page, "mobile escalate offer")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "17a_mobile_dark_escalate_offer.png"), full_page=True)
    page.locator("#escalateBtn").tap()
    compare_shown = wait_until(
        lambda: not is_hidden_attr(page, "#compareCard") and is_hidden_attr(page, "#escalateCard"), 10
    )
    check("escalate-mobile: Gaze re-check shows the comparison card and hides the offer", bool(compare_shown))
    cols = page.evaluate(
        """() => { const a = document.querySelector('#compareGlance').getBoundingClientRect();
                    const b = document.querySelector('#compareGaze').getBoundingClientRect();
                    return { stacked: b.top >= a.bottom - 2, sameLeft: Math.abs(a.left - b.left) <= 2,
                             aW: Math.round(a.width), bW: Math.round(b.width) }; }"""
    )
    check("escalate-mobile: comparison stacks in one column", cols["stacked"] and cols["sameLeft"], json.dumps(cols))
    check("escalate-mobile: delta reports recovered words",
          "recovered 2 words" in text_of(page, "#compareDelta"), text_of(page, "#compareDelta"))
    check("escalate-mobile: Gaze badge shows High 98/100 (relative)",
          attr(page, "#compareGazeBadge", "data-level") == "high"
          and "Score 98/100 (relative)" in text_of(page, "#compareGazeBadge"), text_of(page, "#compareGazeBadge"))
    check("escalate-mobile: main caption updates to the Gaze result (High 98)",
          "before I leave." in text_of(page, "#patientCaption")
          and attr(page, "#patientConfidence", "data-level") == "high", text_of(page, "#patientCaption"))
    mob_ann = page.evaluate(
        "() => document.getElementById('escalateAnnounce') ? document.getElementById('escalateAnnounce').textContent.trim() : ''"
    )
    check("escalate-mobile: completion is announced in the global live region on a phone",
          "Gaze re-check finished" in mob_ann and "98/100 (High)" in mob_ann, mob_ann)
    check_no_overflow(page, "mobile escalate compare")
    check_touch_targets(page, "mobile escalate compare")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "17b_mobile_dark_gaze_compare.png"), full_page=True)
    audit.assert_clean()
    context.close()


# Smart Escalate — tablet portrait 834x1112
def run_smart_escalate_tablet(browser, base_url: str) -> None:
    print("\n=== SMART ESCALATE — TABLET PORTRAIT 834x1112 ===")
    # 1) clip-4 Low → offer → Gaze compare (two columns) + live-region announcement + summary badge
    context = browser.new_context(
        viewport={"width": 834, "height": 1112}, has_touch=True, is_mobile=False, color_scheme="dark"
    )
    page = context.new_page()
    audit = Audit(page, "escalate-tablet")
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    page.locator("#clipList .clip").nth(3).tap()
    low_ok = wait_until(
        lambda: page.locator('#patientStage[data-state="result"]').count() == 1
        and "phone" in text_of(page, "#patientCaption").lower(),
        12,
    )
    check("escalate-tablet: tap clip 4 translates (Low, Glance)", bool(low_ok), text_of(page, "#patientCaption"))
    offer_shown = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 5)
    check("escalate-tablet: Low shows the Gaze offer card on tablet portrait", bool(offer_shown))
    check("escalate-tablet: re-check button label is exact",
          text_of(page, "#escalateBtn") == "Re-check with Gaze (higher detail · 2.4×)", text_of(page, "#escalateBtn"))
    page.wait_for_timeout(250)  # let the .btn background-color transition settle
    tab_tier = page.evaluate(
        """() => {
          const e = document.getElementById('escalateBtn'); const r = document.getElementById('repeatBtn');
          const es = getComputedStyle(e); const rs = getComputedStyle(r);
          const eb = e.getBoundingClientRect(); const rb = r.getBoundingClientRect();
          return { eClass: String(e.className), rClass: String(r.className),
                   eBg: es.backgroundColor, rBg: rs.backgroundColor,
                   eH: Math.round(eb.height), rH: Math.round(rb.height),
                   eW: Math.round(eb.width), rW: Math.round(rb.width) };
        }"""
    )
    check("escalate-tablet: Re-check is the filled primary CTA and repeat is a secondary outline",
          "btn--primary" in tab_tier["eClass"] and tab_tier["eBg"] == "rgb(255, 214, 10)"
          and "btn--low-secondary" in tab_tier["rClass"] and tab_tier["rBg"] == "rgba(0, 0, 0, 0)"
          and tab_tier["eH"] >= 56 and tab_tier["rH"] >= 44, json.dumps(tab_tier))
    tab_fit = page.evaluate(
        """() => { const b = document.getElementById('escalateBtn'); const c = document.getElementById('escalateCard');
                    const l = document.getElementById('escalateBtnLabel');
                    const bb = b.getBoundingClientRect(); const cb = c.getBoundingClientRect();
                    const lb = l.getBoundingClientRect();
                    return { right: Math.round(bb.right), cardRight: Math.round(cb.right),
                             labelRight: Math.round(lb.right), scrollW: b.scrollWidth, clientW: b.clientWidth }; }"""
    )
    check("escalate-tablet: the primary Gaze button fits inside the offer card",
          tab_fit["right"] <= tab_fit["cardRight"] + 1 and tab_fit["labelRight"] <= tab_fit["cardRight"] + 1
          and tab_fit["scrollW"] <= tab_fit["clientW"] + 1, json.dumps(tab_fit))
    check_no_overflow(page, "tablet escalate offer")
    check_touch_targets(page, "tablet escalate offer")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "18a_tablet_portrait_dark_escalate_offer.png"), full_page=True)

    page.locator("#escalateBtn").tap()
    compare_shown = wait_until(
        lambda: not is_hidden_attr(page, "#compareCard") and is_hidden_attr(page, "#escalateCard"), 10
    )
    check("escalate-tablet: Gaze re-check shows the comparison card and hides the offer", bool(compare_shown))
    cols = page.evaluate(
        """() => { const a = document.querySelector('#compareGlance').getBoundingClientRect();
                    const b = document.querySelector('#compareGaze').getBoundingClientRect();
                    return { sameRow: Math.abs(a.top - b.top) <= 2, right: b.left > a.left,
                             aW: Math.round(a.width), bW: Math.round(b.width) }; }"""
    )
    check("escalate-tablet: comparison is two columns at 834px", cols["sameRow"] and cols["right"], json.dumps(cols))
    check("escalate-tablet: delta reports recovered words",
          "recovered 2 words" in text_of(page, "#compareDelta"), text_of(page, "#compareDelta"))
    check("escalate-tablet: Gaze badge shows High 98/100 (relative)",
          attr(page, "#compareGazeBadge", "data-level") == "high"
          and "Score 98/100 (relative)" in text_of(page, "#compareGazeBadge"), text_of(page, "#compareGazeBadge"))
    check("escalate-tablet: both job ids are visible in the comparison",
          text_of(page, "#compareGlanceJob").startswith("Job demo_tr_")
          and text_of(page, "#compareGazeJob").startswith("Job demo_gaze_"),
          text_of(page, "#compareGlanceJob") + " | " + text_of(page, "#compareGazeJob"))
    check("escalate-tablet: main caption updates to the Gaze result (High 98)",
          "before I leave." in text_of(page, "#patientCaption")
          and attr(page, "#patientConfidence", "data-level") == "high", text_of(page, "#patientCaption"))
    tab_ann = page.evaluate(
        """() => { const el = document.getElementById('escalateAnnounce');
                    return el ? { text: el.textContent.trim(), hiddenAncestor: !!el.closest('[hidden]') } : null; }"""
    )
    check("escalate-tablet: completion is announced in the global live region",
          bool(tab_ann) and not tab_ann["hiddenAncestor"]
          and "Gaze re-check finished" in tab_ann["text"] and "98/100 (High)" in tab_ann["text"],
          str(tab_ann))
    check_no_overflow(page, "tablet escalate compare")
    check_touch_targets(page, "tablet escalate compare")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "18b_tablet_portrait_dark_gaze_compare.png"), full_page=True)

    page.locator("#summaryBtn").tap()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is not None, 6)
    wait_until(lambda: page.locator("#summaryTimeline li").count() == 1, 4)
    tab_badge = text_of(page, "#summaryTimeline .t-esc")
    tab_jobs = [t.strip() for t in page.locator("#summaryTimeline .t-job").all_inner_texts()]
    check("escalate-tablet: summary on tablet shows the Gaze badge + both job ids",
          tab_badge == "Double-checked with Gaze (×2.4)" and len(tab_jobs) == 2
          and tab_jobs[0].startswith("Glance job demo_tr_") and tab_jobs[1].startswith("Gaze job demo_gaze_"),
          f"{tab_badge} | {tab_jobs}")
    box = page.evaluate(
        """() => { const d = document.querySelector('#summaryDialog').getBoundingClientRect();
                    const c = document.querySelector('.sheet__card');
                    return { w: Math.round(d.width), vw: window.innerWidth,
                             cardScrollW: c.scrollWidth, cardClientW: c.clientWidth }; }"""
    )
    check("escalate-tablet: summary dialog fits the tablet viewport without horizontal scroll",
          box["w"] <= 834 and box["cardScrollW"] <= box["cardClientW"] + 1, json.dumps(box))
    page.locator("#summaryCloseBtn").tap()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is None, 4)
    audit.assert_clean()
    context.close()

    # 2) Tablet portrait still-low (stubbed Medium → Low): promoted callout + auto avatar + single red CTA
    context = browser.new_context(
        viewport={"width": 834, "height": 1112}, has_touch=True, is_mobile=False, color_scheme="dark"
    )
    page = context.new_page()
    audit = Audit(page, "escalate-tablet-still-low")
    page.on("dialog", lambda d: d.accept())
    payloads = _still_low_payloads()
    page.route("**/api/translate", lambda route: _stub_translate_route(route, payloads))
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    page.locator("#clipList .clip").nth(0).tap()
    med_ok = wait_until(
        lambda: page.locator('#patientStage[data-state="result"]').count() == 1
        and "Hey, I'm confused." in text_of(page, "#patientCaption"), 12
    )
    check("escalate-tablet-still-low: stubbed Medium Glance result", bool(med_ok), text_of(page, "#patientCaption"))
    offer_med = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 4)
    check("escalate-tablet-still-low: Medium offer title",
          bool(offer_med) and text_of(page, "#escalateTitle") == "Want a closer read on this caption?",
          text_of(page, "#escalateTitle"))
    page.locator("#escalateBtn").tap()
    still_low = wait_until(
        lambda: not is_hidden_attr(page, "#compareCard")
        and text_of(page, "#lowTitle") == "Still low confidence after Gaze — please repeat slowly", 12
    )
    check("escalate-tablet-still-low: still-Low callout title is promoted", bool(still_low), text_of(page, "#lowTitle"))
    check("escalate-tablet-still-low: 'Also sign it for the patient' toggle auto-ON",
          page.locator("#repeatSignToggle").is_checked() is True)
    avatar_ready = wait_until(
        lambda: not is_hidden_attr(page, "#repeatSign") and is_hidden_attr(page, "#repeatSignBusy")
        and not is_hidden_attr(page, "#repeatSim"), 10
    )
    check("escalate-tablet-still-low: signed “Please repeat slowly.” avatar plays automatically", bool(avatar_ready),
          f"repeatSign hidden={is_hidden_attr(page, '#repeatSign')} busy={is_hidden_attr(page, '#repeatSignBusy')}")
    tab_ann_low = page.evaluate(
        """() => { const el = document.getElementById('escalateAnnounce');
                    return el ? { text: el.textContent.trim(), hiddenAncestor: !!el.closest('[hidden]') } : null; }"""
    )
    check("escalate-tablet-still-low: still-low is announced in the global live region",
          bool(tab_ann_low) and not tab_ann_low["hiddenAncestor"]
          and "Still low confidence after Gaze" in tab_ann_low["text"]
          and "4 words recovered" in tab_ann_low["text"] and "58/100 (Low)" in tab_ann_low["text"],
          str(tab_ann_low))
    page.wait_for_timeout(250)  # let the .btn background-color transition settle
    tab_low_tier = page.evaluate(
        """() => { const r = document.getElementById('repeatBtn'); const c = getComputedStyle(r);
                    return { cardHidden: !!document.getElementById('escalateCard').hidden,
                             rClass: String(r.className), rBg: c.backgroundColor,
                             rH: Math.round(r.getBoundingClientRect().height) }; }"""
    )
    check("escalate-tablet-still-low: Please repeat slowly is the single filled red CTA",
          tab_low_tier["cardHidden"] and "btn--warn" in tab_low_tier["rClass"]
          and tab_low_tier["rBg"] == "rgb(143, 29, 23)" and tab_low_tier["rH"] >= 56, json.dumps(tab_low_tier))
    check_no_overflow(page, "tablet escalate still-low")
    check_touch_targets(page, "tablet escalate still-low")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "18c_tablet_portrait_dark_still_low_repeat.png"), full_page=True)
    audit.assert_clean()
    context.close()


# Tablet
def run_tablet(browser, base_url: str) -> None:
    print("\n=== TABLET ===")
    # Portrait 834x1112
    context = browser.new_context(viewport={"width": 834, "height": 1112}, has_touch=True, is_mobile=False, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "tablet-portrait")
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check_no_overflow(page, "tablet portrait home")
    single = page.evaluate(
        """() => { const p = document.querySelector('.panel--patient').getBoundingClientRect();
                   const s = document.querySelector('.panel--staff').getBoundingClientRect();
                   return s.top > p.bottom - 2; }"""
    )
    check("tablet portrait: panels stack in one column", bool(single))
    check("tablet portrait: sticky mirror bar is visible",
          page.evaluate("getComputedStyle(document.getElementById('mirrorBar')).display") != "none")
    check("tablet portrait: clip translates", run_clip(page, 0, "Hey, I'm confused"), text_of(page, "#patientCaption"))
    page.locator('.phrase[data-phrase="take-with-food"]').tap()
    check("tablet portrait: tap quick phrase -> avatar reply", wait_staff_text(page, "Take one tablet with food"), text_of(page, "#staffCaption"))
    check("tablet portrait: mirror bar shows the staff reply caption",
          "staff reply" in text_of(page, "#mirrorLabel").lower()
          and "Take one tablet with food" in text_of(page, "#mirrorCaption"),
          text_of(page, "#mirrorLabel") + " | " + text_of(page, "#mirrorCaption"))
    page.locator('.phrase[data-phrase="allergy-check"]').tap()
    check("tablet portrait: second phrase", wait_staff_text(page, "allergies"), text_of(page, "#staffCaption"))
    check("tablet portrait: mirror bar follows the latest staff reply",
          "allergies to medicine" in text_of(page, "#mirrorCaption"), text_of(page, "#mirrorCaption"))
    # sticky behaviour: scroll to the bottom of the page and the mirror stays pinned near the top
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_timeout(250)
    mirror_pin = page.evaluate(
        "() => { const r = document.getElementById('mirrorBar').getBoundingClientRect();"
        " const t = document.querySelector('.topbar').getBoundingClientRect();"
        " return { top: Math.round(r.top), topbarBottom: Math.round(t.bottom), scrollY: Math.round(window.scrollY) }; }"
    )
    check("tablet portrait: mirror bar stays pinned while scrolled to the staff panel",
          mirror_pin["scrollY"] > 200 and -2 <= mirror_pin["top"] <= mirror_pin["topbarBottom"] + 20,
          json.dumps(mirror_pin))
    page.locator("#jumpPatientBtn").click()
    jumped = wait_until(
        lambda: 0 <= page.evaluate("Math.round(document.querySelector('.panel--patient').getBoundingClientRect().top)") <= 420,
        5,
    )
    check("tablet portrait: mirror jump button scrolls back to the patient panel", bool(jumped),
          str(page.evaluate("Math.round(document.querySelector('.panel--patient').getBoundingClientRect().top)")))
    page.locator("#jumpStaffBtn").click()
    jumped_staff = wait_until(
        lambda: 0 <= page.evaluate("Math.round(document.querySelector('.panel--staff').getBoundingClientRect().top)") <= 420,
        5,
    )
    check("tablet portrait: mirror jump button scrolls to the staff panel", bool(jumped_staff),
          str(page.evaluate("Math.round(document.querySelector('.panel--staff').getBoundingClientRect().top)")))
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(150)
    check_no_overflow(page, "tablet portrait flow")
    check_touch_targets(page, "tablet portrait")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "09_tablet_portrait_dark_flow.png"), full_page=True)
    audit.assert_clean()
    context.close()

    # Landscape 1194x834
    context = browser.new_context(viewport={"width": 1194, "height": 834}, has_touch=True, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "tablet-landscape")
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    two_col = page.evaluate(
        """() => { const p = document.querySelector('.panel--patient').getBoundingClientRect();
                   const s = document.querySelector('.panel--staff').getBoundingClientRect();
                   return { sameRow: Math.abs(p.top - s.top) <= 2, right: s.left > p.left, patientH: Math.round(p.height), staffH: Math.round(s.height) }; }"""
    )
    check("tablet landscape: two-column layout", two_col["sameRow"] and two_col["right"], json.dumps(two_col))
    check("tablet landscape: clip translates", run_clip(page, 2, "How are you"), text_of(page, "#patientCaption"))
    page.locator('.phrase[data-phrase="next-appointment"]').tap()
    check("tablet landscape: staff reply", wait_staff_text(page, "Monday at 10 AM"), text_of(page, "#staffCaption"))
    check_no_overflow(page, "tablet landscape flow")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "10_tablet_landscape_dark_flow.png"), full_page=True)
    audit.assert_clean()
    context.close()


# Mobile
def run_mobile(browser, base_url: str) -> None:
    print("\n=== MOBILE 390x844 (@2x) ===")
    context = browser.new_context(
        viewport={"width": 390, "height": 844},
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
        color_scheme="dark",
    )
    page = context.new_page()
    audit = Audit(page, "mobile")
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    page.wait_for_timeout(200)
    check_no_overflow(page, "mobile home")
    check_touch_targets(page, "mobile home")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "11_mobile_dark_home.png"), full_page=True)

    page.locator("#clipList .clip").nth(1).tap()
    check("mobile: tap clip 2 translates", bool(wait_until(
        lambda: page.locator('#patientStage[data-state="result"]').count() == 1
        and "hungry" in text_of(page, "#patientCaption").lower(), 12)), text_of(page, "#patientCaption"))
    check("mobile: caption readable size (>= 27px)",
          float(page.locator("#patientCaption").evaluate("e => parseFloat(getComputedStyle(e).fontSize)")) >= 27)
    page.locator('.phrase[data-phrase="take-with-food"]').tap()
    check("mobile: tap quick phrase -> avatar reply", wait_staff_text(page, "Take one tablet with food"), text_of(page, "#staffCaption"))
    check("mobile: sticky mirror bar shows the latest staff reply",
          "Take one tablet with food" in text_of(page, "#mirrorCaption")
          and "staff reply" in text_of(page, "#mirrorLabel").lower(),
          text_of(page, "#mirrorLabel") + " | " + text_of(page, "#mirrorCaption"))
    check_no_overflow(page, "mobile flow")
    check_touch_targets(page, "mobile flow")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "12_mobile_dark_flow.png"), full_page=True)

    page.locator("#summaryBtn").click()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is not None, 6)
    page.wait_for_timeout(250)
    dialog_box = page.evaluate(
        "() => { const d = document.querySelector('#summaryDialog').getBoundingClientRect();"
        " const c = document.querySelector('.sheet__card');"
        " return { w: Math.round(d.width), h: Math.round(d.height), vw: window.innerWidth, vh: window.innerHeight,"
        " cardScrollW: c.scrollWidth, cardClientW: c.clientWidth }; }"
    )
    check("mobile: summary dialog fits viewport without horizontal scroll",
          dialog_box["w"] <= 390 and dialog_box["cardScrollW"] <= dialog_box["cardClientW"] + 1, json.dumps(dialog_box))
    check("mobile: summary has timeline + checklist items",
          page.locator("#summaryTimeline li").count() == 2 and page.locator("#summaryChecklist li").count() >= 3,
          f"timeline={page.locator('#summaryTimeline li').count()} checklist={page.locator('#summaryChecklist li').count()}")

    # ---- Mobile summary layout: compact footer, scrollable body, bottom cushion ---- #
    geom_js = r"""() => {
      const r = (el) => { const b = el.getBoundingClientRect();
        return { top: Math.round(b.top), bottom: Math.round(b.bottom), h: Math.round(b.height), w: Math.round(b.width) }; };
      const body = document.querySelector('.sheet__body');
      const foot = document.querySelector('.sheet__foot');
      const card = document.querySelector('.sheet__card');
      const head = document.querySelector('.sheet__head');
      const items = [...document.querySelectorAll('#summaryChecklist li')];
      const last = items[items.length - 1];
      const cs = getComputedStyle(body);
      const bs = document.querySelector('.sheet__actions');
      return {
        vh: window.innerHeight, vw: window.innerWidth,
        card: r(card), head: r(head), body: r(body), foot: r(foot),
        footerPosition: getComputedStyle(foot).position,
        bodyOverflowY: cs.overflowY,
        bodyPadBottom: parseFloat(cs.paddingBottom),
        bodyClientH: body.clientHeight, bodyScrollH: body.scrollHeight, bodyScrollTop: body.scrollTop,
        lastItem: last ? r(last) : null,
        lastText: last ? last.innerText.replace(/\s+/g, ' ').slice(0, 48) : null,
        actionBtnHeights: [...document.querySelectorAll('.sheet__actions .btn')].map(b => Math.round(b.getBoundingClientRect().height)),
        actionRows: new Set([...document.querySelectorAll('.sheet__actions .btn')].map(b => Math.round(b.getBoundingClientRect().top))).size,
        actionsW: Math.round(bs.getBoundingClientRect().width), actionsScrollW: bs.scrollWidth,
      };
    }"""
    geom = page.evaluate(geom_js)
    check("mobile: summary footer sits below the scrolling body (no overlay)",
          geom["footerPosition"] == "static"
          and geom["foot"]["top"] >= geom["body"]["bottom"] - 1
          and geom["head"]["bottom"] <= geom["body"]["top"] + 1,
          json.dumps({k: geom[k] for k in ("footerPosition", "head", "body", "foot")}))
    check("mobile: summary footer is compact (<= 150px)",
          geom["foot"]["h"] <= 150, str(geom["foot"]["h"]))
    check("mobile: summary action buttons fit one row at >= 44px tall",
          geom["actionRows"] == 1 and all(h >= 44 for h in geom["actionBtnHeights"])
          and geom["actionsScrollW"] <= geom["actionsW"] + 1,
          json.dumps({k: geom[k] for k in ("actionRows", "actionBtnHeights", "actionsW", "actionsScrollW")}))
    check("mobile: summary body is the scroll container with >= 24px bottom cushion",
          geom["bodyOverflowY"] in ("auto", "scroll")
          and geom["bodyPadBottom"] >= 24
          and geom["bodyScrollH"] > geom["bodyClientH"],
          json.dumps({k: geom[k] for k in ("bodyOverflowY", "bodyPadBottom", "bodyClientH", "bodyScrollH")}))
    check("mobile: summary sheet uses nearly the full viewport height",
          geom["card"]["top"] <= 12 and geom["vh"] - geom["card"]["bottom"] <= 12,
          json.dumps({k: geom[k] for k in ("card", "vh")}))
    page.screenshot(path=str(SHOTS / "13b_mobile_dark_summary_top.png"))

    # scroll the summary body to the bottom and confirm the last checklist item clears the footer
    page.evaluate("() => { const b = document.querySelector('.sheet__body'); b.scrollTop = b.scrollHeight; }")
    page.wait_for_timeout(300)
    geom_bottom = page.evaluate(geom_js)
    check("mobile: summary body scrolls to the end of the checklist",
          geom_bottom["bodyScrollTop"] > 0
          and geom_bottom["bodyScrollTop"] + geom_bottom["bodyClientH"] >= geom_bottom["bodyScrollH"] - 1,
          json.dumps({k: geom_bottom[k] for k in ("bodyScrollTop", "bodyClientH", "bodyScrollH")}))
    check("mobile: last checklist item clears the footer with a bottom cushion (>= 20px)",
          bool(geom_bottom["lastItem"])
          and geom_bottom["lastItem"]["top"] >= geom_bottom["body"]["top"]
          and geom_bottom["lastItem"]["bottom"] <= geom_bottom["body"]["bottom"] - 20
          and geom_bottom["lastItem"]["bottom"] <= geom_bottom["foot"]["top"] - 20,
          json.dumps({k: geom_bottom[k] for k in ("lastItem", "lastText", "body", "foot")}))
    check("mobile: scrolled summary shows the full checklist heading + all items above the footer",
          page.locator("#summaryChecklist li").last.is_visible()
          and "ask if the patient has questions" in text_of(page, "#summaryChecklist").lower(),
          text_of(page, "#summaryChecklist")[-120:])
    check_touch_targets(page, "mobile summary scrolled")
    page.screenshot(path=str(SHOTS / "13_mobile_dark_summary.png"))
    page.locator("#summaryCloseBtn").tap()
    wait_until(lambda: attr(page, "#summaryDialog", "open") is None, 4)
    check("mobile: summary closes", attr(page, "#summaryDialog", "open") is None)

    audit.assert_clean()
    context.close()


def run_trust_and_resilience(browser, base_url: str) -> None:
    """Wait copy, wording, offline banner, one-tap retry and the leave guard.

    Live-mode wait copy is exercised against a stubbed /api/config: the recorded
    live ranges, the "signing avatar" wording, and the model note after a Gaze
    re-check. The resilience group covers the offline banner, one-tap Try again
    after a network error and an HTTP 500, and the beforeunload guard that
    protects a visit in this tab.
    """
    print("\n=== TRUST & TIMING (live copy via stubbed /api/config) ===")
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    page.on("dialog", lambda d: d.accept())
    pending: list = []

    def live_cfg(route):
        resp = route.fetch()
        data = resp.json()
        data.update({
            "live": True, "demo": False, "mode": "live", "badge": "LIVE · Sign-Speak",
            "notice": "LIVE — requests go to the Sign-Speak API (config stubbed by QA for the copy check).",
            "key_configured": True,
        })
        route.fulfill(status=200, content_type="application/json", body=json.dumps(data))

    def hold_translate(route):
        if route.request.url.endswith("/api/translate"):
            pending.append(route)
        else:
            route.continue_()

    page.route("**/api/config", live_cfg)
    page.route("**/api/translate", hold_translate)
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("live-copy: stubbed live config turns the mode badge live",
          text_of(page, "#modeBadgeText").upper() == "LIVE · SIGN-SPEAK", text_of(page, "#modeBadgeText"))
    pending.clear()
    page.locator("#clipList .clip").nth(3).click()
    held = wait_until(lambda: len(pending) == 1 and not is_hidden_attr(page, "#patientBusy"), 6)
    eta_text = text_of(page, "#patientBusyEta")
    check("live-copy: first-translation busy shows the live wait range",
          bool(held) and "15–25 s in our live tests" in eta_text and "Usually" in eta_text, eta_text)
    check("live-copy: busy state shows only the measured wait range",
          "12–15" not in eta_text and "12–15" not in text_of(page, "#patientBusySub"),
          eta_text + " | " + text_of(page, "#patientBusySub"))
    pending.pop(0).continue_()
    offer_shown = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 6)
    offer_status = text_of(page, "#escalateStatus")
    check("live-copy: Gaze offer states the one-tap-once rule and the live wait range",
          bool(offer_shown) and "One tap, once per capture" in offer_status
          and "about 15–25 s in our live tests" in offer_status
          and "first caption stays on screen" in offer_status, offer_status)
    check("live-copy: Gaze offer shows only the measured wait range",
          "12–15" not in offer_status, offer_status)
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "20_desktop_dark_livecopy_offer_stub.png"), full_page=True)
    page.locator("#escalateBtn").click()
    busy_held = wait_until(lambda: len(pending) == 1 and "Re-checking with Gaze" in text_of(page, "#escalateStatus"), 6)
    busy_status = text_of(page, "#escalateStatus")
    check("live-copy: Gaze busy status carries the live wait range",
          bool(busy_held) and "about 15–25 s in our live tests" in busy_status
          and "first caption stays on screen" in busy_status, busy_status)
    check("live-copy: Gaze busy box shows the separate ETA line",
          "Usually about 15–25 s in our live tests." == text_of(page, "#patientBusyEta"), text_of(page, "#patientBusyEta"))
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(150)
    page.screenshot(path=str(SHOTS / "21_desktop_dark_livecopy_gaze_busy_stub.png"), full_page=True)
    pending.pop(0).continue_()
    done = wait_until(lambda: not is_hidden_attr(page, "#compareCard"), 8)
    check("live-copy: Gaze re-check completes on the stubbed live config", bool(done))
    note = text_of(page, "#modelNote")
    check("model-note: after a Gaze re-check the note explains the selector",
          "This caption used Gaze" in note and "next capture starts on Glance" in note, note)
    page.locator("#newVisitBtn").click()
    wait_until(lambda: "credits/min" in text_of(page, "#modelNote"), 4)
    check("model-note: New visit restores the default model note",
          "credits/min" in text_of(page, "#modelNote") and "This caption used" not in text_of(page, "#modelNote"),
          text_of(page, "#modelNote"))
    context.close()

    print("\n=== DEMO COPY + WORDING ===")
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("wording: staff panel says 'signing avatar'",
          "English → signing avatar reply with patient caption" in text_of(page, ".panel--staff .panel__sub")
          and "ASL avatar" not in page.locator("body").inner_text(),
          text_of(page, ".panel--staff .panel__sub"))
    page.locator("#clipList .clip").nth(3).click()
    wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 6)
    demo_offer = text_of(page, "#escalateStatus")
    check("demo-copy: Gaze offer says DEMO PREVIEW simulates the re-check (no live seconds)",
          "DEMO PREVIEW simulates the re-check" in demo_offer and "15–25 s" not in demo_offer
          and "12–15" not in demo_offer, demo_offer)
    check("demo-copy: Gaze offer keeps the one-tap-once rule",
          "One tap, once per capture" in demo_offer and "first caption stays on screen" in demo_offer, demo_offer)
    context.close()

    print("\n=== OFFLINE BANNER + ONE-TAP RETRY ===")
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    page.on("dialog", lambda d: d.accept())
    page_errors: list = []
    page.on("pageerror", lambda e: page_errors.append(str(e)))
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("offline: banner is hidden while online", is_hidden_attr(page, "#offlineNotice"))
    context.set_offline(True)
    shown = wait_until(lambda: not is_hidden_attr(page, "#offlineNotice"), 4)
    check("offline: banner appears when the browser goes offline", bool(shown), text_of(page, "#offlineNoticeText"))
    check("offline: banner is role=alert and explains the visit stays in this tab",
          attr(page, "#offlineNotice", "role") == "alert" and "stays in this browser tab" in text_of(page, "#offlineNoticeText"),
          text_of(page, "#offlineNoticeText"))
    check("offline: mode badge switches to OFFLINE", text_of(page, "#modeBadgeText").upper() == "OFFLINE",
          text_of(page, "#modeBadgeText"))
    page.locator("#clipList .clip").nth(0).click()
    err_shown = wait_until(lambda: not is_hidden_attr(page, "#patientError"), 5)
    check("retry: a failed request shows the error note + one-tap Try again",
          bool(err_shown) and not is_hidden_attr(page, "#patientRetryBtn") and text_of(page, "#patientRetryBtn") == "Try again",
          text_of(page, "#patientErrorText"))
    check("retry: error note explains the server is unreachable",
          "Could not reach the SignCounter server" in text_of(page, "#patientErrorText"), text_of(page, "#patientErrorText"))
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "22_desktop_dark_offline_banner.png"), full_page=True)
    context.set_offline(False)
    back = wait_until(lambda: is_hidden_attr(page, "#offlineNotice"), 4)
    check("offline: banner clears when the connection returns", bool(back))
    check("offline: mode badge returns to DEMO PREVIEW", text_of(page, "#modeBadgeText") == "DEMO PREVIEW",
          text_of(page, "#modeBadgeText"))
    check("offline: a Back online toast confirms recovery", "Back online" in text_of(page, "#toast"), text_of(page, "#toast"))
    page.locator("#patientRetryBtn").click()
    recovered = wait_until(
        lambda: page.locator('#patientStage[data-state="result"]').count() == 1
        and "confused" in text_of(page, "#patientCaption").lower(), 8)
    check("retry: Try again re-runs the same capture and shows the caption", bool(recovered), text_of(page, "#patientCaption"))
    check("retry: error note and Try again hide after success",
          is_hidden_attr(page, "#patientError") and is_hidden_attr(page, "#patientRetryBtn"))
    check("retry: the retried capture is logged once in the timeline",
          page.locator("#timelineList .timeline__item").count() == 1
          and text_of(page, "#turnCount") == "1", str(page.locator("#timelineList .timeline__item").count()))
    # HTTP 500 (server answered) → same one-tap retry path
    fail_once = {"on": True}

    def route_500(route):
        body = route.request.post_data or ""
        if fail_once["on"] and '"clip-2"' in body:
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"ok": False, "error": {"code": "signspeak_unavailable",
                                                                   "message": "Sign-Speak is temporarily unavailable. Please try again in a moment."}}))
        else:
            route.continue_()

    page.route("**/api/translate", route_500)
    page.locator("#clipList .clip").nth(1).click()
    err500 = wait_until(lambda: not is_hidden_attr(page, "#patientError")
                        and not is_hidden_attr(page, "#patientRetryBtn"), 6)
    check("retry: an HTTP 500 capture offers Try again and keeps the previous caption",
          bool(err500) and "confused" in text_of(page, "#patientCaption").lower()
          and is_hidden_attr(page, "#offlineNotice"), text_of(page, "#patientErrorText"))
    fail_once["on"] = False
    page.locator("#patientRetryBtn").click()
    recovered2 = wait_until(
        lambda: "hungry" in text_of(page, "#patientCaption").lower(), 8)
    check("retry: Try again succeeds after the server recovers", bool(recovered2), text_of(page, "#patientCaption"))
    page.unroute("**/api/translate")
    check("resilience: no uncaught page errors during offline / retry flows", len(page_errors) == 0,
          "; ".join(page_errors[:3]))
    context.close()

    print("\n=== BEFOREUNLOAD GUARD ===")
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    seen_dialogs: list = []

    def on_dialog(d):
        seen_dialogs.append(d.type)
        d.accept()

    page.on("dialog", on_dialog)
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    seen_dialogs.clear()
    page.reload(wait_until="load")
    check("leave-guard: an empty visit reloads without a beforeunload prompt",
          "beforeunload" not in seen_dialogs, str(seen_dialogs))
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("leave-guard: clip 1 translates before the guard test", run_clip(page, 0, "confused"), text_of(page, "#patientCaption"))
    seen_dialogs.clear()
    page.reload(wait_until="load")
    check("leave-guard: reloading with a turn in this tab raises the beforeunload guard",
          "beforeunload" in seen_dialogs, str(seen_dialogs))
    context.close()

    print("\n=== MOBILE 390x844 (@2x) OFFLINE + RETRY ===")
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True,
        color_scheme="dark",
    )
    page = context.new_page()
    page.on("dialog", lambda d: d.accept())
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    context.set_offline(True)
    mob_shown = wait_until(lambda: not is_hidden_attr(page, "#offlineNotice"), 4)
    check("mobile resilience: offline banner shows on a phone", bool(mob_shown), text_of(page, "#offlineNoticeText"))
    check_no_overflow(page, "mobile resilience offline banner")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "23_mobile_dark_offline_banner.png"), full_page=True)
    page.locator("#clipList .clip").nth(0).tap()
    mob_err = wait_until(lambda: not is_hidden_attr(page, "#patientError")
                         and not is_hidden_attr(page, "#patientRetryBtn"), 5)
    check("mobile resilience: failed capture shows the error note with Try again on a phone", bool(mob_err),
          text_of(page, "#patientErrorText"))
    check_no_overflow(page, "mobile resilience error retry")
    check_touch_targets(page, "mobile resilience offline retry")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "24_mobile_dark_offline_retry.png"), full_page=True)
    context.set_offline(False)
    wait_until(lambda: is_hidden_attr(page, "#offlineNotice"), 4)
    page.locator("#patientRetryBtn").tap()
    mob_ok = wait_until(lambda: "confused" in text_of(page, "#patientCaption").lower(), 8)
    check("mobile resilience: one-tap Try again succeeds after the connection returns", bool(mob_ok), text_of(page, "#patientCaption"))
    context.close()


def run_phone_offer_cta(browser, base_url: str) -> None:
    """Phone offer CTA layout (390x844 and 360x740).

    The Gaze offer card primary CTA spans the card width, wraps to at most two
    balanced lines, keeps a >= 44px touch target and clears the status note below
    it. Adapter retry behaviour and Idempotency-Key reuse are covered by the
    mock-HTTP unit tests in tests/test_retry_policy.py.
    """
    cta_js = """() => {
      const countLines = (el) => {
        const tops = [];
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = walker.nextNode())) {
          if (!n.textContent.trim()) continue;
          const range = document.createRange();
          range.selectNodeContents(n);
          for (const r of range.getClientRects()) {
            if (r.width < 1 || r.height < 1) continue;
            if (!tops.some(t => Math.abs(t - r.top) < 2)) tops.push(r.top);
          }
        }
        return tops.length;
      };
      const btn = document.getElementById('escalateBtn');
      const card = document.getElementById('escalateCard');
      const icon = card.querySelector('.escalate-card__icon');
      const status = document.getElementById('escalateStatus');
      const label = document.getElementById('escalateBtnLabel');
      const br = btn.getBoundingClientRect();
      const cr = card.getBoundingClientRect();
      const sr = status.getBoundingClientRect();
      const cs = getComputedStyle(btn);
      const ls = getComputedStyle(label);
      return {
        lines: countLines(btn), text: btn.innerText.trim(),
        btnW: Math.round(br.width), btnH: Math.round(br.height),
        btnLeft: Math.round(br.left), btnRight: Math.round(br.right),
        cardLeft: Math.round(cr.left), cardRight: Math.round(cr.right),
        cardW: Math.round(cr.width), cardH: Math.round(cr.height),
        statusGap: Math.round(sr.top - br.bottom),
        fontSize: parseFloat(cs.fontSize), minHeight: cs.minHeight,
        textWrap: ls.textWrap || cs.textWrap,
        whiteSpace: cs.whiteSpace,
        iconDisplay: getComputedStyle(icon).display,
        scrollW: btn.scrollWidth, clientW: btn.clientWidth,
        labelRight: Math.round(label.getBoundingClientRect().right),
      };
    }"""

    def open_offer(page):
        page.goto(base_url + "/", wait_until="networkidle")
        wait_until(lambda: page.locator("#clipList .clip").count() == 4)
        page.locator("#clipList .clip").nth(3).tap()
        low_ok = wait_until(
            lambda: page.locator('#patientStage[data-state="result"]').count() == 1
            and "phone" in text_of(page, "#patientCaption").lower(),
            12,
        )
        offer = wait_until(lambda: not is_hidden_attr(page, "#escalateCard"), 5)
        page.wait_for_timeout(150)
        return bool(low_ok and offer)

    print("\n=== PHONE PRIMARY CTA (390x844 @2x) ===")
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True,
        color_scheme="dark",
    )
    page = context.new_page()
    audit = Audit(page, "phone-offer")
    page.on("dialog", lambda d: d.accept())

    # 1) ordinary primary CTAs on a phone stay single-line
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    base_ctas = page.evaluate(
        """() => {
          const lineCount = (el) => { const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            const tops = []; let n;
            while ((n = walker.nextNode())) { if (!n.textContent.trim()) continue;
              const r = document.createRange(); r.selectNodeContents(n);
              for (const q of r.getClientRects()) { if (q.width < 1 || q.height < 1) continue;
                if (!tops.some(t => Math.abs(t - q.top) < 2)) tops.push(q.top); } }
            return tops.length; };
          return ['recordBtn', 'signBtn'].map(id => { const el = document.getElementById(id);
            const b = el.getBoundingClientRect();
            return { id, lines: lineCount(el), w: Math.round(b.width), h: Math.round(b.height) }; });
        }"""
    )
    check("phone-offer: Record sign / Show in ASL stay one line at >= 56px tall",
          all(c["lines"] == 1 and c["h"] >= 56 for c in base_ctas), json.dumps(base_ctas))

    offer_ok = open_offer(page)
    check("phone-offer: Low-confidence capture shows the Gaze offer card", offer_ok, text_of(page, "#patientCaption"))
    check("phone-offer: CTA label is the exact copy",
          text_of(page, "#escalateBtn") == "Re-check with Gaze (higher detail · 2.4×)", text_of(page, "#escalateBtn"))
    cta = page.evaluate(cta_js)
    check("phone-offer: CTA wraps to at most 2 lines",
          cta["lines"] <= 2 and cta["lines"] >= 1, json.dumps(cta))
    check("phone-offer: CTA spans the offer card width inside its padding",
          cta["btnLeft"] - cta["cardLeft"] <= 16 and cta["cardRight"] - cta["btnRight"] <= 16
          and cta["btnW"] >= cta["cardW"] - 32, json.dumps(cta))
    check("phone-offer: CTA is compact (<= 68px tall) and has a >= 56px touch target",
          56 <= cta["btnH"] <= 68, json.dumps(cta))
    check("phone-offer: CTA keeps a readable 16px label with balanced wrapping",
          cta["fontSize"] >= 16 and cta["textWrap"] == "balance", json.dumps(cta))
    check("phone-offer: CTA label is not clipped (scrollW <= clientW)",
          cta["scrollW"] <= cta["clientW"] + 1 and cta["labelRight"] <= cta["cardRight"], json.dumps(cta))
    check("phone-offer: decorative icon is hidden on a phone so the CTA gets the full card width",
          cta["iconDisplay"] == "none", json.dumps(cta))
    check("phone-offer: status note clears the CTA by >= 12px",
          cta["statusGap"] >= 12, json.dumps(cta))
    check("phone-offer: offer card stays <= 340px tall",
          cta["cardH"] <= 340, json.dumps(cta))
    check_no_overflow(page, "phone-offer escalate offer")
    check_touch_targets(page, "phone-offer escalate offer")
    # Scroll the offer card clear of the sticky topbar + counter mirror bar so the
    # viewport capture shows the headline instead of the bar covering it.
    page.evaluate(
        """() => {
          const card = document.getElementById('escalateCard');
          const topbar = document.querySelector('.topbar');
          const mirror = document.getElementById('mirrorBar');
          const topbarH = topbar ? topbar.getBoundingClientRect().height : 0;
          const mirrorVisible = mirror && getComputedStyle(mirror).display !== 'none';
          const mirrorH = mirrorVisible ? mirror.getBoundingClientRect().height : 0;
          const rect = card.getBoundingClientRect();
          const target = Math.max(0, window.scrollY + rect.top - topbarH - mirrorH - 16);
          window.scrollTo({ top: target, left: 0, behavior: 'instant' });
        }"""
    )
    page.wait_for_timeout(150)
    cover = page.evaluate(
        """() => {
          const title = document.getElementById('escalateTitle').getBoundingClientRect();
          const card = document.getElementById('escalateCard').getBoundingClientRect();
          const mirror = document.getElementById('mirrorBar').getBoundingClientRect();
          const btn = document.getElementById('escalateBtn').getBoundingClientRect();
          return {
            titleTop: Math.round(title.top), titleBottom: Math.round(title.bottom),
            mirrorTop: Math.round(mirror.top), mirrorBottom: Math.round(mirror.bottom),
            cardTop: Math.round(card.top), cardBottom: Math.round(card.bottom),
            btnBottom: Math.round(btn.bottom), vh: window.innerHeight,
          };
        }"""
    )
    check("phone-offer: capture 25 scrolls the offer headline cleanly below the sticky counter mirror bar",
          cover["titleTop"] >= cover["mirrorBottom"] + 4 and cover["cardTop"] >= cover["mirrorBottom"]
          and cover["btnBottom"] <= cover["vh"], json.dumps(cover))
    page.screenshot(path=str(SHOTS / "25_mobile_dark_escalate_cta.png"))
    page.evaluate("window.scrollTo({ top: 0, left: 0, behavior: 'instant' })")
    page.wait_for_timeout(120)

    # tapping the tidy CTA still starts the one-tap Gaze re-check on a phone
    page.locator("#escalateBtn").tap()
    compare_shown = wait_until(
        lambda: not is_hidden_attr(page, "#compareCard") and is_hidden_attr(page, "#escalateCard"), 10
    )
    check("phone-offer: the full-width CTA starts the one-tap Gaze re-check",
          bool(compare_shown), text_of(page, "#compareDelta"))
    audit.assert_clean()
    context.close()

    # 2) small phone 360x740: the same CTA must still fit inside the card on 2 lines
    print("\n=== SMALL PHONE PRIMARY CTA (360x740) ===")
    context = browser.new_context(
        viewport={"width": 360, "height": 740}, device_scale_factor=2, is_mobile=True, has_touch=True,
        color_scheme="dark",
    )
    page = context.new_page()
    audit = Audit(page, "small-phone-offer")
    page.on("dialog", lambda d: d.accept())
    small_ok = open_offer(page)
    check("small-phone-offer: Low-confidence capture shows the Gaze offer card", small_ok,
          text_of(page, "#patientCaption"))
    cta_s = page.evaluate(cta_js)
    check("small-phone-offer: offer CTA stays at most 2 lines and inside the card",
          cta_s["lines"] <= 2 and cta_s["btnRight"] <= cta_s["cardRight"] + 1
          and cta_s["scrollW"] <= cta_s["clientW"] + 1 and cta_s["btnH"] >= 56, json.dumps(cta_s))
    check_no_overflow(page, "small-phone-offer escalate offer")
    check_touch_targets(page, "small-phone-offer escalate offer")
    audit.assert_clean()
    context.close()


def run_first_low_asl_default(browser, base_url: str) -> None:
    """First-Low ASL-first default.

    On a Low-confidence caption (Glance < 60) the "Also sign it for the patient"
    switch is ON by default. Checking the switch is local only — /api/generate runs
    only when staff tap "Please repeat slowly" with the switch on; switching the
    switch off keeps the repeat request text-only, and New visit restores the
    ASL-first default for the next Low.
    """
    print("\n=== FIRST-LOW ASL-FIRST DEFAULT (1440x900) ===")
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "asl-first")
    page.on("dialog", lambda d: d.accept())
    generate_calls: list[str] = []
    page.on("request", lambda req: generate_calls.append(req.url) if req.url.endswith("/api/generate") else None)

    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4)
    check("asl-first: fresh page starts with the low callout hidden and the switch pre-checked",
          is_hidden_attr(page, "#lowCallout") and page.locator("#repeatSignToggle").is_checked() is True)

    check("asl-first: clip 4 translates (first Low, Glance)", run_clip(page, 3, "phone"),
          text_of(page, "#patientCaption"))
    low_visible = wait_until(lambda: not is_hidden_attr(page, "#lowCallout"), 5)
    check("asl-first: first Low opens the callout with the signed-repeat switch ON by default",
          bool(low_visible) and page.locator("#repeatSignToggle").is_checked() is True)
    hint = text_of(page, "#repeatSignHint")
    check("asl-first: switch hint says the signed repeat is on by default", "On by default" in hint, hint)
    page.wait_for_timeout(500)
    check("asl-first: switch ON alone makes zero /api/generate calls and shows no avatar",
          len(generate_calls) == 0 and is_hidden_attr(page, "#repeatSign"),
          f"generate_calls={len(generate_calls)} repeatSignHidden={is_hidden_attr(page, '#repeatSign')}")

    # staff opts out → the repeat request stays text-only
    page.locator(".low-callout label.switch--compact").click()
    check("asl-first: staff can switch the signed repeat off",
          page.locator("#repeatSignToggle").is_checked() is False)
    page.locator("#repeatBtn").click()
    wait_until(lambda: page.locator('.timeline__item[data-kind="prompt"]').count() == 1, 5)
    page.wait_for_timeout(600)
    check("asl-first: switch off keeps the repeat request text-only (0 avatar calls)",
          len(generate_calls) == 0 and is_hidden_attr(page, "#repeatSign"),
          f"generate_calls={len(generate_calls)} repeatSignHidden={is_hidden_attr(page, '#repeatSign')}")

    # New visit → the next first Low restores the ASL-first default ON
    page.locator("#newVisitBtn").click()
    wait_until(lambda: page.locator("#timelineList .timeline__item").count() == 0, 5)
    check("asl-first: New visit restores the switch to the ON default",
          page.locator("#repeatSignToggle").is_checked() is True)
    check("asl-first: clip 4 again → next first Low", run_clip(page, 3, "phone"), text_of(page, "#patientCaption"))
    wait_until(lambda: not is_hidden_attr(page, "#lowCallout"), 5)
    check("asl-first: the next first Low is ON by default again",
          page.locator("#repeatSignToggle").is_checked() is True)
    page.locator("#repeatBtn").click()
    wait_until(lambda: page.locator('.timeline__item[data-kind="prompt"]').count() == 1, 5)
    avatar_ready = wait_until(
        lambda: len(generate_calls) == 1
        and not is_hidden_attr(page, "#repeatSign")
        and is_hidden_attr(page, "#repeatSignBusy")
        and not is_hidden_attr(page, "#repeatSim"),
        8,
    )
    page.wait_for_timeout(300)
    check("asl-first: one tap on Please repeat slowly with the default ON requests the avatar once",
          bool(avatar_ready) and len(generate_calls) == 1, f"generate_calls={len(generate_calls)}")
    audit.assert_clean()
    context.close()


LONG_REPLY = (
    "Take one tablet every morning with breakfast for seven days, and do not take it with dairy or antacids. "
    "Call the pharmacy if you get a rash or swelling."
)
EXTRA_LONG_REPLY = (
    "Your prescription is ready in 10 minutes. Take one tablet every morning with breakfast for seven days. "
    "Do not take it with dairy or antacids. If you get a rash, dizziness, or swelling around your eyes or lips, "
    "stop taking it and call the pharmacy right away. Bring your insurance card and photo ID to the next visit. "
    "Your doctor's appointment is Tuesday at 9 AM. Please arrive 15 minutes early and check in at the front desk."
)

ACTIVE_JS = (
    "() => { const a = document.activeElement; if (!a) return null;"
    " return { tag: a.tagName, id: a.id || '', cls: String(a.className || ''),"
    " phrase: a.dataset ? (a.dataset.phrase || '') : '', clip: a.dataset ? (a.dataset.clip || '') : '' }; }"
)


def caption_metrics(page, selector: str) -> dict:
    return page.evaluate(
        """(sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            return { fit: el.dataset.fit || null, fs: parseFloat(cs.fontSize), h: Math.round(r.height),
                     w: Math.round(r.width), lines: Math.round(r.height / parseFloat(cs.lineHeight)) };
        }""",
        selector,
    )


def run_focus_and_long_caption(browser, base_url: str) -> None:
    print("\n=== KEYBOARD FOCUS RETURN + LONG CAPTION FIT ===")
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "focus-fit")
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4, 8)

    # 1) Keyboard: a sample clip keeps focus after its request finishes.
    page.locator('#clipList .clip[data-clip="clip-3"]').focus()
    page.keyboard.press("Enter")
    wait_until(lambda: page.locator('#patientStage[data-state="result"]').count() == 1, 12)
    page.wait_for_timeout(250)
    active = page.evaluate(ACTIVE_JS)
    check("focus: keyboard clip translation returns focus to the same clip",
          bool(active) and active.get("clip") == "clip-3", json.dumps(active))

    # 2) Keyboard: typing in the composer keeps focus in the composer.
    page.locator("#staffInput").focus()
    page.keyboard.type("Your next appointment is Tuesday at 9 AM.")
    page.keyboard.press("Control+Enter")
    wait_staff_text(page, "Tuesday at 9 AM")
    page.wait_for_timeout(250)
    active = page.evaluate(ACTIVE_JS)
    check("focus: typed reply returns focus to the composer",
          bool(active) and active.get("id") == "staffInput", json.dumps(active))

    # 3) Keyboard: a quick phrase keeps focus after the avatar reply.
    phrase = page.locator('.phrase[data-phrase="take-with-food"]')
    phrase.focus()
    page.keyboard.press("Enter")
    wait_staff_text(page, "Take one tablet with food")
    page.wait_for_timeout(250)
    active = page.evaluate(ACTIVE_JS)
    check("focus: quick phrase returns focus to the same phrase",
          bool(active) and active.get("phrase") == "take-with-food", json.dumps(active))
    short_cap = caption_metrics(page, "#staffCaption")
    check("caption fit: a short reply keeps full display size and no fit step",
          short_cap["fit"] is None and short_cap["fs"] >= 40, json.dumps(short_cap))

    # 4) Long reply (152 chars) steps down one size on desktop.
    page.locator("#staffInput").fill(LONG_REPLY)
    page.locator("#signBtn").click()
    wait_staff_text(page, "seven days")
    page.wait_for_timeout(250)
    long_cap = caption_metrics(page, "#staffCaption")
    check("caption fit: long reply steps down to the long size",
          long_cap["fit"] == "long" and 22 <= long_cap["fs"] <= 30 and long_cap["h"] <= 260,
          json.dumps(long_cap))
    check_no_overflow(page, "long reply desktop")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "26_desktop_dark_long_reply_fit.png"), full_page=True)

    # 5) Extra-long reply (425 chars) steps down again and still fits the stage.
    page.locator("#staffInput").fill(EXTRA_LONG_REPLY)
    page.locator("#signBtn").click()
    wait_staff_text(page, "front desk")
    page.wait_for_timeout(250)
    xlong_cap = caption_metrics(page, "#staffCaption")
    check("caption fit: extra-long reply steps down to the compact size",
          xlong_cap["fit"] == "xlong" and 18 <= xlong_cap["fs"] <= 24 and xlong_cap["h"] <= 360,
          json.dumps(xlong_cap))
    check_no_overflow(page, "extra-long reply desktop")
    prep_shot(page)
    page.screenshot(path=str(SHOTS / "27_desktop_dark_xlong_reply_fit.png"), full_page=True)

    # 6) The next short reply goes back to the full display size.
    page.locator('.phrase[data-phrase="allergy-check"]').click()
    wait_staff_text(page, "allergies to medicine")
    page.wait_for_timeout(250)
    reset_cap = caption_metrics(page, "#staffCaption")
    check("caption fit: a later short reply returns to the full size",
          reset_cap["fit"] is None and reset_cap["fs"] >= 40, json.dumps(reset_cap))

    # 6b) Keyboard: upload through the file chooser keeps focus on the upload button.
    items_before = page.locator("#timelineList .timeline__item").count()
    page.locator("#uploadBtn").focus()
    with page.expect_file_chooser() as chooser_info:
        page.keyboard.press("Enter")
    chooser_info.value.set_files(str(DEMO_SAMPLE_FILE))
    uploaded = wait_until(lambda: page.locator("#timelineList .timeline__item").count() > items_before, 12)
    page.wait_for_timeout(250)
    active = page.evaluate(ACTIVE_JS)
    check("focus: keyboard upload returns focus to the upload button",
          bool(uploaded) and bool(active) and active.get("id") == "uploadBtn",
          json.dumps(active) + f" uploaded={uploaded}")

    # 6c) Keyboard: record → Stop & translate keeps focus on the record button.
    items_before = page.locator("#timelineList .timeline__item").count()
    page.locator("#recordBtn").focus()
    page.keyboard.press("Enter")
    recording = wait_until(lambda: page.locator("#recordBtn.is-recording").count() == 1, 6)
    recorded = False
    if recording:
        page.wait_for_timeout(1300)
        page.keyboard.press("Enter")
        recorded = bool(wait_until(lambda: page.locator("#timelineList .timeline__item").count() > items_before, 12))
    page.wait_for_timeout(250)
    active = page.evaluate(ACTIVE_JS)
    check("focus: keyboard record returns focus to the record button",
          bool(recording) and recorded and bool(active) and active.get("id") == "recordBtn",
          json.dumps(active) + f" recording={recording} recorded={recorded}")
    audit.assert_clean()
    context.close()

    # 7) Phone 390x844 @2x: the same long replies stay readable cards.
    print("=== LONG CAPTION FIT — MOBILE 390x844 (@2x) ===")
    context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                  is_mobile=True, has_touch=True, color_scheme="dark")
    page = context.new_page()
    audit = Audit(page, "focus-fit-mobile")
    page.goto(base_url + "/", wait_until="networkidle")
    wait_until(lambda: page.locator("#clipList .clip").count() == 4, 8)
    page.locator("#staffInput").fill(LONG_REPLY)
    page.locator("#signBtn").tap()
    wait_staff_text(page, "seven days")
    page.wait_for_timeout(250)
    m_long = caption_metrics(page, "#staffCaption")
    check("mobile caption fit: long reply steps down and stays a compact card",
          m_long["fit"] == "long" and m_long["fs"] >= 22 and m_long["h"] <= 320, json.dumps(m_long))
    page.locator("#staffInput").fill(EXTRA_LONG_REPLY)
    page.locator("#signBtn").tap()
    wait_staff_text(page, "front desk")
    page.wait_for_timeout(250)
    m_xlong = caption_metrics(page, "#staffCaption")
    check("mobile caption fit: extra-long reply stays readable and compact",
          m_xlong["fit"] == "xlong" and m_xlong["fs"] >= 18 and m_xlong["h"] <= 540, json.dumps(m_xlong))
    mirror = page.evaluate(
        """() => {
            const bar = document.querySelector('#mirrorBar');
            const cap = document.querySelector('#mirrorCaption');
            const full = document.querySelector('#staffCaption');
            const cs = getComputedStyle(cap);
            return {
                barH: Math.round(bar.getBoundingClientRect().height),
                capH: Math.round(cap.getBoundingClientRect().height),
                cardH: Math.round(full.getBoundingClientRect().height),
                clamp: cs.webkitLineClamp || cs.getPropertyValue('-webkit-line-clamp'),
                clipped: cap.scrollHeight > cap.clientHeight + 1,
                sameText: cap.textContent === full.textContent,
                fullLen: full.textContent.length,
            };
        }"""
    )
    check("mobile mirror bar: long reply is clamped to two lines while the caption keeps the full text",
          mirror["barH"] <= 150 and mirror["capH"] <= 60 and mirror["clamp"] == "2"
          and mirror["clipped"] and mirror["sameText"] and mirror["fullLen"] == len(EXTRA_LONG_REPLY)
          and mirror["barH"] < mirror["cardH"], json.dumps(mirror))
    check_no_overflow(page, "long caption mobile")
    check_touch_targets(page, "long caption mobile")
    page.evaluate(
        "() => { const bar = document.querySelector('#mirrorBar').getBoundingClientRect();"
        " const cap = document.querySelector('#staffCaption').getBoundingClientRect();"
        " window.scrollBy(0, cap.top - bar.bottom - 8); }"
    )
    page.wait_for_timeout(250)
    page.screenshot(path=str(SHOTS / "28_mobile_dark_long_reply_fit.png"))
    audit.assert_clean()
    context.close()


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    # Always run QA in Demo Preview, even if the developer has a key exported.
    env = dict(os.environ)
    env.pop("SIGNSPEAK_API_KEY", None)
    env.pop("SIGNCOUNTER_MODE", None)
    env.pop("SIGNCOUNTER_LIVE", None)
    env["SIGNCOUNTER_DEMO_DELAY_MS"] = DEMO_DELAY_MS
    settings = load_settings(env)
    server = create_server("127.0.0.1", 0, settings=settings, quiet=True)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    started = datetime.now(timezone.utc)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--use-fake-ui-for-media-stream",
                    "--use-fake-device-for-media-stream",
                    "--autoplay-policy=no-user-gesture-required",
                ],
            )
            try:
                run_desktop(browser, base_url)
                run_smart_escalate(browser, base_url)
                run_smart_escalate_tablet(browser, base_url)
                run_trust_and_resilience(browser, base_url)
                run_phone_offer_cta(browser, base_url)
                run_first_low_asl_default(browser, base_url)
                run_focus_and_long_caption(browser, base_url)
                run_tablet(browser, base_url)
                run_mobile(browser, base_url)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    failed = [r for r in RESULTS if not r["ok"]]
    report = {
        "app": "SignCounter",
        "generated_at": started.isoformat(timespec="seconds"),
        "mode": "demo",
        "viewport_matrix": ["desktop 1440x900", "tablet 834x1112", "tablet 1194x834", "mobile 390x844@2x"],
        "total_checks": len(RESULTS),
        "passed": len(RESULTS) - len(failed),
        "failed": len(failed),
        "note": "blob: preview teardown ERR_ABORTED events are browser-internal media cleanup and are excluded from network failures.",
        "failures": failed,
        "checks": RESULTS,
        "screenshots": sorted(
            p.name for p in SHOTS.iterdir() if p.suffix.lower() in {".png", ".pdf", ".json"} and not p.name.startswith("_")
        ),
    }
    report_path = SHOTS / "qa_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n" + "=" * 66)
    print(f"QA RESULT: {report['passed']}/{report['total_checks']} passed, {len(failed)} failed")
    if failed:
        for item in failed:
            print(f"  FAIL: {item['name']} :: {item['detail']}")
    print(f"Report: {report_path}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
