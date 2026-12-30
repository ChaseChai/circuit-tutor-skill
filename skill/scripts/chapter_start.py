#!/usr/bin/env python3
"""Initialize one explicitly requested chapter for one exact student directory.

This tool never scans student_data. It preserves existing event history and only
creates state slots for the requested chapter after its index has been validated.

test10: event ids are always UUID v4, matching the declared event contract; the
previous timestamp-derived id could collide when the same chapter was restarted
on the same day.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def now_iso() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat()


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_event(path: Path, event: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def chapter_spec(chapter: str) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = read_json(ROOT / "references" / "chapter_manifest.json")
    try:
        spec = manifest["chapters"][chapter]
    except KeyError as error:
        raise SystemExit(f"Chapter {chapter} is absent from chapter_manifest.json") from error
    index_path = ROOT / spec["index"]
    if not index_path.is_file():
        raise SystemExit("Chapter index is missing; validate or rebuild it before starting the chapter")
    index = read_json(index_path)
    source = ROOT / index["source"]
    if index.get("chapter") != int(chapter) or index.get("source_line_count") != len(source.read_text(encoding="utf-8").splitlines()):
        raise SystemExit("Chapter index does not match its source; validate or rebuild it before starting the chapter")
    return spec, index


def blank_kp(total_microsteps: int) -> dict[str, Any]:
    return {
        "status": "learning",
        "consecutive_correct": 0,
        "total_attempts": 0,
        "correct_attempts": 0,
        "independent_correct": 0,
        "assisted_correct": 0,
        "incorrect": 0,
        "accuracy": 0.0,
        "current_microstep": 1,
        "total_microsteps": total_microsteps,
        "weak_points": [],
        "error_patterns": [],
        "mastery_achieved_at": None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Start an explicitly requested chapter for one exact student directory")
    parser.add_argument("student_dir", type=Path)
    parser.add_argument("--chapter", required=True, choices=("1", "2", "3", "4"))
    parser.add_argument("--expected-chapter", type=int)
    args = parser.parse_args()

    if not args.student_dir.is_dir():
        raise SystemExit("Student directory does not exist; refuse to create an imprecise path")
    profile_path = args.student_dir / "profile.json"
    state_path = args.student_dir / "state.json"
    events_path = args.student_dir / "events.jsonl"
    if not (profile_path.is_file() and state_path.is_file() and events_path.is_file()):
        raise SystemExit("Exact student profile, state, or event log is missing")

    spec, index = chapter_spec(args.chapter)
    sections = index["sections"]
    first_section = sorted(sections, key=lambda item: tuple(map(int, item.split("."))))[0]
    first_total = len(sections[first_section]["microsteps"])
    first_kp = f"kp_{first_section.replace('.', '_')}"
    next_action = f"KP-{args.chapter}-1-1"

    profile = read_json(profile_path)
    state = read_json(state_path)
    current = profile["current_learning"]
    old_chapter = int(current.get("current_chapter", 1))
    if args.expected_chapter is not None and old_chapter != args.expected_chapter:
        raise SystemExit("Current chapter does not match transition request")
    if old_chapter == int(args.chapter) and current.get("current_section") == first_section:
        raise SystemExit("Requested chapter is already active at its first section")

    tracking = profile.setdefault("section_tracking", {})
    progress = state.setdefault("section_progress", {})
    initialized_sections: list[str] = []
    for section, section_spec in sections.items():
        total = len(section_spec["microsteps"])
        if section not in tracking or section not in progress:
            initialized_sections.append(section)
        tracking.setdefault(section, {
            "status": "not_started",
            "label": "未开始",
            "microsteps_completed": 0,
            "total_microsteps": total,
        })
        progress.setdefault(section, {
            "status": "not_started",
            "microsteps_completed": 0,
            "total_microsteps": total,
        })

    previous_first_status = tracking[first_section].get("status", "not_started")
    tracking[first_section].update({"status": "learning", "label": "学习中", "microsteps_completed": 0, "total_microsteps": first_total})
    progress[first_section].update({"status": "learning", "microsteps_completed": 0, "total_microsteps": first_total})
    state.setdefault("knowledge_points", {}).setdefault(first_kp, blank_kp(first_total))

    timestamp = now_iso()
    current.update({
        "mode": "learning",
        "current_chapter": int(args.chapter),
        "current_section": first_section,
        "current_kp": first_kp,
        "microstep_index": 1,
        "next_action": next_action,
    })
    profile["student_info"]["last_access"] = timestamp
    profile["updated_at"] = timestamp
    state["computed_at"] = timestamp
    if initialized_sections:
        append_event(events_path, {
            "event_id": str(uuid.uuid4()),
            "student_uuid": profile["student_uuid"],
            "session_id": current["session_id"],
            "device_id": "workbuddy-local",
            "timestamp": timestamp,
            "event_type": "section_tracking_initialized",
            "chapter": int(args.chapter),
            "section": None,
            "kp_id": None,
            "payload": {
                "source": "chapter_start",
                "sections": initialized_sections,
                "section_count": len(initialized_sections),
            },
        })
    if previous_first_status != "learning":
        append_event(events_path, {
            "event_id": str(uuid.uuid4()),
            "student_uuid": profile["student_uuid"],
            "session_id": current["session_id"],
            "device_id": "workbuddy-local",
            "timestamp": timestamp,
            "event_type": "section_status_changed",
            "chapter": int(args.chapter),
            "section": first_section,
            "kp_id": first_kp,
            "payload": {
                "section": first_section,
                "previous_status": previous_first_status,
                "new_status": "learning",
                "reason": "chapter_started",
            },
        })
    append_event(events_path, {
        "event_id": str(uuid.uuid4()),
        "student_uuid": profile["student_uuid"],
        "session_id": current["session_id"],
        "device_id": "workbuddy-local",
        "timestamp": timestamp,
        "event_type": "chapter_started",
        "chapter": int(args.chapter),
        "section": first_section,
        "kp_id": first_kp,
        "payload": {
            "chapter_title": spec["title"],
            "source": spec["source"],
            "index": spec["index"],
            "next_action": next_action,
        },
    })
    write_json(profile_path, profile)
    write_json(state_path, state)
    print(json.dumps({"ok": True, "chapter": int(args.chapter), "section": first_section, "next_action": next_action}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
