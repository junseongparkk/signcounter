"""Static content for SignCounter: quick phrases and bundled sample clips.

Sample clips are Sign-Speak's official SDK sample sentences
(Simple / Samples folders, published in Sign-Speak's "Sample Sentences" docs
so developers can test without prior ASL knowledge). They are used only for
demo and integration testing, with attribution shown in the UI.
"""
from __future__ import annotations

SAMPLE_ATTRIBUTION = "Sign-Speak official SDK sample sentences"

# Eight one-tap staff replies for a clinic / pharmacy counter.
QUICK_PHRASES = (
    {
        "id": "rx-ready-10",
        "category": "Pharmacy",
        "label": "Wait time",
        "text": "Your prescription will be ready in 10 minutes.",
    },
    {
        "id": "take-with-food",
        "category": "Medication",
        "label": "How to take",
        "text": "Take one tablet with food, twice a day.",
    },
    {
        "id": "allergy-check",
        "category": "Allergy",
        "label": "Allergy check",
        "text": "Do you have any allergies to medicine?",
    },
    {
        "id": "insurance-id",
        "category": "Check-in",
        "label": "Insurance / ID",
        "text": "Please show your insurance card and photo ID.",
    },
    {
        "id": "doctor-15",
        "category": "Clinic",
        "label": "Wait time",
        "text": "The doctor will see you in about 15 minutes.",
    },
    {
        "id": "next-appointment",
        "category": "Follow-up",
        "label": "Next appointment",
        "text": "Your next appointment is Monday at 10 AM.",
    },
    {
        "id": "refill-bp",
        "category": "Medication",
        "label": "Refill",
        "text": "Do you need a refill of your blood pressure medicine?",
    },
    {
        "id": "dob-pharmacy",
        "category": "Check-in",
        "label": "Identity",
        "text": "Please tell me your date of birth and your pharmacy.",
    },
)

# Bundled official sample ASL clips.
# ``demo_text`` / ``demo_confidence`` / ``demo_segments`` are ONLY used by the
# offline Demo Preview adapter. In Live mode the real file bytes are uploaded
# to Sign-Speak /v1/files and translated with iris.5.
DEMO_SAMPLE_CLIPS = (
    {
        "id": "clip-1",
        "title": "Sample clip 1",
        "caption_hint": "Everyday ASL · 3.4 s",
        "duration_sec": 3.37,
        "src_mp4": "/samples/clip-1.mp4",
        "src_webm": "/samples/clip-1.webm",
        "poster": "/samples/clip-1.jpg",
        "file": "samples/clip-1.mp4",
        "file_webm": "samples/clip-1.webm",
        "mime": "video/mp4",
        "size_bytes": 342025,
        "demo_text": "Hey, I'm confused. Can you help me?",
        "demo_confidence": 0.93,
        "demo_segments": (
            {"start": 0.00, "end": 0.95, "text": "Hey,"},
            {"start": 0.95, "end": 2.05, "text": "I'm confused."},
            {"start": 2.05, "end": 3.30, "text": "Can you help me?"},
        ),
    },
    {
        "id": "clip-2",
        "title": "Sample clip 2",
        "caption_hint": "Everyday ASL · 4.3 s",
        "duration_sec": 4.33,
        "src_mp4": "/samples/clip-2.mp4",
        "src_webm": "/samples/clip-2.webm",
        "poster": "/samples/clip-2.jpg",
        "file": "samples/clip-2.mp4",
        "file_webm": "samples/clip-2.webm",
        "mime": "video/mp4",
        "size_bytes": 395153,
        "demo_text": "I am hungry. Can you give me food, please?",
        "demo_confidence": 0.90,
        "demo_segments": (
            {"start": 0.00, "end": 1.10, "text": "I am hungry."},
            {"start": 1.10, "end": 2.60, "text": "Can you give me food,"},
            {"start": 2.60, "end": 4.20, "text": "please?"},
        ),
    },
    {
        "id": "clip-3",
        "title": "Sample clip 3",
        "caption_hint": "Everyday ASL · 2.9 s",
        "duration_sec": 2.90,
        "src_mp4": "/samples/clip-3.mp4",
        "src_webm": "/samples/clip-3.webm",
        "poster": "/samples/clip-3.jpg",
        "file": "samples/clip-3.mp4",
        "file_webm": "samples/clip-3.webm",
        "mime": "video/mp4",
        "size_bytes": 205963,
        "demo_text": "How are you?",
        "demo_confidence": 0.87,
        "demo_segments": (
            {"start": 0.00, "end": 1.30, "text": "How are you?"},
        ),
    },
    {
        "id": "clip-4",
        "title": "Sample clip 4",
        "caption_hint": "Noisy ASL · 4.0 s",
        "duration_sec": 4.00,
        "src_mp4": "/samples/clip-4.mp4",
        "src_webm": "/samples/clip-4.webm",
        "poster": "/samples/clip-4.jpg",
        "file": "samples/clip-4.mp4",
        "file_webm": "samples/clip-4.webm",
        "mime": "video/mp4",
        "size_bytes": 363657,
        "demo_text": "My phone is dead. I need to ... my phone before I leave.",
        "demo_confidence": 0.46,
        "demo_segments": (
            {"start": 0.00, "end": 1.40, "text": "My phone is dead."},
            {"start": 1.40, "end": 4.00, "text": "I need to ... my phone before I leave."},
        ),
    },
)

_SAMPLE_BY_ID = {c["id"]: c for c in DEMO_SAMPLE_CLIPS}


def get_sample(clip_id: str) -> dict | None:
    return _SAMPLE_BY_ID.get(clip_id)


def public_samples() -> list[dict]:
    """Sample clip metadata safe to send to the browser.

    The demo transcript fields are deliberately stripped: in Demo Preview the
    caption is produced by the adapter, and in Live mode Sign-Speak produces it.
    """
    out = []
    for c in DEMO_SAMPLE_CLIPS:
        out.append(
            {
                "id": c["id"],
                "title": c["title"],
                "caption_hint": c["caption_hint"],
                "duration_sec": c["duration_sec"],
                "src_mp4": c["src_mp4"],
                "src_webm": c["src_webm"],
                "poster": c["poster"],
                "size_bytes": c["size_bytes"],
                "attribution": SAMPLE_ATTRIBUTION,
            }
        )
    return out


def public_quick_phrases() -> list[dict]:
    return [dict(p) for p in QUICK_PHRASES]
