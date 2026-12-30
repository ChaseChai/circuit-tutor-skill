#!/usr/bin/env python3
"""turn telemetry for real end-to-end measurement.

Why this exists: everything measurable on this machine has been measured (input
context, local wall-clock, rule load). What cannot be measured locally is the
remote model's thinking and inference time -- that only exists during a real
conversation. This tool records one line per turn during real sessions so the
end-to-end picture can be reconstructed afterwards instead of inferred.

Telemetry lives at `student_data/<student>/telemetry.jsonl`, separate from the
authoritative `events.jsonl`:

  - it is append-only and diagnostic only;
  - it never affects mastery, accuracy or any learning statistic;
  - it must not contain teaching content, question text or student answers.

Two record kinds are merged by `turn_id`:

  {"kind": "turn_open",  turn_id, ts, chapter, action, payload_chars, local_ms, process_calls}
  {"kind": "turn_close", turn_id, ts, reply_chars, tool_calls, mode, note}

`turn.py --telemetry` writes `turn_open` for the turn it just ran (zero extra
processes), and `--close-turn <id> --reply-chars N` closes the previous turn once
the reply length is known. Use this file directly only for backfill or reporting.

Usage:
  python log_turn.py <student_dir> --report
  python log_turn.py <student_dir> --open  --turn-id T1 --chapter 1 --action KP-1-2-1 --payload-chars 670 --local-ms 820
  python log_turn.py <student_dir> --close --turn-id T1 --reply-chars 380 --tool-calls 1
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import uuid
from pathlib import Path

TELEMETRY_NAME = "telemetry.jsonl"
MAX_NOTE = 80
MODES = ("teaching", "judge", "report", "setup", "other")


def now_iso() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat()


def telemetry_path(student_dir: Path) -> Path:
    if not student_dir.is_dir():
        raise SystemExit("Student directory does not exist; refuse to guess a path")
    return student_dir / TELEMETRY_NAME


def clean_note(value: str | None) -> str | None:
    if not value:
        return None
    flat = " ".join(value.split())
    if len(flat) > MAX_NOTE:
        raise SystemExit(f"note must be at most {MAX_NOTE} characters (no teaching content)")
    return flat


def append(student_dir: Path, record: dict) -> None:
    with telemetry_path(student_dir).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_records(student_dir: Path) -> list[dict]:
    path = student_dir / TELEMETRY_NAME
    if not path.is_file():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def merge_turns(records: list[dict]) -> list[dict]:
    turns: dict[str, dict] = {}
    for record in records:
        turn_id = record.get("turn_id")
        if not turn_id:
            continue
        turn = turns.setdefault(turn_id, {"turn_id": turn_id})
        for key, value in record.items():
            if key not in ("kind", "turn_id"):
                turn[key] = value
        turn["closed"] = turn.get("closed", False) or record.get("kind") == "turn_close"
    return sorted(turns.values(), key=lambda t: t.get("ts") or "")


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * fraction))], 1)


def report(student_dir: Path) -> int:
    turns = merge_turns(read_records(student_dir))
    closed = [t for t in turns if t.get("closed")]
    payload = [t["payload_chars"] for t in turns if isinstance(t.get("payload_chars"), int)]
    replies = [t["reply_chars"] for t in closed if isinstance(t.get("reply_chars"), int)]
    local = [t["local_ms"] for t in turns if isinstance(t.get("local_ms"), (int, float))]
    tools = [t["tool_calls"] for t in closed if isinstance(t.get("tool_calls"), int)]
    ratio = []
    for turn in closed:
        if isinstance(turn.get("reply_chars"), int) and isinstance(turn.get("payload_chars"), int) and turn["payload_chars"]:
            ratio.append(round(turn["reply_chars"] / turn["payload_chars"], 2))

    print(json.dumps({
        "telemetry": str(student_dir / TELEMETRY_NAME),
        "turns_total": len(turns),
        "turns_closed": len(closed),
        "turns_open_only": len(turns) - len(closed),
        "payload_chars": {"n": len(payload), "p50": percentile(payload, 0.5), "p95": percentile(payload, 0.95)},
        "reply_chars": {"n": len(replies), "p50": percentile(replies, 0.5), "p95": percentile(replies, 0.95)},
        "tool_calls": {"n": len(tools), "p50": percentile(tools, 0.5), "mean": round(statistics.mean(tools), 2) if tools else None},
        "local_ms": {"n": len(local), "p50": percentile(local, 0.5), "p95": percentile(local, 0.95)},
        "reply_to_payload_ratio": {"n": len(ratio), "p50": percentile(ratio, 0.5)},
        "modes": sorted({t.get("mode") for t in turns if t.get("mode")}),
        "note": "Input-side and local numbers are measured here. Reply length and tool calls come from the real session; remote inference time is not observable on this machine.",
    }, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Record and report one real turn's telemetry")
    parser.add_argument("student_dir", type=Path)
    parser.add_argument("--open", action="store_true", help="Append a turn_open record")
    parser.add_argument("--close", action="store_true", help="Append a turn_close record")
    parser.add_argument("--report", action="store_true", help="Aggregate telemetry for this student")
    parser.add_argument("--turn-id", default=None)
    parser.add_argument("--chapter")
    parser.add_argument("--action")
    parser.add_argument("--payload-chars", type=int, default=None)
    parser.add_argument("--local-ms", type=float, default=None)
    parser.add_argument("--process-calls", type=int, default=1)
    parser.add_argument("--reply-chars", type=int, default=None)
    parser.add_argument("--tool-calls", type=int, default=None)
    parser.add_argument("--mode", choices=MODES, default="teaching")
    parser.add_argument("--note", default=None)
    args = parser.parse_args()

    if args.report:
        return report(args.student_dir)

    turn_id = args.turn_id or str(uuid.uuid4())
    if args.open:
        for name, value in (("payload_chars", args.payload_chars), ("local_ms", args.local_ms), ("process_calls", args.process_calls)):
            if value is not None and value < 0:
                raise SystemExit(f"{name} must not be negative")
        append(args.student_dir, {
            "kind": "turn_open",
            "turn_id": turn_id,
            "ts": now_iso(),
            "chapter": args.chapter,
            "action": args.action,
            "payload_chars": args.payload_chars,
            "local_ms": args.local_ms,
            "process_calls": args.process_calls,
        })
        print(json.dumps({"ok": True, "recorded": "turn_open", "turn_id": turn_id}, ensure_ascii=False))
        return 0

    if args.close:
        if args.reply_chars is None:
            raise SystemExit("--close requires --reply-chars")
        append(args.student_dir, {
            "kind": "turn_close",
            "turn_id": turn_id,
            "ts": now_iso(),
            "reply_chars": args.reply_chars,
            "tool_calls": args.tool_calls,
            "mode": args.mode,
            "note": clean_note(args.note),
        })
        print(json.dumps({"ok": True, "recorded": "turn_close", "turn_id": turn_id}, ensure_ascii=False))
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
