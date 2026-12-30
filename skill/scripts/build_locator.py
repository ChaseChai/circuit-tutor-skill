#!/usr/bin/env python3
"""emit a compact runtime locator next to each chapter index.

Motivation (measured): the full chapter index is 17k-39k characters, but the
agent only ever needs (a) the current chapter's section -> microstep line ranges,
(b) the source hash/line count for verification, and (c) capability flags.
`heading_outline` alone is 46%-65% of the index and `sections` carries question
blocks, example blocks and image lists that the scripts read from disk anyway.

This tool derives a small `locator_0N.json` from the existing, verified index.
It never mutates the source index, never touches teaching sources, and refuses to
write when the index is stale relative to its source.

Usage:
  python build_locator.py --all
  python build_locator.py --chapter 1 [--check]
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "references" / "chapter_manifest.json"


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def verify_index_fresh(root: Path, chapter: str) -> tuple[dict[str, Any], str]:
    """Return (index, locator_path_suffix) after confirming the index is fresh."""
    chapters = read_json(root / "references" / "chapter_manifest.json")["chapters"]
    spec = chapters[chapter]
    index_path = root / spec["index"]
    source_path = root / spec["source"]
    index = read_json(index_path)
    raw = source_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != index.get("source_sha256"):
        raise SystemExit(
            f"Chapter {chapter} index is stale: source sha256 mismatch. "
            f"Rebuild the index first (build_chapter_index.py) instead of using stale line ranges."
        )
    if len(raw.decode("utf-8").splitlines()) != index.get("source_line_count"):
        raise SystemExit(f"Chapter {chapter} index is stale: line count mismatch.")
    return index, index_path.name.replace("chapter_index_", "locator_")


def build_locator(index: dict[str, Any], chapter: str) -> dict[str, Any]:
    sections: dict[str, Any] = {}
    for name, spec in index["sections"].items():
        entry: dict[str, Any] = {
            "title": spec.get("title", ""),
            "range": spec.get("range"),
            "microsteps": spec.get("microsteps", {}),
        }
        # Image paths stay: the agent must know whether the current section needs
        # a picture, and one short relative path per section is cheap.
        if spec.get("image_paths"):
            entry["image_paths"] = spec["image_paths"]
        if spec.get("example_blocks"):
            # keep only titles + ranges so the agent can name the current example
            entry["example_blocks"] = [
                {"title": block.get("title", ""), "range": block.get("range")}
                for block in spec["example_blocks"]
            ]
        sections[name] = entry
    return {
        "schema_version": 1,
        "kind": "runtime_locator",
        "derived_from": f"chapter_index_{chapter.zfill(2)}.json",
        "chapter": index.get("chapter", int(chapter)),
        "chapter_title": index.get("chapter_title", ""),
        "source": index.get("source"),
        "source_sha256": index.get("source_sha256"),
        "source_line_count": index.get("source_line_count"),
        "line_numbers_are_1_based_inclusive": index.get(
            "line_numbers_are_1_based_inclusive", True),
        "capabilities": index.get("capabilities", {}),
        "special_ranges": index.get("special_ranges", {}),
        "diagnostic_items": index.get("diagnostic_items", {}),
        "prerequisite_calculus": index.get("prerequisite_calculus", {}),
        "note": (
            "Locator only. Question text, options, answers and teaching facts must be read "
            "from the chapter source at the indexed range; full question blocks stay in "
            "chapter_index_0N.json for script-side resolution."
        ),
        "sections": sections,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--chapter", default=None)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--check", action="store_true", help="verify locator is current; do not write")
    args = parser.parse_args()

    root = args.root
    if not (root / MANIFEST.relative_to(ROOT)).is_file():
        raise SystemExit("chapter_manifest.json not found; wrong --root?")

    chapters = list(read_json(root / "references" / "chapter_manifest.json")["chapters"])
    targets = chapters if args.all else [args.chapter] if args.chapter else []
    if not targets:
        raise SystemExit("Specify --chapter N or --all")

    results = []
    for chapter in targets:
        index, locator_name = verify_index_fresh(root, chapter)
        locator = build_locator(index, chapter)
        locator_path = root / "scripts" / locator_name
        payload = json.dumps(locator, ensure_ascii=False, indent=2) + "\n"

        index_chars = len((root / read_json(root / "references" / "chapter_manifest.json")
                           ["chapters"][chapter]["index"]).read_text(encoding="utf-8"))
        locator_chars = len(payload)

        if args.check:
            if not locator_path.is_file():
                raise SystemExit(f"Locator missing for chapter {chapter}: run without --check")
            if locator_path.read_text(encoding="utf-8") != payload:
                raise SystemExit(f"Locator for chapter {chapter} is stale: rebuild required")
        else:
            locator_path.write_text(payload, encoding="utf-8")

        results.append({
            "chapter": chapter,
            "locator": str(locator_path.relative_to(root)).replace("\\", "/"),
            "index_chars": index_chars,
            "locator_chars": locator_chars,
            "shrink_pct": round((1 - locator_chars / index_chars) * 100, 1) if index_chars else None,
            "wrote": not args.check,
        })

    print(json.dumps({"ok": True, "checked_only": args.check, "chapters": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
