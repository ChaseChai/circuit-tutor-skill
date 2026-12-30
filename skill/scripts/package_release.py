#!/usr/bin/env python3
"""Create a privacy-safe distributable ZIP for circuit-tutor.

Student learning records under student_data/ are local runtime data and must not
be included in a skill distribution. Python cache files are excluded as well.
Run verify_release.py first so the package only contains validated sources,
indexes, and scripts.

The archive also carries a README so a recipient can install and validate the
skill without any extra explanation from the author.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDED_PARTS = {"student_data", "__pycache__", ".git", ".idea"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
EXCLUDED_NAMES = {"telemetry.jsonl"}

# Legacy references carried over from earlier versions. Nothing reads them --
# not SKILL.md, not the chapter indexes, not any script -- and some hold
# outdated content (problem_bank.json declares 48 problems while actually
# listing 9; kp_textbook_images.json points at images that no longer exist).
# Shipping them would invite a reader, or the model, to trust stale facts.
# They stay in the working copy but are kept out of the release.
EXCLUDED_RELATIVE = {
    "references/api_reference.md",
    "references/curriculum.md",
    "references/kp_textbook_images.json",
    "references/problem_bank.json",
    "references/problem-solving-method.md",
    "references/textbook-examples.md",
}

CHINA_TZ = timezone(timedelta(hours=8))

README_TEMPLATE = """# 电路分析基础 · 交互式教学技能

- **技能标识**：`circuit-tutor`
- **版本**：@@VERSION@@
- **打包时间**：@@PACKED_AT@@
- **教材依据**：俎云霄 编著《电路分析基础（第四版）》，北京邮电大学出版社

---

## 1. 这是什么

面向大学一年级电子/电气专业学生的《电路分析基础》交互式教学技能，覆盖教材第一章至第四章。
它不是一个通用聊天角色，而是一套带**教学状态机 + 精确资源定位**的教学流程：

- 以教材原文为唯一事实来源，微步讲解按行段精确定位，不依赖模型记忆
- 每轮只读取当前微步所需的原文片段，不整章加载
- 学生进度、答题事件、掌握度全部本地落盘，可生成学习报告

## 2. 安装

1. 解压本压缩包。
2. 把 `circuit-tutor` 整个目录放入 WorkBuddy 技能目录：
   - Windows：`%USERPROFILE%\\.workbuddy\\skills\\`
   - macOS / Linux：`~/.workbuddy/skills/`
3. 重启 WorkBuddy（或刷新技能列表），之后即可用 `/circuit-tutor` 唤起。

> 想改技能名？需要同时改目录名和 `SKILL.md` 顶部 frontmatter 的 `name` 字段，两者必须一致，否则技能可能无法被正确加载。

## 3. 运行环境

| 项 | 要求 |
|---|---|
| Python | 3.10 及以上；**仅用标准库，无任何第三方依赖** |
| 网络 | 不需要，脚本全程离线 |
| 磁盘 | 解压后约 @@SIZE@@ |

脚本调用中的 `<PYTHON>` 指本机可用的 Python 解释器。优先使用 WorkBuddy 托管解释器
（`~/.workbuddy/binaries/python/versions/<版本>/python.exe`），该目录不存在时回退到系统 `python3`。
**不要写死任何用户名下的绝对路径。**

## 4. 首次使用前请先校验

在本技能目录下依次执行（三项静态检查 + 一项发布闸门）：

```
<PYTHON> scripts/build_chapter_index.py --all --check
<PYTHON> scripts/build_locator.py --all --check
<PYTHON> scripts/audit_source.py
<PYTHON> scripts/verify_release.py
```

四项全部输出 PASS 才可开始教学。发布校验会真实起进程跑完整回合（含跨节进入、答题、状态提交与
单进程断言），耗时约 1–2 分钟，属正常现象。

## 5. 覆盖范围

| 章节 | 内容 | 资源状态 |
|---|---|---|
| 第一章 | 电路基础知识（1.1–1.12） | 最完整：前测 5 题、微步讲解、固定四选一检查题、教材例题、电路图 |
| 第二章 | 电阻电路分析方法 | 2.1 图论讲解图；2.2 / 2.4 / 2.5 讲解图与分步教材例题 |
| 第三章 | 电路的基本定理 | 3.1–3.4 讲解图与分步教材例题/讲解题 |
| 第四章 | 一阶电路（对应教材第 5 章） | 5.1 / 5.2 / 5.4–5.8 微步与固定四选一检查题 |

共 @@IMAGE_COUNT@@ 张教材图片、@@INDEX_ACTIONS@@ 个可定位教学动作（微步 / 例题）。

## 6. 已知限制

1. **固定题答案覆盖不全**：77 道微步固定题中，仅 15 道在教材源内带 `正确答案：` 标记。
   其余题目按技能规则改用「依据当前微步核心结论判定」，并在事件日志中记录
   `answer_basis=core_conclusion` 与判定说明，判题依据始终可追溯、可事后审计。
2. **第二、三章的实机教学验证尚不充分**：这两章尚未跑过完整的实机教学会话。
3. **延迟数据来源**：输入侧上下文、工具载荷、本机墙钟均已实测；**远端模型的思考与生成耗时未实测**，
   需在真实会话中用 `log_turn.py` 采集后判断。
4. 教材图片版权归原出版社所有，本包仅供教学研究使用，请勿二次分发。

## 7. 隐私说明

- 本技能**不联网、不上报任何数据**，不含任何云端端点或第三方请求。
- 学生档案写在技能目录下的 `student_data/`，属本地运行数据，**已从本发布包中排除**。
- 轮次遥测（`telemetry.jsonl`）同样只写本地，且不包含题面与作答内容。

## 8. 目录结构

```
circuit-tutor/
├── SKILL.md                      技能主定义（常驻上下文）
├── README.md                     本文件
├── references/
│   ├── 第一章.md ~ 第四章.md        四章教学事实源（唯一事实来源）
│   ├── constraints.md            低频约束条款（按需加载，非常驻）
│   ├── chapter_manifest.json     章节路由清单
│   ├── answer_keys/              教材例题答案键
│   └── textbook_images/          教材图片 @@IMAGE_COUNT@@ 张
└── scripts/
    ├── turn.py                   单进程一轮编排器（教学回合入口）
    ├── prepare_turn.py           教学包准备器
    ├── session_step.py           状态提交器
    ├── student_init.py           建档与跨节进入
    ├── chapter_start.py          显式切换章节初始化器
    ├── verify_release.py         发布校验（任何修改后必跑）
    ├── build_chapter_index.py    索引建立与校验
    ├── build_locator.py          瘦身定位器生成与校验
    ├── audit_source.py           教学源静态审计
    ├── package_release.py        本打包脚本
    ├── measure_round.py          延迟基线打点
    ├── bench_turn.py             思考负荷与本地墙钟打点
    ├── log_turn.py               轮次遥测记录与聚合
    ├── chapter_index_01..04.json 分章索引（仅脚本内部读取）
    └── locator_01..04.json       分章定位器
```
"""


def include(path: Path) -> bool:
    relative = path.relative_to(ROOT)
    if any(part in EXCLUDED_PARTS for part in relative.parts):
        return False
    if relative.as_posix() in EXCLUDED_RELATIVE:
        return False
    if path.suffix in EXCLUDED_SUFFIXES or path.name in EXCLUDED_NAMES:
        return False
    return True


def frontmatter_value(key: str, default: str = "") -> str:
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    if not text.startswith("---"):
        return default
    block = text.split("---", 2)[1]
    for line in block.splitlines():
        name, separator, value = line.partition(":")
        if separator and name.strip() == key:
            return value.strip()
    return default


def human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def count_image_files() -> int:
    images = ROOT / "references" / "textbook_images"
    if not images.is_dir():
        return 0
    return sum(1 for path in images.glob("*.png"))


def count_index_actions() -> int:
    total = 0
    for index_file in sorted(ROOT.glob("scripts/chapter_index_0*.json")):
        data = json.loads(index_file.read_text(encoding="utf-8"))
        for section in (data.get("sections") or {}).values():
            microsteps = section.get("microsteps") or {}
            total += sum(1 for key in microsteps if str(key).isdigit())
    return total


def build_readme(uncompressed_bytes: int) -> str:
    return (
        README_TEMPLATE.replace("@@VERSION@@", frontmatter_value("version", "unknown"))
        .replace("@@PACKED_AT@@", datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M (GMT+8)"))
        .replace("@@SIZE@@", human_size(uncompressed_bytes))
        .replace("@@IMAGE_COUNT@@", str(count_image_files()))
        .replace("@@INDEX_ACTIONS@@", str(count_index_actions()))
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Package circuit-tutor without student records")
    parser.add_argument("--output", type=Path, required=True, help="Destination ZIP path")
    parser.add_argument("--skip-verify", action="store_true",
                        help="Skip verify_release.py (not recommended: the package would no longer be validated)")
    args = parser.parse_args()

    if not args.skip_verify:
        validation = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verify_release.py")], cwd=ROOT
        )
        if validation.returncode:
            return validation.returncode

    payload = [path for path in sorted(ROOT.rglob("*")) if path.is_file() and include(path)]
    uncompressed = sum(path.stat().st_size for path in payload)
    readme = build_readme(uncompressed)

    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    archive_root = ROOT.name
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{archive_root}/README.md", readme)
        for path in payload:
            archive.write(path, f"{archive_root}/{path.relative_to(ROOT).as_posix()}")

    with zipfile.ZipFile(output) as archive:
        names = archive.namelist()
        for name in names:
            parts = Path(name).parts
            for blocked in sorted(EXCLUDED_PARTS):
                if blocked in parts:
                    raise SystemExit(f"Excluded content leaked into package: {name}")
            if Path(name).suffix in EXCLUDED_SUFFIXES:
                raise SystemExit(f"Cache file leaked into package: {name}")
        for required in (f"{archive_root}/SKILL.md", f"{archive_root}/README.md"):
            if required not in names:
                raise SystemExit(f"Package is missing {required}")
        for relative in sorted(EXCLUDED_RELATIVE):
            if f"{archive_root}/{relative}" in names:
                raise SystemExit(f"Legacy resource leaked into package: {relative}")

    print(f"Package written : {output}")
    print(f"  archive root  : {archive_root}/")
    print(f"  entries       : {len(names)} ({len(payload)} payload + README.md)")
    print(f"  uncompressed  : {human_size(uncompressed)}")
    print(f"  zip size      : {human_size(output.stat().st_size)}")
    print(f"  student_data  : excluded (privacy-safe)")
    print(f"  legacy refs   : excluded {len(EXCLUDED_RELATIVE)} unused/outdated files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
