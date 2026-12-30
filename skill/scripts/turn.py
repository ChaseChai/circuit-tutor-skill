#!/usr/bin/env python3
"""single-process turn orchestrator.

Why this exists (measured): launching a Python interpreter on this platform costs
~1.0 s of wall-clock before any work happens. A normal teaching turn used to call
two or three scripts -- prepare_turn, session_step --record-shown, and the answer
write -- so roughly 2-3 s per turn was pure process startup, completely hidden
behind "the skill feels slow".

This tool runs the needed operations inside ONE interpreter and prints a single
merged JSON document. It adds no teaching logic: it reuses the already verified
session_step and prepare_turn entry points unchanged, so behaviour cannot drift.

Writes remain strictly ordered and serial: answer submit -> prepare -> shown.

Usage:
  python turn.py <student_dir> --chapter 1 --section 1.2 --kp-id kp_1_2 \
      --answer-question-id KP-1-2-1-CHECK --answer-source 固定检查题 \
      --answer-text "<题干原文>" --answer-option "A. ..." --answer-option "B. ..." \
      --answer-option "C. ..." --answer-option "D. ..." \
      --student-answer A --correct-answer A --is-correct true \
      --microstep 1 --total-microsteps 6 --expected-next-action KP-1-2-1 \
      --prepare-action KP-1-2-2 --question-id KP-1-2-2-CHECK \
      --record-shown --compact
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import json
import re
import sys
import time
import uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS.parent


def action_parts(action: str | None) -> tuple[str, str, str] | None:
    match = re.fullmatch(r"KP-(\d+)-(\d+)-(\d+)", action or "")
    return match.groups() if match else None


def section_microstep_total(chapter: str, section: str) -> int | None:
    """Count the indexed microsteps of one section, so callers never have to
    hand-write --total-microsteps (a stale guess is rejected by the writer)."""
    manifest_path = SKILL_ROOT / "references" / "chapter_manifest.json"
    if not manifest_path.is_file():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    spec = manifest.get("chapters", {}).get(chapter)
    if not spec:
        return None
    index_path = SKILL_ROOT / spec["index"]
    if not index_path.is_file():
        return None
    index = json.loads(index_path.read_text(encoding="utf-8"))
    microsteps = (index.get("sections", {}).get(section) or {}).get("microsteps") or {}
    count = len([key for key in microsteps if key.isdigit()])
    return count or None


def call_module(module_name: str, argv: list[str]) -> tuple[int, str, str]:
    """Invoke one sibling script's CLI inside this interpreter.

    The sibling modules keep their logic in main() behind an argparse parser, so
    the cheapest correct way to reuse them is to hand them a temporary argv and
    capture what they print.
    """
    module = importlib.import_module(module_name)
    saved_argv = sys.argv
    stdout_buffer, stderr_buffer = io.StringIO(), io.StringIO()
    try:
        sys.argv = [str(SCRIPTS / f"{module_name}.py"), *argv]
        with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stderr_buffer):
            code = module.main()
    except SystemExit as exit_signal:
        code = exit_signal.code
        if isinstance(code, str):
            # Sibling scripts raise SystemExit("<reason>") on refusal; treat the
            # message as a failure reason rather than trying to cast it to int.
            stderr_buffer.write(code)
            code = 1
        else:
            code = int(code or 0)
    finally:
        sys.argv = saved_argv
    return code, stdout_buffer.getvalue(), stderr_buffer.getvalue()


def parse_json(text: str) -> dict | None:
    if not text:
        return None
    start = text.find("{")
    if start == -1:
        return None
    try:
        return json.loads(text[start:])
    except json.JSONDecodeError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one teaching turn's local writes in a single process")
    parser.add_argument("student_dir", type=Path)
    parser.add_argument("--chapter", required=True)
    parser.add_argument("--section", required=True)
    parser.add_argument("--kp-id", required=True)

    answer = parser.add_argument_group("answer submission (previous question)")
    answer.add_argument("--answer-question-id")
    answer.add_argument("--answer-source")
    answer.add_argument("--answer-text")
    answer.add_argument("--answer-option", dest="answer_options", action="append", default=[])
    answer.add_argument("--student-answer")
    answer.add_argument("--correct-answer")
    answer.add_argument("--answer-basis", dest="answer_basis",
                        choices=("source_answer", "core_conclusion", "recomputed"), default=None)
    answer.add_argument("--answer-basis-note", default=None)
    answer.add_argument("--is-correct", choices=("true", "false"))
    answer.add_argument("--is-independent", choices=("true", "false"), default="true")
    answer.add_argument("--error-type")
    answer.add_argument("--error-tag", dest="error_tags", action="append", default=[])
    answer.add_argument("--error-description")
    answer.add_argument("--hint-count", type=int, default=0)
    answer.add_argument("--time-spent-seconds", type=int)
    answer.add_argument("--microstep", type=int)
    answer.add_argument("--total-microsteps", type=int)
    answer.add_argument("--step-title", default="")
    answer.add_argument("--complete-microstep", action="store_true")
    answer.add_argument("--expected-next-action")
    answer.add_argument("--next-action")

    prepare = parser.add_argument_group("prepare next turn")
    prepare.add_argument("--prepare-action")
    prepare.add_argument("--prepare-snippet-lines", nargs=2, type=int)
    prepare.add_argument("--question-id")
    prepare.add_argument("--question-lines", nargs=2, type=int)
    prepare.add_argument("--require-question", action="store_true")
    prepare.add_argument("--image")
    prepare.add_argument("--session-cache", type=Path)
    prepare.add_argument("--output", type=Path)
    prepare.add_argument("--compact", action="store_true")
    prepare.add_argument("--packet-out", type=Path)

    shown = parser.add_argument_group("question_shown event")
    shown.add_argument("--record-shown", action="store_true")

    telemetry = parser.add_argument_group("telemetry (optional, no extra process)")
    telemetry.add_argument("--telemetry", action="store_true",
                           help="Append one turn_open record; closed later via --close-turn")
    telemetry.add_argument("--close-turn", default=None,
                           help="turn_id of the previous turn; its reply length is known now")
    telemetry.add_argument("--reply-chars", type=int, default=None)
    telemetry.add_argument("--tool-calls", type=int, default=None)
    telemetry.add_argument("--turn-mode", choices=("teaching", "judge", "report", "setup", "other"),
                           default="teaching")
    telemetry.add_argument("--turn-note", default=None)

    args = parser.parse_args()
    started = time.perf_counter()

    # Preparing the next action IS the pointer target, so let callers omit
    # --next-action instead of repeating themselves (fewer arguments to get wrong).
    if not args.next_action and args.prepare_action:
        args.next_action = args.prepare_action

    result: dict[str, object] = {"ok": True, "phases": [], "processes": 1}
    prepared_chars: int | None = None
    telemetry_module = None

    def write_telemetry() -> None:
        """Record this turn even when a later phase refused, so failures are measured
        too. Telemetry rides along with a process that was going to start anyway."""
        nonlocal telemetry_module
        if not args.telemetry:
            return
        if telemetry_module is None:
            telemetry_module = importlib.import_module("log_turn")
        turn_id = str(uuid.uuid4())
        telemetry_module.append(args.student_dir, {
            "kind": "turn_open",
            "turn_id": turn_id,
            "ts": telemetry_module.now_iso(),
            "chapter": args.chapter,
            "action": args.prepare_action or args.answer_question_id,
            "payload_chars": prepared_chars,
            "local_ms": round((time.perf_counter() - started) * 1000, 1),
            "process_calls": 1,
        })
        result["telemetry"] = {"turn_id": turn_id, "closed_previous": args.close_turn or None}
        if args.close_turn:
            telemetry_module.append(args.student_dir, {
                "kind": "turn_close",
                "turn_id": args.close_turn,
                "ts": telemetry_module.now_iso(),
                "reply_chars": args.reply_chars,
                "tool_calls": args.tool_calls,
                "mode": args.turn_mode,
                "note": telemetry_module.clean_note(args.turn_note),
            })

    def fail(phase: str, code: int, message: str) -> int:
        result["ok"] = False
        result["failed_at"] = phase
        result["error"] = (message or "").strip()[:400]
        write_telemetry()
        print(json.dumps(result, ensure_ascii=False))
        return code

    # 1) Answer submission for the previous question (mutates the pointer).
    if args.answer_question_id:
        argv = [str(args.student_dir), "--chapter", args.chapter, "--section", args.section,
                "--kp-id", args.kp_id, "--question-id", args.answer_question_id,
                "--source", args.answer_source or "", "--question-text", args.answer_text or ""]
        for option in args.answer_options:
            argv += ["--question-option", option]
        argv += ["--student-answer", args.student_answer or "", "--correct-answer", args.correct_answer or "",
                 "--is-correct", args.is_correct or "false", "--is-independent", args.is_independent,
                 "--microstep", str(args.microstep), "--total-microsteps", str(args.total_microsteps),
                 "--expected-next-action", args.expected_next_action or ""]
        if args.step_title:
            argv += ["--step-title", args.step_title]
        if args.complete_microstep:
            argv.append("--complete-microstep")
        if args.next_action:
            argv += ["--next-action", args.next_action]
        if args.answer_basis:
            argv += ["--answer-basis", args.answer_basis]
        if args.answer_basis_note:
            argv += ["--answer-basis-note", args.answer_basis_note]
        if args.error_type:
            argv += ["--error-type", args.error_type]
        for tag in args.error_tags:
            argv += ["--error-tag", tag]
        if args.error_description:
            argv += ["--error-description", args.error_description]
        if args.hint_count:
            argv += ["--hint-count", str(args.hint_count)]
        if args.time_spent_seconds is not None:
            argv += ["--time-spent-seconds", str(args.time_spent_seconds)]
        code, out, err = call_module("session_step", argv)
        result["phases"].append({"name": "answer_submitted", "code": code, "payload": parse_json(out)})
        if code != 0:
            return fail("answer_submitted", code, err or out)

    # 2) Prepare the next turn's assets (read-only with respect to student data).
    if args.prepare_action or args.prepare_snippet_lines:
        argv = ["--chapter", args.chapter]
        if args.prepare_action:
            argv += ["--action", args.prepare_action]
        else:
            argv += ["--snippet-lines", str(args.prepare_snippet_lines[0]), str(args.prepare_snippet_lines[1])]
        if args.question_id:
            argv += ["--question-id", args.question_id]
        if args.question_lines:
            argv += ["--question-lines", str(args.question_lines[0]), str(args.question_lines[1])]
        if args.require_question:
            argv.append("--require-question")
        if args.image:
            argv += ["--image", args.image]
        if args.session_cache:
            argv += ["--session-cache", str(args.session_cache)]
        if args.output:
            argv += ["--output", str(args.output)]
        if args.compact:
            argv.append("--compact")
        if args.packet_out:
            argv += ["--packet-out", str(args.packet_out)]
        code, out, err = call_module("prepare_turn", argv)
        prepared_chars = len(out)
        result["phases"].append({"name": "prepared", "code": code, "payload": parse_json(out)})
        if code != 0:
            return fail("prepared", code, err or out)

    # 3) question_shown must exist before the question becomes visible.
    if args.record_shown:
        if not args.question_id:
            raise SystemExit("--record-shown requires --question-id")
        # Neither number needs to be written by hand: the microstep comes from the
        # action being prepared, the total from the chapter index. A hand-written
        # guess is rejected by the writer as "does not match the chapter index".
        shown_microstep = args.microstep
        if shown_microstep is None:
            parts = action_parts(args.prepare_action)
            shown_microstep = int(parts[2]) if parts else 1
        shown_total = args.total_microsteps or section_microstep_total(args.chapter, args.section) or 1
        argv = [str(args.student_dir), "--chapter", args.chapter, "--section", args.section,
                "--kp-id", args.kp_id, "--question-id", args.question_id,
                "--source", args.answer_source or "固定检查题",
                "--record-shown", "--microstep", str(shown_microstep),
                "--total-microsteps", str(shown_total)]
        code, out, err = call_module("session_step", argv)
        result["phases"].append({"name": "question_shown", "code": code, "payload": parse_json(out)})
        if code != 0:
            return fail("question_shown", code, err or out)

    # Surface the next turn's pointer directly: callers should not have to hunt
    # through the phase array (its length varies with which phases ran).
    prepared_phase = next((phase for phase in result["phases"]
                           if phase["name"] == "prepared" and phase.get("payload")), None)
    if prepared_phase:
        payload = prepared_phase["payload"]
        result["next"] = {
            "action": payload.get("action"),
            "question_id": (payload.get("question") or {}).get("id"),
            "lines": payload.get("lines"),
        }

    write_telemetry()

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
