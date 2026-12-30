#!/usr/bin/env python3
"""Release validation for circuit-tutor without touching student records."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def run(*args: str) -> None:
    completed = subprocess.run([PYTHON, *args], cwd=ROOT, text=True, capture_output=True)
    if completed.returncode:
        raise SystemExit(completed.stderr or completed.stdout)


def capture(*args: str) -> str:
    """Run a script and return its stdout (used for compact-payload checks)."""
    completed = subprocess.run([PYTHON, *args], cwd=ROOT, text=True, capture_output=True)
    if completed.returncode:
        raise SystemExit(completed.stderr or completed.stdout)
    return completed.stdout


def validate_index(chapter: str, spec: dict[str, object]) -> dict[str, object]:
    index_path = ROOT / str(spec["index"])
    index = json.loads(index_path.read_text(encoding="utf-8"))
    source = ROOT / str(index["source"])
    if int(index["chapter"]) != int(chapter):
        raise SystemExit(f"Chapter number mismatch in {index_path}")
    if index["source_line_count"] != len(source.read_text(encoding="utf-8").splitlines()):
        raise SystemExit(f"Source line count mismatch for chapter {chapter}")
    if index.get("runtime_source_mutation") is not False or index.get("runtime_index_rebuild") is not False:
        raise SystemExit(f"Chapter {chapter} index must declare runtime mutation disabled")
    if not index["sections"]:
        raise SystemExit(f"No sections indexed for chapter {chapter}")
    for section, item in index["sections"].items():
        start, end = item["range"]
        if not (1 <= start <= end <= index["source_line_count"]):
            raise SystemExit(f"Invalid range for section {section}")
        optional_empty = set(spec.get("optional_empty_sections", []))
        if not item["microsteps"]:
            if section in optional_empty and not item["example_blocks"] and not item["image_paths"]:
                continue  # intentionally emptied placeholder section
            raise SystemExit(f"Section {section} has no microsteps")
        for microstep, line_range in item["microsteps"].items():
            step_start, step_end = line_range
            if not (start <= step_start <= step_end <= end):
                raise SystemExit(f"Invalid microstep {section}.{microstep}")
        if not spec["supports_textbook_examples"] and item["example_blocks"]:
            raise SystemExit(f"Chapter {chapter} must not contain textbook examples")
        if not spec["supports_images"] and item["image_paths"]:
            raise SystemExit(f"Chapter {chapter} must not contain image paths")
        if chapter in {"2", "3"}:
            question_blocks = item["fixed_question_blocks"]
            worked_blocks = item.get("worked_example_blocks", [])
            check_blocks = question_blocks + worked_blocks
            if not check_blocks:
                raise SystemExit(f"Chapter {chapter} section {section} has no fixed question or worked example")
            if len(check_blocks) < len(item["microsteps"]):
                raise SystemExit(f"Chapter {chapter} section {section} must have at least one fixed question or worked example for every microstep")
            for microstep, (step_start, step_end) in item["microsteps"].items():
                step_blocks = [block for block in check_blocks if step_start <= block["range"][0] <= block["range"][1] <= step_end]
                if not step_blocks:
                    raise SystemExit(f"Chapter {chapter} section {section} microstep {microstep} has no fixed question or worked example")
            for block in check_blocks:
                block_start, block_end = block["range"]
                if not any(step_start <= block_start <= block_end <= step_end for step_start, step_end in item["microsteps"].values()):
                    raise SystemExit(f"Chapter {chapter} fixed question or worked example is outside its microstep: {section}")
        if chapter == "2" and section == "2.1":
            expected_figs = [f"references/textbook_images/tu2-{k}.png" for k in range(2, 9)]
            for fig in expected_figs:
                if fig not in item["image_paths"]:
                    raise SystemExit(f"Chapter 2 section 2.1 missing textbook figure reference: {fig}")
            if len(item["microsteps"]) != 5:
                raise SystemExit("Chapter 2 section 2.1 must have 5 microsteps")
        if item["textbook_example_question_blocks"] and not spec["supports_textbook_examples"]:
            raise SystemExit(f"Chapter {chapter} contains textbook-example questions but the capability is disabled")
        if item["textbook_example_question_blocks"] and not item["example_blocks"]:
            raise SystemExit(f"Chapter {chapter} textbook-example questions require example blocks: {section}")
        for example_question in item["textbook_example_question_blocks"]:
            q_start, q_end = example_question["range"]
            if not (start <= q_start <= q_end <= end):
                raise SystemExit(f"Invalid textbook example question range: {section}")
        for image in item["image_paths"]:
            if not (ROOT / image).is_file():
                raise SystemExit(f"Missing image: {image}")
    return index


def read_events(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def assert_uuid_v4(value: object, label: str) -> None:
    try:
        parsed = uuid.UUID(str(value))
    except (TypeError, ValueError) as error:
        raise SystemExit(f"{label} is not a UUID: {value!r}") from error
    if parsed.version != 4:
        raise SystemExit(f"{label} is not UUID v4: {value!r}")


def validate_event_logging() -> None:
    """Exercise newly declared event types in an isolated disposable student record."""
    with tempfile.TemporaryDirectory() as temp:
        student = Path(temp) / "student"
        run("scripts/student_init.py", str(student), "--mode", "register", "--anonymous")
        events_path = student / "events.jsonl"
        events = read_events(events_path)
        if [event["event_type"] for event in events] != ["section_tracking_initialized", "session_start"]:
            raise SystemExit("New registration must write tracking initialization before session_start")
        initialized = events[0]
        if initialized["payload"].get("source") != "new_registration" or initialized["payload"].get("section_count") != 12:
            raise SystemExit("section_tracking_initialized registration payload regression")
        for event in events:
            assert_uuid_v4(event.get("event_id"), "event_id")
            assert_uuid_v4(event.get("session_id"), "session_id")

        for question_number, answer in enumerate(["B", "C", "D", "D", "A"], 1):
            question_id = f"CH01-DIAG-0{question_number}"
            run(
                "scripts/session_step.py", str(student), "--chapter", "1", "--section", "1.1", "--kp-id", "kp_1_1",
                "--question-id", question_id, "--source", "诊断测试",
                "--question-text", [
                    "手电筒接通后能够发光。请分别指出其中的电源、负载和连接部分是什么？",
                    "若有 \\(6\\,\\mathrm{C}\\) 电荷在 \\(2\\,\\mathrm{s}\\) 内通过某截面，平均电流是多少？",
                    "若写作 \\(u_{ab}=5\\,\\mathrm{V}\\)，其含义是？",
                    "一个 \\(100\\,\\Omega\\) 电阻两端电压为 \\(10\\,\\mathrm{V}\\)。按 \\(u=Ri\\)，电流 \\(i\\) 是多少？",
                    "当穿过线圈的磁通量发生变化时，最符合电磁感应定律的描述是？",
                ][question_number - 1],
                "--question-option", [
                    "电池是负载，灯泡是电源，导线和开关属于连接部分。" if question_number == 1 else "\\(12\\,\\mathrm{A}\\)" if question_number == 2 else "b 点相对 a 点的电压为 \\(5\\,\\mathrm{V}\\)。" if question_number == 3 else "\\(1\\,\\mathrm{A}\\)" if question_number == 4 else "线圈中会产生感应电动势，其方向趋向于阻碍磁通量的变化。",
                ][0],
                "--question-option", [
                    "电池是电源，灯泡是负载，导线和开关属于连接或控制部分。" if question_number == 1 else "\\(\\frac{1}{3}\\,\\mathrm{A}\\)" if question_number == 2 else "a、b 两点电压的乘积为 \\(5\\,\\mathrm{V}\\)。" if question_number == 3 else "\\(0.01\\,\\mathrm{A}\\)" if question_number == 4 else "线圈中电流和电压一定恒为零。",
                ][0],
                "--question-option", [
                    "电池和灯泡都是连接部分，导线是负载，开关是电源。" if question_number == 1 else "\\(3\\,\\mathrm{A}\\)" if question_number == 2 else "a 点和 b 点的电流之和为 \\(5\\,\\mathrm{V}\\)。" if question_number == 3 else "\\(1000\\,\\mathrm{A}\\)" if question_number == 4 else "磁通量变化只会改变电阻，不会产生感应效应。",
                ][0],
                "--question-option", [
                    "电池、灯泡、导线和开关都属于负载。" if question_number == 1 else "\\(3\\,\\mathrm{C}\\)" if question_number == 2 else "a 点相对 b 点的电压为 \\(5\\,\\mathrm{V}\\)。" if question_number == 3 else "\\(0.1\\,\\mathrm{A}\\)" if question_number == 4 else "感应电动势方向总是与磁通量方向相同。",
                ][0],
                "--student-answer", answer, "--correct-answer", answer, "--is-correct", "true",
                # The five diagnostic questions carry no 正确答案 marker in the chapter
                # source, so the recorded basis must say how the verdict was actually
                # reached: arithmetic items are recomputed, the rest rest on the
                # microstep core conclusions.
                "--answer-basis", "recomputed" if question_number in (2, 4) else "core_conclusion",
                "--answer-basis-note", "release-check diagnostic basis",
                "--microstep", str(question_number), "--total-microsteps", "5", "--expected-next-action", "KP-1-1-1",
            )
        events = read_events(events_path)
        summaries = [event for event in events if event["event_type"] == "diagnostic_completed"]
        if len(summaries) != 1 or summaries[0]["payload"].get("question_count") != 5:
            raise SystemExit("Diagnostic completion summary event regression")

        student_later = Path(temp) / "student-later"
        run("scripts/student_init.py", str(student_later), "--mode", "register", "--anonymous")
        run("scripts/student_init.py", str(student_later), "--mode", "enter-section", "--chapter", "1", "--section", "1.2", "--kp-id", "kp_1_2")
        later_profile = json.loads((student_later / "profile.json").read_text(encoding="utf-8"))
        later_state = json.loads((student_later / "state.json").read_text(encoding="utf-8"))
        later_events = read_events(student_later / "events.jsonl")
        if not (later_profile["current_learning"]["next_action"] == "KP-1-2-1" and later_profile["section_tracking"]["1.1"]["status"] == "skipped_pending" and later_profile["section_tracking"]["1.2"]["status"] == "learning" and later_state["section_progress"]["1.1"]["status"] == "skipped_pending" and later_state["section_progress"]["1.2"]["status"] == "learning" and later_state["knowledge_points"]["kp_1_2"]["status"] == "learning"):
            raise SystemExit("Later-section entry state regression")
        later_changes = [event for event in later_events if event["event_type"] == "section_status_changed"]
        if len(later_changes) != 2 or {event["payload"].get("new_status") for event in later_changes} != {"skipped_pending", "learning"}:
            raise SystemExit("Later-section entry event regression")

        run("scripts/chapter_start.py", str(student), "--chapter", "2", "--expected-chapter", "1")
        events = read_events(events_path)
        types = [event["event_type"] for event in events]
        if "section_tracking_initialized" not in types[2:] or "section_status_changed" not in types[2:]:
            raise SystemExit("Chapter switch must write initialization and section-status events")
        changed = next(event for event in events[2:] if event["event_type"] == "section_status_changed")
        if changed["payload"].get("previous_status") != "not_started" or changed["payload"].get("new_status") != "learning":
            raise SystemExit("section_status_changed chapter-start payload regression")
        for event in events:
            assert_uuid_v4(event.get("event_id"), "event_id")
            assert_uuid_v4(event.get("session_id"), "session_id")


def validate_chapter_one_example_index() -> None:
    index = json.loads((ROOT / "scripts" / "chapter_index_01.json").read_text(encoding="utf-8"))
    blocks = index["sections"]["1.2"]["textbook_example_question_blocks"]
    ids = [block.get("range") for block in blocks]
    if len(blocks) < 3 or len(set(tuple(item) for item in ids)) != len(ids):
        raise SystemExit("Chapter 1 example question marker index regression")
    source_lines = (ROOT / "references" / "第一章.md").read_text(encoding="utf-8").splitlines()
    for block in blocks[:3]:
        marker = source_lines[block["range"][0] - 1]
        if not re.match(r"^##### 图[（(][^）)]*[）)]作答题", marker):
            raise SystemExit("Chapter 1 图(a)作答题 marker was not indexed")


def main() -> int:
    run("-m", "py_compile", "scripts/build_chapter_index.py", "scripts/prepare_turn.py", "scripts/session_step.py", "scripts/chapter_start.py", "scripts/package_release.py", "scripts/student_init.py", "scripts/audit_source.py")
    run("scripts/build_chapter_index.py", "--all", "--check")
    run("scripts/audit_source.py")
    validate_chapter_one_example_index()
    validate_event_logging()
    manifest = json.loads((ROOT / "references" / "chapter_manifest.json").read_text(encoding="utf-8"))
    indexes = {chapter: validate_index(chapter, spec) for chapter, spec in manifest["chapters"].items()}

    with tempfile.TemporaryDirectory() as temp:
        output1 = Path(temp) / "chapter1.json"
        session_cache = Path(temp) / "session-cache" / "chapter1.json"
        lines1 = indexes["1"]["sections"]["1.2"]["microsteps"]["4"]
        question1 = indexes["1"]["sections"]["1.2"]["fixed_question_blocks"][3]["range"]
        run("scripts/prepare_turn.py", "--chapter", "1", "--action", "KP-1-2-4", "--session-cache", str(session_cache), "--question-id", "KP-1-2-4-CHECK", "--question-lines", str(question1[0]), str(question1[1]), "--require-question", "--image", "references/textbook_images/ch01_1_2_1.png", "--output", str(output1))
        payload1 = json.loads(output1.read_text(encoding="utf-8"))
        packet1 = payload1.get("question_packet", {})
        cache_payload = json.loads(session_cache.read_text(encoding="utf-8"))
        image1 = payload1["image"]
        if not (payload1["chapter"] == 1 and payload1["section"] == "1.2" and payload1["action"] == "KP-1-2-4" and payload1["snippet"]["lines"] == lines1 and payload1.get("teaching_packet", {}).get("ready") and list(packet1.get("options", {})) == ["A", "B", "C", "D"] and all(packet1["options"].values()) and image1["ready"] and image1.get("html_preview_ready") is True and Path(image1["html_preview_path"]).is_file() and image1.get("render_status_contract", {}).get("success") == "IMAGE_RENDER_OK" and image1.get("requires_render_receipt") is True and image1.get("fallback") == "direct_png" and Path(image1["path"]).is_file() and cache_payload.get("source_sha256") == indexes["1"]["source_sha256"]):
            raise SystemExit("Chapter 1 prepared teaching/question/render-fallback regression check failed")
        html_text = Path(image1["html_preview_path"]).read_text(encoding="utf-8")
        if "IMAGE_RENDER_PENDING" not in html_text or "IMAGE_RENDER_OK" not in html_text or "data:image/png;base64," not in html_text:
            raise SystemExit("Embedded image HTML render contract regression failed")

        # compact-turn gate: --action must resolve the microstep, auto-resolve
        # the fixed-question block, and return only the fields needed to compose the
        # reply (plus a packet path). It must stay strictly smaller than full mode.
        # KP-1-2-1 is used because it is a microstep that genuinely owns a fixed
        # question block in the index.
        compact_lines = indexes["1"]["sections"]["1.2"]["microsteps"]["1"]
        compact_output = Path(temp) / "chapter1-compact.packet.json"
        compact_stdout = capture(
            "scripts/prepare_turn.py", "--chapter", "1", "--action", "KP-1-2-1",
            "--question-id", "KP-1-2-1-CHECK", "--compact", "--require-question",
            "--packet-out", str(compact_output),
        )
        compact = json.loads(compact_stdout[compact_stdout.index("{"):])
        compact_question = compact.get("question") or {}
        if not (
            compact.get("ok") is True
            and compact.get("compact") is True
            and compact.get("lines") == compact_lines
            and compact.get("section") == "1.2"
            and compact.get("source_sha256") == indexes["1"]["source_sha256"]
            and Path(compact["packet"]).is_file()
            and compact_question.get("text")
            and list(compact_question.get("options", {})) == ["A", "B", "C", "D"]
            and all(compact_question["options"].values())
            and compact.get("teach")
        ):
            raise SystemExit("Compact-turn regression check failed: malformed compact payload")
        full_stdout = capture(
            "scripts/prepare_turn.py", "--chapter", "1", "--action", "KP-1-2-1",
            "--question-id", "KP-1-2-1-CHECK", "--require-question",
        )
        if len(compact_stdout) >= len(full_stdout):
            raise SystemExit("Compact-turn regression check failed: compact payload is not smaller than full payload")
        # The whole point of the compact turn is that the fixed question travels
        # exactly once: either inside the teaching text or as structured fields,
        # never both.
        if compact_question.get("text") and compact_question["text"] in compact.get("teach", ""):
            raise SystemExit("Compact-turn regression check failed: question text is duplicated inside the teaching text")
        packet_on_disk = json.loads(Path(compact["packet"]).read_text(encoding="utf-8"))
        if not packet_on_disk.get("question_packet", {}).get("ready"):
            raise SystemExit("Compact-turn regression check failed: packet file lost the full question packet")

        # single-process turn gate: answer + prepare + question_shown must
        # complete inside ONE interpreter process. Process startup is ~1s here, so
        # a regression back to multiple calls costs ~1.5s per turn.
        fixture = Path(temp) / "turn-fixture" / "校验大学_VERIFY"
        run("scripts/student_init.py", str(fixture), "--mode", "register", "--school", "校验大学", "--student-id", "VERIFY")
        run("scripts/student_init.py", str(fixture), "--mode", "enter-section", "--chapter", "1", "--section", "1.2")
        first_stdout = capture(
            "scripts/prepare_turn.py", "--chapter", "1", "--action", "KP-1-2-1",
            "--question-id", "KP-1-2-1-CHECK", "--compact", "--require-question",
        )
        first_question = json.loads(first_stdout[first_stdout.index("{"):])
        question = first_question["question"]
        turn_argv = [
            "scripts/turn.py", str(fixture), "--chapter", "1", "--section", "1.2", "--kp-id", "kp_1_2",
            "--answer-question-id", question["id"], "--answer-source", "固定检查题",
            "--answer-text", question["text"],
            "--student-answer", "A", "--correct-answer", "A", "--is-correct", "true",
            "--answer-basis", "core_conclusion",
            "--answer-basis-note", "release-check: microstep core conclusion",
            "--microstep", "1", "--total-microsteps", "6",
            "--expected-next-action", "KP-1-2-1", "--complete-microstep",
            "--prepare-action", "KP-1-2-2", "--question-id", "KP-1-2-2-CHECK",
            "--require-question", "--compact", "--record-shown",
        ]
        for key in "ABCD":
            turn_argv += ["--answer-option", f"{key}. {question['options'][key]}"]
        turn_stdout = capture(*turn_argv)
        turn_result = json.loads(turn_stdout[turn_stdout.index("{"):])
        phase_names = [phase["name"] for phase in turn_result.get("phases", [])]
        if not (
            turn_result.get("ok") is True
            and turn_result.get("processes") == 1
            and phase_names == ["answer_submitted", "prepared", "question_shown"]
            and all(phase["code"] == 0 for phase in turn_result["phases"])
        ):
            raise SystemExit("Single-process turn regression check failed: phases did not all succeed in one process")
        turn_profile = json.loads((fixture / "profile.json").read_text(encoding="utf-8"))
        turn_events = [json.loads(line)["event_type"]
                       for line in (fixture / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        if turn_profile["current_learning"]["next_action"] != "KP-1-2-2":
            raise SystemExit("Single-process turn regression check failed: pointer did not advance")
        for required in ("answer_submitted", "microstep_complete", "question_shown"):
            if required not in turn_events:
                raise SystemExit(f"Single-process turn regression check failed: missing {required} event")

        # Answer-basis gate: a question with no 正确答案 marker in the chapter source
        # must not be recordable as judged by the source answer, and the recorded
        # basis must survive into the event stream for later audit.
        answer_events = [json.loads(line) for line in (fixture / "events.jsonl").read_text(encoding="utf-8").splitlines()
                         if line.strip() and json.loads(line)["event_type"] == "answer_submitted"]
        basis_payload = answer_events[-1]["payload"] if answer_events else {}
        if basis_payload.get("answer_basis") != "core_conclusion" or basis_payload.get("answer_source_marker_present") is not False:
            raise SystemExit("Answer-basis regression check failed: basis fields missing or wrong in answer_submitted")
        source_claim_argv = []
        for token in turn_argv:
            if token == "core_conclusion":
                source_claim_argv.append("source_answer")
            elif token == str(fixture):
                # Use a fresh student so the only reason left to refuse is the basis,
                # not a pointer that already moved on.
                source_claim_argv.append(str(Path(temp) / "turn-fixture-basis" / "校验大学_VERIFY2"))
            else:
                source_claim_argv.append(token)
        source_fixture = Path(temp) / "turn-fixture-basis" / "校验大学_VERIFY2"
        run("scripts/student_init.py", str(source_fixture), "--mode", "register", "--school", "校验大学", "--student-id", "VERIFY2")
        run("scripts/student_init.py", str(source_fixture), "--mode", "enter-section", "--chapter", "1", "--section", "1.2")
        source_claim = subprocess.run([PYTHON, *source_claim_argv], cwd=ROOT, text=True, capture_output=True)
        if source_claim.returncode == 0:
            raise SystemExit("Answer-basis regression check failed: source_answer was accepted for an unmarked question")
        if "no 正确答案 marker" not in (source_claim.stdout + source_claim.stderr):
            raise SystemExit(
                "Answer-basis regression check failed: refusal reason is not explicit "
                f"(got: {(source_claim.stdout + source_claim.stderr).strip()[:160]!r})"
            )

        # Telemetry gate: it must stay diagnostic. It may not leak into events.jsonl,
        # may not carry free text, and must refuse an unknown student directory.
        # Only the read-only prepare phase runs here so the pointer stays intact.
        telemetry_stdout = capture(
            "scripts/turn.py", str(fixture), "--chapter", "1", "--section", "1.2", "--kp-id", "kp_1_2",
            "--prepare-action", "KP-1-2-2", "--question-id", "KP-1-2-2-CHECK",
            "--require-question", "--compact", "--telemetry",
        )
        telemetry_result = json.loads(telemetry_stdout[telemetry_stdout.index("{"):])
        if telemetry_result.get("ok") is not True or not telemetry_result.get("telemetry", {}).get("turn_id"):
            raise SystemExit("Telemetry regression check failed: turn_open was not recorded")
        telemetry_path = fixture / "telemetry.jsonl"
        if not telemetry_path.is_file():
            raise SystemExit("Telemetry regression check failed: telemetry.jsonl missing")
        telemetry_records = [json.loads(line) for line in telemetry_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if [record for record in telemetry_records if record.get("kind") != "turn_open"]:
            raise SystemExit("Telemetry regression check failed: unexpected record kind")
        post_events = [json.loads(line)["event_type"]
                       for line in (fixture / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        if any(name.startswith("turn_") for name in post_events):
            raise SystemExit("Telemetry regression check failed: telemetry leaked into events.jsonl")
        overlong = subprocess.run(
            [PYTHON, "scripts/log_turn.py", str(fixture), "--close", "--turn-id", "probe",
             "--reply-chars", "1", "--note", "x" * 200],
            cwd=ROOT, text=True, capture_output=True)
        if overlong.returncode == 0:
            raise SystemExit("Telemetry regression check failed: over-long note was accepted")

        output2 = Path(temp) / "chapter2.json"
        lines2 = indexes["2"]["sections"]["2.4"]["microsteps"]["4"]
        question2 = indexes["2"]["sections"]["2.4"]["fixed_question_blocks"][3]["range"]
        run("scripts/prepare_turn.py", "--chapter", "2", "--snippet-lines", str(lines2[0]), str(lines2[1]), "--question-id", "KP-2-4-4-CHECK", "--question-lines", str(question2[0]), str(question2[1]), "--require-question", "--image", "references/textbook_images/ch02_4_1.png", "--output", str(output2))
        payload2 = json.loads(output2.read_text(encoding="utf-8"))
        packet2 = payload2.get("question_packet", {})
        example2 = indexes["2"]["sections"]["2.4"]["textbook_example_question_blocks"][0]["range"]
        output2_example = Path(temp) / "chapter2-example.json"
        run("scripts/prepare_turn.py", "--chapter", "2", "--snippet-lines", str(example2[0]), str(example2[1]), "--question-id", "EX-2-2-CHECK", "--question-lines", str(example2[0]), str(example2[1]), "--require-question", "--image", "references/textbook_images/ex_2_2.png", "--output", str(output2_example))
        example_packet2 = json.loads(output2_example.read_text(encoding="utf-8")).get("question_packet", {})
        if not (payload2["chapter"] == 2 and payload2["snippet"]["lines"] == lines2 and payload2.get("teaching_packet", {}).get("ready") and list(packet2.get("options", {})) == ["A", "B", "C", "D"] and all(packet2["options"].values()) and payload2["image"]["ready"] and Path(payload2["image"]["path"]).is_file() and list(example_packet2.get("options", {})) == ["A", "B", "C", "D"] and all(example_packet2["options"].values())):
            raise SystemExit("Chapter 2 teaching, image, and example-question regression check failed")

        example_specs = {
            "2": {
                "2.2": [("ex_2_1.png", "EX-2-1", 3)],
                "2.4": [
                    ("ex_2_2.png", "EX-2-2", 4),
                    ("ex_2_3.png", "EX-2-3", 4),
                    ("ex_2_4.png", "EX-2-4", 4),
                    ("ex_2_5.png", "EX-2-5", 4),
                ],
                "2.5": [
                    ("ex2_6.png", "EX-2-6", 3),
                    ("ex2_7.png", "EX-2-7", 3),
                ],
            },
            "3": {
                "3.1": [("ex_3_1.png", "EX-3-1", 3)],
                "3.2": [("ex_3_2.png", "EX-3-2", 4)],
                "3.3": [("ex_3_3.png", "EX-3-3", 3)],
                "3.5": [
                    ("ex_3_4.png", "EX-3-4", 3),
                    ("ex_3_5.png", "EX-3-5", 4),
                ],
            },
            "4": {
                "4.1": [
                    ("ex_5_1.png", "EX-4-1-1", 3),
                    ("ex_5_2.png", "EX-4-1-2", 2),
                    ("ex_5_3.png", "EX-4-1-3", 2),
                ],
                "4.2": [
                    (None, "EX-4-2-4", 2),
                    ("ex_5_4.png", "EX-4-2-5", 2),
                    ("ex_5_5.png", "EX-4-2-6", 2),
                ],
                "4.3": [
                    ("ex_5_6.png", "EX-4-3-7", 2),
                    ("ex_5_7.png", "EX-4-3-8", 2),
                ],
                "4.4": [
                    ("ex_5_8.png", "EX-4-4-12", 3),
                ],
                "4.5": [
                    ("ex_5_9.png", "EX-4-5-14", 3),
                    ("ex_5_10.png", "EX-4-5-15", 2),
                ],
                "4.6": [
                    ("ex_5_11.png", "EX-4-6-16", 3),
                ],
                "4.7": [
                    ("ex_5_12.png", "EX-4-7-19", 3),
                ],
            },
        }
        for chapter, sections in example_specs.items():
            for section, specs in sections.items():
                example_questions = indexes[chapter]["sections"][section]["textbook_example_question_blocks"]
                expected_count = sum(count for _, _, count in specs)
                if len(example_questions) != expected_count:
                    raise SystemExit(f"Chapter {chapter} {section} textbook-example question count regression failed: expected {expected_count}, got {len(example_questions)}")
                question_iter = enumerate(example_questions, 1)
                for image_name, question_prefix, count in specs:
                    for _ in range(count):
                        number, question = next(question_iter)
                        output = Path(temp) / f"chapter{chapter}-{section.replace('.', '-')}-example-{number}.json"
                        line_range = question["range"]
                        command = ["scripts/prepare_turn.py", "--chapter", chapter, "--snippet-lines", str(line_range[0]), str(line_range[1]), "--question-id", f"{question_prefix}-{number}", "--question-lines", str(line_range[0]), str(line_range[1]), "--require-question"]
                        if image_name:
                            command.extend(["--image", f"references/textbook_images/{image_name}"])
                        command.extend(["--output", str(output)])
                        run(*command)
                        packet = json.loads(output.read_text(encoding="utf-8"))["question_packet"]
                        if list(packet.get("options", {})) != ["A", "B", "C", "D"] or not all(packet["options"].values()):
                            raise SystemExit(f"Chapter {chapter} {section} example question {number} packet regression failed")

        output3 = Path(temp) / "chapter3.json"
        lines3 = indexes["3"]["sections"]["3.4"]["microsteps"]["1"]
        worked3 = indexes["3"]["sections"]["3.4"]["worked_example_blocks"][0]["range"]
        run("scripts/prepare_turn.py", "--chapter", "3", "--snippet-lines", str(lines3[0]), str(lines3[1]), "--question-id", "KP-3-4-1-WORKED", "--output", str(output3), "--image", "references/textbook_images/ch03_4_1.png")
        payload3 = json.loads(output3.read_text(encoding="utf-8"))
        if not (payload3["chapter"] == 3 and payload3["snippet"]["lines"] == lines3 and payload3.get("teaching_packet", {}).get("ready") and payload3.get("image", {}).get("ready") and Path(payload3["image"]["path"]).is_file()):
            raise SystemExit("Chapter 3 microstep 1 worked-example regression check failed")

        output3_worked = Path(temp) / "chapter3-worked.json"
        worked3_1 = indexes["3"]["sections"]["3.1"]["worked_example_blocks"][0]["range"]
        run("scripts/prepare_turn.py", "--chapter", "3", "--snippet-lines", str(worked3_1[0]), str(worked3_1[1]), "--question-id", "KP-3-1-1-WORKED", "--output", str(output3_worked), "--image", "references/textbook_images/ch03_1_1.png")
        payload3_worked = json.loads(output3_worked.read_text(encoding="utf-8"))
        if not (payload3_worked["chapter"] == 3 and payload3_worked.get("teaching_packet", {}).get("ready") and payload3_worked["image"]["ready"] and Path(payload3_worked["image"]["path"]).is_file()):
            raise SystemExit("Chapter 3 section 3.1 worked-example image regression check failed")

        output3_example = Path(temp) / "chapter3-example.json"
        example3 = indexes["3"]["sections"]["3.1"]["textbook_example_question_blocks"][0]["range"]
        run("scripts/prepare_turn.py", "--chapter", "3", "--snippet-lines", str(example3[0]), str(example3[1]), "--question-id", "EX-3-1-1", "--question-lines", str(example3[0]), str(example3[1]), "--require-question", "--image", "references/textbook_images/ex_3_1.png", "--output", str(output3_example))
        example_packet3 = json.loads(output3_example.read_text(encoding="utf-8")).get("question_packet", {})
        if not (list(example_packet3.get("options", {})) == ["A", "B", "C", "D"] and all(example_packet3["options"].values())):
            raise SystemExit("Chapter 3 textbook-example question regression check failed")

        output4 = Path(temp) / "chapter4-worked.json"
        lines4 = indexes["4"]["sections"]["4.5"]["microsteps"]["2"]
        worked4 = indexes["4"]["sections"]["4.5"]["worked_example_blocks"][1]["range"]
        run("scripts/prepare_turn.py", "--chapter", "4", "--snippet-lines", str(lines4[0]), str(lines4[1]), "--question-id", "KP-4-5-2-WORKED", "--image", "references/textbook_images/ch04_5_2.png", "--output", str(output4))
        payload4 = json.loads(output4.read_text(encoding="utf-8"))
        section45 = indexes["4"]["sections"]["4.5"]
        if not (payload4["chapter"] == 4 and payload4["snippet"]["lines"] == lines4 and payload4.get("teaching_packet", {}).get("ready") and payload4.get("image", {}).get("ready") and Path(payload4["image"]["path"]).is_file() and len(section45["worked_example_blocks"]) == 3 and len(section45["textbook_example_question_blocks"]) == 5):
            raise SystemExit("Chapter 4 section 4.5 explanation/example regression check failed")

        example4_specs = [("ex_5_1.png", 3), ("ex_5_2.png", 2), ("ex_5_3.png", 2)]
        example4_questions = indexes["4"]["sections"]["4.1"]["textbook_example_question_blocks"]
        if len(example4_questions) != sum(count for _, count in example4_specs):
            raise SystemExit("Chapter 4 4.1 textbook-example question count regression failed")
        question_iter4 = iter(example4_questions)
        for image_name, count in example4_specs:
            for _ in range(count):
                question = next(question_iter4)
                line_range = question["range"]
                output = Path(temp) / f"chapter4-example-{image_name}-{line_range[0]}.json"
                run("scripts/prepare_turn.py", "--chapter", "4", "--snippet-lines", str(line_range[0]), str(line_range[1]), "--question-id", f"EX-4-1-{line_range[0]}", "--question-lines", str(line_range[0]), str(line_range[1]), "--require-question", "--image", f"references/textbook_images/{image_name}", "--output", str(output))
                payload = json.loads(output.read_text(encoding="utf-8"))
                packet = payload.get("question_packet", {})
                if not (payload["chapter"] == 4 and payload.get("image", {}).get("ready") and Path(payload["image"]["path"]).is_file() and list(packet.get("options", {})) == ["A", "B", "C", "D"] and all(packet["options"].values())):
                    raise SystemExit(f"Chapter 4 example question regression failed: {image_name} line {line_range[0]}")
    chapter_start_help = subprocess.run([PYTHON, "scripts/chapter_start.py", "--help"], cwd=ROOT, text=True, capture_output=True)
    if chapter_start_help.returncode or "--chapter" not in chapter_start_help.stdout:
        raise SystemExit("Chapter start command regression check failed")
    print("Release checks: PASS | chapters=1,2,3,4")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
