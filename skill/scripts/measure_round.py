#!/usr/bin/env python3
"""per-turn input-context cost meter (IDEA 14 / latency baseline).

We cannot time the remote model from this machine, so we measure the *read set*
an agent must re-prefill for one teaching round in each architecture variant:

  A (whole)  : the whole chapter source file (references/第一章.md) every turn
  B (split)  : a per-section file every turn (older split-file layout)
  C (current): chapter index resolved in-process (never in context) + only the current
               microstep line range (+ the question block, which is inside it)

Reported per variant:
  - exact character counts (deterministic)
  - estimated input tokens (zh ~2 chars/token)
  - estimated TTFT seconds, calibrated to literature anchors
    (~2.5s @ 20k tok, ~8s @ 100k tok), used only as a comparable proxy.

Usage:
  python measure_round.py <root> --variant A|B|C --chapter 1 --section 1.4 [--microstep 1]
  python measure_round.py <root> --report            # all sections/chapters summary
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

TOK_PER_CHAR = 0.5  # ~2 chars per token for Chinese-heavy content
TTFT_BASE_S = 0.4
TTFT_S_PER_TOKEN = 0.00006875  # 20k tok -> ~1.78s slope, anchored to lit. range

MANIFEST = "references/chapter_manifest.json"
SKILL = "SKILL.md"


def chars_of(path: Path) -> int | None:
    if not path.is_file():
        return None
    return len(path.read_text(encoding="utf-8"))


def est_tokens(chars: int) -> int:
    return int(chars * TOK_PER_CHAR)


def est_ttft(tokens: int) -> float:
    return round(TTFT_BASE_S + tokens * TTFT_S_PER_TOKEN, 2)


def load_manifest(root: Path) -> dict:
    return json.loads((root / MANIFEST).read_text(encoding="utf-8"))["chapters"]


def chapter_paths(root: Path, chapter: str) -> tuple[dict, Path, Path]:
    spec = load_manifest(root)[chapter]
    return spec, root / spec["source"], root / spec["index"]


def read_set_a(root: Path, chapter: str) -> dict[str, int]:
    """Whole chapter source every turn.

    Roots without chapter_manifest.json fall back to the plain chapter file name
    instead of resolving through the manifest.
    """
    manifest_path = root / MANIFEST
    source = None
    if manifest_path.is_file():
        spec = json.loads(manifest_path.read_text(encoding="utf-8"))["chapters"].get(chapter)
        if spec:
            source = root / spec["source"]
    if source is None or not source.is_file():
        source = root / "references" / "第一章.md"
    out = {}
    n = chars_of(source)
    if n is not None:
        out[f"{source.name} (every turn)"] = n
    return out


def read_set_b(root: Path, chapter: str, section: str) -> dict[str, int]:
    """Older split-file layout: one file per section every turn."""
    root8 = root.parent  # caller passes the layout root; sections live one level down
    out = {}
    for rel in ["references/global_meta.md", f"references/sections/{section.replace('.', '_')}.md"]:
        n = chars_of(root8 / rel)
        if n is not None:
            out[f"{rel} (every turn)"] = n
    return out


def read_set_c(root: Path, chapter: str, section: str, microstep: int) -> tuple[dict[str, int], dict[str, int]]:
    """Current layout: verified index (once) + current microstep range (per turn)."""
    _, source, index_path = chapter_paths(root, chapter)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    lines = source.read_text(encoding="utf-8").splitlines()

    static = {"scripts/%s (once per session)" % index_path.name: chars_of(index_path) or 0}

    sec = index["sections"].get(section)
    if sec is None:
        return static, {}
    steps = sec.get("microsteps", {})
    key = str(microstep)
    span = steps.get(key) or steps.get("check")
    if span is None:
        span = sec["range"]
    start, end = span
    snippet_chars = sum(len(line) + 1 for line in lines[start - 1:end])
    return static, {"microstep %s.%s[%s] range" % (section, key, span): snippet_chars}


def summarize(label: str, per_turn: dict[str, int], static: dict[str, int] | None = None) -> dict:
    static = static or {}
    turn_chars = sum(per_turn.values())
    turn_tokens = est_tokens(turn_chars)
    static_chars = sum(static.values())
    static_tokens = est_tokens(static_chars)
    return {
        "variant": label,
        "per_turn_files": per_turn,
        "per_turn_chars": turn_chars,
        "per_turn_tokens": turn_tokens,
        "est_ttft_per_turn_s": est_ttft(turn_tokens),
        "static_once_files": static,
        "static_once_chars": static_chars,
        "static_once_tokens": static_tokens,
        "first_turn_chars": turn_chars + static_chars,
        "first_turn_est_ttft_s": est_ttft(turn_tokens + static_tokens),
    }


def all_sections(root: Path, chapter: str) -> list[tuple[str, int]]:
    _, _, index_path = chapter_paths(root, chapter)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    out = []
    for section, spec in index["sections"].items():
        steps = [k for k in spec.get("microsteps", {}) if k.isdigit()]
        first = min(steps, key=int) if steps else "1"
        out.append((section, int(first)))
    return out


def measure_payload(root: Path, chapter: str, actions: list[str], compact: bool) -> list[dict]:
    """Measure the real stdout size of prepare_turn for actual actions.

    Whatever the script prints is exactly what the model must carry. Full mode
    duplicates the question block and re-sends verbose contracts every turn;
    compact mode is the optimized path.
    """
    import subprocess
    import sys

    script = root / "scripts" / "prepare_turn.py"
    rows = []
    for action in actions:
        command = [sys.executable, str(script), "--chapter", chapter, "--action", action]
        if compact:
            command.append("--compact")
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        output = completed.stdout or ""
        rows.append({
            "action": action,
            "chars": len(output),
            "est_tokens": est_tokens(len(output)),
            "ok": '"ok": true' in output or '"ok":true' in output,
        })
    return rows


def actions_for_chapter(root: Path, chapter: str) -> list[str]:
    _, _, index_path = chapter_paths(root, chapter)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    out = []
    for section, spec in index["sections"].items():
        number = section.split(".")[-1]
        for microstep in (spec.get("microsteps") or {}):
            if microstep.isdigit():
                out.append(f"KP-{chapter}-{number}-{microstep}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--variant", choices=["A", "B", "C"], default="C")
    parser.add_argument("--chapter", default="1")
    parser.add_argument("--section", default="1.4")
    parser.add_argument("--microstep", type=int, default=1)
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--payload", action="store_true",
                        help="Measure real prepare_turn stdout size (full vs --compact)")
    parser.add_argument("--split-root", dest="split_root", type=Path, default=None, help="root of the split-file layout for the B baseline")
    parser.add_argument("--whole-root", dest="whole_root", type=Path, default=None, help="root used for the A baseline (whole-chapter read)")
    args = parser.parse_args()

    root = args.root
    if args.payload:
        chapters = [args.chapter] if args.chapter else ["1", "2", "3", "4"]
        rows = []
        for chapter in chapters:
            actions = actions_for_chapter(root, chapter)
            full = measure_payload(root, chapter, actions, compact=False)
            small = measure_payload(root, chapter, actions, compact=True)
            for a, b in zip(full, small):
                rows.append({
                    "chapter": chapter,
                    "action": a["action"],
                    "full_chars": a["chars"],
                    "compact_chars": b["chars"],
                    "reduction_pct": round((1 - b["chars"] / a["chars"]) * 100, 1) if a["chars"] else None,
                    "full_ok": a["ok"],
                    "compact_ok": b["ok"],
                })
        print(json.dumps({"report": "payload", "rows": rows}, ensure_ascii=False, indent=2))
        return 0

    if args.report:
        rows = []
        for chapter in ["1", "2", "3", "4"]:
            for section, step in all_sections(root, chapter):
                static, per_turn = read_set_c(root, chapter, section, step)
                c = summarize("C(current)", per_turn, static)
                row = {
                    "chapter": chapter,
                    "section": section,
                    "microstep": step,
                    "C_per_turn_chars": c["per_turn_chars"],
                    "C_per_turn_tokens": c["per_turn_tokens"],
                    "C_est_ttft_s": c["est_ttft_per_turn_s"],
                    "C_static_once_tokens": c["static_once_tokens"],
                }
                if args.whole_root:
                    a = summarize("A(whole)", read_set_a(args.whole_root, "1"), {SKILL: chars_of(args.whole_root / SKILL) or 0})
                    row["A_per_turn_tokens"] = a["per_turn_tokens"]
                    row["A_est_ttft_s"] = a["est_ttft_per_turn_s"]
                if args.split_root:
                    b_files = read_set_b(args.split_root, chapter, section)
                    b = summarize("B(split)", b_files, {SKILL: chars_of(args.split_root / SKILL) or 0})
                    row["B_per_turn_tokens"] = b["per_turn_tokens"]
                    row["B_est_ttft_s"] = b["est_ttft_per_turn_s"]
                if "A_per_turn_tokens" in row and row["A_per_turn_tokens"]:
                    row["C_vs_A_token_reduction_pct"] = round(
                        (1 - row["C_per_turn_tokens"] / row["A_per_turn_tokens"]) * 100, 1)
                rows.append(row)
        print(json.dumps({"report": True, "rows": rows}, ensure_ascii=False, indent=2))
        return 0

    if args.variant == "A":
        items = read_set_a(root, args.chapter)
        s = summarize("A(whole/chapter)", items, {SKILL: chars_of(root / SKILL) or 0})
    elif args.variant == "B":
        items = read_set_b(root, args.chapter, args.section)
        s = summarize("B(split/section)", items, {SKILL: chars_of(root / SKILL) or 0})
    else:
        static, items = read_set_c(root, args.chapter, args.section, args.microstep)
        s = summarize("C(current/microstep)", items, static)
    print(json.dumps(s, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
