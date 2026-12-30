# 实现设计

本文说明 Circuit Tutor 的数据模型、定位协议、状态机与模块边界。运行规则本身写在 [`skill/SKILL.md`](../skill/SKILL.md) 里；这里讲的是"为什么这样组织"。

---

## 1. 一次回合的数据流

```
学生在对话中发来一条消息
        │
        ├─ turn.py（一个解释器进程，一次工具调用）
        │     ├─ session_step   提交上一题答案 → events.jsonl / state.json
        │     ├─ prepare_turn   --action 解析 → 索引定位行段 → 切片 → 题块解析 → 图片
        │     └─ session_step   写入 question_shown
        │
        └─ 返回一份合并 JSON（teach + question + next）
                 │
                 └─ 模型：读这段教材原文，按规则组织讲解与题目
```

设计要点：**模型只接触「原文行段」与「规则」，不接触索引、不接触行号计算、不接触状态写入**。凡是会被重复执行、需要一致性保证的工作都在脚本里。

---

## 2. 四类文件的边界

| 类 | 位置 | 谁读 | 变更频率 |
|----|------|------|---------|
| 教学事实 | `references/第N章.md` | 模型（按行段） | 低（改后须重跑校验） |
| 运行规则 | `SKILL.md`、`references/constraints.md` | 模型（前者常驻，后者按需） | 中 |
| 机械操作 | `scripts/*.py` | 模型只调用，不阅读 | 中 |
| 机器数据 | `scripts/chapter_index_0N.json`、`locator_0N.json`、`student_data/` | 脚本进程内 | 高 |

三条不变量：

1. **教材原文是唯一事实源**——题面、选项、答案、微步顺序只能来自章节源，脚本用逐字比对（`question_text not in source_text` 即拒写）保证这一点
2. **`events.jsonl` 是唯一事实**——`state.json` 是可重建的缓存，可由 `session_step.py --rebuild-state` 重算并报告偏差
3. **写入前强校验**——指针、章节、题干原文、判定依据、选项完整性任一不满足就拒绝写入

---

## 3. 数据模型

### 3.1 学生档案目录

`skill/student_data/<学校>_<学号>/`（匿名时为 `ANON-xxxx`）：

| 文件 | 内容 |
|------|------|
| `profile.json` | 身份、当前学习指针、章节进度槽位 |
| `state.json` | 知识点掌握度、小节进度、章节统计（缓存） |
| `events.jsonl` | 事件日志，**只追加**，唯一事实来源 |
| `sync_meta.json` | 同步元数据（当前恒为 `local_only`、`cloud_enabled: false`） |
| `telemetry.jsonl` | 轮次遥测（可选，仅诊断，与学习事件完全隔离） |

### 3.2 `profile.json`

```json
{
  "student_info": {"school": "...", "student_id": "...", "anonymous": false, "timezone": "Asia/Shanghai"},
  "current_learning": {
    "mode": "learning",
    "next_action": "KP-1-1-2",
    "current_chapter": 1,
    "current_section": "1.1",
    "current_kp": "kp_1_1",
    "microstep_index": 2,
    "session_id": "6850ba80-4a77-44bc-88a2-9e61faabb15d"
  },
  "section_tracking": {
    "1.1": {"status": "learning", "label": "学习中", "microsteps_completed": 1, "total_microsteps": 4}
  }
}
```

`next_action` 是**唯一动作指针**。它既是下一轮要准备的目标，也是写入时的乐观锁：提交时必须带 `--expected-next-action`，与当前档案不符即拒绝。

### 3.3 `state.json`

- `knowledge_points`：按 kp 记录答题统计（`total_attempts` / `correct_attempts` / `independent_correct` / `consecutive_correct` / `status`）
- `section_progress`：小节进度
- `chapter_summary`：章节汇总（正确率、已掌握 kp 数、薄弱点等）

**掌握度只由 `session_step.py` 按阈值写入**，不允许模型在讲解或报告中临场改写；输出任何"已掌握"表述前须与事件日志比对。

### 3.4 `events.jsonl`

每行一个 JSON，事件类型包括：

```
session_start / study_start / question_shown / answer_submitted / hint_requested
microstep_complete / mastery_achieved / review_marked
section_status_changed / section_tracking_initialized / diagnostic_completed / session_end
```

`answer_submitted` 的 payload 含关键判题字段：

| 字段 | 说明 |
|------|------|
| `student_answer` / `correct_answer` / `is_correct` | 判题结果 |
| `is_independent` | 是否独立作答（只有独立作答计入掌握度） |
| `answer_basis` | 判定依据：`source_answer` / `core_conclusion` / `recomputed` |
| `answer_source_marker_present` | 该题在源中是否确有 `正确答案：` 标记（自动化核对） |
| `answer_basis_note` | 复算或依据核心结论时的说明 |

`event_id` 为 UUID v4；`time_spent_seconds` 无法采集时写 `null` 而不是静默留空。

---

## 4. 索引与定位协议

### 4.1 三层文件

| 层 | 文件 | 体积（第 1 章） | 谁消费 |
|----|------|----------------:|--------|
| 事实 | `references/第一章.md` | 3,104 行 / 68,333 字符 | 模型，按行段 |
| 索引 | `scripts/chapter_index_01.json` | 38,740 字符 | **脚本进程内** |
| 定位器 | `scripts/locator_01.json` | 9,014 字符 | 模型仅在人工核对时读它 |

索引正文（4 章合计 111,518 字符）**从不进入模型上下文**；定位器 4 章合计 27,236 字符，比索引小 76%。模型做的只是调用一个带 `--action` 的命令。

### 4.2 源哈希绑定

索引里固定记录四个值：

```json
{"source": "references/第一章.md", "source_sha256": "b41d15a3...", "source_line_count": 3104}
```

定位前先验真：哈希或行数不符 → 立即停止，提示重建索引，**绝不使用旧行号**。这解决了"教学源改了但索引没重建"这类静默错误。

### 4.3 索引结构

```json
{
  "source": "references/第一章.md",
  "source_sha256": "...", "source_line_count": 3104,
  "capabilities": {"images": true, "textbook_examples": true},
  "sections": {
    "1.1": {
      "title": "...",
      "range": [508, 700],
      "microsteps": {"1": [525, 544], "2": [545, 568]},
      "fixed_question_blocks": [{"range": [525, 544], ...}],
      "textbook_example_question_blocks": [],
      "example_blocks": [], "worked_example_blocks": [],
      "image_paths": []
    }
  },
  "diagnostic_items": {...}, "special_ranges": {...},
  "heading_outline": [...], "use_policy": [...]
}
```

### 4.4 定位流程

```
--action KP-1-1-1
   → 验源哈希与行数
   → sections["1.1"]["microsteps"]["1"] → [525, 544]
   → 读取源文件 525–544 行
   → 若该微步下有固定题块：解析题干 + A–D 四项（任一为空即报错）
   → 切分：teach（讲解正文）+ question（题干 + 选项），保证不重复
```

题块行号由脚本按「题块范围被哪个微步范围包含」自动解析，不需要人工填写 `--question-lines`。

---

## 5. 动作编码

| 形式 | 含义 |
|------|------|
| `KP-C-S-M` | 第 C 章第 S 节第 M 微步（如 `KP-1-1-1`） |
| `CH01-DIAG-01`…`CH01-DIAG-05` | 第一章前测固定题 |
| `EX-x-y` | 教材例题 |

约束：`KP-C-S-M` 的首段必须等于当前学生的 `current_chapter`，否则拒绝提交。

相邻且篇幅较短的微步允许合并连讲，但**所合并的每个微步都要覆盖其必讲内容**，且只在末尾出题；合并包内的微步仍各自完成状态提交。

---

## 6. 状态机与写入闸门

### 6.1 指针推进

```
前测(可选) → KP-1-1-1 → KP-1-1-2 → … → 节完成 → 下一节（前序未学者标 skipped_pending）
```

跨节入口是 `student_init.py --mode enter-section --chapter <C> --section <S>`：学生明确指定后续小节时，把无学习证据的前序节标为 `skipped_pending`、目标节标为 `learning`，并写入对应事件。

### 6.2 写入前强校验（`session_step.py`）

| 闸门 | 不满足时 |
|------|---------|
| `--chapter` 与档案、小节、索引一致 | 拒绝写入 |
| `--expected-next-action` 与当前指针一致 | 拒绝写入（防重复/错位提交） |
| 题干、选项逐字出现在当前章源切片中 | 拒绝写入（防"凭记忆编题"） |
| 判定依据 `source_answer` 但源中无 `正确答案：` 标记 | 拒绝写入 |
| 选项为四项且均非空 | 拒绝写入 |

拦截时**不产生任何事件**——失败尝试不留痕，避免污染统计。

### 6.3 两种提交路径

- **有检查题**：`--student-answer --correct-answer --is-correct ... --complete-microstep` → 写 `answer_submitted` + `microstep_complete`
- **无检查题**：`--complete-without-question --complete-microstep` → 只写 `microstep_complete`，不创建答题统计

---

## 7. 模块职责

| 脚本 | 职责 | 读/写 |
|------|------|------|
| `student_init.py` | 建档 / 登录 / 跨节进入 / 会话生命周期 | 写 |
| `turn.py` | **单进程回合编排**：answer_submitted → prepared → question_shown，输出合并 JSON | 编排 |
| `prepare_turn.py` | 教学包只读准备器：解析 `--action`、切片、题块解析、图片内联预览 | 只读 |
| `session_step.py` | 单次状态提交器：判题、推进、掌握度、事件写入、`--rebuild-state` | 写 |
| `chapter_start.py` | 显式切换章节：补齐该章进度槽位并切到首微步 | 写 |
| `build_chapter_index.py` | 建立 / 校验章节索引（维护期） | 索引 |
| `build_locator.py` | 由索引派生瘦身定位器；索引陈旧时拒绝生成 | 索引 |
| `measure_round.py` | 时延基线：整章读 / 按节读 / 按微步读三种口径对照，`--payload` 对照完整与紧凑载荷 | 只读 |
| `bench_turn.py` | 认知负荷（`--load`）与本地墙钟（`--wall N`，临时夹具） | 只读 |
| `log_turn.py` | 轮次遥测记录与聚合（`--report`：p50/p95、回复/载荷比） | 诊断 |
| `audit_source.py` | 教学源静态审计：题面自洽、LaTeX 定界符、讲解是否前置答案 | 只读 |
| `verify_release.py` | 发布校验：四条闸门的集成回归 | 只读 |
| `package_release.py` | 隐私安全打包：排除 `student_data/`、缓存与遥测，生成包内 README | 只读 |

---

## 8. 校验与发布

```
build_chapter_index.py --all --check   索引与源哈希、行数一致
build_locator.py --all --check         定位器与索引一致
audit_source.py                        教学源静态审计
verify_release.py                      发布闸门（含回合级回归）
```

`verify_release.py` 会在临时夹具上真跑回合，断言：

- 紧凑模式载荷严格小于完整模式，且**讲解正文中不再出现题干**（防重复注入）
- 单进程回合 `processes == 1`，三类事件齐全，指针推进正确
- `source_answer` 用于无标记题目时被拒绝
- 遥测不写入 `events.jsonl`，不影响答题统计

打包：`package_release.py --output <zip>` 先跑上述校验，再排除学生数据、`__pycache__`、遥测与失效遗留文件。

---

## 9. 新增一章的步骤

1. 新增 `references/第N章.md`（沿用现有章节源的章节结构与小节标题层级）
2. 在 `references/chapter_manifest.json` 增加一个章节项（源、索引、前缀、能力开关）
3. 运行 `build_chapter_index.py --chapter N` 生成 `scripts/chapter_index_0N.json`
4. 运行 `build_locator.py --all` 生成 `scripts/locator_0N.json`
5. 运行四项校验，全部 PASS 后才可开放该章教学

各章保持独立哈希、独立索引与能力开关，不把多章正文合并成一个文件。
