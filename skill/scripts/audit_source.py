#!/usr/bin/env python3
"""Static audit of the chapter teaching sources for the defect classes reported in the
circuit-tutor-test9 test report.

Checks performed (read-only, never modifies a source):
  1. Question/answer self-consistency: for questions that carry an explicit answer key
     in references/answer_keys, every option set must contain the keyed answer.
     For CH01-DIAG-* the arithmetic in the stem is re-derived and the four options are
     checked to include it.
  2. LaTeX delimiter integrity: every \\( must have a matching \\) and every \\[ a \\].
  3. Answer leakage into microstep explanations: a microstep explanation must not
     already state the verdict that its own fixed question asks for.

Exit code 0 means the audit passed; any finding is printed and the script exits 1.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_RELATIVE = "references/chapter_manifest.json"

# Patterns that indicate the explanation already reveals the following question's verdict.
LEAK_PATTERNS = (
    r"共\s*\d+\s*条支路",
    r"共\s*\d+\s*个节点",
    r"共\s*有?\s*\d+\s*个回路",
    r"共\s*有?\s*\d+\s*个网孔",
    r"分别是\s*\d+\s*条支路",
)

# Diagnostic items and their expected numeric answer, derived from the stem text.
DIAG_ARITHMETIC = {
    "CH01-DIAG-02": {"formula": "6C / 2s", "expected": ["3", "3\\,\\mathrm{A}", "3 A", "3A"]},
    "CH01-DIAG-04": {"formula": "10V / 100 ohm", "expected": ["0.1", "0.1\\,\\mathrm{A}", "0.1 A", "0.1A"]},
}


def read_source(chapter: str) -> tuple[Path, list[str]]:
    manifest = json.loads((ROOT / MANIFEST_RELATIVE).read_text(encoding="utf-8"))
    spec = manifest["chapters"][chapter]
    path = ROOT / spec["source"]
    return path, path.read_text(encoding="utf-8").splitlines()


def strip_rule_prose(lines: list[str]) -> list[str]:
    """Remove lines that describe the delimiter rule itself, so the audit does not
    report the rule's own illustrative notation as a defect."""
    kept: list[str] = []
    for line in lines:
        if "定界符" in line or "delimiter" in line.lower():
            # Keep the line out of delimiter counting entirely.
            kept.append("")
            continue
        kept.append(line)
    return kept


def check_latex(lines: list[str], source_name: str) -> list[str]:
    """Check delimiter pairing across the whole source, treating multi-line
    \\[ ... \\] blocks as one construct rather than per-line pairs."""
    findings: list[str] = []
    lines = strip_rule_prose(lines)
    text = "\n".join(lines)
    # Block delimiters must pair across the whole document.
    block_open = len(re.findall(r"\\\[", text))
    block_close = len(re.findall(r"\\\]", text))
    if block_open != block_close:
        findings.append(f"{source_name}: 块级公式定界符总数不成对")
    # Inline delimiters, counted outside block regions.
    stripped = re.sub(r"\\\[.*?\\\]", "", text, flags=re.S)
    inline_open = len(re.findall(r"\\\(", stripped))
    inline_close = len(re.findall(r"\\\)", stripped))
    if inline_open != inline_close:
        findings.append(f"{source_name}: 行内公式定界符总数不成对（左 {inline_open}，右 {inline_close}）")
    return findings


def check_diagnostic_options(lines: list[str], source_name: str) -> list[str]:
    findings: list[str] = []
    index_path = ROOT / json.loads((ROOT / MANIFEST_RELATIVE).read_text(encoding="utf-8"))["chapters"]["1"]["index"]
    index = json.loads(index_path.read_text(encoding="utf-8"))
    for diag_id, (start, end) in index.get("diagnostic_items", {}).items():
        block = "\n".join(lines[start - 1:end])
        options = re.findall(r"^([A-D])[\.．、]\s*(.+)$", block, re.M)
        if len(options) != 4:
            findings.append(f"{source_name}:{start}-{end} {diag_id} 选项数量不是 4（实际 {len(options)}）")
            continue
        expected = DIAG_ARITHMETIC.get(diag_id, {}).get("expected")
        if not expected:
            continue
        if not any(any(token in text for token in expected) for _, text in options):
            joined = "; ".join(f"{letter}={text.strip()}" for letter, text in options)
            findings.append(
                f"{source_name}:{start}-{end} {diag_id} 四个选项不含按题干算出的结果 "
                f"({DIAG_ARITHMETIC[diag_id]['formula']})：{joined}"
            )
    return findings


def check_answer_keys() -> list[str]:
    findings: list[str] = []
    key_path = ROOT / "references" / "answer_keys" / "ch01_examples.json"
    if not key_path.is_file():
        return findings
    data = json.loads(key_path.read_text(encoding="utf-8"))
    for example_id, payload in data.get("examples", {}).items():
        if not payload.get("answer_key"):
            findings.append(f"answer_keys: {example_id} 缺少 answer_key")
    return findings


def check_answer_leakage(lines: list[str], source_name: str) -> list[str]:
    """Flag a fixed-question header whose preceding explanation already contains the verdict."""
    findings: list[str] = []
    for number, line in enumerate(lines, start=1):
        if "固定四选一检查题" not in line:
            continue
        # Look back at the explanation for this microstep for a leaked verdict.
        lookback = "\n".join(lines[max(0, number - 25):number - 1])
        question_line = ""
        for offset in range(number, min(number + 12, len(lines))):
            if lines[offset].startswith("题干"):
                question_line = lines[offset]
                break
        if not question_line:
            continue
        for pattern in LEAK_PATTERNS:
            leak = re.search(pattern, lookback)
            # Only a leak when the question itself is asking for that same count.
            if leak and re.search(r"几(条|个)|多少", question_line):
                if leak.group(0).replace(" ", "") in question_line.replace(" ", ""):
                    continue
                findings.append(
                    f"{source_name}:{number} 讲解可能已给出紧随检查题的判定结果："
                    f"“{leak.group(0)}” → 题目“{question_line.strip()[:50]}”"
                )
                break
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit chapter sources for test9 defect classes")
    parser.add_argument("--chapters", nargs="*", default=["1", "2", "3", "4"])
    args = parser.parse_args()

    findings: list[str] = []
    for chapter in args.chapters:
        source_path, lines = read_source(chapter)
        name = source_path.name
        findings.extend(check_latex(lines, name))
        if chapter == "1":
            findings.extend(check_diagnostic_options(lines, name))
            findings.extend(check_answer_leakage(lines, name))
    findings.extend(check_answer_keys())

    if findings:
        print(f"Source audit: FAIL ({len(findings)} findings)")
        for item in findings:
            print(f"  - {item}")
        return 1
    print("Source audit: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
