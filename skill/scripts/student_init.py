#!/usr/bin/env python3
"""Create or resume one precise student profile and record session lifecycle events.

test10 requirements addressed here:
- session_id and student_uuid are always UUID v4 (never a date-derived string).
- session_start is written on every login, study_start when a section begins, and
  session_end when the session closes, so the declared event table matches reality.
- The tool only ever touches the exact student directory passed on the command
  line. It never enumerates student_data/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_RELATIVE = "references/chapter_manifest.json"
SECTION_ORDER = [f"1.{n}" for n in range(1, 13)]

APP_VERSION = "circuit-tutor/2.5.0"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat()


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_event(path: Path, event: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def make_event(profile: dict[str, Any], timestamp: str, event_type: str,
               chapter: int, section: str | None, kp_id: str | None,
               payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": str(uuid.uuid4()),
        "student_uuid": profile["student_uuid"],
        "session_id": profile["current_learning"]["session_id"],
        "device_id": "workbuddy-local",
        "timestamp": timestamp,
        "event_type": event_type,
        "chapter": chapter,
        "section": section,
        "kp_id": kp_id,
        "payload": payload,
    }


def chapter_one_sections() -> dict[str, int]:
    """Return section -> microstep count for chapter 1 from the validated index."""
    manifest = read_json(ROOT / MANIFEST_RELATIVE)
    spec = manifest["chapters"]["1"]
    index = read_json(ROOT / spec["index"])
    return {section: len(item["microsteps"]) for section, item in index["sections"].items()}


def build_profile(school: str, student_id: str, anonymous: bool, chapter: int) -> dict[str, Any]:
    now = now_iso()
    section_totals = chapter_one_sections()
    tracking = {
        section: {
            "status": "not_started",
            "label": "未开始",
            "microsteps_completed": 0,
            "total_microsteps": totals,
        }
        for section, totals in section_totals.items()
    }
    return {
        "student_uuid": str(uuid.uuid4()),
        "student_info": {
            "school": school,
            "student_id": student_id,
            "anonymous": anonymous,
            "timezone": "Asia/Shanghai",
            "registered_at": now,
            "last_access": now,
        },
        "current_learning": {
            "mode": "learning",
            "next_action": f"KP-{chapter}-1-1",
            "current_chapter": chapter,
            "current_section": f"{chapter}.1",
            "current_kp": f"kp_{chapter}_1",
            "microstep_index": 1,
            "session_id": str(uuid.uuid4()),
        },
        "preferences": {
            "language": "zh-CN",
            "hint_frequency": "normal",
            "adaptive_difficulty": True,
        },
        "section_tracking": tracking,
        "created_at": now,
        "updated_at": now,
    }


def build_state(profile: dict[str, Any]) -> dict[str, Any]:
    now = now_iso()
    section_totals = chapter_one_sections()
    first_section = profile["current_learning"]["current_section"]
    points: dict[str, Any] = {}
    for section, totals in section_totals.items():
        points[f"kp_{section.replace('.', '_')}"] = {
            "status": "not_started",
            "consecutive_correct": 0,
            "total_attempts": 0,
            "correct_attempts": 0,
            "independent_correct": 0,
            "assisted_correct": 0,
            "incorrect": 0,
            "accuracy": 0.0,
            "current_microstep": 1,
            "total_microsteps": totals,
            "first_study_at": None,
            "last_study_at": None,
            "total_time_spent_seconds": 0,
            "mastery_achieved_at": None,
            "error_patterns": [],
            "weak_points": [],
        }
    points[f"kp_{first_section.replace('.', '_')}"]["status"] = "learning"
    return {
        "computed_at": now,
        "knowledge_points": points,
        "section_progress": {
            section: {"status": "not_started", "microsteps_completed": 0, "total_microsteps": totals}
            for section, totals in section_totals.items()
        },
        "chapter_summary": {
            "status": "learning",
            "total_attempts": 0,
            "correct_attempts": 0,
            "independent_correct": 0,
            "assisted_correct": 0,
            "incorrect": 0,
            "accuracy": 0.0,
            "mastered_kps": 0,
            "learning_kps": 1,
            "needs_review_kps": 0,
            "weak_points": [],
            "common_errors": [],
        },
    }


def initialize_missing_chapter_one_tracking(profile: dict[str, Any], state: dict[str, Any]) -> list[str]:
    """Backfill incomplete historical chapter-one tracking from this student's own state."""
    totals = chapter_one_sections()
    tracking = profile.setdefault("section_tracking", {})
    progress = state.setdefault("section_progress", {})
    current_section = profile.get("current_learning", {}).get("current_section")
    changed: list[str] = []
    for section, total in totals.items():
        kp = state.get("knowledge_points", {}).get(f"kp_{section.replace('.', '_')}", {})
        existing_status = tracking.get(section, {}).get("status") or progress.get(section, {}).get("status")
        status = existing_status or kp.get("status") or ("learning" if section == current_section else "not_started")
        if status == "not_started" and section == current_section:
            status = "learning"
        if section not in tracking or section not in progress or any(
            key not in tracking.get(section, {}) for key in ("status", "label", "microsteps_completed", "total_microsteps")
        ):
            changed.append(section)
        tracking[section] = {
            "status": status,
            "label": {"not_started": "未开始", "skipped_pending": "此前跳过，待学习", "learning": "学习中", "mastered": "已掌握", "needs_review": "需复习"}.get(status, "学习中"),
            "microsteps_completed": int(tracking.get(section, {}).get("microsteps_completed", 0)),
            "total_microsteps": total,
        }
        progress[section] = {
            "status": status,
            "microsteps_completed": int(progress.get(section, {}).get("microsteps_completed", tracking[section]["microsteps_completed"])),
            "total_microsteps": total,
        }
    return changed


def build_sync_meta(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "student_uuid": profile["student_uuid"],
        "device_id": "workbuddy-local",
        "last_sync_at": None,
        "last_synced_event_id": None,
        "pending_upload_count": 0,
        "sync_version": 1,
        "cloud_enabled": False,
        "consent_status": "not_granted",
        "consent_scope": [],
        "consent_at": None,
        "server_profile": None,
        "endpoint": None,
        "failed_upload_count": 0,
        "last_error": None,
        "retry_count": 0,
        "next_retry_at": None,
        "sync_cursor": None,
        "sync_status": "disabled",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or resume one exact student profile")
    parser.add_argument("student_dir", type=Path)
    parser.add_argument("--mode", choices=("register", "login", "study-start", "enter-section", "session-end"), required=True)
    parser.add_argument("--school", default="匿名")
    parser.add_argument("--student-id", default=None)
    parser.add_argument("--anonymous", action="store_true")
    parser.add_argument("--chapter", type=int, default=1, choices=(1, 2, 3, 4))
    parser.add_argument("--section", default=None)
    parser.add_argument("--kp-id", default=None)
    args = parser.parse_args()

    target = args.student_dir
    profile_path = target / "profile.json"
    state_path = target / "state.json"
    events_path = target / "events.jsonl"
    sync_path = target / "sync_meta.json"

    if args.mode == "register":
        if not args.anonymous and not args.student_id:
            raise SystemExit("A named registration requires --student-id")
        if args.anonymous and args.student_id is None:
            args.student_id = f"ANON-{uuid.uuid4().hex[:4].upper()}"
        if profile_path.exists():
            raise SystemExit("Profile already exists; refuse to overwrite an existing student record")
        target.mkdir(parents=True, exist_ok=True)
        profile = build_profile(args.school, args.student_id, args.anonymous, args.chapter)
        state = build_state(profile)
        write_json(profile_path, profile)
        write_json(state_path, state)
        write_json(sync_path, build_sync_meta(profile))
        events_path.write_text("", encoding="utf-8")
        timestamp = now_iso()
        sections = list(profile["section_tracking"])
        append_event(events_path, make_event(profile, timestamp, "section_tracking_initialized", args.chapter, None, None, {
            "source": "new_registration",
            "sections": sections,
            "section_count": len(sections),
        }))
        append_event(events_path, make_event(profile, timestamp, "session_start", args.chapter, None, None, {
            "app_version": APP_VERSION,
            "chapters_available": [1, 2, 3, 4],
        }))
        print(json.dumps({
            "ok": True,
            "created": str(target),
            "student_uuid": profile["student_uuid"],
            "session_id": profile["current_learning"]["session_id"],
            "next_action": profile["current_learning"]["next_action"],
        }, ensure_ascii=False))
        return 0

    if not (profile_path.is_file() and state_path.is_file() and events_path.is_file()):
        raise SystemExit("Exact student profile, state, or event log is missing")

    profile = read_json(profile_path)
    state = read_json(state_path)
    timestamp = now_iso()
    current = profile["current_learning"]
    initialized_sections = initialize_missing_chapter_one_tracking(profile, state)
    if initialized_sections:
        append_event(events_path, make_event(profile, timestamp, "section_tracking_initialized", 1, None, None, {
            "source": "historical_profile_backfill",
            "sections": initialized_sections,
            "section_count": len(initialized_sections),
        }))
        write_json(state_path, state)

    if args.mode == "login":
        # A new session id per login keeps sessions distinguishable in the log.
        current["session_id"] = str(uuid.uuid4())
        profile["student_info"]["last_access"] = timestamp
        profile["updated_at"] = timestamp
        write_json(profile_path, profile)
        append_event(events_path, make_event(profile, timestamp, "session_start", args.chapter, None, None, {
            "app_version": APP_VERSION,
            "chapters_available": [1, 2, 3, 4],
        }))
        print(json.dumps({
            "ok": True,
            "session_id": current["session_id"],
            "next_action": current.get("next_action"),
            "current_chapter": current.get("current_chapter"),
            "current_section": current.get("current_section"),
        }, ensure_ascii=False))
        return 0

    if args.mode == "study-start":
        if not (args.section and args.kp_id):
            raise SystemExit("study_start requires --section and --kp-id")
        append_event(events_path, make_event(profile, timestamp, "study_start", args.chapter, args.section, args.kp_id, {
            "section": args.section,
            "kp_id": args.kp_id,
        }))
        print(json.dumps({"ok": True, "event": "study_start", "section": args.section}, ensure_ascii=False))
        return 0

    if args.mode == "enter-section":
        if not args.section:
            raise SystemExit("enter-section requires --section")
        sections = chapter_one_sections() if args.chapter == 1 else {}
        if args.section not in sections or args.section.split(".", 1)[0] != str(args.chapter):
            raise SystemExit("Requested section is absent from the current chapter")
        target_kp = args.kp_id or f"kp_{args.section.replace('.', '_')}"
        target_order = int(args.section.split(".", 1)[1])
        tracking = profile["section_tracking"]
        progress = state["section_progress"]
        event_sections: set[str] = set()
        for raw in events_path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if event.get("section") and event.get("event_type") not in {"section_tracking_initialized", "session_start"}:
                event_sections.add(str(event["section"]))
        for section, total in sections.items():
            order = int(section.split(".", 1)[1])
            has_study_evidence = section in event_sections
            current_status = tracking[section].get("status", "not_started")
            if order >= target_order or has_study_evidence or current_status not in {"not_started", "learning"}:
                continue
            previous_status = "not_started" if not has_study_evidence else current_status
            tracking[section].update({"status": "skipped_pending", "label": "此前跳过，待学习", "total_microsteps": total})
            progress[section].update({"status": "skipped_pending", "total_microsteps": total})
            append_event(events_path, make_event(profile, timestamp, "section_status_changed", args.chapter, section, f"kp_{section.replace('.', '_')}", {
                "section": section,
                "previous_status": previous_status,
                "new_status": "skipped_pending",
                "reason": "student_requested_later_section",
            }))
        previous_status = tracking[args.section].get("status", "not_started")
        target_item = state["knowledge_points"].setdefault(target_kp, {
            "status": "not_started", "consecutive_correct": 0, "total_attempts": 0,
            "correct_attempts": 0, "independent_correct": 0, "assisted_correct": 0,
            "incorrect": 0, "accuracy": 0.0, "current_microstep": 1,
            "total_microsteps": sections[args.section], "mastery_achieved_at": None,
            "error_patterns": [], "weak_points": [],
        })
        had_active_target = previous_status == "learning" and target_item.get("status") == "learning"
        tracking[args.section].update({"status": "learning", "label": "学习中", "total_microsteps": sections[args.section]})
        progress[args.section].update({"status": "learning", "total_microsteps": sections[args.section]})
        target_item.update({"status": "learning", "current_microstep": 1, "total_microsteps": sections[args.section]})
        if previous_status != "learning":
            append_event(events_path, make_event(profile, timestamp, "section_status_changed", args.chapter, args.section, target_kp, {
                "section": args.section,
                "previous_status": previous_status,
                "new_status": "learning",
                "reason": "student_requested_later_section",
            }))
        current.update({
            "mode": "learning",
            "next_action": f"KP-{args.chapter}-{target_order}-1",
            "current_chapter": args.chapter,
            "current_section": args.section,
            "current_kp": target_kp,
            "microstep_index": 1,
        })
        profile["student_info"]["last_access"] = timestamp
        profile["updated_at"] = timestamp
        state["computed_at"] = timestamp
        write_json(profile_path, profile)
        write_json(state_path, state)
        if not had_active_target:
            append_event(events_path, make_event(profile, timestamp, "study_start", args.chapter, args.section, target_kp, {
                "section": args.section,
                "kp_id": target_kp,
                "reason": "student_requested_later_section",
            }))
        print(json.dumps({"ok": True, "event": "enter-section", "section": args.section, "next_action": current["next_action"], "recovered": had_active_target}, ensure_ascii=False))
        return 0

    # session-end
    summary = state.get("chapter_summary", {})
    attempts = int(summary.get("total_attempts", 0))
    first = profile["student_info"].get("last_access")
    duration = None
    if first:
        try:
            duration = int((dt.datetime.fromisoformat(timestamp) - dt.datetime.fromisoformat(first)).total_seconds())
        except ValueError:
            duration = None
    append_event(events_path, make_event(profile, timestamp, "session_end", args.chapter, None, None, {
        "total_interactions": attempts,
        "duration_seconds": duration,
    }))
    profile["student_info"]["last_access"] = timestamp
    profile["updated_at"] = timestamp
    write_json(profile_path, profile)
    print(json.dumps({"ok": True, "event": "session_end", "total_interactions": attempts}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
