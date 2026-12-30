#!/usr/bin/env python3
"""Build source-hash-bound locators for chapter teaching sources.

Indexes are navigation caches only. Teaching facts always remain in the matching
references/<章节>.md file selected through references/chapter_manifest.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "references" / "chapter_manifest.json"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_manifest() -> dict[str, Any]:
    payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(payload.get("chapters"), dict):
        raise ValueError("chapter_manifest.json must contain chapters")
    return payload


def heading_level(line: str) -> int | None:
    match = re.match(r"^(#{1,6})\s+", line)
    return len(match.group(1)) if match else None


def heading_text(line: str) -> str:
    return re.sub(r"^#{1,6}\s+", "", line).strip()


def make_outline(lines: list[str]) -> list[dict[str, Any]]:
    headings = [
        (number + 1, heading_level(line), heading_text(line))
        for number, line in enumerate(lines)
        if heading_level(line)
    ]
    outline: list[dict[str, Any]] = []
    for position, (start, level, title) in enumerate(headings):
        end = len(lines)
        for later_start, later_level, _ in headings[position + 1:]:
            if later_level <= level:
                end = later_start - 1
                break
        outline.append({"title": title, "level": level, "range": [start, end]})
    return outline


def section_key(title: str) -> str | None:
    match = re.match(r"^(\d+)\.(\d+)\s+", title)
    return f"{match.group(1)}.{match.group(2)}" if match else None


def first_range(outline: list[dict[str, Any]], title: str) -> list[int]:
    for entry in outline:
        if entry["title"] == title:
            return entry["range"]
    raise ValueError(f"Required heading not found: {title}")


def range_until_heading(outline: list[dict[str, Any]], title: str, next_title: str) -> list[int]:
    start = first_range(outline, title)[0]
    end = first_range(outline, next_title)[0] - 1
    if end < start:
        raise ValueError(f"Invalid semantic range: {title} -> {next_title}")
    return [start, end]


def scoped_entries(outline: list[dict[str, Any]], start: int, end: int, pattern: str) -> list[dict[str, Any]]:
    matcher = re.compile(pattern)
    return [entry for entry in outline if start <= entry["range"][0] <= end and matcher.search(entry["title"])]


def question_blocks(lines: list[str], start: int, end: int, marker: str, kind: str) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for line_no in range(start, end + 1):
        if marker not in lines[line_no - 1]:
            continue
        prompt = next(
            (candidate for candidate in range(line_no, end + 1) if "请选择 A、B、C 或 D。" in lines[candidate - 1]),
            None,
        )
        if prompt is None:
            raise ValueError(f"{kind} question at line {line_no} lacks A-D prompt")
        blocks.append({"marker_line": line_no, "range": [line_no, prompt]})
    return blocks


def example_question_markers(lines: list[str], start: int, end: int) -> list[dict[str, Any]]:
    """Index every staged textbook-example question through its answer prompt.

    Chapter 1 uses ``图(a)作答题`` / ``图（a）作答题`` markers, while later
    chapters use ``小问N``.  Both are source-defined question blocks and must
    be indexed without changing the teaching source at runtime.
    """
    blocks: list[dict[str, Any]] = []
    marker_pattern = re.compile(
        r"^##### (?:小问[0-9]+(?:：|四选一：)|图[（(][^）)]*[）)]作答题)"
    )
    for line_no in range(start, end + 1):
        if not marker_pattern.match(lines[line_no - 1]):
            continue
        prompt = next(
            (candidate for candidate in range(line_no, end + 1) if "请选择 A、B、C 或 D。" in lines[candidate - 1]),
            None,
        )
        if prompt is None:
            raise ValueError(f"Textbook example question at line {line_no} lacks A-D prompt")
        blocks.append({"marker_line": line_no, "range": [line_no, prompt]})
    return blocks


def chapter_spec(chapter: str) -> dict[str, Any]:
    manifest = read_manifest()
    try:
        return manifest["chapters"][chapter]
    except KeyError as error:
        raise ValueError(f"Unknown chapter: {chapter}") from error


def build(chapter: str) -> dict[str, Any]:
    spec = chapter_spec(chapter)
    source_relative = spec["source"]
    source_path = ROOT / source_relative
    raw = source_path.read_bytes()
    lines = raw.decode("utf-8").splitlines()
    outline = make_outline(lines)
    if not outline:
        raise ValueError(f"No Markdown headings found in {source_relative}")

    sections: dict[str, Any] = {}
    for entry in outline:
        key = section_key(entry["title"])
        if entry["level"] != 2 or not key or key.split(".", 1)[0] != chapter:
            continue
        start, end = entry["range"]
        microsteps = scoped_entries(outline, start, end, r"^微步[0-9]+：")
        question_specs = question_blocks(lines, start, end, "固定四选一检查题", "Fixed")
        example_question_specs = example_question_markers(lines, start, end)
        examples = scoped_entries(outline, start, end, r"^例题|^教材例题|^对应教材例")
        worked_examples = scoped_entries(outline, start, end, r"^讲解题")
        images = sorted(set(re.findall(r"`(references/textbook_images/[^`]+\.(?:png|jpg|jpeg))`", "\n".join(lines[start - 1:end]))))
        sections[key] = {
            "title": entry["title"].split(" ", 1)[1] if " " in entry["title"] else entry["title"],
            "range": [start, end],
            "microsteps": {
                re.search(r"微步([0-9]+)", item["title"]).group(1): item["range"]
                for item in microsteps
            },
            "fixed_question_blocks": question_specs,
            "textbook_example_question_blocks": example_question_specs,
            "example_blocks": [{"title": item["title"], "range": item["range"]} for item in examples],
            "worked_example_blocks": [{"title": item["title"], "range": item["range"]} for item in worked_examples],
            "image_paths": images,
        }

    if not sections:
        raise ValueError(f"No {chapter}.x sections found in {source_relative}")

    payload = {
        "schema_version": 3,
        "chapter": int(chapter),
        "chapter_title": spec["title"],
        "source": source_relative,
        "source_sha256": digest(raw),
        "source_line_count": len(lines),
        "line_numbers_are_1_based_inclusive": True,
        "source_is_unique_fact_source": True,
        "runtime_source_mutation": False,
        "runtime_index_rebuild": False,
        "capabilities": {
            "supports_images": bool(spec.get("supports_images", False)),
            "supports_textbook_examples": bool(spec.get("supports_textbook_examples", False)),
        },
        "sections": sections,
        "heading_outline": outline,
        "use_policy": [
            "Verify source_sha256 before indexed reads; a mismatch is a release/runtime error and must not trigger runtime source or index mutation.",
            "Use the smallest action-specific source range; never teach from index text.",
            "Index generation is a release-time operation only; runtime teaching must not write this skill directory.",
            "For a fixed question, read the full question block from the matching chapter source and copy its A-D options verbatim.",
            "If mapping, range, or checksum validation fails, stop indexed teaching and locate the matching chapter source by heading.",
        ],
    }
    if chapter == "1":
        prerequisite = first_range(outline, "1.6节前置：电容、电感所需微积分知识")
        prerequisite_points = scoped_entries(outline, prerequisite[0], prerequisite[1], r"^知识点[1-5]：")
        diagnostic = range_until_heading(outline, "六、第一章前测", "七、错误诊断规则")
        diagnostic_items = scoped_entries(outline, diagnostic[0], diagnostic[1], r"^`CH01-DIAG-[0-9]+`\s*→")
        global_rules_end = first_range(outline, "一、角色与教学任务")[0] - 1
        payload["prerequisite_calculus"] = {
            "range": prerequisite,
            "knowledge_points": {item["title"].split("：", 1)[0]: item["range"] for item in prerequisite_points},
        }
        payload["diagnostic_items"] = {
            re.search(r"CH01-DIAG-[0-9]+", item["title"]).group(0): item["range"]
            for item in diagnostic_items
        }
        payload["special_ranges"] = {
            "global_rules": [1, global_rules_end],
            "startup_and_intent": first_range(outline, "五、启动与意图识别"),
            "diagnostic_protocol": diagnostic,
            "error_diagnosis": range_until_heading(outline, "七、错误诊断规则", "八、第一章各节教学脚本"),
            "example_protocol": range_until_heading(outline, "九、教材例题统一执行流程", "十一、练习选择顺序"),
            "exercise_selection": range_until_heading(outline, "十一、练习选择顺序", "十二、掌握度规则"),
            "mastery_rules": range_until_heading(outline, "十二、掌握度规则", "十三、学习状态数据（事件溯源 + 云同步就绪）"),
            "state_and_logging": range_until_heading(outline, "十三、学习状态数据（事件溯源 + 云同步就绪）", "十四、第一章错误标签"),
            "error_tags": range_until_heading(outline, "十四、第一章错误标签", "十五、禁止行为"),
            "prohibitions": range_until_heading(outline, "十五、禁止行为", "十六、会话结束规则"),
            "session_end": range_until_heading(outline, "十六、会话结束规则", "十七、首次回复模板"),
            "first_response": first_range(outline, "十七、首次回复模板"),
            "prerequisite_calculus": prerequisite,
        }
    return payload


def render(chapter: str) -> str:
    return json.dumps(build(chapter), ensure_ascii=False, indent=2) + "\n"


def write_or_check(chapter: str, check: bool) -> None:
    spec = chapter_spec(chapter)
    output = ROOT / spec["index"]
    payload = render(chapter)
    if check:
        if not output.is_file() or output.read_text(encoding="utf-8") != payload:
            raise SystemExit(f"Chapter {chapter} index is stale or missing; rebuild it before teaching.")
        print(f"Chapter {chapter} index: PASS")
        return
    output.write_text(payload, encoding="utf-8")
    parsed = json.loads(payload)
    print(json.dumps({"ok": True, "chapter": chapter, "output": str(output), "lines": parsed["source_line_count"], "sections": sorted(parsed["sections"])}, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or validate source-hash-bound chapter locators.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--chapter", choices=("1", "2", "3", "4"), default="1")
    group.add_argument("--all", action="store_true", help="Build or validate every chapter in chapter_manifest.json.")
    parser.add_argument("--check", action="store_true", help="Fail when committed index differs from current source-derived index.")
    args = parser.parse_args()
    chapters = sorted(read_manifest()["chapters"], key=int) if args.all else [args.chapter]
    for chapter in chapters:
        write_or_check(chapter, args.check)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
