# 现有项目的局限与改进优先级

[仓库首页](../README.md) · [开发计划](roadmap.md) · [架构复盘与复用建议](data-agent-review.md)

这份文档只记录**当前代码里真实存在**的局限，每条都给出代码位置和影响面，不做功能承诺。目的是把"哪些地方是设计选择、哪些地方是没做完"写清楚。

## 先说结论：框架通用，业务层长在一个业务上

`runtime/`、`planner/`、`memory/`、`context/`、`tools/` 里没有出现 olist、order_id、买家州等业务名，通用层与业务层是分开的。`api/server.py` 是唯一从通用层反向引用 `olist` 的入口，属于装配，不算耦合。

真正的局限集中在业务定义层和任务约束层，下面按影响面排序。

---

## 局限清单

### L1 通用性已在第二个业务上跑通（客服工单），但仍有前提

- `population.py:36` 的 `monthly_population()` 自动登记业务范围的条件是：库中**唯一**一张同时具备**唯一单列主键**和**唯一月份列**（`month` 或以 `_month` 结尾）的表。
- **已完成的探针**：`evals/support_probe.py` 用客服工单表（`ticket_id` 主键、`month` 月份、`team`/`first_response_minutes`/`reopened`）跑通完整链路：规划 → compare_rate → test_factor → probe_driver → 核验 → 报告，**未修改任何通用模块**，结果与手算一致（50% → 16.667%，剔除 B 后 50% → 25%）。
- **仍存在的卡点**：
  - 自动登记只覆盖整表范围（`all`）；像“已关闭工单”这类分母已由库内 `populations` 表声明验证（`evals/support_probe_declared.py`，第三十三轮），但声明表要求模型在样本 SQL 里写同样的筛选条件，程序按 `Population.condition` 独立核对；「排除内部工单」这类否定式分母仍需手写。
  - `probe_target_index` / `requires_probe` / `stopping_rule` 依赖中文维度名和中文句式；新业务换一套说法（如“处理组”“SLA 超时”）时识别可能失效。
  - `hit_condition` 对 `first_response_minutes > 120` 能识别，但未登记 `measurements` 时不会做单位换算或逐单复算（`not_available`）。
- **影响**：对外说"支持不同业务"时，要限定在「单表、单主键、单月份列、整表范围」这个前提。

### L2 任务约束靠中文句式正则解析

- `rate_task.py` 的 `check_request`、`stopping_rule`、`factor_path`、`constraints`、`single_choice`，以及 `experiments.py` 的 `requires_probe`，都是按中文短语切分。
- `docs/adaptive-investigation.md` 也写明"覆盖常见中文表达，不能保证理解所有歧义句"。
- 问题不在准确率，而在**语义层和语言层耦合**：换一种说法（"顺带看看星期"）正则就漏。
- **影响**：这是"把用户要求结构化"需要解决的核心点，比补六类业务对象更优先。

### L3 两套任务模型平行，没有统一

- 月度汇总调查走 `olist/investigation.py`（`Goal` / `SavedGoal` / `follow_goal`），工具是 `execute_sql` 加 `hypotheses.py` 提名因素。
- 两期比率调查走 `rate_task.py` + `experiments.py`（`RateTask` / `FactorPath` / `compare_rate`），约束更硬。
- 两套各自有 `schedule`、`remember`、`scope_only`、`recall_mode`、`verify`，在 `agent.py:224-226` 和 `adaptive.py` 分别注册。
- **影响**：完成判断散在 `submit_when`、`verify`、`FactorPath`、`constraints` 多处，根因是这套分裂，不是"缺一个集中模块"。

### L4 语义层：维度与指标声明已从数据读，计算 SQL 仍是函数（部分完成）

- **已完成**：`backend/app/olist/dimensions.py` 从快照实测低基数分组字段（沿共享键最多两跳，排除主键/`*_id`/月份列/数值度量列），输出 `{column, table, distinct, join, groupable, aggregate, values}`（`values` 为该字段最多 3 个真实取值样例），并进入 `rate_planner` 的 payload、`adaptive_prompt` 与 investigation 的候选维度清单。
- **已完成**：指标名/口径描述/维度/因子/是否比率已迁到 `backend/app/olist/semantics.json`，由 `load_semantics()` 加载并校验（引用未声明维度、比率维度缺 effects、名称不一致均报错）；`DIMENSIONS`/`FACTORS`/`MEASURES` 由 JSON 生成。
- **已完成**：`RATIOS`（五个 Olist 指标的样本 SQL，含 `basket` / `cutoff` 占位符与 `ratios` 段）已迁到 `semantics.json`，由 `_metric_from_json()` 渲染；`repurchase(days)` 按 `days` 注入参数。`semantics.py` 只剩加载与校验逻辑。

### L5 核验以对账为主（独立复算已扩到原始明细）

- `consistent()`（分组加总 = 汇总）、`reconcile()`（剔除结果 = 汇总 − 该组）、`validate_sample()`（期内唯一、hit 为 0/1）都是内部一致性对账。
- **已完成**：`MeasurementRule` 的 `audit` 与 `CountRule` 的 `audit_sql` 改为从原始明细表（`order_items` / `payments`）按实体重新 `SUM`/`COUNT` 逐单复算，与查询读的 `order_totals` 不同源；`describe()` 带 `independent: True`，四档记 `independent` 而不是 `consistency`。
- 核验结果已分四档 `passed / failed / not_available / not_applicable`。
- **仍存在**：未登记 `audit` 的新业务指标只能记 `consistency`；独立复算仍只覆盖登记了原始明细来源的指标。

### L6 自主调查 Level 3（事后追加维度）已实现，仍有边界

- 两期比率调查的样本 SQL 仍只预留最多 2 个维度（`RateTask.axes`）。
- **已完成**：新增 `test_dimension(sample_id, column)` 工具——模型在两个已声明维度都不足以解释时，可从实测候选维度清单中挑一个 `groupable` 字段追加检验，程序按共享键路径自动生成查询。
- **约束**：只在 `factor_path.order == "free"`、`stop == "model"`、已声明维度都已检验时允许；`verify` / `evaluate` 共用 `walk` 校验。
- "是否调查够了"仍是 `sufficient()` 的固定阈值（同向且 ≥ 总变化的 50%）；`test_dimension` 的 `sufficient` 是展示字段（用通用阈值 `major_either` 算），不参与 `explicit_stop`。
- **已覆盖**：`adaptive_grading.dimension_patterns()` 按程序同款文案核对追加维度（`test_report_with_after_the_fact_dimension_passes_grader`）；`rate_memory.remember` 记下追加维度，追问不重复检验。
- **仍未覆盖**：`check_adaptive` / `check_branching` 还没有一条「两个声明维度都不够 → 追加 `test_dimension`」的真实模型题；报告结构仍以 a/b 为主。

### L7 模型仍可写 SQL，但已有一条确定性编译路径

- `Sample.sql` 已改为可选：留空时 `experiments.compile_sample()` 按已登记的分母（`Population`）、命中规则（`MeasurementRule` / `CountRule`）和维度列（`dimensions.candidates` 的 `groupable` 或 `aggregate`——后者按实体 `MAX` 聚合后 JOIN，避免 fan-out 放大样本）确定性生成样本查询，模型不再必须写 SQL。
- **仍存在**：只有登记了 `measurements`（有单位）或 `order_count`（items/payments）且维度可分组时才走编译；其余情况模型仍写 SQL，程序只在事后校验（别名、分组列、集合、hit 范围）。
- 附带硬约束不变：`reader.py` 每次查询独立子进程、独立连接，临时表不能跨调用复用。

### L8 评测已扩到第三批 holdout（31 题）并输出四列归因，样本量仍小

- **已完成**：`holdout_cases.BATCH2` 两个新库扩到 6 题；`holdout_cases_batch3.py` 再新增 `canteen / parcel / library` 三个合成库各 6 题（反向比较、同比、环比、错误前提、反向期间、缺字段），共 18 题，`check_holdout.py --batch batch3` 复用同一评分器与四列归因。
- **已完成**：`check_holdout.py --batch batch2/batch3` 每条记录带 `columns` 四列归因（理解 / 执行 / 路径 / 报告），轨迹评测有 `evals/trajectory.py`（strict/unordered/subset/super）。
- **已完成**：`four_axis.classify` 增加 `execution_check` 回调，`check_holdout` 传入基于独立计数的判据，`execution` 列不再恒为 `not_available`（`test_holdout_execution_column_is_decidable`）。
- **已完成**：`rate_planner` 重试时携带字段级结构纠错（`plan_repair_detail`：指出被拒字段与约束，仅用于纠正提示，不进事件与会话）；候选维度附带 `values` 样例取值，用于把题面用词对到真实字段取值（如「窗口」→ `desk` 的「东窗」「西窗」）。两项修复后对已揭晓的第三批整批回归：18/18 通过、全部首轮规划通过（属于回归，不计入盲测，详见 [holdout.md](holdout.md)）。
- 样本量：首批 7 题 + 第二批 6 题 + 第三批 18 题（合计 31 题）、adaptive 5 题、transfer 若干条，都是自建合成数据。真实模型结果：首批 7/7；第二批 4 题版第三次 4/4，6 题版 5/6（缺字段题澄清错误）；第三批生成后首次运行 14/18（餐厅 6/6、包裹 6/6、借阅 2/6；借阅 4 题因模型把「窗口」当成时间窗口返回空 `axes`，违反 `RateTask` 至少 1 项的约束，判 `invalid_plan` 执行失败，详见 [holdout.md](holdout.md)）。文档已写明不是盲测、不能估算真实业务正确率。
- **仍未覆盖**：31 题都是小规模合成库，没有真实业务库上的盲测；第三批题目在首次结果揭晓后已转为回归集，不能重复计入盲测成绩；规划器修复后的效果尚无新一批独立留出题验证。

### L9 只支持 SQLite，单连接子进程

- `docs/olist.md` 明确"先使用 SQLite"。
- **影响**：边界选择，写进边界清单即可，不算缺陷。

---

## 改进优先级（改动量 × 收益）

| 优先级 | 动作 | 对应局限 | 改动量 | 收益 | 验收 |
|---|---|---|---|---|---|
| 已撤销 | ~~`sufficient()` 双重职责~~：复核后不成立，`criterion()` 已按停止规则选 effect | — | — | — | `major_within` + mix 60% 实测返回 False（继续调查） |
| P0 已完成 | 结构化复查目标：`RateTask` 加 `probe_target`，`Probe` 与 `verify` 校验剔除维度 | L5 | — | 高：关掉真实漏洞 | `test_wrong_probe_target_is_rejected`、`test_probe_target_beyond_remaining_axes_is_cleared` |
| P1 部分完成 | 把中文正则约束换成语义绑定：`probe_required` / `choice` / `stop_when` / `investigation_order` / `probe_target` 已由规划器字段声明，正则退为兜底 | L2 | — | 高 | `test_planner_declared_*` |
| P4 部分完成 | 候选维度从快照实测（`dimensions.py`） | L4 | — | 中 | 新库也能列出可分组维度 |
| P5 已完成 | 命中条件按原始明细逐单复算，四档区分独立来源 | L5 | — | 中 | `test_registered_detail_audit_makes_hit_check_independent` |
| P6 已完成（有限） | `test_dimension` 事后追加维度（Level 3） | L6 | — | 中 | 端到端 `compare → test_factor → test_dimension` |
| P7 部分完成 | `Sample.sql` 留空时确定性编译 | L7 | — | 高但重 | 已登记口径下模型不用写 SQL |
| P8 部分完成 | 第二批 holdout 6 题 + 四列归因输出 | L8 | — | 中 | 4 题版真机 4/4；6 题版新增两题离线判分通过 |
| P1 | 抽 `TaskProgress` 纯函数，迁移 `submit_when` / `verify` / `FactorPath`（已实现） | L3 | 3–5 天 | 中高：新增约束只改一处 | 现有 426 项行为不变 |
| P1 | 核对等级加四档（passed / failed / not_available / not_applicable） | L5 | 1–2 天 | 中：前端不再把对账当独立复算 | 无独立来源的检查显示为 not_available |
| P2 | 证据存 `sample_key` / `parent_id` / `dimension_id`，失效按 `sample_key` 判断 | L3 L7 | 2–3 天 | 中：改月份全失效、改维度只失效该分支 | 三条构造用例 |
| P2 部分完成 | 用第二个真实业务（客服工单）跑现有机制，记录卡点 | L1 L4 | — | 中高：卡点才是真实通用化需求 | `support_probe`（整表）与 `support_probe_declared`（库内 `populations` 声明自定义分母）均不修改通用模块跑通 |
| P2 | 用新 holdout 题补四列归因与轨迹匹配评测 | L8 | 3–5 天 | 中：可对外报数字 | 同题两条合法顺序都判通过 |
| P3 | `SampleSpec → Query Compiler` | L7 | 2 周以上 | 高但重 | 模型不再输出 SQL，仍能通过现有评测 |
| P3 | 多方言适配 | L9 | — | 低：先不做 | — |

原则：**P0 与 P1 之前不要动 `olist/` 的目录结构，也不要先造抽象接口**——抽象要等第二个真实业务把卡点暴露出来再抽。

---

## 边界清单（对外的能力声明）

支持：

- 单实体、单月份字段、两期比较
- 一到两个候选维度（证据不足时可用 `test_dimension` 事后追加一个实测可分组维度）
- 命中条件为单数值门槛或已登记枚举
- SQLite，只读查询，独立子进程

不支持（选择，不是没做完）：

- 多实体多对多归属（一张订单属于多个品类）
- 任意漏斗分析
- 任意 Python 表达式、自定义函数、未登记关联
- 多数据库方言
- Multi-Agent、向量库、独立语义查询服务、MCP

---

## 工程层局限（P15–P18）与处置

| 编号 | 问题 | 现状 | 处置 |
|---|---|---|---|
| P15 已处理 | 无数据保留/清理策略 | `runs.sqlite3`、`checkpoints/` 原来无 TTL | 新增 `app/maintenance.py` 的 `prune(directory, days)` 与 `python -m app --prune DAYS`：检查点按 mtime、运行按 `runs.created_at`（旧库补列，缺失时退回文件时间）只删超过 TTL 且非 running 的运行，并级联清理 events/conversations；命令同时覆盖 `.insightagent/` 与工作台 `.insightagent/web/`；默认不自动清理 |
| P16 | 沙箱并发与全局并发不一致 | `executor.py` 信号量 3，`sandbox.py` 每次调用新建 `AsyncMonty(max_processes=1)` 池 | 记录为已知行为：并发执行多个 `execute_python` 会串行化，不影响正确性 |
| P17 已澄清 | 报告句子本身无结构化校验 | 实际两处都已是程序拼接：两期比率调查走 `adaptive.py` 的 `lines`，通用表格模式走 `tools/general.py` 的 `verify_general` 拼 `lines`（`Review.answer`）；模型的 `reviewer` 只负责判定通过/补算，不产出正文 | 无需改动；文档按现状更正（此前写成「通用模式最终文字由模型输出」与代码不符） |
| P18 已处理 | 无成本计量，只能报 token | `usage.py` 原来只统计 token | `RunUsage` 增加可选 `prompt_price/completion_price` 与 `cost` 属性；单价由环境变量 `LLM_PROMPT_PRICE_PER_1K`/`LLM_COMPLETION_PRICE_PER_1K` 配置，未配置时 `cost=None`（不代表免费） |

**已完成的工程项**：

- P10：`ModelClient` 对 408/409/425/429/5xx 和传输错误做指数退避重试（默认 2 次，`Retry-After` 生效），4xx 不重试；`request_turn` 的 `model.failed` 事件带错误消息。
- P11：`.github/workflows/ci.yml` 用 `uv sync --locked` + `unittest discover`，覆盖率门槛 90%，校验已提交的 `frontend/dist` 与源码构建一致；`backend/.env.example` 保留真实默认值并注明 `LLM_ALLOWED_BASES`。
- P12：`LLM_ALLOWED_BASES` 白名单放行容器/兼容端点；提供 `Dockerfile`（需显式环境变量，不打包密钥）。容器默认以非 root 用户运行，`INSIGHTAGENT_HOST/PORT` 控制绑定地址（本机默认仍为 `127.0.0.1:8000`，容器内置为 `0.0.0.0:8000`，访问仍需用 `http://localhost:8000` 才能通过 Host 白名单）。
- 流式输出（更正旧表述）：规划 / 执行 / 审查三阶段的模型正文、思考过程和工具参数增量已通过 `model.delta` 进入 SSE，工作台实时显示并按时间片合并后落库，回放保留生成顺序。仍存在的边界是：增量为约 0.12 秒或 160 字合并一次的块，不是逐 token 持久化；离线演示没有真实模型增量；命令行 `--jsonl` 输出同一事件流（含合并后的 `model.delta`）。“无 token 流 / 不支持流式”的说法已过时。
