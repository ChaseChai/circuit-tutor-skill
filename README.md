# Circuit Tutor · 电路分析基础交互式教学 Skill

> 面向《电路分析基础（第四版）》的 Agent Skill：把教材原文变成按微步推进、可判题、可追踪进度的对话式课堂，并把每轮输入上下文从 32,258 token 压到 156 token。

`Python 3.10+` ｜ `仅标准库` ｜ `无网络依赖` ｜ `MIT License`

---

## 目录

1. [项目背景](#1-项目背景)
2. [它是什么](#2-它是什么)
3. [功能特性](#3-功能特性)
4. [快速开始](#4-快速开始)
5. [目录结构](#5-目录结构)
6. [使用方式](#6-使用方式)
7. [核心机制](#7-核心机制)
8. [实测数据](#8-实测数据)
9. [关键配置](#9-关键配置)
10. [示例](#10-示例)
11. [已知限制与注意事项](#11-已知限制与注意事项)
12. [路线图](#12-路线图)
13. [设计参考](#13-设计参考)

---

## 1. 项目背景

大学生创新创业训练项目（北京邮电大学）的产物。指定教材为**《电路分析基础（第四版）》，俎云霄编著，北京邮电大学出版社**。

项目要解决两个问题：

| 问题 | 做法 |
|------|------|
| **内容可信度**——通用大模型讲电路时会"凭记忆编题"，参数、图号、答案都可能出错 | 教材原文是唯一事实源：题面、选项、答案、微步顺序只能取自章节源，且**逐字校验**（题干不是原文就直接拒绝写入） |
| **交互时延**——早期版本教学可用，但每轮实测等待 19 秒到 1 分钟，破坏学习连续性 | 工程侧优化：把模型每轮必须重新读的内容压到最小，把一轮内的多次工具调用合并成一次 |

**一个关键结论写在前面**：延迟的大头不在本机工具链（实测只占单轮时延约 1%），而在模型侧的 prefill 与 thinking。因此本版真正的收益来自两处——**每轮上下文 −99.5%**，以及**每轮工具调用 3 次 → 1 次**（等价于少做两次整段上下文的预填充）。完整归因见 [docs/optimization.md](docs/optimization.md)。

---

## 2. 它是什么

一个 **Agent Skill**（WorkBuddy / Claude Code 等支持 SKILL.md 规范的运行时通用）：

```
SKILL.md      运行编排与硬约束（模型读它才知道怎么教、不能做什么）
references/   四章教学事实源 + 教材图片 + 路由清单
scripts/      13 个参数化脚本（索引、定位、状态写入、校验、打包）
```

模型在其中的职责被压缩到两件事：**读脚本给出的行段**、**按规则组织讲解**。所有需要精确计算、需要一致性保证、需要跨文件对账的工作都交给脚本。

**覆盖范围**（教材第一至第四章内容，离线可用）：

| 章 | 教材内容 | 小节 | 微步 | 固定题块 | 教材图 |
|---|---|---:|---:|---:|---:|
| 第一章 | 电路的基本概念和基本定律 | 12 | 49 | 21 | 62（全章共用图库） |
| 第二章 | 电阻电路的基本分析方法 | 9 | 20 | 20 | — |
| 第三章 | 电路的基本定理 | 9 | 13 | 9 | — |
| 第四章 | 一阶电路（对应教材第 5 章） | 7 | 31 | 27 | — |
| **合计** | | **37** | **113** | **77** | **62** |

---

## 3. 功能特性

### 教学侧

- **固定五题前测**——`CH01-DIAG-01` 至 `05`，确定学习起点，可在开始前或进行中随时跳过
- **微步讲解**——每个微步强制覆盖 8 项：位置与作用 / 核心结论 / 依据 / 符号与单位 / 适用条件 / 最小例子 / 常见误区 / 固定检查题
- **固定四选一检查题**——题干与 A–D 选项逐字取自教材源，以交互卡片呈现；答案缺失时不得凭临场计算判定
- **教材例题分步讲解**——四选一作答题与讲解题两类，答案按小问逐次核对（含答案曲线图对照）
- **教材图片按需内联**——62 张教材原图，只在源文指定的节展示；每张图的加载结果都会校验「实际可见」后才用于讲解
- **掌握度判定**——只有**独立作答**计入掌握度（提示后答对只记辅助正确）；达阈值才算掌握（基础知识点连续 2 题、综合知识点连续 3 题独立正确），且只能由状态提交器按阈值写入
- **学习档案与事件溯源**——`student_data/<学校>_<学号>/` 下的 `profile.json`、`state.json`、`events.jsonl`，全部本地存储

### 工程侧

- **源哈希绑定索引**——定位行号前先验 `source_sha256`，失配即停，杜绝过期行号
- **按微步行段读取**——每轮只读 156–670 字符，索引（4 章共 11 万字符）永不进入模型上下文
- **单进程回合编排**——「提交答案 → 准备下一题 → 登记出题」合并进一个解释器进程，输出一份合并 JSON
- **四项发布闸门**——索引校验、定位器校验、教学源审计、发布校验；改过教学源或脚本必须全过
- **隐私安全打包**——`package_release.py` 排除学生档案、遥测与缓存，只分发教学源与脚本
- **可选轮次遥测**——每轮载荷、回复长度、本机耗时，写入独立的 `telemetry.jsonl`，与学习事件完全隔离

---

## 4. 快速开始

**环境要求**：Python 3.10+（只用标准库）、支持 Agent Skill 的运行时（如 WorkBuddy）、约 5 MB 磁盘。

```bash
# 1. 获取
git clone https://github.com/ChaseChai/circuit-tutor-skill.git
cd circuit-tutor-skill

# 2. 安装：把 skill/ 复制为技能目录，目录名必须与 SKILL.md 的 name 一致
mkdir -p ~/.workbuddy/skills
cp -r skill ~/.workbuddy/skills/circuit-tutor
```

```bash
# 3. 校验（任一步失败都不要开始教学）
cd ~/.workbuddy/skills/circuit-tutor
python scripts/build_chapter_index.py --all --check   # 索引与源哈希一致
python scripts/build_locator.py --all --check         # 瘦身定位器一致
python scripts/audit_source.py                        # 教学源静态审计
python scripts/verify_release.py                      # 发布闸门，约 1 分钟
```

四条全部 PASS 后，重启运行时，用斜杠命令唤起：

```
/circuit-tutor
```

首次进入会要求确认身份（学校 + 学号，或回复「匿名」），随后给出前测选择。

---

## 5. 目录结构

```
circuit-tutor-skill/
├── README.md
├── LICENSE                  代码与文档：MIT
├── NOTICE.md                课程内容与教材图片的版权说明
├── docs/
│   ├── design.md            实现逻辑：数据模型、状态机、索引协议、模块职责
│   ├── optimization.md      时延优化：基线、方法与来源、落地、实测数据
│   └── roadmap.md           从单 Skill 到专家包（1 人格 + 2 能力）的路线
└── skill/                   ← 安装这个目录
    ├── SKILL.md             运行编排与硬约束（243 行）
    ├── references/
    │   ├── chapter_manifest.json    章节路由清单
    │   ├── constraints.md           异常路径与低频约束（按需加载，不常驻）
    │   ├── 第一章.md ~ 第四章.md    四章教学事实源（合计 7,545 行）
    │   ├── answer_keys/             教材例题答案键
    │   └── textbook_images/         62 张教材图
    └── scripts/
        ├── student_init.py          建档 / 登录 / 跨节进入 / 会话生命周期
        ├── turn.py                  单进程回合编排（教学主入口）
        ├── prepare_turn.py          教学包只读准备器（讲解 + 本步检查题 + 图片）
        ├── session_step.py          单次状态提交器（判题 / 推进 / 掌握度）
        ├── chapter_start.py         显式切换章节初始化
        ├── build_chapter_index.py   建立或校验章节索引（维护期）
        ├── build_locator.py         生成或校验瘦身定位器
        ├── chapter_index_01..04.json  源哈希绑定索引（只由脚本读取）
        ├── locator_01..04.json        瘦身定位器（人工核对时读）
        ├── measure_round.py         时延基线测量（三种加载策略对照）
        ├── bench_turn.py            认知负荷与本地墙钟测量
        ├── log_turn.py              轮次遥测记录与聚合（诊断用）
        ├── audit_source.py          教学源静态审计
        ├── verify_release.py        发布校验
        └── package_release.py       隐私安全打包
```

---

## 6. 使用方式

### 6.1 对话式教学

在运行时里用 `/circuit-tutor` 唤起后，交互流程为：

```
身份确认 → 前测（可跳过）→ 章节/小节选择 → 微步讲解 → 固定检查题 → 下一微步 …
```

学生档案落在技能目录下的 `student_data/<学校>_<学号>/`（匿名为 `ANON-xxxx`），包含：

| 文件 | 作用 |
|------|------|
| `profile.json` | 身份、当前学习指针、小节进度槽位 |
| `state.json` | 掌握度与统计缓存（可由事件重建） |
| `events.jsonl` | 事件日志，**唯一事实来源** |
| `sync_meta.json` | 同步元数据（当前恒为本地） |

### 6.2 命令行：跑一遍完整回合

对话之外也可以直接驱动状态机，便于集成与自动化测试。

```bash
# ① 建档（匿名）
python scripts/student_init.py student_data/ANON-DEMO \
    --mode register --anonymous --student-id ANON-DEMO

# ② 第一轮：准备 1.1 微步 1 的讲解与检查题
python scripts/turn.py student_data/ANON-DEMO \
    --chapter 1 --section 1.1 --kp-id kp_1_1 \
    --prepare-action KP-1-1-1 --question-id KP-1-1-1-CHECK \
    --require-question --compact --record-shown

# ③ 第二轮起：提交上一题答案，同时准备下一题
python scripts/turn.py student_data/ANON-DEMO \
    --chapter 1 --section 1.1 --kp-id kp_1_1 \
    --answer-question-id KP-1-1-1-CHECK --answer-source 固定检查题 \
    --answer-text "<题干原文>" \
    --answer-option "A. <选项原文>" --answer-option "B. …" \
    --answer-option "C. …" --answer-option "D. …" \
    --student-answer B --correct-answer B --is-correct true --is-independent true \
    --answer-basis core_conclusion --answer-basis-note "依据微步1核心结论" \
    --microstep 1 --total-microsteps 4 \
    --expected-next-action KP-1-1-1 --complete-microstep \
    --prepare-action KP-1-1-2 --question-id KP-1-1-2-CHECK \
    --require-question --compact --record-shown
```

几条约定：

- **`--action KP-C-S-M`**：`KP-<章>-<节>-<微步>`，行段由脚本从索引解析，不需要手写行号
- **`--compact`**：只回传组稿必需字段，完整包写到临时文件并回传路径
- **`--expected-next-action`**：乐观锁，指针不符即拒绝写入，防止重复或错位提交
- **`--answer-basis`**：判定依据三分支——`source_answer`（源中须有 `正确答案：` 标记）/ `core_conclusion`（依据当前微步核心结论，须写 `note`）/ `recomputed`（按题干参数复算），会写入事件

### 6.3 校验与打包

```bash
# 完整发布序列（任何修改后都要跑）
python scripts/build_chapter_index.py --all --check
python scripts/build_locator.py --all --check
python scripts/audit_source.py
python scripts/verify_release.py

# 生成可分发的压缩包（自动先跑校验，并生成包内安装说明）
python scripts/package_release.py --output dist/circuit-tutor.zip

# 时延与负荷测量（如需复现 README 里的数据）
python scripts/measure_round.py . --report
python scripts/measure_round.py . --payload
python scripts/bench_turn.py --load --chapter 1
python scripts/bench_turn.py --wall 8 --chapter 1 --action KP-1-2-1
```

---

## 7. 核心机制

| 机制 | 一句话 | 实现位置 |
|------|--------|---------|
| **索引协议** | 先验真 → 再定位 → 后读取；`source_sha256` 失配即停 | `prepare_turn.py` / `build_chapter_index.py` |
| **动作编码** | `KP-C-S-M` 唯一确定"哪一节哪一微步"，行段与题块由索引解析 | `prepare_turn.py` |
| **最小读取** | 每轮只读当前微步行段；索引与定位器都不进模型上下文 | `SKILL.md §2.2` |
| **事件溯源** | `events.jsonl` 是唯一事实，`state.json` 是可由事件重建的缓存 | `session_step.py --rebuild-state` |
| **单进程回合** | 一轮一个解释器进程、一次工具调用，输出合并 JSON | `turn.py` |
| **更新闸门** | 期望指针、原文校验、判定依据、章节一致性四项在写入前强校验 | `session_step.py` |
| **发布闸门** | 四项校验全过才允许分发；打包器排除学生数据 | `verify_release.py` / `package_release.py` |

更完整的实现说明（数据模型、状态机、索引结构、模块职责边界）见 **[docs/design.md](docs/design.md)**。

---

## 8. 实测数据

| 指标 | 改造前 | 改造后 | 变化 |
|------|-------:|-------:|-----:|
| 每轮输入上下文 | 32,258 token | **156 token**（中位） | −99.5% |
| 每轮工具载荷 | 2,305 字符 | **670 字符**（中位） | −70.9% |
| 每轮脚本进程数 | 2–3 | **1** | — |
| 每轮本机耗时 | 2,126 ms | **821 ms** | −61% |
| 常驻约束条款 | 101 条 | **76 条** | −25% |
| 每轮需扫描的规则 | 148.3 处 | **120.3 处** | −19% |
| 每轮工具调用次数 | 3 | **1** | 推理循环 4 → 2 |

> 口径：均为本机可复现的实测值（对应 `docs/optimization.md` 的 A 级数据），可用 §6.3 的命令重新测。**这些数字不解释最终体感**——端到端时延里本机只占约 1%，真正有价值的是"每轮工具调用 3 → 1"带来的两次完整预填充的省略。

---

## 9. 关键配置

### `SKILL.md` frontmatter

```yaml
name: circuit-tutor              # 必须与技能目录名一致
version: 2.5.0
subject: 电路分析基础（第四版）第一至第四章
based_on: 俎云霄编著，《电路分析基础（第四版）》，北京邮电大学出版社
audience: 大学一年级电子/电气工程专业学生
license: MIT
```

### `references/chapter_manifest.json`

章节路由清单——只描述"章 → 源文件 / 索引 / 能力开关"，不存教学事实：

```json
{
  "1": {
    "title": "第一章 电路的基本概念和基本定律",
    "source": "references/第一章.md",
    "index": "scripts/chapter_index_01.json",
    "action_prefix": "KP-1-",
    "supports_images": true,
    "supports_textbook_examples": true
  }
}
```

### `scripts/chapter_index_0N.json`

源哈希绑定索引，**只由脚本读取**。顶层字段：

| 字段 | 说明 |
|------|------|
| `source` / `source_sha256` / `source_line_count` | 绑定的源文件与其哈希、行数 |
| `sections` | 每节的行段、微步行段、固定题块、例题块、图片路径 |
| `diagnostic_items` / `special_ranges` | 前测题范围、首条回复模板等特殊行段 |
| `capabilities` | 本章能力开关（图片、例题） |
| `heading_outline` / `use_policy` | 标题大纲与使用策略 |

### `references/constraints.md`

异常路径与低频场景的完整约束条款（档案边界、掌握度判定、事件一致性、教学事实冲突、图示与公式、维护与失效回退）。**不常驻**——常态回合只按 `SKILL.md §0.1` 的摘要执行，命中对应场景时才读取同名小节。

---

## 10. 示例

**一轮请求（第一轮，准备微步 1）**

```bash
$ python scripts/turn.py student_data/ANON-DEMO --chapter 1 --section 1.1 --kp-id kp_1_1 \
    --prepare-action KP-1-1-1 --question-id KP-1-1-1-CHECK \
    --require-question --compact --record-shown
```

返回（省略部分字段）：

```json
{
  "ok": true,
  "phases": [
    {"name": "prepared", "code": 0, "payload": {
      "compact": true, "action": "KP-1-1-1", "section": "1.1", "lines": [525, 544],
      "teach": "### 微步1：实际电路\n\n核心结论：\n\n实际电路由电源、负载、连接导体以及控制或保护部分组成，承担能量传输、信号处理或信息控制等功能。",
      "question": {
        "id": "KP-1-1-1-CHECK",
        "text": "以手电筒电路为例，电池、灯泡、导线和开关的分类正确的是？",
        "options": {"A": "电池是负载，灯泡是电源，导线和开关属于连接部分。", "B": "…", "C": "…", "D": "…"},
        "prompt": "请选择 A、B、C 或 D。"
      }
    }},
    {"name": "question_shown", "code": 0, "payload": {"ok": true, "event": "question_shown", "question_id": "KP-1-1-1-CHECK"}}
  ],
  "processes": 1,
  "next": {"action": "KP-1-1-1", "question_id": "KP-1-1-1-CHECK", "lines": [525, 544]}
}
```

**第二轮：提交答案并取下一微步**，`phases` 变为三段（`answer_submitted` → `prepared` → `question_shown`），`next` 自动指向 `KP-1-1-2`，事件日志按序追加：

```
section_tracking_initialized → session_start → question_shown
→ answer_submitted → microstep_complete → question_shown
```

`state.json` 的统计随之更新（`total_attempts: 1, correct_attempts: 1, independent_correct: 1, mastered_kps: 0`）。

> 事件日志只追加、不修改；`state.json` 可由 `session_step.py --rebuild-state` 由事件重算并报告偏差。

---

## 11. 已知限制与注意事项

| 项 | 说明 |
|----|------|
| **答案覆盖不足** | 77 个固定题块中仅 15 个在源中有 `正确答案：` 标记（第二、三、四章为 0）。因此判定依据改为三分支显式声明：`source_answer` 无标记却声称会被直接拒绝，`core_conclusion` 须写明依据，全部记入事件可审计 |
| **验证深度不均** | 第一章跑过完整教学会话；第二、三章仅有静态校验（索引、定位器、源审计、发布闸门全 PASS），未实机跑完一轮教学；第四章有教材例题的分步回归 |
| **教材内容与图片版权** | 教学源是对教材内容的改写，图片为教材插图（62 张），版权归出版社。**仅供教学研究，不得商用或二次分发**；对外分发请自行确认授权 |
| **仅本地存储** | 学生档案与遥测全部落在本地 `student_data/`，不联网、不采集。`package_release.py` 打包时会排除该目录 |
| **运行时依赖** | 需要支持 SKILL.md 规范的运行时；纯命令行脚本只用标准库，但教学内容需由模型组织 |
| **不要写死路径** | 脚本一律使用相对路径或由 `__file__` 推导；`C:/Users/xxx` 这类路径会让换机后直接跑不起来 |
| **修改流程** | 改教学源或脚本后必须重跑四项校验；不要在运行时修改 `references/` 与 `scripts/`，维护请在独立版本目录中做 |

---

## 12. 路线图

已发布版本是**单个 Skill**（v2.5.0）。下一步是升级为**专家包**：1 个人格 + 2 个能力，学生不感知能力切换。

| 阶段 | 内容 | 状态 |
|------|------|------|
| **P0 解耦** | `prepare_turn` → `prepare_teaching` + `prepare_quiz`；抽出共享内核 `_core.py`；新增 `quiz_turn.py` | 解耦原型完成（16 项冒烟 + 4 项发布校验 PASS），待题库落地后合并 |
| **P1 题库** | 独立题库 + 组卷 / 判题 / 报表；补齐 77 道固定题的答案 | 待做 |
| **P2 拆内容** | 人格抽成常驻 Agent MD（≤120 行）；SKILL.md 拆为两份能力文件 | 待做 |
| **P3 套壳** | 生成专家包、头像、校验注册 | 待做 |

设计要点与验收标准见 [docs/roadmap.md](docs/roadmap.md)。同期计划中的还有两项时延优化：**分层八项完整性**（核心微步全量展开、复习类微步精简，针对生成侧）与**双档思考路由**（针对 thinking 侧）。

---

## 13. 设计参考

本项目的工程侧大量借鉴了公开规范与研究。完整清单（含每条来源如何落地到具体文件）见 [docs/optimization.md](docs/optimization.md)，这里只列主干：

| 方向 | 来源 | 借鉴点 |
|------|------|--------|
| 技能编写规范 | [anthropics/skills](https://github.com/anthropics/skills) | 渐进式披露、脚本固化、"脚本执行不进上下文，只有输出消耗 token" |
| 上下文与缓存 | arXiv:2601.06007 等 | 静态前置/动态后置的缓存友好布局；朴素全文缓存可能更慢 |
| 测试时早停 | ThinkBrake、CoDE-Stop、REFRAIN（ACL 2026） | stop rules、一次性成稿取代多轮自检 |
| 过度反思诊断 | DECS（ICLR 2026）、ReCo、arXiv:2604.05643 | "重复反思/无差别反思"两类诊断 → 低频条款外置 |
| 输出长度 | CROP（arXiv:2604.14214） | 技能文件精简、判题三句模板 |
| 确定性替代 | SCoT（arXiv:2504.19095） | 模型只调用脚本，不现场写代码 |
| 交互体验 | ACM 2025 AI 导师实验、CHI'26 | 2.1–2.3 秒才被感知为"近乎即时"；延迟损害信任 |

其中**编排折叠**（`N 次工具调用 = N+1 次推理 = N+1 次整段上下文预填充`）是实测中独立发现的成本项，未在所调研文献中见到单独论述。

---

## License

代码与文档采用 [MIT License](LICENSE)。

教材正文改写内容与教材插图（`skill/references/` 下的章节源与 `textbook_images/`）版权归原作者与出版社所有，仅用于教学研究，**不在 MIT 许可覆盖范围内**——详见 [NOTICE.md](NOTICE.md)。
