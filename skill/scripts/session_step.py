#!/usr/bin/env python3
"""Single-pass local state/event writer for circuit-tutor.

This script performs one precise student-state transition without scanning other
student directories. It does not contain teaching facts; those remain in the
chapter source selected by references/chapter_manifest.json.

test10 changes over test9:
- Mastery is decided here, by threshold, on every answer_submitted; a
  mastery_achieved event is appended the moment a knowledge point first crosses
  its threshold. The status is never left at "learning" once the threshold is met.
- event_id and session_id are always UUID v4; date- or timestamp-derived ids are
  no longer produced.
- time_spent_seconds is captured instead of being hardcoded to null.
- question_shown, hint_requested and study_start can be appended explicitly.
- Option labels for the four-choice card are emitted with letter + full text so
  the client renders non-empty option rows.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any


MANIFEST_RELATIVE = "references/chapter_manifest.json"

# Knowledge points whose mastery requires three consecutive independent correct
# answers (comprehensive topics: KCL/KVL, power direction, controlled sources).
COMPREHENSIVE_KEYWORDS = (
    "kcl", "kvl", "功率", "power", "受控源", "controlled",
    "1_4", "1_11", "1_5", "1_9", "1_10",
)
DEFAULT_MASTERY_THRESHOLD = 2
COMPREHENSIVE_MASTERY_THRESHOLD = 3
# Maximum attempts before an unmastered knowledge point is marked needs_review.
MAX_ATTEMPTS_BEFORE_REVIEW = 6


def mastery_threshold(kp_id: str) -> int:
    """Return the consecutive-independent-correct threshold for a knowledge point."""
    lowered = kp_id.lower()
    if any(keyword in lowered for keyword in COMPREHENSIVE_KEYWORDS):
        return COMPREHENSIVE_MASTERY_THRESHOLD
    return DEFAULT_MASTERY_THRESHOLD



def read_manifest(skill_root: Path) -> dict[str, Any]:
    return json.loads((skill_root / MANIFEST_RELATIVE).read_text(encoding="utf-8"))


def get_chapter_spec(skill_root: Path, chapter: int) -> dict[str, Any]:
    try:
        return read_manifest(skill_root)["chapters"][str(chapter)]
    except KeyError as error:
        raise SystemExit(f"Chapter {chapter} is absent from chapter_manifest.json") from error


def load_section_specs(skill_root: Path, chapter: int) -> dict[str, tuple[str, int]]:
    manifest = read_manifest(skill_root)
    spec = manifest.get("chapters", {}).get(str(chapter))
    if not spec:
        raise SystemExit(f"Chapter {chapter} is absent from chapter_manifest.json")
    index_path = skill_root / spec["index"]
    result: dict[str, tuple[str, int]] = {}
    if index_path.is_file():
        index = json.loads(index_path.read_text(encoding="utf-8"))
        for section, section_spec in index.get("sections", {}).items():
            result[section] = (section_spec["title"], len(section_spec.get("microsteps", {})))
    return result


def load_diagnostic_items(skill_root: Path) -> dict[str, tuple[int, int]]:
    spec = get_chapter_spec(skill_root, 1)
    index = json.loads((skill_root / spec["index"]).read_text(encoding="utf-8"))
    return {question_id: tuple(line_range) for question_id, line_range in index.get("diagnostic_items", {}).items()}


def now_iso() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat()


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_event(path: Path, event: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


SECTION_LABELS = {
    "not_started": "未开始",
    "skipped_pending": "此前跳过，待学习",
    "learning": "学习中",
    "mastered": "已掌握",
    "needs_review": "需复习",
}


def sync_section_status(profile: dict[str, Any], state: dict[str, Any], events_path: Path,
                        timestamp: str, chapter: int, section: str, kp_id: str,
                        new_status: str, reason: str) -> bool:
    """Synchronize one real section-status transition and append its event once."""
    tracking = profile.setdefault("section_tracking", {}).setdefault(section, {})
    progress = state.setdefault("section_progress", {}).setdefault(section, {})
    previous_status = tracking.get("status", "not_started")
    tracking["status"] = new_status
    tracking["label"] = SECTION_LABELS[new_status]
    progress["status"] = new_status
    if previous_status == new_status:
        return False
    append_event(events_path, make_event(profile, timestamp, "section_status_changed", chapter, section, kp_id, {
        "section": section,
        "previous_status": previous_status,
        "new_status": new_status,
        "reason": reason,
    }))
    return True


def maybe_record_diagnostic_completed(profile: dict[str, Any], events_path: Path,
                                      timestamp: str, section: str, kp_id: str) -> bool:
    """Append one summary only after all five first-chapter diagnostic answers exist."""
    required_ids = [f"CH01-DIAG-0{number}" for number in range(1, 6)]
    events: list[dict[str, Any]] = []
    for raw in events_path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    session_id = profile["current_learning"]["session_id"]
    if any(event.get("event_type") == "diagnostic_completed" and event.get("session_id") == session_id
           for event in events):
        return False
    latest_answers: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("event_type") != "answer_submitted" or event.get("session_id") != session_id:
            continue
        payload = event.get("payload", {})
        question_id = payload.get("question_id")
        if event.get("chapter") == 1 and payload.get("source") == "诊断测试" and question_id in required_ids:
            latest_answers[question_id] = payload
    if set(latest_answers) != set(required_ids):
        return False
    append_event(events_path, make_event(profile, timestamp, "diagnostic_completed", 1, section, kp_id, {
        "question_ids": required_ids,
        "question_count": len(required_ids),
        "correct_count": sum(1 for payload in latest_answers.values() if payload.get("is_correct")),
        "completed_by": "all_diagnostic_answers_recorded",
    }))
    return True


def load_scoped_source_text(skill_root: Path, chapter: int, section: str, source: Path,
                            source_relative: str, source_kind: str | None = None) -> str:
    """Read only the indexed question blocks needed for the declared source kind."""
    try:
        spec = get_chapter_spec(skill_root, chapter)
        index_path = skill_root / spec["index"]
        index = json.loads(index_path.read_text(encoding="utf-8"))
        if source_kind == "诊断测试":
            ranges = [
                {"range": value} for value in index.get("diagnostic_items", {}).values()
            ]
        else:
            section_spec = index.get("sections", {}).get(section)
            if not section_spec:
                return source.read_text(encoding="utf-8")
            ranges = list(section_spec.get("fixed_question_blocks", [])) + list(section_spec.get("textbook_example_question_blocks", []))
        if not ranges:
            return source.read_text(encoding="utf-8")
        needed = sorted(ranges, key=lambda block: block.get("range", (0, 0))[0])
        max_end = max(block.get("range", (0, 0))[1] for block in needed)
        kept: list[str] = []
        with source.open(encoding="utf-8") as handle:
            for line_no, line in enumerate(handle, start=1):
                if line_no > max_end:
                    break
                kept.append(line.rstrip("\n"))
        blocks: list[str] = []
        for block in needed:
            start, end = block.get("range", (0, 0))
            if 1 <= start <= end <= len(kept):
                blocks.append("\n".join(kept[start - 1:end]))
        scoped = "\n".join(blocks)
        return scoped if scoped else source.read_text(encoding="utf-8")
    except Exception:
        return source.read_text(encoding="utf-8")


def find_source_answer_marker(skill_root: Path, args: argparse.Namespace) -> bool:
    """Check whether the chapter source states the answer for THIS question.

    A large share of the fixed questions were authored without a `正确答案：X。`
    marker, so the chapter source holds no internal answer for them. That fact
    must be visible to the caller instead of being papered over: such a question
    cannot be judged "by the source answer" because there is no source answer.

    The search stops at the next `题干：` line, so a later question's marker can
    never validate this one.
    """
    chapter_spec = get_chapter_spec(skill_root, args.chapter)
    source = skill_root / chapter_spec["source"]
    lines = source.read_text(encoding="utf-8").splitlines()
    question_index = next((index for index, line in enumerate(lines) if args.question_text in line), None)
    if question_index is None:
        return False
    expected = f"正确答案：{args.correct_answer}"
    for line in lines[question_index + 1: question_index + 61]:
        if "题干：" in line or "题干:" in line:
            break
        if expected in line:
            return True
    return False


def validate_fixed_question(args: argparse.Namespace, skill_root: Path) -> dict[str, Any] | None:
    if args.source not in {"诊断测试", "固定检查题", "教材例题"}:
        return None
    chapter_spec = get_chapter_spec(skill_root, args.chapter)
    if args.source == "教材例题" and not chapter_spec.get("supports_textbook_examples", False):
        raise SystemExit("Current chapter does not permit textbook-example submissions")
    source_relative = chapter_spec["source"]
    source = skill_root / source_relative
    source_text = load_scoped_source_text(skill_root, args.chapter, args.section, source, source_relative, args.source)
    if args.question_text not in source_text:
        raise SystemExit(f"Fixed-question text is absent from {source_relative}; refuse to write")

    source_has_answer = find_source_answer_marker(skill_root, args)
    if args.answer_basis == "source_answer" and not source_has_answer:
        raise SystemExit(
            "This question carries no 正确答案 marker in the chapter source, so it cannot be judged "
            "by source_answer; resubmit with --answer-basis core_conclusion (or recomputed) so the "
            "recorded basis matches how the verdict was actually reached"
        )
    basis_proof = {
        "answer_basis": args.answer_basis,
        "answer_source_marker_present": source_has_answer,
    }

    if args.source == "诊断测试":
        if len(args.question_options) != 4 or any(not option.strip() for option in args.question_options):
            raise SystemExit("Diagnostic submission requires exactly four non-empty A-D options")
        missing_options = [option for option in args.question_options if option not in source_text]
        if missing_options:
            raise SystemExit(f"Diagnostic options are absent from {source_relative}; refuse to write")
        return {
            "source": source_relative,
            "question_id": args.question_id,
            "question_text_present": True,
            "options_present": True,
            "option_labels_present": False,
            **basis_proof,
        }
    if len(args.question_options) != 4 or any(not option.strip() for option in args.question_options):
        raise SystemExit("Fixed-question submission requires exactly four non-empty A-D options")
    missing_options = [option for option in args.question_options if option not in source_text]
    if missing_options:
        raise SystemExit(f"Fixed-question options are absent from {source_relative}; refuse to write")
    if args.option_labels:
        if len(args.option_labels) != 4:
            raise SystemExit("Card labels must cover exactly four options")
        for index, (letter, label) in enumerate(zip("ABCD", args.option_labels)):
            option_text = args.question_options[index]
            if not label.strip() or not label.strip().startswith(f"{letter}."):
                raise SystemExit(
                    f"Card label {letter} must start with '{letter}.' and carry the option text; "
                    "an empty or letter-only label renders blank option rows in the client"
                )
            if label.strip() not in source_text and option_text not in label:
                raise SystemExit(f"Card label {letter} does not reproduce the indexed option text")
    return {
        "source": source_relative,
        "question_id": args.question_id,
        "question_text_present": True,
        "options_present": True,
        "option_labels_present": bool(args.option_labels),
        **basis_proof,
    }


def make_event(profile: dict[str, Any], timestamp: str, event_type: str,
               chapter: int, section: str | None, kp_id: str | None, payload: dict[str, Any]) -> dict[str, Any]: 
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


def update_summary(state: dict[str, Any]) -> None:
    attempts = 0
    correct = 0
    independent = 0
    assisted = 0
    incorrect = 0
    for item in state.get("knowledge_points", {}).values():
        attempts += int(item.get("total_attempts", 0))
        correct += int(item.get("correct_attempts", 0))
        independent += int(item.get("independent_correct", 0))
        assisted += int(item.get("assisted_correct", 0))
        incorrect += int(item.get("incorrect", 0))
    summary = state.setdefault("chapter_summary", {})
    summary.update({
        "total_attempts": attempts,
        "correct_attempts": correct,
        "independent_correct": independent,
        "assisted_correct": assisted,
        "incorrect": incorrect,
        "accuracy": round(correct / attempts, 3) if attempts else 0.0,
        "learning_kps": sum(1 for x in state.get("knowledge_points", {}).values() if x.get("status") == "learning"),
        "mastered_kps": sum(1 for x in state.get("knowledge_points", {}).values() if x.get("status") == "mastered"),
        "needs_review_kps": sum(1 for x in state.get("knowledge_points", {}).values() if x.get("status") == "needs_review"),
    })


def replay_events(state: dict[str, Any], events_path: Path) -> list[str]:
    """Recompute every knowledge point's counters and mastery from events.jsonl.

    Returns the list of inconsistencies that were corrected. events.jsonl stays
    the single source of truth, so whenever a cache value disagrees with the
    replayed value the cache is rewritten to match the log.
    """
    if not events_path.is_file():
        return []
    replayed: dict[str, dict[str, Any]] = {}
    for line in events_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("event_type") != "answer_submitted":
            continue
        kp_id = event.get("kp_id")
        if not kp_id:
            continue
        payload = event.get("payload", {})
        timestamp = event.get("timestamp")
        item = replayed.setdefault(kp_id, {
            "status": "learning", "consecutive_correct": 0, "total_attempts": 0,
            "correct_attempts": 0, "independent_correct": 0, "assisted_correct": 0,
            "incorrect": 0, "accuracy": 0.0, "weak_points": [], "error_patterns": [],
            "mastery_achieved_at": None, "first_study_at": timestamp, "last_study_at": timestamp,
            "total_time_spent_seconds": 0,
        })
        is_correct = bool(payload.get("is_correct"))
        is_independent = bool(payload.get("is_independent", True))
        before = int(item["consecutive_correct"])
        item["total_attempts"] += 1
        if is_correct:
            item["correct_attempts"] += 1
            if is_independent:
                item["independent_correct"] += 1
                item["consecutive_correct"] = before + 1
        else:
            item["incorrect"] += 1
            item["consecutive_correct"] = 0
            for tag in payload.get("error_tags") or []:
                if tag not in item["weak_points"]:
                    item["weak_points"].append(tag)
        item["accuracy"] = round(item["correct_attempts"] / item["total_attempts"], 3)
        item["last_study_at"] = timestamp
        seconds = payload.get("time_spent_seconds")
        if isinstance(seconds, (int, float)):
            item["total_time_spent_seconds"] += int(seconds)
        threshold = mastery_threshold(kp_id)
        if item["consecutive_correct"] >= threshold:
            item["status"] = "mastered"
            if item["mastery_achieved_at"] is None:
                item["mastery_achieved_at"] = timestamp
        elif item["total_attempts"] >= MAX_ATTEMPTS_BEFORE_REVIEW:
            item["status"] = "needs_review"

    corrections: list[str] = []
    points = state.setdefault("knowledge_points", {})
    for kp_id, replayed_item in replayed.items():
        cached = points.get(kp_id)
        if cached is None:
            points[kp_id] = replayed_item
            corrections.append(f"{kp_id}: created from event replay")
            continue
        for field in ("status", "consecutive_correct", "total_attempts", "correct_attempts",
                      "independent_correct", "assisted_correct", "incorrect", "accuracy",
                      "mastery_achieved_at"):
            if cached.get(field) != replayed_item.get(field):
                corrections.append(f"{kp_id}.{field}: {cached.get(field)!r} -> {replayed_item.get(field)!r}")
                cached[field] = replayed_item[field]
    # A knowledge point with no answer events must never claim mastery.
    for kp_id, cached in points.items():
        if kp_id not in replayed and cached.get("status") == "mastered":
            corrections.append(f"{kp_id}.status: mastered -> not_started (no answer events)")
            cached["status"] = "not_started"
            cached["mastery_achieved_at"] = None
    return corrections


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply one local circuit tutor state transition")
    parser.add_argument("student_dir", type=Path)
    parser.add_argument("--chapter", type=int, required=True, choices=(1, 2, 3, 4))
    parser.add_argument("--section", required=True)
    parser.add_argument("--kp-id", required=True)
    parser.add_argument("--question-id")
    parser.add_argument("--source")
    parser.add_argument("--question-text")
    parser.add_argument("--question-option", dest="question_options", action="append", default=[])
    parser.add_argument("--option-label", dest="option_labels", action="append", default=[],
                        help="Card label per option, must be '<letter>. <full option text>'; repeat four times")
    parser.add_argument("--student-answer")
    parser.add_argument("--correct-answer")
    parser.add_argument("--answer-basis", dest="answer_basis",
                        choices=("source_answer", "core_conclusion", "recomputed"),
                        default="source_answer",
                        help="How the verdict was reached. source_answer requires a 正确答案 marker in the chapter source.")
    parser.add_argument("--answer-basis-note", default=None,
                        help="Short note on the basis, e.g. which microstep conclusion the verdict used")
    parser.add_argument("--is-correct", choices=("true", "false"))
    parser.add_argument("--is-independent", choices=("true", "false"), default="true")
    parser.add_argument("--error-type", default=None)
    parser.add_argument("--error-tag", dest="error_tags", action="append", default=[])
    parser.add_argument("--error-description", default=None)
    parser.add_argument("--time-spent-seconds", type=int, default=None)
    parser.add_argument("--hint-count", type=int, default=0)
    parser.add_argument("--difficulty-level", type=int, default=None)
    parser.add_argument("--microstep", type=int, required=True)
    parser.add_argument("--total-microsteps", type=int, required=True)
    parser.add_argument("--step-title", default="")
    parser.add_argument("--complete-microstep", action="store_true")
    parser.add_argument("--complete-without-question", action="store_true")
    parser.add_argument("--expected-next-action")
    parser.add_argument("--next-action")
    parser.add_argument("--record-shown", action="store_true",
                        help="Append a question_shown event for the question about to be displayed")
    parser.add_argument("--record-hint", action="store_true",
                        help="Append a hint_requested event")
    parser.add_argument("--hint-level", type=int, default=None)
    parser.add_argument("--hint-content", default=None)
    parser.add_argument("--rebuild-state", action="store_true",
                        help="Recompute state.json from events.jsonl and report mastery consistency")
    args = parser.parse_args()

    skill_root = Path(__file__).resolve().parent.parent
    section_specs = load_section_specs(skill_root, args.chapter)
    if args.section not in section_specs:
        raise SystemExit(f"Unknown section: {args.section}")
    if args.section.split(".", 1)[0] != str(args.chapter):
        raise SystemExit("Section does not belong to requested chapter")
    expected_total = section_specs[args.section][1]
    diagnostic_items = load_diagnostic_items(skill_root) if args.chapter == 1 else {}
    is_diagnostic_submission = args.source == "诊断测试"
    if is_diagnostic_submission:
        if args.question_id not in diagnostic_items:
            raise SystemExit("Diagnostic submission requires a registered CH01-DIAG question_id")
        diagnostic_position = list(diagnostic_items).index(args.question_id) + 1
        if args.microstep != diagnostic_position or args.total_microsteps != len(diagnostic_items):
            raise SystemExit("Diagnostic microstep or total does not match the diagnostic index")
    else:
        if args.total_microsteps != expected_total:
            raise SystemExit("total_microsteps does not match the chapter index")
        if not 1 <= args.microstep <= expected_total:
            raise SystemExit("microstep is outside the chapter index range")
    if not args.student_dir.is_dir():
        raise SystemExit("Student directory does not exist; refuse to create an imprecise path")
    if args.complete_without_question and not args.complete_microstep:
        raise SystemExit("No-question completion must complete a microstep")

    profile_path = args.student_dir / "profile.json"
    state_path = args.student_dir / "state.json"
    events_path = args.student_dir / "events.jsonl"
    profile = read_json(profile_path)
    state = read_json(state_path)
    timestamp = now_iso()

    current = profile["current_learning"]
    if int(current.get("current_chapter", 1)) != args.chapter:
        raise SystemExit("Current chapter does not match transition request")
    if args.expected_next_action and current.get("next_action") != args.expected_next_action:
        raise SystemExit("Current next_action does not match transition request")

    # A question is only ever sent after question_shown has been appended; this
    # branch exists so the caller can record that fact before displaying the card.
    if args.rebuild_state:
        corrections = replay_events(state, events_path)
        state["computed_at"] = timestamp
        update_summary(state)
        write_json(state_path, state)
        print(json.dumps({
            "ok": True,
            "rebuilt": True,
            "corrections": corrections,
            "mastered_kps": state["chapter_summary"]["mastered_kps"],
            "learning_kps": state["chapter_summary"]["learning_kps"],
        }, ensure_ascii=False))
        return 0

    if args.record_shown:
        if not (args.question_id and args.source):
            raise SystemExit("question_shown requires question_id and source")
        append_event(events_path, make_event(profile, timestamp, "question_shown", args.chapter, args.section, args.kp_id, {
            "question_id": args.question_id,
            "source": args.source,
            "difficulty": args.difficulty_level,
            "step_number": args.microstep,
        }))
        print(json.dumps({"ok": True, "event": "question_shown", "question_id": args.question_id}, ensure_ascii=False))
        return 0

    if args.record_hint:
        if not args.question_id:
            raise SystemExit("hint_requested requires question_id")
        append_event(events_path, make_event(profile, timestamp, "hint_requested", args.chapter, args.section, args.kp_id, {
            "question_id": args.question_id,
            "hint_level": int(args.hint_level or 1),
            "hint_content": args.hint_content or "",
        }))
        print(json.dumps({"ok": True, "event": "hint_requested", "level": args.hint_level}, ensure_ascii=False))
        return 0

    if args.complete_without_question:
        if not args.expected_next_action or not args.next_action:
            raise SystemExit("No-question completion requires expected and next actions")
        if current.get("current_section") != args.section or current.get("current_kp") != args.kp_id:
            raise SystemExit("Current section or knowledge point does not match no-question completion request")
        if int(current.get("microstep_index", 0)) != args.microstep:
            raise SystemExit("Current microstep does not match no-question completion request")
        tracking = profile["section_tracking"][args.section]
        tracking["microsteps_completed"] = max(int(tracking.get("microsteps_completed", 0)), args.microstep)
        state["section_progress"][args.section]["microsteps_completed"] = tracking["microsteps_completed"]
        item = state.get("knowledge_points", {}).get(args.kp_id)
        if item is not None:
            item["current_microstep"] = args.microstep
            item["total_microsteps"] = args.total_microsteps
        append_event(events_path, make_event(profile, timestamp, "microstep_complete", args.chapter, args.section, args.kp_id, {
            "step": args.microstep,
            "total_steps": args.total_microsteps,
            "step_title": args.step_title,
            "completion_mode": "student_confirmed_no_question",
        }))
        profile["student_info"]["last_access"] = timestamp
        profile["updated_at"] = timestamp
        current["microstep_index"] = args.microstep + 1
        current["next_action"] = args.next_action
        state["computed_at"] = timestamp
        update_summary(state)
        write_json(profile_path, profile)
        write_json(state_path, state)
        print(json.dumps({"ok": True, "section": args.section, "kp_id": args.kp_id, "microstep": current["microstep_index"], "next_action": args.next_action}, ensure_ascii=False))
        return 0

    required_answer_fields = [args.question_id, args.source, args.question_text, args.student_answer, args.correct_answer, args.is_correct]
    if not all(required_answer_fields):
        raise SystemExit("Question completion requires all answer fields")
    if not args.expected_next_action:
        raise SystemExit("Question completion requires expected next_action")
    if not is_diagnostic_submission:
        if current.get("current_section") != args.section or current.get("current_kp") != args.kp_id:
            raise SystemExit("Current section or knowledge point does not match question completion request")
        if int(current.get("microstep_index", 0)) != args.microstep:
            raise SystemExit("Current microstep does not match question completion request")
    fixed_question_proof = validate_fixed_question(args, skill_root)
    is_correct = args.is_correct == "true"
    is_independent = args.is_independent == "true"

    item = state.setdefault("knowledge_points", {}).setdefault(args.kp_id, {
        "status": "learning", "consecutive_correct": 0, "total_attempts": 0,
        "correct_attempts": 0, "independent_correct": 0, "assisted_correct": 0,
        "incorrect": 0, "accuracy": 0.0, "current_microstep": args.microstep,
        "total_microsteps": args.total_microsteps, "weak_points": [], "error_patterns": [],
        "mastery_achieved_at": None,
    })
    item.setdefault("mastery_achieved_at", None)
    item.setdefault("first_study_at", timestamp)
    before = int(item.get("consecutive_correct", 0))
    was_mastered = item.get("status") == "mastered"
    item["total_attempts"] = int(item.get("total_attempts", 0)) + 1
    if is_correct:
        item["correct_attempts"] = int(item.get("correct_attempts", 0)) + 1
        if is_independent:
            item["independent_correct"] = int(item.get("independent_correct", 0)) + 1
            item["consecutive_correct"] = before + 1
        else:
            item["assisted_correct"] = int(item.get("assisted_correct", 0)) + 1
            item["consecutive_correct"] = before
    else:
        item["incorrect"] = int(item.get("incorrect", 0)) + 1
        item["consecutive_correct"] = 0
    item["accuracy"] = round(item["correct_attempts"] / item["total_attempts"], 3)
    item["current_microstep"] = args.microstep
    item["total_microsteps"] = args.total_microsteps
    item["last_study_at"] = timestamp
    if args.time_spent_seconds is not None:
        item["total_time_spent_seconds"] = int(item.get("total_time_spent_seconds", 0)) + int(args.time_spent_seconds)

    # Mastery is computed here, deterministically, from the threshold. A knowledge
    # point never stays at "learning" once consecutive_correct reaches the
    # threshold, and a knowledge point with no answers can never become mastered.
    threshold = mastery_threshold(args.kp_id)
    consecutive = int(item["consecutive_correct"])
    newly_mastered = False
    if consecutive >= threshold and item["total_attempts"] > 0:
        item["status"] = "mastered"
        if not was_mastered:
            item["mastery_achieved_at"] = timestamp
            newly_mastered = True
    elif int(item["total_attempts"]) >= MAX_ATTEMPTS_BEFORE_REVIEW and not was_mastered:
        item["status"] = "needs_review"
    else:
        item["status"] = "learning"

    # Keep error_patterns aggregated from the event stream.
    if not is_correct:
        patterns = {pattern["error_type"]: pattern for pattern in item.get("error_patterns", [])}
        for tag in (args.error_tags or []):
            entry = patterns.get(args.error_type or "UNKNOWN")
            if entry is None:
                entry = {"error_type": args.error_type or "UNKNOWN", "count": 0, "tags": [], "last_occurred": timestamp}
                patterns[entry["error_type"]] = entry
                item.setdefault("error_patterns", []).append(entry)
            entry["count"] = int(entry.get("count", 0)) + 1
            entry["last_occurred"] = timestamp
            if tag not in entry["tags"]:
                entry["tags"].append(tag)
            if tag not in item.get("weak_points", []):
                item.setdefault("weak_points", []).append(tag)

    payload = {
        "question_id": args.question_id,
        "source": args.source,
        "step_number": args.microstep,
        "question_text": args.question_text,
        "question_options": args.question_options,
        "question_option_labels": args.option_labels,
        "fixed_question_proof": fixed_question_proof,
        "student_answer": args.student_answer,
        "correct_answer": args.correct_answer,
        "is_correct": is_correct,
        "is_independent": is_independent,
        "answer_basis": args.answer_basis,
        "answer_source_marker_present": bool((fixed_question_proof or {}).get("answer_source_marker_present")),
        "answer_basis_note": args.answer_basis_note,
        "error_type": args.error_type,
        "error_tags": args.error_tags or [],
        "error_description": args.error_description,
        "time_spent_seconds": args.time_spent_seconds,
        "hint_count_before_answer": int(args.hint_count or 0),
        "consecutive_correct_before": before,
        "consecutive_correct_after": item["consecutive_correct"],
        "difficulty_level": args.difficulty_level,
        "knowledge_points": [args.kp_id],
        "mastery_status_after": item["status"],
        "mastery_threshold": threshold,
    }
    append_event(events_path, make_event(profile, timestamp, "answer_submitted", args.chapter, args.section, args.kp_id, payload))

    if newly_mastered:
        append_event(events_path, make_event(profile, timestamp, "mastery_achieved", args.chapter, args.section, args.kp_id, {
            "kp_id": args.kp_id,
            "consecutive_correct": item["consecutive_correct"],
            "threshold": threshold,
        }))
    if item["status"] == "needs_review" and not was_mastered:
        append_event(events_path, make_event(profile, timestamp, "review_marked", args.chapter, args.section, args.kp_id, {
            "kp_id": args.kp_id,
            "reason": "exceeded_max_attempts_without_mastery",
            "total_attempts": item["total_attempts"],
        }))

    if not is_diagnostic_submission:
        section_status = item["status"] if item["status"] in {"mastered", "needs_review"} else "learning"
        sync_section_status(
            profile, state, events_path, timestamp, args.chapter, args.section, args.kp_id,
            section_status,
            "mastery_status_updated" if section_status in {"mastered", "needs_review"} else "answer_submitted",
        )

    if args.chapter == 1 and args.source == "诊断测试":
        maybe_record_diagnostic_completed(profile, events_path, timestamp, args.section, args.kp_id)

    if args.complete_microstep:
        tracking = profile["section_tracking"][args.section]
        tracking["microsteps_completed"] = max(int(tracking.get("microsteps_completed", 0)), args.microstep)
        state["section_progress"][args.section]["microsteps_completed"] = tracking["microsteps_completed"]
        append_event(events_path, make_event(profile, timestamp, "microstep_complete", args.chapter, args.section, args.kp_id, {
            "step": args.microstep, "total_steps": args.total_microsteps, "step_title": args.step_title,
        }))

    profile["student_info"]["last_access"] = timestamp
    profile["updated_at"] = timestamp
    if not is_diagnostic_submission:
        profile["current_learning"]["current_chapter"] = args.chapter
        profile["current_learning"]["current_section"] = args.section
        profile["current_learning"]["current_kp"] = args.kp_id
        profile["current_learning"]["microstep_index"] = args.microstep + (1 if args.complete_microstep else 0)
        if args.next_action:
            profile["current_learning"]["next_action"] = args.next_action
    state["computed_at"] = timestamp
    update_summary(state)
    write_json(profile_path, profile)
    write_json(state_path, state)
    print(json.dumps({"ok": True, "section": args.section, "kp_id": args.kp_id, "microstep": profile["current_learning"]["microstep_index"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
