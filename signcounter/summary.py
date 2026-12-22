"""Stateless Visit Summary builder.

Takes the browser's in-memory conversation turns and returns a clean,
printable summary: a timeline, a medication & care checklist and plain text.
Nothing is stored: the function is a pure transformation of its input.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable

from .adapter import confidence_level
from .config import APP_NAME, APP_VERSION

PRIVACY_LINE = (
    "Generated in this browser tab. Nothing is stored on a SignCounter server; "
    "this summary only exists until the tab is closed, unless you print or export it."
)

_ROLE_LABELS = {
    ("patient", "message"): "Patient (ASL → English)",
    ("staff", "message"): "Staff (English → ASL)",
    ("staff", "prompt"): "Counter prompt (English)",
    ("patient", "prompt"): "Patient (ASL → English)",
}

_VISIT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,40}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")
_QUESTION_START_RE = re.compile(
    r"^(?:do|does|did|are|is|was|were|have|has|had|can|could|would|will|should|may|might"
    r"|what|when|where|which|who|whom|whose|why|how)\b",
    re.I,
)


def _is_question(text: str) -> bool:
    """True when a staff line is phrased as a question rather than a statement."""
    stripped = text.strip()
    return stripped.endswith("?") or bool(_QUESTION_START_RE.match(stripped))


# Rules that pull care-relevant items out of the conversation.
# ``speakers`` limits which side can produce a *confirmed* extracted item:
# an allergy or a symptom only counts when the PATIENT said it. Staff questions
# and safety advice are handled separately below so they never become a
# patient-reported finding.
_EXTRACT_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "allergy-confirm",
        "category": "Allergy",
        "pattern": re.compile(r"\ballerg(?:y|ies|ic)\b|\bpenicillin\b|\banaphyla", re.I),
        "speakers": ("patient",),
        "text": "Confirm allergy details: which medicine and what reaction",
    },
    {
        "id": "med-instructions",
        "category": "Medication",
        "pattern": re.compile(
            r"\b(?:once|twice|three times)\s+a\s+day\b|\bwith food\b|\bbefore meals?\b|\bafter meals?\b"
            r"|\b(?:tablet|pill|capsule)s?\b|\bdosage\b|\bdose\b"
            r"|\btake\b.*\b(?:medicine|medication|tablet|pill|capsule|daily|dose)\b",
            re.I,
        ),
        "text": "Medication instructions: explain how and when to take it",
    },
    {
        "id": "refill",
        "category": "Pharmacy",
        "pattern": re.compile(r"\brefill\b|\bpick(?:ing)?[- ]?up\b", re.I),
        "text": "Pickup / refill: confirm which medicine and when it will be ready",
    },
    {
        "id": "wait-time",
        "category": "Wait time",
        "pattern": re.compile(r"\bwait(?:ing)?\b|\bready in\b|\bin about\s+\d+\s+minutes?\b|\b\d+\s+minutes?\b", re.I),
        "text": "Wait time: tell the patient how long and where to wait",
    },
    {
        "id": "next-appointment",
        "category": "Follow-up",
        "pattern": re.compile(r"\bappointment\b|\bnext visit\b|\bfollow[- ]?up\b|\bcome back\b|\breschedule\b", re.I),
        "text": "Next appointment: confirm the date, time and location",
    },
    {
        "id": "identity-insurance",
        "category": "Check-in",
        "pattern": re.compile(r"\binsurance\b|\bphoto id\b|\bid card\b|\bdate of birth\b|\bidentification\b|\bidentity\b", re.I),
        "text": "Check-in: verify identity and insurance card",
    },
    {
        "id": "symptoms",
        "category": "Safety",
        "pattern": re.compile(
            r"\bchest pain\b|\bchest tight(?:ness)?\b|\bshortness of breath\b|\bfever\b|\bdizz(?:y|iness)\b"
            r"|\bbleeding\b|\bsevere pain\b|\bemergency\b|\bfaint(?:ed|ing)?\b|\bnumb(?:ness)?\b|\bhurt(?:s|ing)?\b",
            re.I,
        ),
        "speakers": ("patient",),
        "text": "Symptom mentioned — flag it for the clinician",
    },
)

# Always-present medication safety checks (skipped when the visit already
# produced a more specific item for the same topic).
_STANDARD_CHECKS: tuple[dict[str, Any], ...] = (
    {
        "id": "std-allergy",
        "category": "Medication safety",
        "text": "Confirm allergies before dispensing or treatment",
        "skip_if": "allergy-confirm",
    },
    {
        "id": "std-instructions",
        "category": "Medication safety",
        "text": "Explain how and when to take each medicine — dose, timing, with food",
        "skip_if": "med-instructions",
    },
    {
        "id": "std-questions",
        "category": "Medication safety",
        "text": "Ask if the patient has questions about side effects or next steps",
        "skip_if": None,
    },
)


def _clean_text(value: Any, limit: int = 1000) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_RE.sub(" ", value).strip()
    return cleaned[:limit]


def _parse_time(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
        except ValueError:
            pass
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _short_time(iso_value: str, label: Any) -> str:
    if isinstance(label, str):
        clean = _CONTROL_RE.sub("", label).strip()[:12]
        if clean:
            return clean
    try:
        dt = datetime.fromisoformat(iso_value)
        return dt.strftime("%H:%M")
    except ValueError:
        return ""


def _excerpt(text: str, limit: int = 120) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_summary(
    entries: Iterable[Any],
    *,
    visit_id: str | None = None,
    mode: str = "demo",
    checked_ids: Iterable[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """Build the Visit Summary from browser-supplied conversation turns."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(visit_id, str) or not _VISIT_ID_RE.match(visit_id):
        visit_id = f"SC-{now:%Y%m%d}-{uuid.uuid4().hex[:4].upper()}"
    mode_value = "live" if mode == "live" else "demo"
    checked_set = {str(x) for x in (checked_ids or []) if isinstance(x, (str, int))}

    timeline: list[dict] = []
    raw_entries = list(entries or [])[:200]
    for raw in raw_entries:
        if not isinstance(raw, dict):
            continue
        speaker = raw.get("speaker")
        if speaker not in ("patient", "staff"):
            continue
        kind = raw.get("kind") if raw.get("kind") in ("message", "prompt") else "message"
        text = _clean_text(raw.get("text"))
        if not text:
            continue
        iso_time = _parse_time(raw.get("time"))
        confidence: float | None = None
        raw_conf = raw.get("confidence")
        if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool):
            confidence = max(0.0, min(1.0, float(raw_conf)))
        model = raw.get("model") if isinstance(raw.get("model"), str) else None
        raw_job = raw.get("job_id") if isinstance(raw.get("job_id"), str) else raw.get("id")
        job_id = None
        if isinstance(raw_job, str):
            candidate = raw_job.strip()
            if _JOB_ID_RE.match(candidate) and not candidate.startswith("prompt-"):
                job_id = candidate
        index = len(timeline) + 1
        timeline.append(
            {
                "index": index,
                "speaker": speaker,
                "kind": kind,
                "role_label": _ROLE_LABELS.get((speaker, kind), "Conversation"),
                "time": iso_time,
                "time_short": _short_time(iso_time, raw.get("time_label")),
                "text": text,
                "confidence": confidence,
                "confidence_level": confidence_level(confidence),
                "model": _clean_text(model, 60) if model else None,
                "job_id": job_id,
            }
        )

    # ---- checklist ------------------------------------------------------- #
    checklist: list[dict] = []
    extracted_ids: set[str] = set()
    for rule in _EXTRACT_RULES:
        allowed_speakers = rule.get("speakers", ("patient", "staff"))
        for turn in timeline:
            if turn["kind"] == "prompt":
                continue
            if turn["speaker"] not in allowed_speakers:
                continue
            if rule.get("speakers") and _is_question(turn["text"]):
                # A question is not a reported allergy or symptom, even from the patient side.
                continue
            if rule["pattern"].search(turn["text"]):
                item_id = f"x-{rule['id']}"
                extracted_ids.add(rule["id"])
                checklist.append(
                    {
                        "id": item_id,
                        "category": rule["category"],
                        "text": rule["text"],
                        "detail": _excerpt(turn["text"]),
                        "source": "visit",
                        "source_turn": turn["index"],
                        "source_speaker": turn["speaker"],
                        "checked": item_id in checked_set,
                    }
                )
                break

    # A staff *question* about allergies is NOT a patient-reported allergy: keep
    # the standard "Confirm allergies" check and log the open question explicitly.
    allergy_rule = _EXTRACT_RULES[0]
    symptom_rule = _EXTRACT_RULES[-1]
    if "allergy-confirm" not in extracted_ids:
        for turn in timeline:
            if turn["kind"] == "prompt" or turn["speaker"] != "staff":
                continue
            if allergy_rule["pattern"].search(turn["text"]) and _is_question(turn["text"]):
                item_id = "q-allergy-asked"
                checklist.append(
                    {
                        "id": item_id,
                        "category": "Allergy",
                        "text": "Allergy question asked — the patient's answer is not recorded yet",
                        "detail": _excerpt(turn["text"]),
                        "source": "asked",
                        "source_turn": turn["index"],
                        "source_speaker": "staff",
                        "checked": item_id in checked_set,
                    }
                )
                break

    for base in _STANDARD_CHECKS:
        if base["skip_if"] and base["skip_if"] in extracted_ids:
            continue
        checklist.append(
            {
                "id": base["id"],
                "category": base["category"],
                "text": base["text"],
                "detail": "",
                "source": "standard",
                "source_turn": None,
                "source_speaker": None,
                "checked": base["id"] in checked_set,
            }
        )

    # ---- notes ----------------------------------------------------------- #
    notes: list[str] = []
    low_turns = [t for t in timeline if t["confidence_level"] == "low"]
    for turn in low_turns:
        score = int(round((turn["confidence"] or 0.0) * 100))
        notes.append(
            f"Turn {turn['index']} had low confidence (relative score {score}/100) — confirm the details with the patient before acting on them."
        )
    # Staff safety advice / questions are not patient-reported symptoms.
    for turn in timeline:
        if turn["kind"] == "prompt" or turn["speaker"] != "staff":
            continue
        if allergy_rule["pattern"].search(turn["text"]) and not _is_question(turn["text"]):
            notes.append(
                f"Turn {turn['index']}: staff mentioned allergy ({_excerpt(turn['text'], 80)!r}) — not a patient-reported allergy."
            )
        if symptom_rule["pattern"].search(turn["text"]):
            if _is_question(turn["text"]):
                notes.append(
                    f"Turn {turn['index']}: staff asked about symptoms (\"{_excerpt(turn['text'], 80)}\") — no patient answer was recorded."
                )
            else:
                notes.append(
                    f"Turn {turn['index']}: staff gave safety or side-effect advice (\"{_excerpt(turn['text'], 80)}\") — not a patient-reported symptom."
                )
    if timeline and not any(t["speaker"] == "patient" for t in timeline):
        notes.append("No patient signs were translated in this visit.")
    if timeline and not any(t["speaker"] == "staff" and t["kind"] == "message" for t in timeline):
        notes.append("No staff replies were signed in this visit.")
    prompts = [t for t in timeline if t["kind"] == "prompt"]
    if prompts:
        notes.append(
            "A repeat request was shown to the patient"
            + (f" (turn {prompts[0]['index']})." if len(prompts) == 1 else ".")
        )

    generated_at = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    summary: dict[str, Any] = {
        "app": APP_NAME,
        "version": APP_VERSION,
        "visit_id": visit_id,
        "generated_at": generated_at,
        "mode": mode_value,
        "demo": mode_value == "demo",
        "turn_count": len(timeline),
        "timeline": timeline,
        "checklist": checklist,
        "notes": notes,
        "privacy": PRIVACY_LINE,
    }
    summary["text"] = summary_to_text(summary)
    return summary


def summary_to_text(summary: dict) -> str:
    lines: list[str] = []
    mode_label = "DEMO PREVIEW (simulated)" if summary.get("demo") else "LIVE · Sign-Speak API"
    lines.append(f"{APP_NAME} — Visit Summary")
    lines.append(f"Visit ID: {summary['visit_id']}")
    lines.append(f"Generated: {summary['generated_at']}")
    lines.append(f"Mode: {mode_label}")
    lines.append(f"Turns: {summary['turn_count']}")
    lines.append("")
    lines.append("CONVERSATION TIMELINE")
    if not summary["timeline"]:
        lines.append("  (no turns yet)")
    for turn in summary["timeline"]:
        meta = f"{turn['index']}. {turn['time_short']} · {turn['role_label']}"
        if turn["confidence"] is not None:
            score = int(round(turn["confidence"] * 100))
            meta += f" · relative score {score}/100 ({turn['confidence_level']})"
        if turn.get("job_id"):
            meta += f" · job {turn['job_id']}"
        lines.append(meta)
        lines.append(f"   {turn['text']}")
    lines.append("")
    lines.append("MEDICATION & CARE CHECKLIST")
    for item in summary["checklist"]:
        box = "x" if item["checked"] else " "
        suffix = f"  [from turn {item['source_turn']}]" if item.get("source_turn") else "  [standard]"
        lines.append(f"[{box}] {item['text']} ({item['category']}){suffix}")
        if item.get("detail"):
            lines.append(f"      \"{item['detail']}\"")
    if summary["notes"]:
        lines.append("")
        lines.append("NOTES")
        for note in summary["notes"]:
            lines.append(f"- {note}")
    lines.append("")
    lines.append(summary["privacy"])
    return "\n".join(lines)
