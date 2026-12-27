# 优化实施步骤（可执行版）

[仓库首页](../README.md) · [局限清单](limitations.md) · [开发计划](roadmap.md)

按顺序执行。每一步都给出：**改哪里、怎么改、验收命令、风险**。原则是**先关掉会改变用户可见行为的缺陷，再搬家，再扩能力，最后才碰抽象**。在 P0/P1 完成前不要动 `olist/` 目录结构，也不要先造接口。

---

## Step 0 · 冻结基线（半天）

**做什么**

1. 记录当前测试数并跑全量，确认绿色：

```powershell
cd backend
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests
```

2. 记录三个数字：测试总数、通过数、当前 git HEAD。
3. 记下当前真实模型评测的基准值（`docs/holdout.md` 已有 7 题一次 6/7、adaptive 5 题 10/10 的记录），后面不要重复跑，只作对照。

**验收**：全量测试通过；后续任何一步只要这批评测变红就停手回滚。**这一步是所有后续的安全网。**

---

## P0-1 · 更正：`sufficient()` 没有双重职责（2026-12 复核后撤销）

**原判断有误，已撤销。** 原以为「`major_within` 时 mix 贡献 60% 会提前停止」——实际不会：`FactorPath.criterion()` 在 `stop` 为固定判据时返回固定规则，`sufficient()` 的 `effects` 映射只取对应效果，所以 `major_within` 下 mix 60% 判定为 `False`（继续调查）。

复核命令（在 `backend/` 下）：

```powershell
$env:PYTHONPATH='.'; .\.venv\Scripts\python.exe -B -X utf8 -c `
  "from app.olist.rate_task import FactorPath; from app.olist.experiments import sufficient; `
   p=FactorPath('free','major_within'); rows=[('2018-06',100,20),('2018-07',100,10)]; `
   print(sufficient(p.criterion('within'), rows, -0.06, -0.04))"
```

输出 `False`，即继续调查。现有实现已经正确处理「证据同时保有 mix/within 数值」与「判据按规则选 effect」两件事，**不需要拆分 `sufficient`**。

结论：P0-1 不做，B 阶段只剩 P0-2（复查目标结构化）。原方案 8.4「一份证据支持多个假设」的风险在现有代码里已被 `criterion()` 隔离，无需额外设计。

---

## P0-2 · 结构化复查目标（已实现）

**为什么**：`Probe` 原来只有 `test_id`，`verify()` 只查「有没有调过 `probe_driver`」，不查剔除的是哪个维度。用户要复查买家州、Agent 复查星期，原实现会放行。

**改哪里**

- `backend/app/olist/rate_task.py`：`RateTask.probe_target` + `probe_target_index()` + `bind_task` 写入。
- `backend/app/olist/experiments.py`：`probe()` 校验 `spec.probe_target` 与 `axis`，证据带 `probe_axis`/`probe_target`。
- `backend/app/olist/adaptive.py`：`verify()` 双重校验（逐条证据 + 最终 probes 集合）。
- `backend/app/olist/rate_memory.py`：`probe_target` 随 `rate_task` 跨轮继承（已验证）。

**验收**：

| 用例 | 期望 |
|---|---|
| 用户明确指定复查维度，模型复查了另一维度 | `Review` 拒绝，`wrong_probe_target` / `inconsistent_experiment` 反馈 |
| 用户只说「剔除重点组复查」未指定维度 | 任一已检验维度通过（保持现状） |
| 连续追问后 `probe_target` 仍保留 | 通过（`test_rate_memory.py` 新增） |

**说明**：「不用复查」时 `probe_target` 字段仍保留在 `rate_task` 中（它描述的是“指定了哪个维度”），但 `carry.probe=False` 使 `probe_driver` 不可用，语义上不会触发复查。若希望字段也清空，可后续在 `follow_rate` 里补一句，不影响当前行为。

---

## P1-0 · 约束冲突前置检查（已实现）

`rate_task.constraint_conflict()` 在 `check_request()` 里被执行前调用：
「只看 SP 州，取消地区筛选」这类互相矛盾的筛选要求会直接抛 `ToolError`，交给规划器澄清，不再等到运行期才发现。验收：`test_conflicting_filters_are_rejected_before_query`。

---

## P1-1 · 中文正则约束 → 结构化任务定义（已实现）

**做法**：规划器在 `PLAN` 里直接声明结构化字段，正则退居「兜底 + 一致性校验」。
- 正则识别到 → 以正则（读的是用户原话）为准，防止模型误读；
- 正则识别不到 → 用规划器声明补位（覆盖口语化/非典型说法）。

**已结构化的字段**：

| 字段 | 规划器声明 | 正则兜底 | 说明 |
|---|---|---|---|
| `investigation_order` | `free / first / both` | `factor_path` | 顺序约束 |
| `probe_target` | `a / b / null` | `probe_target_index` | 复查对象 |
| `probe_required` | `true / false` | `requires_probe` | 复查意图（否定句仍由正则压制） |
| `choice` | `true / false` | `single_choice` | 任选一个维度 |
| `stop_when` | `major_mix / major_within / major_either / model` | `stopping_rule` | 停止判据 |

**保留为校验（不再作为唯一来源）**：`check_request` 的 `direction` 与 `rate_comparison` 校验用户原话与规划器声明是否一致；`stopping_rule` 在题面明确提到「构成/组内」时仍以题面为准。

**验收**：`test_planner_declared_order_fills_unrecognized_phrasing`、`test_investigation_order_is_kept_in_bound_task`、`test_planner_declared_probe_required_fills_unrecognized_phrasing`、`test_planner_declared_choice_fills_unsupported_phrasing` 通过；全量 369 项通过。

---

## P1-2 · `TaskProgress` 纯函数（已实现）

**新增** `backend/app/olist/progress.py`：

- `TaskSpec`：从 `scope` 读取绑定后的任务视图（metric / population / direction / baseline / target / axes / probe_required / probe_target / stop_when / order / stop），并提供 `path()` 复用 `FactorPath`。
- `TaskProgress`：`completed / pending / allowed_actions / can_finish / explicit_stop / reached / reason`。
- `evaluate(task, evidence)`：纯函数，只读任务定义与有效证据，不保存可变状态。

**已接入**：

- `adaptive.submit_when()` 改为读 `evaluate()` 的 `can_finish and explicit_stop`（`stop=model` 时仍由模型决定，不跳过）。
- `adaptive.verify()` 在最终交付前检查 `evaluate().can_finish`，并用 `progress.reached` 输出判据结论。

**验收**：`backend/tests/test_progress.py` 10 项纯函数测试通过；原有 33 项相关测试行为不变。

**尚未迁移**：`verify()` 内的逐条 `path.blocked`、`probes` 分支仍保留原有错误码（供反馈定位），未全部改读 `evaluate()`，因为错误码语义不同。

---

## P1-3 · 核对等级四档（已实现）

**为什么**：原来只有「通过 / 不通过」，没有 `not_available` / `not_applicable`。前端把「分组汇总对账」和「独立复算」并列打勾。

**实现**（`backend/app/olist/checks.py` + `adaptive._sample_checks` + `runtime/loop.py`）：

- 新增等级枚举 `passed / failed / not_available / not_applicable` 与 `entry/independent/consistency/missing/unused` 构造器。
- `Review.checks` 记录四档结论，`verification.passed` 事件带 `checks` 字段，前端据此显示「报告核验通过（N 项未独立核验）」。
- 逐项分级：
  - 统计对象：独立核对（按原始主键与登记分母比对）→ `independent`
  - 命中条件：逐单核对但共用预聚合数据源 → `consistency`，未登记规则 → `not_available`
  - 比较窗口：有窗口检查 → `consistency`，否则 `not_applicable`
  - 分组与复查对账 → `consistency`
- **不改报告正文**：评分器（`evals/adaptive_grading.py`）逐行严格匹配报告文本，四档放在结构化事件里，避免破坏评分。

**验收**：`test_verification_levels_are_recorded_four_ways`、`test_verification_levels_mark_missing_source` 均通过；原有 25 项 `test_adaptive` 全绿。

---

## P2-1 · 证据依赖与缓存键（已实现）

**改哪里**

- `backend/app/olist/experiments.py`：`sample_key(spec)` 计算样本定义指纹（SQL 先经 SQLGlot 规范化，格式化差异不改变 key）。
  - `compare_rate` 证据带 `sample_key`。
  - `test_factor` 证据带 `parent_id`（样本编号）、`dimension_id`（axis）、`sample_key`。
  - `probe_driver` 证据带 `parent_id`（test 编号）、`dimension_id`、`sample_key`。
- `current()` 的失效判断改为比较 `sample_key`：同一口径重复查询不再作废旧证据；样本定义变化则作废。
- `adaptive.verify()` 起点改为「同 sample_key 的最早 compare_rate」，重复查询同一口径不另起证据链。

**验收**：`test_sample_key_ignores_formatting_but_not_definition`、`test_evidence_carries_sample_key_and_parent_links`、`test_replacement_invalidates_previous_tests` 均通过。

## P2-2 · 第二个真实业务探针（已完成）

**做了什么**：`evals/support_probe.py` 新建客服工单库（`ticket_id` 主键、`month` 月份、`team`、`first_response_minutes`、`reopened`），用现有 `adaptive_registry` 跑一题两期比率调查。**未修改任何通用模块**。

**结果**：通过。50% → 16.667%（−33.333 个百分点），剔除 B 后 50% → 25%（趋势仍成立），与手算一致。

**记录的卡点**（写入 `limitations.md` L1）：
- 自动登记只覆盖整表 `all`；自定义分母（如“已关闭工单”）仍需手写 `Population`，接口待第二业务验证。
- 中文正则依赖维度名和句式；换业务话术可能失效。
- 未登记 `measurements` 时命中条件为 `not_available`，不做单位换算或逐单复算。

**规则**：卡点未重复出现两次前，不抽 `datasets/` 目录结构。

---

## P2-3 · 四列归因与轨迹匹配（已实现）

**新增**：

- `evals/trajectory.py`：轨迹匹配器，`Expectation(required, mode, forbidden, args)` 支持四种模式 `strict / unordered / subset / super` 和禁止调用、参数匹配，不依赖第三方库。
- `evals/four_axis.py`：四列归因 `classify()`，输出 understanding / execution / trajectory / report，每列 `passed / failed / not_applicable / not_available`；`summary()` 只做计数，不计算总体正确率。
- `evals/adaptive_grading.py`：新增 `diagnose(case, result, expectation)`，在原有 `grade` 之外给出四列归因，不改评分语义。
- `backend/tests/test_four_axis.py`：8 项离线测试。

**验收**：
- 同一道开放性题，两条不同维度的合法顺序在 `unordered/subset` 下都通过；用户说「先查 A 再查 B」时顺序错判失败。
- 缺字段题：澄清且无证据 → understanding=passed、其余 not_applicable。
- 只失败计算时 execution=failed 而 trajectory/report 仍 passed。

**说明**：真实模型的新 holdout 题需要外部额度，本次只做了离线判分器，未产生真实新题成绩。

---

## P2-0 · `prepared()` 混合计划短路（已实现）

`RuntimeGraph.prepared()` 原来只要计划里出现过带完整参数的步骤，就把所有 ready 步骤直接派发，跳过模型。现在：**计划中所有 ready 的带工具步骤都必须带完整参数**才直接派发；混合计划（部分固定、部分需要模型决定）交回模型。仅剩 `report`（tool=None）时沿用旧行为直接进入核验。

验收：`test_mixed_plan_keeps_model_deciding`；原有 72 项相关测试（`test_sales` / `test_comparison` / `test_rates` / `test_data_agent` / `test_planning` / `test_runtime`）全绿。

---

## P3 · 留作储备（不承诺交付）

| 项 | 前置条件 | 说明 |
|---|---|---|
| `SampleSpec → Query Compiler` | P1-1 完成、且 P2-2 的卡点集中在 SQL 生成 | 模型不再写 SQL，工作量 2 周以上 |
| 多方言适配 | 出现第二个数据库需求 | 先不做 |
| 多 Agent / 向量库 / MCP / 独立语义服务 | 评测显示瓶颈 | 明确不做 |

---

## 执行顺序总表

```
Step 0  冻结基线
  ↓
P0-1  sufficient 拆分            ← 会改可见行为，单独 commit
  ↓
P0-2  结构化复查目标             ← 关真实漏洞
  ↓
P1-1  TaskSpec（正则→结构化）    ← 3 步：搬迁 / 来源 / 语义绑定
  ↓
P1-2  TaskProgress 纯函数        ← 验收标准是「零行为变化」
  ↓
P1-3  核对等级四档
  ↓
P2-1  证据依赖与缓存键
  ↓
P2-2  第二业务探针（只记录卡点）
  ↓
P2-3  评测四列归因 + 轨迹匹配
  ↓
P3    储备，不承诺
```

每步结束必做：

```powershell
cd backend
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests
```

---

## 每步交付什么（对面试）

1. **一个被关掉的缺陷**：P0-2，有 commit、有用例、有前后对比。
2. **一个不再分裂的判定**：P1-2，用 P0-2 的改动举证「原来改四处 → 现在改两处」。
3. **一组诚实的数字**：P2-3，新 holdout 题四列结论 + 查询次数 + Token + 耗时，写清题量与重复次数。
4. **一段带代码位置的讲法**：每个问题对应「问题 → 复现的反例 → 改的代码位置 → 改完的验证」。

---

## 第二轮迭代（分析 → 优化 → 验证）

第一轮改动落地后，逐个复查新代码路径，发现并修复 6 个问题：

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R1 | 同口径重复 `compare_rate` 会让 `verify()` 走到「无法核实的证据」而失败 | `verify()` 起点取同 `sample_key` 的最早样本，跳过链内重复的 `compare_rate`；`sample` 用最新参数 | `test_same_definition_requery_does_not_break_verification` |
| R2 | `progress._sample_start` 与 `verify` 起点不一致（同样问题会漏判） | 改为同 `sample_key` 的最早 compare_rate，并跳过重复样本项 | `tests.test_progress` 40 项通过 |
| R3 | `verify()` 末尾 `raise ToolError` 穿透核验器变成节点异常 | 改为返回 `Review("progress_incomplete", feedback=...)` | `tests.test_adaptive` 32 项通过 |
| R4 | `_sample_checks` 的 `matched` 恒为 True（`validate_sample` 已提前拦截） | 去掉伪条件，如实记为通过 | 断言 `checks["统计对象"] == passed` |
| R5 | 折叠工具结果时丢掉 `evidence_id`，模型无法引用被折叠证据 | `_folded()` 保留 `evidence_id` 与编号 | `test_folded_tool_message_keeps_evidence_id` |
| R6 | `four_axis.classify` 把 `invalid_plan` 等失败也判为 understanding passed | 按 reason 区分理解失败与执行失败；`diagnose` 不再把未交付失败重复记到执行列 | `test_failed_run_blames_understanding_only_for_plan_or_protocol_errors` |

**附带收紧**：

- `LLM_ALLOWED_BASES` 只接受 `http(s)://` 绝对地址（防配置错误把令牌发往其它协议）。
- `catalog.official_olist` 替换全部 `catalog.counts.keys() == TABLES.keys()` 业务判断（P13 完成，含 `experiments` / `order_hit` / `rate_task` / `adaptive` 共 6 处，并清掉 4 个未用 import）。
- `constraint_conflict` 保持与追问一致的合并语义（同句给出两个不同地区结论即要求澄清），不改原有约定。

**回归**：全量 350 项通过；离线端到端 `check_general` 通过（orders + delivery）；`check_agent` 12/12。

---

## 第三轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R7 | `progress.evaluate` 在「只有样本、未做分组、要求复查」时报 `missing_probe`，与 `verify` 的 `missing_test` 语义不一致 | 先判 `not groups` → `missing_test`，再做复查判断 | `test_sample_only_with_probe_first_reports_missing_test` |
| R8 | `bind_task` 用原始 `task.axes` 算 `probe_target`，维度被裁掉（时间列 / 单选）后 a/b 会指到别的维度 | 改为在裁剪后用「命中的维度标签是否保留」换算；被裁掉时置 `None` | `test_probe_target_points_to_kept_axis_after_trimming` |
| R9 | `probe_target` 换算缺少标签级辅助函数 | 新增 `probe_target_label()` | 同上 |

**回归**：全量 352 项通过。

---

## 第四轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R10 | `stopping_rule` 的停止词表不含「找出…就停」，规划器声明的 `major_mix / major_within / major_either` 被退回 `model` | 停止动词表加 `找出 / 就算 / 即停`；识别到停止意图但未指明解释类型时保留规划器声明 | `test_stopping_rule_keeps_planner_declaration_for_unlisted_phrasing` |
| R11 | 同上覆盖面补全（`finding` 场景枚举验证） | 枚举 `stop_when × order × axes` 组合确认无 `can_finish` 失配 | `test_progress` 全绿 |

**回归**：全量 353 项通过；`check_general` 离线通过；`support_probe` 第二业务通过。

---

## 第五轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R12 | `evaluate` 在 `probe_target` 指定了尚未检验的维度时，`allowed_actions` 只给 `probe_driver:<target>`，缺前置的 `test_factor:<target>`，按 allowed_actions 调度会卡死 | 先给出 `test_factor:<target>`，检验过之后才给 `probe_driver:<target>` | `test_probe_target_not_yet_tested_allows_test_factor_first` |
| R13 | `--verification rules`（planner=None）下 adaptive 路径没有任何回归测试覆盖 | 补一条端到端离线测试（模型直接填完整参数） | `test_rules_only_mode_without_planner_completes` |
| R15 | `verify()` 的 `wrong_probe_target` 分支是死代码（循环里已先抛 `ToolError` → `inconsistent_experiment`） | 删除死分支；行为不变（错误复查对象仍由循环内校验拦下，回归通过） | 53 项相关测试 + 全量 355 项 |
| R14 | `adaptive.PROMPT` 没有告诉模型 `probe_target` 约束，模型可能复查错维度后被拒、浪费预算 | 在提示词第 4 条后补充：`probe_target` 有值时只能对同一维度的 `test_factor` 证据调用 `probe_driver` | 提示词文本校验 + 69 项相关测试通过 |

**回归**：全量 355 项通过。

---

## 第六轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R16 | `TaskSpec.from_scope` 在 `--verification rules`（scope 无 `inputs`）下拿到空 `axes/order/stop`，`evaluate` 会误判 `can_finish=True`（双维度「解释不了再查第二个」漏判） | `from_scope` 增加可选 `evidence` 参数，从样本 `arguments`/`data` 补读 `axes/order/stop/probe_required/probe_target`；`evaluate` 也从证据补 `axes` 与 `factor_path` | `test_task_spec_can_read_axes_from_evidence_when_scope_is_empty` 等 3 项 |
| R17 | `probe_target` 只在 `arguments`（不在 `data`），`from_scope` 未从 `arguments` 补读 | 补读 `sample_args["probe_target"]` | 同上 |

**回归**：全量 357 项通过。
| R18 | `evaluate` 的 `missing_alternative` 与 `missing_test` 分支只写 `pending`，`allowed_actions` 为空 | 两处都同步填充 `allowed_actions`（`test_factor:b` / `test_factor:a`） | `test_allowed_actions_never_empty_when_pending_nonempty` |

**附加断言**：`allowed_actions` 在 `pending` 非空时不允许为空（新增不变量测试）。
| R19 | `progress.evaluate` 里 `if not groups` 分支重复（前面已提前返回），死代码 | 删除 | 全量 358 项 |

---

## 第七轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R20 | 同口径重查把 `compare_rate` 编号变了之后，模型对新编号再调 `test_factor`（同 axis）被 `verify` 判「不是同一批样本」→ 整轮 `needs_input` | `verify` 收集同一 `sample_key` 链上所有 `compare_rate` 编号为 `chain_samples`；`experiments.test()` 按同 key 链判断「该维度已检验」并返回提示 | `test_requery_same_definition_then_retest_axis_is_rejected_cleanly` |
| R21 | 重查后用**旧编号**调 `test_factor` 也须可用（同一链） | `current()` 已按 `sample_key` 放行；工具侧验证 | 端到端重现通过 |

**回归**：全量 359 项通过。
| R22 | 尝试让 `requires_probe` 采信规划器摘录的「其余组」类非典型说法 → 会误伤「排除取消订单后分析」这类过滤句 | 验证后**回退**，保持只按正则 + 现有摘录规则判断 | `test_probe_intent_distinguishes_filter_negation_and_recheck` 仍通过 |

**本轮结论**：连续多轮迭代后，可自查的缺陷已收敛（R20 是真实缺陷，其余为边界确认与一次回退）。剩余推进需要外部输入：真实模型额度（新 holdout 题）、是否提交 git、P3 大工程（`SampleSpec → Query Compiler` / 多方言）。

---

## 第八轮迭代（真实模型复测）

真实模型桥接可用，补跑之前因为「怕消耗额度」一直没跑的评测：

| 评测 | 结果 |
|---|---|
| `check_adaptive --arm adaptive`（5 题 × 1 轮） | **5 / 5**，平均 2.0 次工具调用、7,566 tokens，零诊断/零拒绝 |
| `check_holdout`（7 题） | **7 / 7** |
| `check_monthly`（8 题） | **8 / 8** |
| `check_general --live` | orders / delivery 通过 |
| `check_transfer`（6 题） | **6 / 6** |
| `check_branching`（4 题，两轮） | 3/4 + 4/4（一次 `turn_limit` 为模型在审核拒绝后重跑导致，非代码缺陷） |

**分析结论**：修复覆盖的复查目标、核验四档、`sample_key` 证据链、`TaskProgress`、上下文折叠与判据声明，在真实模型下全部守住，没有回归。

**仍属已知局限**：`check_branching` 那一次 `turn_limit` 属于审核被拒后模型策略波动（第二轮恢复 4/4），不是本轮能修的代码问题；如需改善需调审核提示或预算，属另一议题。
### 九轮迭代后的收敛说明

| 轮次 | 新发现实质问题 |
|---|---|
| 1–2 | R1–R6（证据链起点、verify 抛穿、伪检查、折叠丢编号、四列归因） |
| 3–4 | R7–R11（missing_test 顺序、probe_target 裁剪、stopping_rule 词表） |
| 5–6 | R12–R15（allowed_actions 前置、rules 模式覆盖、提示词约束、死分支） |
| 7 | R16–R19（rules 模式 TaskSpec 缺字段、allowed_actions 同步、死代码） |
| 8 | R20–R22（同口径重查后重测被拒、回退一次误伤改动） |
| 9 | 真实模型复测全部通过（5/5、7/7、8/8、6/6、4/4） |

**收敛判断**：第 9 轮只剩真实模型评测的验证（全部通过）与一次 `check_branching` 的模型波动（非代码缺陷）。代码侧没有新的实质缺陷；剩余待办是 **git 提交**（32 个未提交改动）与 **P3 大工程**（`SampleSpec → Query Compiler`、多方言），都超出「按上述要求优化」的范围。

---

## 第十轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R23 | `adaptive.verify()` 的 `except ToolError` 返回 `Review("inconsistent_experiment", clarification=str(exc))`，而 `clarification` 会让运行时 `finish("needs_input")` 把模型自己的取证错误（分组重复、复查对象不符、顺序违规）当成向用户澄清的问题展示 | 改为 `feedback=str(exc)`，走 revise 路径让模型自己改正；`inconsistent_experiment` 不再带 `clarification` | `test_inconsistent_experiment_is_feedback_not_user_clarification` |

**回归**：全量 360 项通过；70 项相关测试（adaptive/population/rate_memory/eval）通过。

**说明**：`rates.py` / `report.py` 有自己的 `clarification`（如探测对账不一致），属既有预设语义，未改；本轮只修正 `adaptive.verify` 中把模型取证错误误报为澄清的问题。

---

## 第十一轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R24 | 变化前提不成立（`confirmed=False`）时，核验四档把「分组与复查对账」记为 `failed`（0 个分组），但此时本来就**不做**分组归因，应记 `not_applicable` | `verify` 在 `not confirmed` 分支改为 `unused("分组与复查对账", "变化前提不成立，未进行分组归因")` | `test_premise_refuted_records_grouping_as_not_applicable` |
| R25 | `window_sensitive` 路径提前返回，四档里缺「分组与复查对账」项 | 该分支补 `unused(..., "比较窗口阻断，未进行分组归因")` | `test_window_blocked_checks_keep_all_four_entries` |

**回归**：全量 362 项通过；`check_adaptive` 真实模型复测仍 5/5（零诊断、零拒绝）。

**本轮发现方式**：逐条核对「Review 字段 → 运行时后果」与「四档核验的语义正确性」这两张映射表（上一轮 R23 也是同一种方法找到的）。
| R26 | `progress.evaluate` 仍按 `sample_id == start`（链上最早 compare_rate）判断 test_factor，而 `verify` 已放宽为同 `sample_key` 链上任意编号；同口径重查后引用新编号的 test_factor 会被跳过，返回 `progress_incomplete` | `evaluate` 构造 `chain = {同 sample_key 的 compare_rate 编号}`，`sample_id in chain` 即认可；与 verify 对齐 | `test_chain_samples_count_for_test_factor` |

**回归**：全量 363 项通过。

---

## 第十二轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R27 | `verify` 与 `progress` 各自实现「证据链起点 + 链成员」逻辑，R26 就是只改了一边导致的分叉 | 抽出 `progress.sample_chain(evidence) -> (start, chain)` 单一来源；`verify` 与 `evaluate` 都调用它；删掉 `_sample_start` 重复函数 | `test_sample_chain_returns_latest_key_group`；91 项相关测试 + 全量 363 项 |

**回归**：全量 363 项通过。

---

## 第十三轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R28 | 规划器声明 `probe_target="b"`，但维度裁剪后只剩单维度（`axes=["州"]`）时，`probe_target` 仍保留 `b` → `test_factor` 永远无法对 b 执行（`pos >= len(axes)` 被拒），任务永久卡在 `pending: test_factor:b` | `bind_task` 在裁剪后检查 `probe_target` 的位置是否超出 `len(values["axes"])`，超出则置 `None` | `test_probe_target_beyond_remaining_axes_is_cleared` |

**回归**：全量 365 项通过；85 项相关测试通过。

**同类风险排查**：单维度下原本 `infer`（正则）算出的 `probe_target` 也是 `a`（合法），只有「规划器显式声明了被裁掉的维度」这一条路会留下非法值。

---

## 第十五轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R30 | 用户说「不用复查」后 `probe_target` 仍残留（`carry.probe=False` 使复查不触发，但字段值留着会误读） | `follow_rate` 在 `probe` 为假时把 `task["probe_target"]` 清为 `None` | `test_rate_memory` 断言 `probe_target is None` |

**回归**：全量 366 项通过。

**本轮核查**（未发现问题、已确认的项）：
- `verify` 的「未知证据类型」分支只对真实不在白名单的工具触发，`adaptive_registry` 只注册 4 个工具，正常链路不触发
- 重复 `compare_rate` 后报告引用编号与 `sources` 对应一致（同 `sample_key` 同数据）
- `probe_target` 在 `verify`（用 args）与 `progress`（args 或 task 兜底）两种模式下取值一致
- `_sample_checks` 的 checks 与 verify 最终 checks 无重复
- `official_olist` 已覆盖所有业务判断，`agent.py` 中 `catalog.counts` 仅用于统计表数量

---

## 第十六轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R31 | `evaluate` 在 `order=first, stop=tested`（先查 a，解释不了再查 b）且 a 未达标时，报 `missing_probe` 并只给 `probe_driver:a`；而 `verify` 正确要求 `missing_alternative`（先查 b）。按 `allowed_actions` 调度会跳过用户要求的第二步 | 把 `needs_second` 分支移到复查判断**之前**（顺序约束优先于复查），与 `verify` 的分支顺序一致 | `test_ordered_second_axis_precedes_probe_when_first_not_reached` |

**回归**：全量 367 项通过；93 项相关测试通过。

**本轮方法**：用真实工具（`compare_rate`/`test_factor`/`probe_driver`）产出的证据，逐组合对比 `verify` 与 `evaluate` 的 `code`/`can_finish`/`reason`，而不是只跑单测。

---

## 第十七轮迭代

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R32 | `verify` 与 `progress.evaluate` 各自实现一遍「按证据顺序重放 `test_factor` / `probe_driver`」的规则（重复维度、样本链、顺序约束 `path.blocked`、复查目标、数值对账），R26/R31 的分叉都源于此 | `progress.walk(...) -> Walk` 成为唯一遍历：`verify` 用 `strict=True` 取第一个违规作 `feedback`，`evaluate` 用 `strict=False` 跳过不合规条目估进度；`verify` 只负责渲染文案 | `test_walk_reports_first_violation_only_in_strict_mode`、`test_verify_and_evaluate_share_one_evidence_walk`；99 项相关 + 全量 372 项 |
| R33 | `probe_required` 的推导在 `experiments.compare` 与 `adaptive.verify` 各写一份，且 `probe_required or spec.probe_required` 会让规划器声明 `True` 覆盖用户明确否定（「不用去掉重点组」） | 新增 `experiments.probe_intent(question, probe_request, declared)`：正则命中即真；规划器声明只在正则未识别**且** `probe_denied(question)` 为假时补位，两处共用 | `test_planner_declared_probe_required_cannot_override_negation`、`test_probe_intent_distinguishes_filter_negation_and_recheck` |

**回归**：全量 372 项通过。

**本轮方法**：先做「同一判断是否有多份实现」的检索（`grep` 判定关键词），把 `walk` 与 `probe_intent` 各收成一份；`verify` 与 `evaluate` 现在共享遍历、`compare` 与 `verify` 共享复查意图。

---

## 第十八轮迭代（P4 · 维度从数据里读）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R34 | P4 说「维度可用性判定藏在提示词和正则里」。实际 `dimensions` 候选只在 `semantics.py` 的常量里，新库（客服工单）根本没有可读的候选清单 | 新增 `backend/app/olist/dimensions.py`：从快照实测低基数字段并沿共享键（最多两跳）找出能关联回分母表的列，输出 `{column, table, distinct, join}`；排除主子键、`*_id`、月份列、基数>100 | `test_dimensions_are_read_from_the_database`、`test_scan_skips_primary_key_and_high_cardinality` |
| R35 | 规划器上下文没有携带实测维度，模型只能从 schema 自己猜 | `rate_planner` 的 payload 增加 `dimensions`；`adaptive_prompt` 与 investigation `PLAN` 追加「候选维度（从快照实测）」；`olist_registry` 把 `catalog` 传给 `investigation.plan` | `test_planner_payload_lists_dimensions_from_snapshot`；`evals/support_probe.py` 仍跑通 |

**回归**：全量 375 项通过。

**边界（仍是文档不是模型的部分）**：`semantics.py` 里 Olist 的五个指标定义与 `FACTORS` 仍是业务常量（已写明是官方 Olist 口径）；本轮只把「候选维度」这一块从常量/提示词搬到了数据。

---

## 第十九轮迭代（P5 · 命中条件的独立复算）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R36 | 命中条件的逐单核对与查询读的是同一张预聚合表 `order_totals`，核验等级只能记「一致性对账」 | `measurement.Rule` 增加可选 `audit`（原始明细表/实体/列）；登记了 `audit` 时 `audit_sql` 改为 `SELECT entity, SUM/COUNT … FROM 明细 GROUP BY entity` 逐单复算，与查询读的表不同源；`describe()` 带 `independent: True` | `test_registered_detail_audit_makes_hit_check_independent`、`test_detail_audit_catches_mismatched_hits` |
| R37 | `adaptive._sample_checks` 对所有已登记规则都记 `consistency`，即使登记了独立明细来源 | 规则带 `independent` 时记 `independent("命中条件", …)`，否则仍是 `consistency` | 同上；四档其余用例不变 |
| R38 | 明细复算里「明细表没有某实体的行」被 `trusted.entity IS NULL` 判为差异（全站 775 单无明细，直接误报） | `audit_sql` 对明细复算用 `missing_zero=True`：空值按 0 参与条件判断，只比较 `s.hit IS NOT (cond)` | 真实 Olist 数据上重跑两期「每单商品额超过100雷亚尔占比」：7269 单 / 6728 单命中与明细逐单一致，`measurement_check.independent=True` |

**登记**：`catalog.OLIST_MEASUREMENTS` 的 goods/paid/freight 各加 `audit={table, entity, column}`（`order_items.price_cents` / `order_payments.payment_value_cents` / `order_items.freight_value_cents`）；`order_hit.CountRule` 的 `items`/`payments` 自动从 `order_items` / `payments` 重新 `COUNT(*)`。

**回归**：全量 377 项通过；`evals/support_probe.py` 仍跑通。

**边界**：`measurements` 未登记 `audit` 的指标（新业务默认）仍只能记 `consistency`；`四档`里「命中条件」是否独立取决于数据提供者是否给出原始明细来源。

---

## 第二十轮迭代（P6 · 自主调查 Level 3：事后追加维度）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R39 | P6「候选维度查询前定死」：`RateTask.axes` 上限 2，样本 SQL 里只能预留 a/b；两个维度都不足以解释变化时没有下一步 | 新增工具 `test_dimension(sample_id, column)`：模型在证据不足时从候选维度清单挑选 `groupable` 字段，程序按 `dimensions.py` 的共享键路径自动生成分组查询，结果进 `evidence` 并参与 `verify` 渲染 | `test_extra_dimension_after_declared_axes_are_exhausted`（端到端：compare → test_factor → test_dimension → completed） |
| R40 | `test_dimension` 可能被用来绕过用户的顺序/停止约束 | `walk`（verify 与 evaluate 共用）与 handler 同时要求：`factor_path.order == "free"`、`stop == "model"`、已声明的 a/b 维度都已检验过 | `test_extra_dimension_rejected_when_user_sets_stop_rule` |
| R41 | 候选维度只标了「低基数」，没标能否安全分组（沿共享键是否放大样本） | `dimensions.Candidate` 增加 `groupable`（沿关联路径每个分母对象至多一行）与 `hops` 连接路径，`test_dimension` 只接受 `groupable` 字段 | `test_dimensions_are_read_from_the_database` 扩展断言 |

**回归**：全量 379 项通过；`evals/support_probe.py`、`evals/check_general.py`（离线）仍通过。

**仍未做**：`RateTask.axes` 仍是 1–2 个（`test_dimension` 是事后追加，不改样本 SQL 的列数）；报告并未把 `test_dimension` 结果并入评分器断言（`evals/adaptive_grading.py` 只认 a/b 轴），所以 Level 3 目前只在离线链路生效、未计入既有评测分数。

---

## 第二十一轮迭代（P7 · 模型不再必须写 SQL：结构化编译的最小白名单）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R42 | 模型仍自由写 SQL（`SampleQuery.sql` / `Sample.sql` 都是必填），程序只能事后校验 | `Sample.sql` 改为可选；留空时 `experiments.compile_sample()` 按已登记的口径确定性生成样本查询：分母表的月份/主键、`MeasurementRule` 或 `CountRule` 的命中表达式、各维度列（经 `dimensions` 的共享键路径 join），已签收等筛选从 `Population.condition` 带入 | `test_compiler_generates_sample_sql_when_model_omits_it`、`test_compiler_refuses_domain_without_registered_rule` |
| R43 | 没有登记命中规则时无法编译，需要明确拒绝 | `compile_sample` 在缺少 `MeasurementRule`/`CountRule` 时抛出 `ToolError`，不放宽校验 | 同上（`opaque` 库因单位未登记，走 `NeedsInput`） |

**回归**：全量 381 项通过。

**范围与边界**：这只覆盖「已登记 `measurements`（带单位）或 `order_count`（items/payments）」且维度在 `dimensions.candidates` 中 `groupable` 的指标。其余情况（自定义筛选、非登记命中条件、时间窗口外的口径）仍要求模型写 SQL，`sample_sql` 的结构校验与 `amount_problem` 检查保持不变。P7 是储备大项，这一轮只交出「让模型交出 SQL 的必经路径之外，存在一条确定性编译路径」，不承诺替换全部查询生成。

---

## 第二十二轮迭代（P8 · 新一批 holdout 与四列归因输出）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R44 | 评测只有首批 7 题且 holdout 输出无四列归因 | `holdout_cases.BATCH2` 新增两个库（clinic/repair）4 题；`check_holdout.py` 增加 `--batch batch1|batch2`，每条记录带 `columns`（understanding / execution / trajectory / report） | `test_batch2_independent_counts_match_queries`、`test_batch2_grades_with_same_scorer` |
| R45 | 真实模型跑 batch2 时把数值列（`wait_minutes`、`rework`）当成可分组维度追加，暴露 `dimensions.py` 未排除度量列 | `dimensions._scan` 记录 `PRAGMA table_info` 的数值类型列并跳过，候选维度只剩真正的类别列（`clinic`/`crew`） | `test_numeric_measure_columns_are_not_grouping_dimensions` |
| R46 | `check_holdout.score` 见到 Level 3 的 `test_dimension` 证据会误判路径不符 | 评分时把 `test_dimension` 视为额外分析、不参与 `tail` 严格序列比较 | 重放第一次运行记录：3/4 从「理解错误」修正为通过 |

**真实模型结果**（deepseek-v4.1-flash，同机同预算）：
- 首批 7 题回归：**7 / 7**
- 第二批 4 题：第一次 1/4（暴露 R45）；修后第二次 3/4；第三次 **4 / 4**
- 输出：`.insightagent/holdout-batch1-20261226.jsonl`、`holdout-batch2-20261226c.jsonl`（本机，未入库）

**边界**：`execution` 列在 holdout 中为 `not_available`（通用分类器需要显式 `expected_value`，holdout 的独立答案由 `score()` 逐项核对，未转成该参数）；两批题都是合成数据、单次运行，不能当真实业务正确率。

---

## 第二十三轮迭代（P7 编译路径的两个真缺陷）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| R47 | `compile_sample` 直接读 `catalog.populations` 原始定义，忽略 `buyer_state` 收窄后的 `population`，编译出的样本 SQL 会漏掉州筛选 | `compile_sample(..., population=None)` 接收已收窄的 `population`，`compare` 传入局部变量 | `test_compiled_sample_keeps_buyer_state_filter` |
| R48 | `population` 的 `month`/`entity`/`condition` 自带表别名（`orders o` → `o.order_id`），而 `compile_sample` 用 `"orders"` 无别名拼接，遇到含别名的分母直接 `SqlglotError` 解析失败 | 从 `population.entity` 取别名，`FROM "orders" o`，命中外键与维度列都带同一别名；`dimensions.Candidate.joins_sql(base_table, base_alias)` 同步支持别名 | 同上；6 项相关测试通过 |

**回归**：全量 385 项通过。

---

## 第二十四轮迭代（清单收尾核对）

- **P17 更正**：此前文档写「通用表格模式最终文字由模型输出」，核对代码后确认 `tools/general.py::verify_general` 已由程序拼接报告 `lines`，模型 `reviewer` 只决定通过/补算。已改 `docs/limitations.md` 与 `docs/master-plan.md`，标注 P17 澄清（无需改代码）。
- **P9 / P15 / P16 / P18**：按清单「写进边界」的处置，核对 `docs/limitations.md` 的边界清单与工程层局限表，四条均有明确声明（SQLite 单进程、无 TTL、沙箱并发串行化、只报 token 不计费）。
- **`check_branching` 与 `turn_limit`**：本轮真机复跑 4 / 4 通过，未再出现该波动；文档已说明它属于模型在审核被拒后的重试策略波动、非代码路径缺陷。

---

## 第二十五轮迭代（A 组：四条已验证的真缺口）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| A1 | 默认入口（`semantic_review=True`）下 `compare_rate.model_input=SampleQuery` 的 `sql` 必填，而规划器产出的 `inputs.compare_rate`（`RateTask`）没有 `sql` 字段 → P7 编译路径在默认入口**根本走不到**，只有 `semantic_review=False` 才可达 | `SampleQuery.sql` 改 `default=""`；`adaptive_prompt` 改为「已有固定参数时通常已预填 sql，可编译时可不填」 | `test_model_may_omit_sql_in_default_registry`（默认注册表端到端，模型不写 sql 直接完成） |
| A2 | `compile_sample` 对 `MeasurementRule` 不 `COALESCE`，真实 Olist 775 单 `goods_cents IS NULL` → `(NULL > 10000) AS hit` 为 NULL，`validate_sample` 报错；且 `CountRule` 编译访问 `rule.table` 直接 `AttributeError` | 编译统一用 `COALESCE(piece,0)` 再比较（与 `audit_sql(missing_zero=True)` 对齐）；`CountRule` 固定读 `order_totals.items/payments` | `test_compiler_handles_count_rule_and_null_measure_values` |
| A3 | `dimensions._cached` 键只有 `(path, base_table, entity, month)`：`prepare()` 原子替换同路径后仍命中旧 schema 的维度 | 缓存键加入 `catalog.version` | `test_dimension_cache_invalidates_when_snapshot_version_changes` |
| A4 | `dimensions._graph` 与 `_scan` 各自对每表每列做一遍 `COUNT(DISTINCT)`，真实 Olist 冷启动 3.16s | 单次统计 `(distinct, total)`，`_graph(tables, columns, counts)` 复用；冷启动 2.29s | 全量 388 项 |
| A5 | `_graph` 多共享列时盲取 `shared[0]`，可能把非唯一列当键而误判 `no_fanout` | 优先选两侧都唯一的列，否则退回 `shared[0]` 且保留唯一侧判定 | 同上 |

**回归**：全量 388 项通过。

---

## 第二十六轮迭代（B 组：接通 Level 3 与四列归因）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| B1 | `test_dimension` 的 `sufficient` 恒为 False：`path.criterion("mix")` 在 `stop=model` 时返回 `"model"`，不在 `effects` 里 | `sufficient` 增加 `hypothesis` 参数，`model/tested` 保留原语义（返回 False，保证 `explicit_stop` 不误触）；`test_dimension` 的展示字段改用通用阈值 `major_either` | `tests/test_progress.py`、`tests/test_adaptive.py` |
| B2 | `rate_memory.remember` 不记 `test_dimension` 发现，追问会把追加维度当没查过 | `tests` 增加 `{"column", "sufficient"}` 条目 | `test_remember_keeps_after_the_fact_dimension` |
| B3 | `adaptive_grading.check_report` 遇到 `test_dimension` 证据落到 `else: 引用关系不符`，带追加维度的正确报告被打回 | 新增 `dimension_patterns()`，按 `adaptive.py` 同款文案模板逐行核对（`按事后追加维度 {column} 检验…`） | `test_report_with_after_the_fact_dimension_passes_grader`（端到端跑完整链路） |
| B4 | `execution` 列在 holdout 恒为 `not_available`（`expected_value=None`） | `four_axis.classify` 增加 `execution_check` 回调；`check_holdout` 用独立计数判据传进去，`execution` 列为 passed/failed | `test_holdout_execution_column_is_decidable` |
| B5 | Olist 真业务维度 `payment_type`/`product_category_name`/`seller_state` 走一对多路径全部 `groupable=False`，Level 3 无法追加 | `Candidate` 增加 `aggregate` 标记与 `aggregate_sql()`：按实体 `MAX(attr) GROUP BY 实体` 聚合后再 join，不放大样本；`test_dimension` 与 `compile_sample` 都接受 `aggregate` 维度 | `test_fanout_dimension_gets_aggregate_form`；真实 Olist 上 `payment_type` 聚合后 99440 实体唯一一行 |

**回归**：全量 392 项通过。

---

## 第二十七轮迭代（C 组：C3 指标声明化、C4 扰动评测、C1 判据与词表统一、C2 自定义分母声明、C5 复测）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| C3 | 指标/维度/因子定义写死在 Python（`semantics.py` 137 行五个 SQL + `DIMENSIONS`/`FACTORS`），换业务要改代码 | 新增 `backend/app/olist/semantics.json`；`load_semantics()` 加载并校验（引用未声明维度、比率维度缺 effects、名称不一致都会报错）；`MEASURES`/`DIMENSIONS`/`FACTORS` 由 JSON 生成 | `test_metric_definitions_come_from_declarative_json` |
| C4 | 中文正则的识别率没有量化，无法判断哪些约束需要完全交给规划器字段 | 新增 `backend/tests/test_perturbation.py`：`measure()` 输出每个约束的「应识别/不应识别」命中率（现状 probe 6/6+7/7、stopping 5/5+4/4、order 3/3）；「正则漏掉的改写由规划器声明补位」有专门断言 | `tests.test_perturbation` 4 项 |
| C1 | 两套任务模型重复：方向词表各写一份，`major_either` 的「过半」阈值在 `experiments.sufficient` 与 `hypotheses.assess` 各写一遍 | 方向词表收进 `periods.UP_WORDS/DOWN_WORDS`（investigation 与 rate_task 共用，`check_request` 现在能拦截「增长/攀升/提高」等相反方向）；新增 `rates.major(effect, delta)` 作为唯一「主要因素」判据，`sufficient` 与 `hypotheses.assess` 都调用它 | `tests.test_perturbation.SharedJudgementTests` |
| C2 | 自动登记只覆盖整表 `all`；第二个业务的自定义分母（「已关闭工单」）要在 Python 手写 `Population` | `monthly_population` 读取数据里声明的 `populations(name, definition, condition)` 表，验证条件可执行后注册为分母；`populations` 元数据表不暴露给模型 | `test_second_business_can_declare_custom_population_in_data`、`test_bad_declared_condition_is_rejected` |
| C5 | 真实模型回归 | `check_adaptive --arm adaptive` 复测：首轮 7/10（本轮提示词新增 `dimensions` 清单后模型把列名 `depot` 当成中文 axes 标签）→ 在 `PLAN` 里明确「axes 填题面中文维度名，字段名只放 axis_columns」→ 复测 **10 / 10** | `.insightagent/adaptive-b-round2.jsonl` |

**回归**：全量 399 项通过；真实模型 `check_adaptive --arm adaptive` 10/10。

**仍保留**：`investigation.py` 的 `Goal/SavedGoal` 与 `rate_task.py` 的 `RateTask/FactorPath` 两套结构尚未合并成同一模型（本轮只统一了它们共用的判据与词表）；完整合并是下一个大项。

---

## 第二十八轮迭代（C6：工程层 P15 / P18）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| P15 | `checkpoints/` 与 `runs.sqlite3` 只增不减，无清理入口 | 新增 `backend/app/maintenance.py` 的 `prune(directory, days)`：按 mtime 删过期检查点；删 `runs` 里非 `running` 的运行及其 `events`。CLI `python -m app --prune DAYS`（实测清理本机 4 个旧检查点） | `test_prune_removes_stale_checkpoints_and_finished_runs` |
| P18 | `usage.py` 只报 token，无成本字段 | `RunUsage` 增加可选单价与 `cost` 属性；单价来自 `LLM_PROMPT_PRICE_PER_1K` / `LLM_COMPLETION_PRICE_PER_1K`，未配置时 `cost=None` | `CostTests` 2 项 |

**回归**：全量 402 项通过。

**仍为已知边界**：P16（沙箱并发与全局并发串行化）保留为声明；P17 已澄清为程序拼接报告。

---

## 第二十九轮迭代（第 0 步：文档与代码对齐）

- **L4**：`semantics.json` 已承载指标/维度/因子声明（C3），L4 的「仍是业务常量」改为「`RATIOS` 的计算 SQL 与 `repurchase(days)` 仍是 Python 函数」。
- **L6**：`adaptive_grading.dimension_patterns()`（B3）与 `rate_memory.remember`（B2）已覆盖；改为记录「`check_adaptive`/`check_branching` 仍无 Level 3 真题」。
- **L8**：`execution_check`（B4）使 `execution` 列不再恒 `not_available`。

---

## 第三十轮迭代（第 0/1 步：文档对齐 + 前端补 test_dimension 与成本）

| # | 动作 | 文件 | 验证 |
|---|---|---|---|
| 0 | L4/L6/L8 三处过时描述按当前代码更正（`semantics.json` 已声明化、`dimension_patterns` 已覆盖追加维度、`execution_check` 已使 execution 可判） | `docs/limitations.md` | 文档核对 |
| 1 | 前端 `tools` 表与证据白名单补 `test_dimension`（宽 5 列，与 `test_factor` 一致）；`plan.revised` 描述补该工具；`run.*` 摘要显示 `usage.cost`（¥） | `frontend/app.js` | `node --check frontend/app.js` 通过 |
| 1 | `RunUsage.as_dict()` 带上 `cost`（`asdict` 不含 property），`Agent._publish` / `run.cancelled` 改用它 | `backend/app/models/usage.py`、`backend/app/runtime/agent.py` | `test_run_event_carries_cost_when_prices_configured` |

---

## 第三十一轮迭代（第 2 步：三条测试闭环 + 发现的两个代码缺口）

| # | 动作 | 文件 | 验证 |
|---|---|---|---|
| 2a | 不变量测试：`stop=model` 时 `test_dimension` 即使 `sufficient=True` 也不得让 `evaluate().explicit_stop` 变 True | `backend/tests/test_progress.py` | `test_test_dimension_does_not_trigger_explicit_stop` |
| 2b | 编译路径端到端：`Sample(sql="")` → agent 运行 → 证据 `data.sample_sql` 是编译后的 SQL、`arguments.sql` 仍空、`verify` 通过 | `backend/app/olist/experiments.py`、`backend/tests/test_measurement.py` | `test_compiled_sql_passes_verify_and_evidence_carries_sql` |
| 2b 修复 | 编译后的样本 SQL 没有留在证据里（审计看不到）→ `fact["sample_sql"] = spec.sql` | `backend/app/olist/experiments.py` | 同上 |
| 2c | 新增 Level 3 真题：新库 `store`（`region`/`channel` 各组涨幅相同，只有 `tier` 各组涨幅不同）、`ddl_level3()`、`level3_grade()`、`evals/check_level3.py` | `evals/adaptive_cases.py`、`evals/adaptive_grading.py`、`evals/check_level3.py` | `Level3GradingTests` 2 项；真实模型 3 次：1 通过（模型有时只追加 `channel` 就停、有时重复批次） |
| 2c 修复 | `submit_when` 对 `test_dimension` 返回 False → 追加维度后还得再要一轮「完成」；改为与 `test_factor` 同规则 | `backend/app/olist/adaptive.py` | `tests.test_adaptive` / `tests.test_progress` 64 项 |

**回归**：全量 406 项通过。

**真实模型 Level 3 结果**：`evals/check_level3.py --trials 3` → 1/3（第 1 次 `repeated_batch`，第 2 次审核 `revise_axis` 后 `insufficient_evidence`，第 3 次通过）。模型行为波动，证据链与判据均按预期工作。

---

## 第三十二轮迭代（第 3 步 a：C1 统一视图 + L4 剩余 SQL 声明化）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| C1 剩余 | 月度 `Goal` 与两期 `TaskSpec` 仍是两套任务定义结构 | `TaskSpec.from_goal(scope)`：把月度调查（mode/direction/baseline/target/focus/major/probe）映射到同一 `TaskSpec` 视图，两套共享 | `test_monthly_goal_maps_to_the_same_task_spec_view` |
| L4 剩余 | 五个指标的样本 SQL 仍在 `semantics.py`（`RATIOS` 常量） | `semantics.json` 增加 `ratios` 段与 `sql.basket`/`sql.cutoff` 片段；`semantics.py` 的 `RATIOS`/`repurchase()` 改由 JSON 渲染，`basket`/`cutoff` 占位符替换 | `test_ratio_sql_is_declarative_too` |

**回归**：`test_semantic_layer` 10 项、`test_rates`/`test_analysis`/`test_adaptive`/`test_rate_memory` 88 项通过。

---

## 第三十三轮迭代（第 3 步 b：L1 第二业务自定义分母探针）

| # | 动作 | 文件 | 验证 |
|---|---|---|---|
| L1 | 第二个业务（客服工单）用库里声明的 `populations` 表登记「已关闭工单」自定义分母，跑通从规划到报告的完整链路（`population="closed"`，不修改通用模块） | `evals/support_probe_declared.py` | 运行通过：2025-01→2025-02 复开工单占比 40%→60%，+20.000 个百分点，与手算一致 |
| 说明 | 自定义分母要求模型在样本 SQL 里写同样的筛选条件（`state='closed'`），程序按 `Population.condition` 独立核对样本数，不一致会拒绝（`validate_sample`）。这是设计如此（分母独立核对），不是缺陷 | — | 探针首次不带筛选被拒「应有 5，实际 6」 |

---

## 第三十四轮迭代（第 3 步 c：L2 冲突审计 + L7 编译支持 aggregate 维度）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| L2 剩余 | 规划器声明与正则读出的约束冲突时没有任何记录，无法判断「谁说了算」 | 新增 `rate_task.declared_conflicts(task, question, stop)`：只记录冲突（`stop_when` / `investigation_order`），不覆盖判定（正则读用户原话仍是权威）；`rate_planner` 在 scope 顶层写入 `declared_conflicts`（不进 `inputs`/locked，避免触发 `task_mismatch`） | `test_conflicts_between_planner_declaration_and_regex_are_recorded` |
| L7 剩余 | `compile_sample` 只接受 `groupable` 维度，B5 的 `aggregate`（fan-out）维度走不了编译路径 | `compile_sample` 支持 `aggregate`：`JOIN (SELECT entity, MAX(attr) label ... GROUP BY entity) dim_N ON dim_N.entity=...`；`sample_sql` 的 `axis_columns` 校验在 `dim_N.label` 情形下改用整条 SQL 的列集合判断 | `test_compile_sample_supports_aggregate_dimensions`；真实 Olist 上「按支付类型分组」编译并执行通过（7269/2952 → 6728/2711） |

---

## 第三十五轮迭代（第 3 步 d：L8 第二批 holdout 扩题）

| # | 动作 | 文件 | 验证 |
|---|---|---|---|
| L8 | 第二批 holdout 从 4 题扩到 6 题：新增「等候超时-错误前提」（问下降但实际上升，应停止归因）、「返工率-反向比较」（4 月比 3 月） | `evals/holdout_cases.py` | `test_batch2_new_trials_score_offline` 通过；两题用独立期望值离线判分均「通过」 |
| 阻塞 | 真实模型复测未完成：本机桥接返回 HTTP 429（限流/额度），非代码问题；恢复后执行 `evals/check_holdout.py --batch batch2` | — | `ModelClient.chat` 报 `HTTP 429` |

### 回归修复（L7 aggregate 校验放宽过头）

`sample_sql` 对 `axis_columns` 的放宽最初用「整条 SQL 的列集合包含该列」判断，导致 `test_fixed_task_cannot_be_overwritten_or_bound_to_the_wrong_column` 回归（错列 `shift` 被放行）。收紧为：只对编译产出的 `dim_N.label` 聚合别名放行，其余仍要求列名直接出现在分组表达式里。全量 410 项通过。

---

## 第三十六轮迭代（前端改为 Vue 3 + Vite，构建产物随仓库提交）

| # | 动作 | 文件 | 验证 |
|---|---|---|---|
| 前端框架 | 工作台前端从单文件原生 JS（628 行 `app.js` + `index.html` + `styles.css`）改为 Vue 3 + Vite：`src/App.vue` 管状态与 SSE，`components/` 拆 `Sidebar`/`HomeSection`/`TurnCard`/`SalesComparison`，`lib/` 放 `api`/`describe`/`report`/`labels`；样式迁入 `src/styles.css` | `frontend/package.json`、`vite.config.js`、`src/` | `npm run build` 产出 `dist/assets/index-*.js|css` |
| 静态资源服务 | `WorkbenchFiles` 改从 `frontend/dist` 提供页面，对入口 HTML 的 `/assets/...` 引用按内容哈希加 `?v=`；未构建时返回 503 并提示构建命令；`server.py` 挂载 `frontend/dist` | `backend/app/api/assets.py`、`server.py` | `test_assets.py` 新增「未构建提示」用例；411 项通过 |
| 工程化 | `.gitignore` 不再忽略 `dist/`（构建产物随仓库提交，开箱即用）；CI 加 frontend job（`npm ci && npm run build`）；Dockerfile 复制 `frontend/dist`；README 改为先构建再启动 | `.gitignore`、`.github/workflows/ci.yml`、`Dockerfile`、`README.md` | 全量 411 项通过；浏览器回归通过 |
| 浏览器回归 | `browser_fixture.py` 旧缓存路径改 `/previous.js`；`browser_regression.mjs` 版本脚本断言改为 `/assets/*.js?v=` | `evals/browser_fixture.py`、`browser_regression.mjs` | ego-browser 跑通 `checkWorkbench`（断线续传/刷新/取消/失败/追问）与 `checkWindowReport`（窗口待核实） |

---

## 第三十七轮迭代（文档同步 + 前端防重入 + 真机复测）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| 文档数字过期 | `interview-guide.md` 仍写 410 项；`limitations.md`/`holdout.md` 仍写第二批 4 题；`limitations.md` L4 说 RATIOS 仍是 Python 常量、L7 未提 aggregate | 改为 411 项 / 7+6 题；L4 改为已迁 `semantics.json`；L7 补 `aggregate`；`holdout.md` 补 6 题版结果；补第三十六轮 Vue 改造记录 | 全文 grep 无 410 / 「4 题」残留（历史轮次记录除外） |
| 前端提交无防重入 | Vue 迁移时丢了原 `app.js` 的 `button.disabled` 守卫，连点会发多个 `POST /api/runs` | `App.vue` 新增 `busy` 锁：`submit()` 入口拦截 + `finally` 释放；四个按钮 `:disabled="busy"` | 浏览器回归新增 `checkDuplicateSubmit`：连点两次 `#start` 后 `/api/sessions` 只多 1 条（0 → 1） |
| Node 版本未声明 | `package.json` 无 `engines`，Vite 8 实际要求 `^20.19.0 || >=22.12.0` | `engines` 写入 `package.json` | `npm run build` 通过 |
| 真机复测待跑 | 6 题版 batch2 与 Level 3 缺真机结果 | 桥接恢复后补跑 | batch2 6 题 **5/6**；Level 3 **1/3**（repeated_batch / turn_limit，模型波动，同第三十一轮记录） |

---

## 第三十八轮迭代（前端单元测试 + 模板 HTML 合规 + 收尾）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| 前端无单元测试 | 只有 `browser_regression.mjs` 两条端到端；纯函数与组件交互没有回归保护 | 引入 Vitest + happy-dom（不引 `@vue/test-utils`，避免其 dev 依赖链的 moderate 漏洞），新增 `src/lib/report.test.js`、`src/lib/describe.test.js`、`src/components/TurnCard.test.js`、`src/components/HomeSection.test.js`；`package.json` 加 `test` 脚本；CI frontend job 跑 `npm test` | `npm test` 19 项通过；`npm audit` 0 漏洞 |
| 模板 HTML 不合规 | `TurnCard`/`HomeSection` 的 `<table>` 直接放 `<tr>`，Vue 编译告警（hydration 风险） | 加 `<thead>` / `<tbody>` | `npm test` 无 Vue 警告；三条浏览器回归通过 |
| 残留文件 | `frontend/.gitkeep` 在 `src/` 已非空后仍保留 | 删除 | `git status` 干净 |

---

## 第三十九轮迭代（复查遗留：L1 描述、清理死参数、Sidebar 测试、README 验证命令）

| # | 发现的问题 | 修复 | 验证 |
|---|---|---|---|
| L1 描述过期 | `limitations.md` 仍写「自定义分母接口未被第二业务验证」；优先级表 P2 仍把第二业务探针列为待做 | L1 改为已由 `support_probe_declared` 验证（`populations` 声明表 + 程序按 `Population.condition` 核对），仅「排除内部工单」这类否定式分母仍需手写；P2 标为部分完成 | 文档与第三十三轮记录一致 |
| 死参数 | `report.js` 的 `buildReport(status, data, copyLabel)` 第三个参数从未被使用与传入 | 删除 `copyLabel` | `npm test` 仍 23 项通过 |
| 组件覆盖缺口 | `Sidebar.vue` 没有单元测试（最近会话渲染、`aria-current`、新建会话、折叠 toggle） | 新增 `src/components/Sidebar.test.js` 4 项 | `npm test` 23 项通过 |
| README 缺前端验证 | 「在本地验证」只列后端命令，未提 `npm test` / `npm run build` | 补前端三行命令 | 与 `docs/interview-guide.md` 一致 |
| 重复行 | 第三十八轮表格末尾残留 3 行与第三十七轮重复的旧行 | 删除 | 第三十八轮只剩本轮实际 3 项 |

