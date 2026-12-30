#!/usr/bin/env python3
"""measure the two costs we actually control, without the remote model.

Two modes:

  --load   Count the *thinking load* the model must carry: mandatory clauses
           (must/never/only) and conditional branches in the always-loaded
           context, in the once-per-session chapter rules, and in the per-turn
           snippet. This is the local proxy for "how much rule-scanning and
           re-checking the model is forced into" (the redundancy patterns the
           2026 overthinking papers describe).

  --wall   Run real teaching rounds end to end on a throwaway fixture and report
           wall-clock for each local phase (reset pointer / prepare turn / submit
           state). This is genuine wall-clock for the part we own; it isolates
           "non-model overhead" from remote inference time.

Neither mode touches real student records or teaching sources.

Usage:
  python bench_turn.py --load
  python bench_turn.py --wall 20 --chapter 1 --action KP-1-2-1
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANDATORY = re.compile(r"必须|不得|禁止|严禁|只能|仅可|一律|绝不|不要|不能")
CONDITIONAL = re.compile(r"若|如果|当[^，。]{0,12}时|一旦|命中")
ITEM = re.compile(r"^\s*(?:\d+\.|[-*])\s+", re.M)
MANIFEST = ROOT / "references" / "chapter_manifest.json"


def scan(text: str) -> dict[str, int]:
    return {
        "chars": len(text),
        "mandatory": len(MANDATORY.findall(text)),
        "conditional": len(CONDITIONAL.findall(text)),
        "items": len(ITEM.findall(text)),
    }


def strip_to_rules(text: str) -> str:
    """Chapter preamble = everything before the per-section teaching script."""
    for marker in ("\n# 八、", "\n## 八、", "\n# 8."):
        if marker in text:
            return text.split(marker)[0]
    return text


def chapter_sources() -> dict[str, Path]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))["chapters"]
    return {chapter: ROOT / spec["source"] for chapter, spec in manifest.items()}


def load_mode(chapter: str | None) -> int:
    report: dict[str, object] = {}

    skill_text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    report["skill_md"] = scan(skill_text)

    # Break SKILL.md down so the bulk is attributable.
    sections = re.split(r"(?m)^(#{2,3} .+)$", skill_text)
    rows = []
    index = 1
    while index < len(sections):
        name = sections[index].strip()
        body = sections[index + 1] if index + 1 < len(sections) else ""
        stats = scan(body)
        if stats["chars"] > 0:
            rows.append({"section": name, **stats})
        index += 2
    rows.sort(key=lambda r: (-r["mandatory"], -r["chars"]))
    report["skill_md_sections"] = rows[:10]

    sources = chapter_sources()
    targets = {chapter: sources[chapter]} if chapter else sources
    rules = {}
    for name, path in targets.items():
        rules[f"chapter_{name}_rules"] = scan(strip_to_rules(path.read_text(encoding="utf-8")))
    report["chapter_rule_preambles"] = rules

    # Per-turn snippet load for the selected chapter.
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))["chapters"]
    per_turn: dict[str, dict[str, float]] = {}
    for name, spec in manifest.items():
        if chapter and name != chapter:
            continue
        index_data = json.loads((ROOT / spec["index"]).read_text(encoding="utf-8"))
        lines = (ROOT / spec["source"]).read_text(encoding="utf-8").splitlines()
        totals = {"chars": 0, "mandatory": 0, "conditional": 0, "items": 0, "n": 0}
        for section_spec in index_data["sections"].values():
            for microstep, span in (section_spec.get("microsteps") or {}).items():
                if not microstep.isdigit():
                    continue
                text = "\n".join(lines[span[0] - 1:span[1]])
                stats = scan(text)
                for key in ("chars", "mandatory", "conditional", "items"):
                    totals[key] += stats[key]
                totals["n"] += 1
        if totals["n"]:
            per_turn[f"chapter_{name}_per_microstep_avg"] = {
                key: round(totals[key] / totals["n"], 1) for key in ("chars", "mandatory", "conditional", "items")
            }
    report["per_turn_snippet_average"] = per_turn

    always = report["skill_md"]["mandatory"]
    rules_total = sum(v["mandatory"] for v in report["chapter_rule_preambles"].values())
    turn_total = sum(v["mandatory"] for v in per_turn.values())
    report["totals"] = {
        "always_loaded_mandatory": always,
        "chapter_rules_mandatory": rules_total,
        "per_turn_mandatory": turn_total,
        "rules_to_scan_at_start": always + rules_total,
        "rules_to_scan_every_turn": always + turn_total,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def run(command: list[str], cwd: Path) -> float:
    started = time.perf_counter()
    completed = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    elapsed = time.perf_counter() - started
    if completed.returncode:
        raise SystemExit((completed.stderr or completed.stdout).strip()[:400])
    return elapsed


def wall_mode(repeats: int, chapter: str, action: str) -> int:
    """Compare one turn done in a single process against the same turn split
    across separate script calls. Process startup dominates local cost here, so
    this is the number that decides how a turn should be wired."""
    python = sys.executable
    section = ".".join(action.split("-")[1:3])
    kp_id = f"kp_{section.replace('.', '_')}"
    microstep = action.rsplit("-", 1)[-1]
    next_action = f"{action.rsplit('-', 1)[0]}-{int(microstep) + 1}"

    fixture_root = Path(tempfile.mkdtemp(prefix="circuit_tutor_bench_"))
    student_dir = fixture_root / "基准大学_BENCH"
    results: dict[str, dict[str, list[float]]] = {"single_process": {}, "separate_calls": {}}
    payload_chars: list[int] = []

    def reset() -> float:
        return run([python, "scripts/student_init.py", str(student_dir), "--mode", "enter-section",
                    "--chapter", chapter, "--section", section], ROOT)

    try:
        run([python, "scripts/student_init.py", str(student_dir), "--mode", "register",
             "--school", "基准大学", "--student-id", "BENCH"], ROOT)

        prepared = subprocess.run(
            [python, "scripts/prepare_turn.py", "--chapter", chapter, "--action", action,
             "--question-id", f"{action}-CHECK", "--compact", "--require-question"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        if prepared.returncode:
            raise SystemExit((prepared.stderr or prepared.stdout).strip()[:400])
        question = json.loads(prepared.stdout[prepared.stdout.index("{"):])["question"]

        # Benchmarks measure performance, not marking accuracy, so the verdict
        # basis is declared explicitly. Without this the writer refuses the
        # submission: most fixed questions carry no source answer marker.
        basis_argv = ["--answer-basis", "core_conclusion",
                      "--answer-basis-note", "bench_turn 性能基准；不涉及判题正确性"]

        answer_argv = [python, "scripts/session_step.py", str(student_dir), "--chapter", chapter,
                       "--section", section, "--kp-id", kp_id, "--question-id", question["id"],
                       "--source", "固定检查题", "--question-text", question["text"]]
        for key in "ABCD":
            answer_argv += ["--question-option", f"{key}. {question['options'][key]}"]
        answer_argv += ["--student-answer", "A", "--correct-answer", "A", "--is-correct", "true",
                        "--is-independent", "true", "--microstep", microstep, "--total-microsteps", "6",
                        "--expected-next-action", action, "--complete-microstep", "--next-action", next_action]
        answer_argv += basis_argv
        prepare_argv = [python, "scripts/prepare_turn.py", "--chapter", chapter, "--action", next_action,
                        "--question-id", f"{next_action}-CHECK", "--compact", "--require-question"]
        shown_argv = [python, "scripts/session_step.py", str(student_dir), "--chapter", chapter,
                      "--section", section, "--kp-id", kp_id, "--question-id", f"{next_action}-CHECK",
                      "--source", "固定检查题", "--record-shown", "--microstep", str(int(microstep) + 1),
                      "--total-microsteps", "6"]

        for _ in range(repeats):
            reset_seconds = reset()

            # One process for the whole turn.
            turn_argv = [python, "scripts/turn.py", str(student_dir), "--chapter", chapter,
                         "--section", section, "--kp-id", kp_id,
                         "--answer-question-id", question["id"], "--answer-source", "固定检查题",
                         "--answer-text", question["text"],
                         "--student-answer", "A", "--correct-answer", "A", "--is-correct", "true",
                         "--microstep", microstep, "--total-microsteps", "6",
                         "--expected-next-action", action, "--complete-microstep",
                         "--prepare-action", next_action, "--question-id", f"{next_action}-CHECK",
                         "--require-question", "--compact", "--record-shown"]
            for key in "ABCD":
                turn_argv += ["--answer-option", f"{key}. {question['options'][key]}"]
            turn_argv += basis_argv
            single = run(turn_argv, ROOT)
            results["single_process"].setdefault("turn", []).append(single)
            results["single_process"].setdefault("reset", []).append(reset_seconds)

            reset_seconds = reset()
            separate = run(answer_argv, ROOT) + run(prepare_argv, ROOT) + run(shown_argv, ROOT)
            results["separate_calls"].setdefault("turn", []).append(separate)
            results["separate_calls"].setdefault("reset", []).append(reset_seconds)
            payload_chars.append(len(prepared.stdout))
    finally:
        shutil.rmtree(fixture_root, ignore_errors=True)

    def summarize(values: list[float]) -> dict[str, float]:
        ordered = sorted(values)
        return {
            "p50_ms": round(statistics.median(ordered) * 1000, 1),
            "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] * 1000, 1),
        }

    single_ms = summarize(results["single_process"]["turn"])
    separate_ms = summarize(results["separate_calls"]["turn"])
    print(json.dumps({
        "mode": "wall",
        "repeats": repeats,
        "action": action,
        "single_process_turn": single_ms,
        "separate_calls_turn": separate_ms,
        "saved_ms": round(separate_ms["p50_ms"] - single_ms["p50_ms"], 1),
        "saved_pct": round((1 - single_ms["p50_ms"] / separate_ms["p50_ms"]) * 100, 1) if separate_ms["p50_ms"] else None,
        "reset_baseline_ms": summarize(results["single_process"]["reset"]),
        "payload_chars_p50": statistics.median(payload_chars) if payload_chars else None,
        "note": "Local wall-clock only. Process startup is ~1s on this platform, so call count dominates; remote model inference time is not included.",
    }, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--load", action="store_true", help="Count mandatory clauses and branches in the carried context")
    parser.add_argument("--wall", type=int, metavar="N", help="Run N real turns on a throwaway fixture and time local phases")
    parser.add_argument("--chapter", default="1")
    parser.add_argument("--action", default="KP-1-2-1")
    args = parser.parse_args()

    if args.load:
        return load_mode(None if args.chapter == "all" else args.chapter)
    if args.wall:
        return wall_mode(args.wall, args.chapter, args.action)
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
