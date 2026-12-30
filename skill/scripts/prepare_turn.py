#!/usr/bin/env python3
"""Prepare one complete, immutable teaching packet without touching student data.

The caller supplies line ranges already resolved from the current chapter index.
A successful fixed-question packet contains the full microstep teaching text and
one parsed, non-empty A-D question. Send the teaching packet before the question;
never send the question by itself. The caller must re-read the exact student's
state before sending and may commit one transition only after delivery succeeds.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import html
import json
import mimetypes
import re
import struct
import tempfile
from pathlib import Path
from typing import Any


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def source_file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_validated_index(root: Path, chapter: str, session_cache: Path | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate the current chapter index once, then safely reuse its cached snapshot.

    The cache is an optional short-lived session artifact outside the skill directory.
    It stores only chapter/index metadata, never source teaching facts or student data.
    Every invocation still verifies the source file hash before using cached metadata.
    """
    manifest = read_json(root / "references" / "chapter_manifest.json")
    chapter_spec = manifest.get("chapters", {}).get(chapter)
    if not chapter_spec:
        raise ValueError("Requested chapter is absent from chapter_manifest.json")
    source_path = root / chapter_spec["source"]
    index_path = root / chapter_spec["index"]
    index = read_json(index_path)
    source_hash = source_file_hash(source_path)
    if index.get("chapter") != int(chapter) or index.get("source") != chapter_spec["source"]:
        raise ValueError("Chapter index routing does not match the chapter manifest")
    if index.get("source_sha256") != source_hash:
        raise ValueError("Chapter source hash does not match its index; rebuild before teaching")
    if index.get("source_line_count") != len(source_path.read_text(encoding="utf-8").splitlines()):
        raise ValueError("Chapter source line count does not match its index; rebuild before teaching")
    if session_cache:
        cache_path = session_cache.resolve()
        if root in cache_path.parents:
            raise ValueError("Session cache must remain outside the skill directory")
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps({
            "chapter": int(chapter),
            "source": chapter_spec["source"],
            "source_sha256": source_hash,
            "index": chapter_spec["index"],
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return chapter_spec, index


def resolve_action(index: dict[str, Any], action: str) -> tuple[str, tuple[int, int]]:
    """Map one KP-C-S-M action to its exact current-chapter microstep range."""
    match = re.fullmatch(r"KP-(\d+)-(\d+)-(\d+)", action)
    if not match:
        raise ValueError("Action must use KP-C-S-M format")
    chapter, section_number, microstep = match.groups()
    if int(chapter) != int(index.get("chapter", -1)):
        raise ValueError("Action chapter does not match the validated index")
    section = f"{chapter}.{section_number}"
    try:
        line_range = index["sections"][section]["microsteps"][microstep]
    except KeyError as error:
        raise ValueError("Action is absent from the validated chapter index") from error
    return section, (int(line_range[0]), int(line_range[1]))


def resolve_question_lines(index: dict[str, Any], section: str, microstep: str) -> tuple[int, int] | None:
    """Resolve the fixed-question block that belongs to one indexed microstep.

    The caller otherwise has to hand-write --question-lines, which costs tokens
    and invites transcription errors. The block is only accepted when it lies
    fully inside the microstep range, so a stale or mismatched index cannot
    silently pull an unrelated question.
    """
    spec = index.get("sections", {}).get(section) or {}
    step_range = (spec.get("microsteps") or {}).get(str(microstep))
    if not step_range:
        return None
    start, end = int(step_range[0]), int(step_range[1])
    for block in (spec.get("fixed_question_blocks") or []):
        block_range = block.get("range")
        if not block_range:
            continue
        block_start, block_end = int(block_range[0]), int(block_range[1])
        if start <= block_start and block_end <= end:
            return block_start, block_end
    return None


def source_slice_hash(lines: list[str], start: int, end: int) -> str:
    if start < 1 or end < start or end > len(lines):
        raise ValueError("invalid source line range")
    return sha256_text("\n".join(lines[start - 1:end]) + "\n")


def prepare_snippet(lines: list[str], start: int, end: int, source_path: Path | None = None) -> dict[str, Any]:
    if start < 1 or end < start or end > len(lines):
        raise ValueError("invalid snippet range")
    text = "\n".join(lines[start - 1:end])
    return {
        "source": str(source_path) if source_path is not None else "",
        "lines": [start, end],
        "text": text,
        "sha256": source_slice_hash(lines, start, end),
    }


def make_teaching_packet(snippet: dict[str, Any]) -> dict[str, Any]:
    return {
        "ready": True,
        "source": snippet["source"],
        "lines": snippet["lines"],
        "microstep_text": snippet["text"],
        "source_sha256": snippet["sha256"],
        "required_coverage": [
            "本微步在本节/本章的位置、作用、关联与重要程度",
            "核心结论及其定义依据或最小必要推导",
            "公式符号的物理意义、单位、方向或正负约定",
            "适用条件与不能直接使用的情况",
            "最小例子或物理直觉及其物理含义",
            "至少一个常见误区及其错误原因",
        ],
        "send_gate": "先根据 microstep_text 完成实质讲解，再原文显示 question_packet；禁止只显示题干、选项或答案。",
    }


QUESTION_MARKER = "固定四选一检查题"


def temp_output_path(suffix: str) -> Path:
    """Allocate one temp file path outside the skill directory."""
    handle = tempfile.NamedTemporaryFile(prefix="circuit_tutor_", suffix=suffix, delete=False)
    handle.close()
    return Path(handle.name)


def split_teach_and_question(packet_text: str) -> tuple[str, str]:
    """Split a microstep snippet into (teach_text, question_block).

    The fixed question already lives at the tail of the microstep range, so a
    compact turn must not carry it twice. Everything before the question marker
    stays as teaching text; from the marker onward becomes the question block.
    """
    index = packet_text.find(QUESTION_MARKER)
    if index == -1:
        return packet_text, ""
    return packet_text[:index].rstrip(), packet_text[index:].strip()


def parse_fixed_question(question_block: str) -> tuple[str, dict[str, str], str]:
    lines = [line.strip() for line in question_block.splitlines()]
    question_text = ""
    options: dict[str, list[str]] = {}
    current_option: str | None = None
    prompt = ""

    for line in lines:
        if not line:
            continue
        question_match = re.match(r"^题干[：:]\s*(.+)$", line)
        if question_match:
            question_text = question_match.group(1).strip()
            current_option = None
            continue
        option_match = re.match(r"^(?:[-*]\s*)?([A-D])[\.．、]\s*(.*)$", line)
        if option_match:
            key, value = option_match.groups()
            if key in options:
                raise ValueError(f"duplicate option {key}")
            options[key] = [value.strip()] if value.strip() else []
            current_option = key
            continue
        if "请选择 A、B、C 或 D。" in line or "请点击一个选项作答。" in line:
            prompt = line
            current_option = None
            continue
        if current_option is not None:
            options[current_option].append(line)

    parsed_options = {key: " ".join(value).strip() for key, value in options.items()}
    expected = ["A", "B", "C", "D"]
    if not question_text:
        raise ValueError("fixed question lacks a non-empty 题干")
    if list(parsed_options) != expected or any(not parsed_options[key] for key in expected):
        raise ValueError("fixed question must contain exactly four non-empty A-D options in order")
    if not prompt:
        raise ValueError("fixed question lacks an answer prompt")
    return question_text, parsed_options, prompt


def prepare_question(lines: list[str], question_id: str, script_lines: tuple[int, int] | None, source_path: Path | None = None) -> dict[str, Any]:
    if script_lines is None:
        return {"registered": False, "question_id": question_id, "ready": False, "reason": "script_question_lines_required"}
    packet = prepare_snippet(lines, *script_lines, source_path)
    question_text, options, prompt = parse_fixed_question(packet["text"])
    return {
        "registered": True,
        "script_sourced": True,
        "ready": True,
        "question_id": question_id,
        "source": str(source_path),
        "lines": list(script_lines),
        "question_block": packet["text"],
        "question_text": question_text,
        "options": options,
        "answer_prompt": prompt,
        "source_sha256": packet["sha256"],
        "send_gate": "逐字使用 question_text、options.A 至 options.D 和 answer_prompt；任一字段为空、选项不是四项或与 question_block 不一致时停止发送和写入。",
    }


def validate_image_bytes(image_path: Path, image_bytes: bytes) -> tuple[str, int, int]:
    """Validate common image bytes and return MIME type plus dimensions."""
    suffix = image_path.suffix.lower()
    if suffix == ".png":
        if image_bytes[:8] != b"\x89PNG\r\n\x1a\n" or len(image_bytes) < 24:
            raise ValueError("invalid_png_signature")
        width, height = struct.unpack(">II", image_bytes[16:24])
        mime = "image/png"
    elif suffix in {".jpg", ".jpeg"}:
        if not image_bytes.startswith(b"\xff\xd8"):
            raise ValueError("invalid_jpeg_signature")
        width = height = 0
        mime = "image/jpeg"
    else:
        raise ValueError("unsupported_image_format")
    if width == 0 or height == 0:
        # JPEG dimensions are validated by the browser data URI load gate.
        if mime != "image/jpeg":
            raise ValueError("invalid_image_dimensions")
    return mime, width, height


def build_embedded_html(image_bytes: bytes, mime: str, image_sha256: str, output_path: Path) -> None:
    encoded = base64.b64encode(image_bytes).decode("ascii")
    safe_hash = html.escape(image_sha256, quote=True)
    document = f'''<!doctype html>
<meta charset="utf-8">
<title>教材图片渲染验证</title>
<style>html,body{{margin:0;padding:0;background:#fff}}#image{{display:block;max-width:100%;height:auto}}#render-status{{font:12px sans-serif;color:#666}}</style>
<div id="render-status" data-render-status="IMAGE_RENDER_PENDING">IMAGE_RENDER_PENDING</div>
<img id="image" alt="教材图片" data-source-sha256="{safe_hash}" src="data:{mime};base64,{encoded}">
<script>
(() => {{
  const img = document.getElementById("image");
  const status = document.getElementById("render-status");
  const set = (value) => {{
    status.dataset.renderStatus = value;
    status.textContent = value;
    document.documentElement.dataset.imageRenderStatus = value;
  }};
  const verify = () => {{
    const rect = img.getBoundingClientRect();
    if (img.complete && img.naturalWidth > 0 && img.naturalHeight > 0 && rect.width > 0 && rect.height > 0) set("IMAGE_RENDER_OK");
    else set("IMAGE_RENDER_FAILED");
  }};
  img.addEventListener("load", verify, {{once:true}});
  img.addEventListener("error", () => set("IMAGE_RENDER_FAILED"), {{once:true}});
  if (img.complete) verify();
}})();
</script>
'''
    output_path.write_text(document, encoding="utf-8")


def prepare_image(root: Path, image_relative_path: str | None) -> dict[str, Any]:
    if not image_relative_path:
        return {"requested": False}
    image_path = (root / image_relative_path).resolve()
    if not image_path.is_file():
        return {"requested": True, "ready": False, "reason": "image_not_found", "path": str(image_path)}
    image_bytes = image_path.read_bytes()
    image_sha256 = hashlib.sha256(image_bytes).hexdigest()
    try:
        mime, width, height = validate_image_bytes(image_path, image_bytes)
    except ValueError as error:
        return {"requested": True, "ready": False, "reason": str(error), "path": str(image_path)}
    html_path = Path(tempfile.mkdtemp(prefix="circuit_tutor_image_")) / "image_preview.html"
    build_embedded_html(image_bytes, mime, image_sha256, html_path)
    return {
        "requested": True,
        "ready": True,
        "path": str(image_path),
        "relative_path": image_relative_path,
        "bytes": len(image_bytes),
        "sha256": image_sha256,
        "mime": mime,
        "width": width,
        "height": height,
        "html_preview_path": str(html_path),
        "html_preview_ready": html_path.is_file(),
        "render_status_contract": {
            "pending": "IMAGE_RENDER_PENDING",
            "success": "IMAGE_RENDER_OK",
            "failure": "IMAGE_RENDER_FAILED",
            "checks": ["img.complete", "img.naturalWidth>0", "img.naturalHeight>0", "layout_width>0", "layout_height>0"],
        },
        "present_instruction": (
            "先调用 present_files 展示 html_preview_path（自包含 HTML，图片已内嵌）；"
            "优先读取页面的 IMAGE_RENDER_OK 状态或等价 DOM/截图渲染回执。"
            "原始 PNG 只作为备用展示路径，不得把 present_files 调用成功当作渲染成功。"
            "若 HTML 状态为 IMAGE_RENDER_FAILED，自动回退到原始图片；若仍无法取得渲染回执，"
            "状态标记为 RENDER_UNVERIFIED，不得声称已显示或依据未验证图片继续讲解。"
        ),
        "temporary": True,
        "requires_render_receipt": True,
        "fallback": "direct_png",
        "failure_action": "try_direct_png_then_stop_if_render_unverified",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare one complete immutable teaching packet.")
    parser.add_argument("--skill-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--chapter", choices=("1", "2", "3", "4"), required=True, help="Chapter selected from chapter_manifest.json")
    parser.add_argument("--snippet-lines", nargs=2, type=int, metavar=("START", "END"), help="Current microstep's complete indexed range")
    parser.add_argument("--action", help="Validated next_action in KP-C-S-M form; resolves snippet lines from the chapter index")
    parser.add_argument("--session-cache", type=Path, help="Optional session-local index metadata cache outside the skill directory")
    parser.add_argument("--question-id")
    parser.add_argument("--question-lines", nargs=2, type=int, metavar=("START", "END"))
    parser.add_argument("--require-question", action="store_true", help="Fail unless a parsed four-option fixed question is prepared")
    parser.add_argument("--image")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--compact", action="store_true",
                        help="Print only the fields needed to compose the reply; the full packet goes to a file")
    parser.add_argument("--packet-out", type=Path,
                        help="Where to write the full packet in --compact mode (defaults to a temp file)")
    args = parser.parse_args()

    root = args.skill_root.resolve()
    if args.output and root in args.output.resolve().parents:
        raise SystemExit("Prepared JSON must not be written inside the skill directory")
    try:
        chapter_spec, index = load_validated_index(root, args.chapter, args.session_cache)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    if bool(args.action) == bool(args.snippet_lines):
        raise SystemExit("Provide exactly one of --action or --snippet-lines")
    if args.action:
        try:
            resolved_section, snippet_lines = resolve_action(index, args.action)
        except ValueError as error:
            raise SystemExit(str(error)) from error
    else:
        resolved_section = None
        snippet_lines = tuple(args.snippet_lines)
    if args.action and args.question_id and not args.question_lines and resolved_section:
        microstep = args.action.rsplit("-", 1)[-1]
        auto_lines = resolve_question_lines(index, resolved_section, microstep)
        if auto_lines:
            args.question_lines = [auto_lines[0], auto_lines[1]]
    if args.image and not chapter_spec.get("supports_images", False):
        raise SystemExit("This chapter does not permit image preparation")
    if args.require_question and (not args.question_id or not args.question_lines):
        raise SystemExit("A fixed-question turn requires question_id and question_lines")

    source_path = root / chapter_spec["source"]
    source_lines = source_path.read_text(encoding="utf-8").splitlines()
    tasks: dict[str, Any] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        snippet_task = pool.submit(prepare_snippet, source_lines, *snippet_lines, source_path)
        tasks["snippet"] = snippet_task
        if args.question_id:
            question_lines = tuple(args.question_lines) if args.question_lines else None
            tasks["question_packet"] = pool.submit(prepare_question, source_lines, args.question_id, question_lines, source_path)
        if args.image:
            tasks["image"] = pool.submit(prepare_image, root, args.image)
        result = {name: future.result() for name, future in tasks.items()}

    result["teaching_packet"] = make_teaching_packet(result["snippet"])
    if args.require_question and not result.get("question_packet", {}).get("ready"):
        raise SystemExit("Fixed-question packet is not ready; refuse to send an incomplete question")
    result["chapter"] = int(args.chapter)
    result["section"] = resolved_section
    result["action"] = args.action
    result["source"] = chapter_spec["source"]
    result["source_sha256"] = index["source_sha256"]
    result["prepared_only"] = True
    result["cache_policy"] = "Session cache only reuses validated chapter metadata. The source hash and line count are rechecked before every packet; no student data or teaching text is cached."
    result["commit_rule"] = "Re-read exact student state immediately before sending. Keep visible delivery and events serial: write question_shown, send one complete teaching-and-question message, then submit one transition only after delivery succeeds. Never parallelize writes to events.jsonl."
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.compact:
        packet_path = args.packet_out or temp_output_path(".packet.json")
        if root in packet_path.resolve().parents:
            raise SystemExit("Prepared packet must not be written inside the skill directory")
        packet_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        # Only the fields needed to compose one reply. Static rules, duplicate
        # blocks, hashes and verbose contracts stay in the packet file: they are
        # invariant across turns and must not be re-sent into context.
        teach_text, question_block = split_teach_and_question(result["snippet"]["text"])
        compact: dict[str, Any] = {
            "ok": True,
            "compact": True,
            "packet": str(packet_path),
            "action": result.get("action"),
            "section": result.get("section"),
            "lines": result["snippet"]["lines"],
            "source_sha256": result["source_sha256"],
            "teach": teach_text,
        }
        question_packet = result.get("question_packet") or {}
        if question_packet.get("ready"):
            compact["question"] = {
                "id": question_packet["question_id"],
                "text": question_packet["question_text"],
                "options": question_packet["options"],
                "prompt": question_packet["answer_prompt"],
            }
        elif question_block:
            compact["question_block"] = question_block
        image = result.get("image") or {}
        if image.get("ready"):
            compact["image"] = {
                "html": image.get("html_preview_path"),
                "png": image.get("path"),
                "sha256": image.get("sha256"),
            }
        print(json.dumps(compact, ensure_ascii=False))
        return 0

    print(json.dumps({"ok": True, "prepared": sorted(result.keys()), "payload": result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
