"""Unit tests for the stateless Visit Summary builder."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from signcounter.summary import build_summary, summary_to_text  # noqa: E402

NOW = datetime(2026, 12, 21, 10, 30, 0, tzinfo=timezone.utc)


def entry(speaker, text, **extra):
    base = {
        "speaker": speaker,
        "kind": "message",
        "text": text,
        "time": "2026-12-21T10:00:00+00:00",
        "time_label": "7:00 PM",
    }
    base.update(extra)
    return base


class SummaryBuilderTests(unittest.TestCase):
    def test_empty_visit_has_standard_checklist_and_placeholder_text(self):
        summary = build_summary([], visit_id="SC-20261221-ABCD", mode="demo", now=NOW)
        self.assertEqual(summary["visit_id"], "SC-20261221-ABCD")
        self.assertEqual(summary["turn_count"], 0)
        self.assertEqual(summary["timeline"], [])
        self.assertEqual([c["id"] for c in summary["checklist"]], ["std-allergy", "std-instructions", "std-questions"])
        self.assertTrue(all(c["checked"] is False for c in summary["checklist"]))
        self.assertTrue(all(c["source"] == "standard" for c in summary["checklist"]))
        self.assertEqual(summary["notes"], [])
        self.assertTrue(summary["demo"])
        self.assertIn("DEMO PREVIEW (simulated)", summary["text"])
        self.assertIn("(no turns yet)", summary["text"])
        self.assertIn("SignCounter — Visit Summary", summary["text"])
        self.assertIn("browser tab", summary["privacy"])
        json.dumps(summary)

    def test_visit_id_is_generated_when_invalid(self):
        for bad in (None, "", "bad visit id!", "x" * 50, "../etc"):
            summary = build_summary([], visit_id=bad, now=NOW)
            self.assertRegex(summary["visit_id"], r"^SC-20261221-[0-9A-F]{4}$")

    def test_invalid_entries_are_ignored(self):
        entries = [
            "not a dict",
            {"speaker": "robot", "text": "hello"},
            {"speaker": "patient", "text": "   "},
            {"speaker": "staff"},
            entry("patient", "Hello there", confidence="high"),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        self.assertEqual(summary["turn_count"], 1)
        self.assertEqual(summary["timeline"][0]["text"], "Hello there")
        self.assertIsNone(summary["timeline"][0]["confidence"])
        self.assertEqual(summary["timeline"][0]["confidence_level"], "unknown")

    def test_timeline_labels_confidence_and_prompt_kind(self):
        entries = [
            entry("patient", "Hey, I'm confused. Can you help me?", confidence=0.93, model="iris.5.glance"),
            entry("staff", "Please repeat slowly.", kind="prompt"),
            entry("staff", "Take one tablet with food, twice a day.", model="demo-signing-avatar"),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        timeline = summary["timeline"]
        self.assertEqual([t["index"] for t in timeline], [1, 2, 3])
        self.assertEqual(timeline[0]["role_label"], "Patient (ASL → English)")
        self.assertEqual(timeline[0]["confidence_level"], "high")
        self.assertEqual(timeline[0]["time_short"], "7:00 PM")
        self.assertEqual(timeline[1]["role_label"], "Counter prompt (English)")
        self.assertEqual(timeline[1]["kind"], "prompt")
        self.assertEqual(timeline[2]["role_label"], "Staff (English → ASL)")
        self.assertEqual(timeline[2]["model"], "demo-signing-avatar")

    def test_confidences_are_clamped_and_levelled(self):
        summary = build_summary(
            [
                entry("patient", "one", confidence=1.7),
                entry("patient", "two", confidence=0.64),
                entry("patient", "three", confidence=0.41),
                entry("patient", "four", confidence=-3),
            ],
            now=NOW,
        )
        levels = [t["confidence_level"] for t in summary["timeline"]]
        self.assertEqual(levels, ["high", "medium", "low", "low"])
        values = [t["confidence"] for t in summary["timeline"]]
        self.assertEqual(values, [1.0, 0.64, 0.41, 0.0])

    def test_checklist_extraction_from_clinic_conversation(self):
        entries = [
            entry("patient", "My chest hurts and I feel dizzy since this morning.", confidence=0.88),
            entry("staff", "Take one tablet with food, twice a day."),
            entry("staff", "Do you have any allergies to medicine?"),
            entry("staff", "Your prescription will be ready in 10 minutes."),
            entry("staff", "Your next appointment is Monday at 10 AM."),
            entry("staff", "Please show your insurance card and photo ID."),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        ids = [c["id"] for c in summary["checklist"]]
        self.assertEqual(
            ids,
            [
                "x-med-instructions",
                "x-wait-time",
                "x-next-appointment",
                "x-identity-insurance",
                "x-symptoms",
                "q-allergy-asked",
                "std-allergy",
                "std-questions",
            ],
        )
        by_id = {c["id"]: c for c in summary["checklist"]}
        # Specific visit items replace the generic standard items for the same topic.
        self.assertNotIn("x-allergy-confirm", ids)
        # A staff QUESTION is not a confirmed allergy: the standard safety check stays.
        self.assertIn("std-allergy", ids)
        self.assertNotIn("std-instructions", ids)
        self.assertEqual(by_id["x-med-instructions"]["source_turn"], 2)
        self.assertEqual(by_id["x-med-instructions"]["source_speaker"], "staff")
        self.assertEqual(by_id["x-med-instructions"]["category"], "Medication")
        self.assertIn("Take one tablet", by_id["x-med-instructions"]["detail"])
        self.assertEqual(by_id["x-symptoms"]["category"], "Safety")
        self.assertEqual(by_id["x-symptoms"]["source_turn"], 1)
        self.assertEqual(by_id["x-symptoms"]["source_speaker"], "patient")
        self.assertEqual(by_id["q-allergy-asked"]["category"], "Allergy")
        self.assertEqual(by_id["q-allergy-asked"]["source"], "asked")
        self.assertEqual(by_id["q-allergy-asked"]["source_turn"], 3)
        self.assertEqual(by_id["q-allergy-asked"]["source_speaker"], "staff")
        self.assertIn("not recorded yet", by_id["q-allergy-asked"]["text"])
        self.assertEqual(by_id["std-questions"]["source"], "standard")
        self.assertIsNone(by_id["std-questions"]["source_turn"])

    def test_checked_ids_are_reflected_in_checklist_and_text(self):
        entries = [
            entry("staff", "Do you have any allergies to medicine?"),
            entry("staff", "Your prescription will be ready in 10 minutes."),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", checked_ids=["q-allergy-asked"], now=NOW)
        by_id = {c["id"]: c for c in summary["checklist"]}
        self.assertTrue(by_id["q-allergy-asked"]["checked"])
        self.assertFalse(by_id["x-wait-time"]["checked"])
        self.assertIn("[x] Allergy question asked", summary["text"])
        self.assertIn("[ ] Wait time", summary["text"])
        # stateless: a second build with different checked_ids does not remember the first
        summary2 = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        self.assertFalse(summary2["checklist"][0]["checked"])

    def test_notes_for_low_confidence_and_prompts(self):
        entries = [
            entry("patient", "My phone is dead. I need to ... my phone before I leave.", confidence=0.46),
            entry("staff", "Please repeat slowly.", kind="prompt"),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        notes = " ".join(summary["notes"])
        self.assertIn("Turn 1 had low confidence (relative score 46/100)", notes)
        self.assertIn("repeat request", notes.lower())
        self.assertIn("No staff replies were signed", notes)
        self.assertIn("NOTES", summary["text"])
        self.assertIn("Turn 1 had low confidence (relative score 46/100)", summary["text"])
        # The confidence score is worded as a relative score, never as a percentage probability.
        self.assertNotIn("confidence 46%", summary["text"])
        self.assertNotIn("(46%)", summary["text"])

    def test_notes_when_no_patient_or_staff_turns(self):
        staff_only = build_summary([entry("staff", "Hello")], now=NOW)
        self.assertIn("No patient signs were translated", " ".join(staff_only["notes"]))
        self.assertNotIn("No staff replies", " ".join(staff_only["notes"]))
        patient_only = build_summary([entry("patient", "Hello", confidence=0.9)], now=NOW)
        self.assertIn("No staff replies were signed", " ".join(patient_only["notes"]))

    def test_live_mode_labels(self):
        summary = build_summary([entry("patient", "Hello", confidence=0.8)], mode="live", now=NOW)
        self.assertEqual(summary["mode"], "live")
        self.assertFalse(summary["demo"])
        self.assertIn("LIVE · Sign-Speak API", summary["text"])
        unknown_mode = build_summary([], mode="whatever", now=NOW)
        self.assertEqual(unknown_mode["mode"], "demo")

    def test_text_export_matches_summary_to_text(self):
        summary = build_summary([entry("staff", "Take one tablet with food.")], now=NOW)
        self.assertEqual(summary["text"], summary_to_text(summary))
        self.assertIn("CONVERSATION TIMELINE", summary["text"])
        self.assertIn("MEDICATION & CARE CHECKLIST", summary["text"])
        self.assertIn("MEDICATION", summary["text"])

    def test_summary_is_pure_and_does_not_mutate_input(self):
        entries = [entry("patient", "Hey, I'm confused.", confidence=0.93)]
        snapshot = json.dumps(entries, sort_keys=True)
        build_summary(entries, now=NOW)
        self.assertEqual(json.dumps(entries, sort_keys=True), snapshot)

    # ---- regression: clinical false positives (audit TOP 3) ---------------- #
    def test_staff_allergy_question_is_not_a_confirmed_allergy(self):
        entries = [entry("staff", "Do you have any allergies to medicine?")]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        by_id = {c["id"]: c for c in summary["checklist"]}
        self.assertNotIn("x-allergy-confirm", by_id)
        self.assertIn("std-allergy", by_id)
        self.assertEqual(by_id["std-allergy"]["source"], "standard")
        self.assertEqual(by_id["q-allergy-asked"]["source"], "asked")
        self.assertEqual(by_id["q-allergy-asked"]["source_speaker"], "staff")
        self.assertIn("Confirm allergies before dispensing or treatment", summary["text"])
        self.assertNotIn("Confirm allergy details", summary["text"])

    def test_staff_safety_advice_is_not_a_patient_symptom(self):
        entries = [
            entry("staff", "Take this medicine after lunch, and call us if you feel dizzy."),
            entry("staff", "Go to the emergency room if you have chest pain."),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        ids = [c["id"] for c in summary["checklist"]]
        self.assertNotIn("x-symptoms", ids)
        self.assertNotIn("Symptom mentioned", summary["text"])
        notes = " ".join(summary["notes"])
        self.assertIn("not a patient-reported symptom", notes)
        self.assertIn("Turn 1", notes)

    def test_patient_reported_allergy_and_symptom_are_still_captured(self):
        entries = [
            entry("patient", "I'm allergic to penicillin.", confidence=0.91),
            entry("patient", "My chest hurts and I feel dizzy.", confidence=0.88),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        ids = [c["id"] for c in summary["checklist"]]
        self.assertIn("x-allergy-confirm", ids)
        self.assertIn("x-symptoms", ids)
        # A patient-reported allergy replaces the generic standard check; no open question item is added.
        self.assertNotIn("std-allergy", ids)
        self.assertNotIn("q-allergy-asked", ids)
        by_id = {c["id"]: c for c in summary["checklist"]}
        self.assertEqual(by_id["x-allergy-confirm"]["source_speaker"], "patient")
        self.assertEqual(by_id["x-symptoms"]["source_speaker"], "patient")

    def test_questions_and_prompts_never_become_reported_findings(self):
        entries = [
            entry("staff", "Please repeat slowly.", kind="prompt"),
            entry("patient", "Am I allergic to penicillin?", confidence=0.8),
            entry("staff", "Do you feel dizzy?"),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        ids = [c["id"] for c in summary["checklist"]]
        self.assertNotIn("x-allergy-confirm", ids)
        self.assertNotIn("x-symptoms", ids)
        self.assertIn("std-allergy", ids)

    # ---- job id + relative confidence wording ------------------------------ #
    def test_job_ids_are_carried_into_timeline_json_and_text(self):
        entries = [
            entry("patient", "Hey, I'm confused.", confidence=0.64, job_id="slrtx_c568f7bb1a1947b789710790d79ebf4d"),
            entry("staff", "Please repeat slowly.", kind="prompt", id="prompt-123"),
            entry("staff", "Your prescription is ready for pickup.", job_id="slggen_9255f0127922494c97d2bf5256c30ca5"),
        ]
        summary = build_summary(entries, visit_id="SC-20261221-ABCD", now=NOW)
        timeline = summary["timeline"]
        self.assertEqual(timeline[0]["job_id"], "slrtx_c568f7bb1a1947b789710790d79ebf4d")
        self.assertIsNone(timeline[1]["job_id"])  # local prompt ids are not API job ids
        self.assertEqual(timeline[2]["job_id"], "slggen_9255f0127922494c97d2bf5256c30ca5")
        self.assertIn("job slrtx_c568f7bb1a1947b789710790d79ebf4d", summary["text"])
        self.assertIn("job slggen_9255f0127922494c97d2bf5256c30ca5", summary["text"])
        self.assertNotIn("prompt-123", summary["text"])
        self.assertIn("relative score 64/100 (medium)", summary["text"])
        json.dumps(summary)

    def test_legacy_entry_id_is_accepted_as_job_id_and_garbage_is_ignored(self):
        entries = [
            entry("patient", "Hello", confidence=0.9, id="demo_tr_abc123"),
            entry("patient", "Hi", confidence=0.9, job_id="bad id with spaces!"),
        ]
        summary = build_summary(entries, now=NOW)
        self.assertEqual(summary["timeline"][0]["job_id"], "demo_tr_abc123")
        self.assertIsNone(summary["timeline"][1]["job_id"])


if __name__ == "__main__":
    unittest.main()
