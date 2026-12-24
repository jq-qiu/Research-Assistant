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
  - 自动登记只覆盖整表范围（`all`）；像“已关闭工单”“排除内部工单”这类分母必须手写 `Population`，接口仍未被第二业务验证。
  - `probe_target_index` / `requires_probe` / `stopping_rule` 依赖中文维度名和中文句式；新业务换一套说法（如“处理组”“SLA 超时”）时识别可能失效。
  - `hit_condition` 对 `first_response_minutes > 120` 能识别，但未登记 `measurements` 时不会做单位换算或逐单复算（`not_available`）。
- **影响**：对外说"支持不同业务"时，要限定在「单表、单主键、单月份列、整表范围」这个前提。

### L2 任务约束靠中文句式正则解析

- `rate_task.py` 的 `check_request`（L76）、`stopping_rule`（L88）、`factor_path`（L124）、`constraints`（L147）、`single_choice`（L157），以及 `experiments.py:57` 的 `requires_probe`，都是按中文短语切分。
- `docs/adaptive-investigation.md` 也写明"覆盖常见中文表达，不能保证理解所有歧义句"。
- 问题不在准确率，而在**语义层和语言层耦合**：换一种说法（"顺带看看星期"）正则就漏。
- **影响**：这是"把用户要求结构化"需要解决的核心点，比补六类业务对象更优先。

### L3 两套任务模型平行，没有统一

- 月度汇总调查走 `olist/investigation.py`（`Goal` / `SavedGoal` / `follow_goal`），工具是 `execute_sql` 加 `hypotheses.py` 提名因素。
- 两期比率调查走 `rate_task.py` + `experiments.py`（`RateTask` / `FactorPath` / `compare_rate`），约束更硬。
- 两套各自有 `schedule`、`remember`、`scope_only`、`recall_mode`、`verify`，在 `agent.py:224-226` 和 `adaptive.py` 分别注册。
- **影响**：完成判断散在 `submit_when`、`verify`、`FactorPath`、`constraints` 多处，根因是这套分裂，不是"缺一个集中模块"。

### L4 所谓的语义层目前是文档，不是模型

- `semantics.py` 137 行是五个 Olist 指标（差评率、复购率、留存率等）的 SQL 字符串加中文定义，按业务写死。
- `retrieval/business.py` 里的 `OLIST` 业务说明是纯文本，`investigation.py:208` 用 `HybridSearch` 检索它。
- 没有维度可用性判定（哪个维度能用来解释哪个指标），那张表目前藏在提示词和正则里，不在数据里。
- **影响**：六类业务对象确实能补这块，但要承认现在的语义层是文档。

### L5 核验以对账为主，独立复算只覆盖两个命中条件

- `consistent()`（分组加总 = 汇总）、`reconcile()`（剔除结果 = 汇总 − 该组）、`validate_sample()`（期内唯一、hit 为 0/1）都是内部一致性对账。
- 独立的逐单复算只有商品件数和支付笔数，且两者都来自**导入时预聚合的同一张 `order_totals`**。查询和核验用同一份数据源，不是从原始明细独立重算。
- 核验结果目前只有"通过 / 不通过"，没有 `not_available` / `not_applicable` 两档。
- **影响**：前端把"分组汇总对账"和"独立复算"并列打勾，与"缺少独立来源不能显示通过"的原则冲突。

### L6 自主调查只到 Level 2

- 两期比率调查的候选维度最多 2 个（`RateTask.axes`），由规划器在查询前一次性定死。
- "是否调查够了"是 `sufficient()` 的固定阈值（同向且 ≥ 总变化的 50%），不是假设驱动。
- Level 3（自主提出假设、根据证据改变方向）没有实现。
- **影响**：这是已知状态，不是缺陷；说"具备自主调查"时要限定在"可选维度内"。

### L7 模型仍然自由写 SQL

- `experiments.py:29` 的 `SampleQuery.sql` 和 `:33` 的 `Sample.sql` 是模型填的 SQL 字符串，程序只在事后校验（别名、分组列、集合、hit 范围）。
- 要在查询生成阶段就限制，需要 `SampleSpec → Query Compiler`，这是方案里工作量最大的一块，不是可选项。
- 附带硬约束：`reader.py:1` 每次查询是独立子进程、独立连接，临时表不能跨调用复用，所以"基础样本落盘、后续维度直接 join"的中间结果方案当前架构做不到，需要先改进程模型或做物化。

### L8 评测归因靠事后日志，样本量小

- `adaptive_grading.py`、`check_holdout.py` 判"通过 / 失败"，四列归因（理解 / 计算 / 路径 / 报告）是从日志事后归类，不是每题有独立判据。
- 轨迹评测（无序、子集、超集匹配）没有，只有调用顺序是否合法的硬编码检查。
- 样本量：holdout 7 题、adaptive 5 题、transfer 若干条，都是自建合成数据、单次运行。文档已写明"不能估算真实业务正确率"。

### L9 只支持 SQLite，单连接子进程

- `docs/olist.md` 明确"先使用 SQLite"。
- **影响**：边界选择，写进边界清单即可，不算缺陷。

---

## 改进优先级（改动量 × 收益）

| 优先级 | 动作 | 对应局限 | 改动量 | 收益 | 验收 |
|---|---|---|---|---|---|
| 已撤销 | ~~`sufficient()` 双重职责~~：复核后不成立，`criterion()` 已按停止规则选 effect | — | — | — | `major_within` + mix 60% 实测返回 False（继续调查） |
| P0 | 结构化复查目标：`RateTask` 加 `probe_target`，`Probe` 与 `verify` 校验剔除维度 | L5 | 1–2 天 | 高：关掉真实漏洞 | 用户要买家州、Agent 复查星期 → 拒绝 |
| P1 | 把中文正则约束换成语义绑定（TaskSpec） | L2 | 3–5 天 | 高：语义层和语言层解耦 | 同义改写句式仍能识别约束 |
| P1 | 抽 `TaskProgress` 纯函数，迁移 `submit_when` / `verify` / `FactorPath`（已实现） | L3 | 3–5 天 | 中高：新增约束只改一处 | 现有 359 项行为不变 |
| P1 | 核对等级加四档（passed / failed / not_available / not_applicable） | L5 | 1–2 天 | 中：前端不再把对账当独立复算 | 无独立来源的检查显示为 not_available |
| P2 | 证据存 `sample_key` / `parent_id` / `dimension_id`，失效按 `sample_key` 判断 | L3 L7 | 2–3 天 | 中：改月份全失效、改维度只失效该分支 | 三条构造用例 |
| P2 | 用第二个真实业务（客服工单）跑现有机制，记录卡点 | L1 L4 | 1 周 | 中高：卡点才是真实通用化需求 | 不修改通用模块跑通一题，或记录卡住的位置 |
| P2 | 用新 holdout 题补四列归因与轨迹匹配评测 | L8 | 3–5 天 | 中：可对外报数字 | 同题两条合法顺序都判通过 |
| P3 | `SampleSpec → Query Compiler` | L7 | 2 周以上 | 高但重 | 模型不再输出 SQL，仍能通过现有评测 |
| P3 | 多方言适配 | L9 | — | 低：先不做 | — |

原则：**P0 与 P1 之前不要动 `olist/` 的目录结构，也不要先造抽象接口**——抽象要等第二个真实业务把卡点暴露出来再抽。

---

## 边界清单（对外的能力声明）

支持：

- 单实体、单月份字段、两期比较
- 一到两个候选维度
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
| P15 | 无数据保留/清理策略 | `runs.sqlite3`、`checkpoints/` 无 TTL，`runs`/`events`/`uploads` 只增不减 | 写进边界：工作台限本机单进程、明文保存、演示前不处理；需要时再加重试/清理命令 |
| P16 | 沙箱并发与全局并发不一致 | `executor.py` 信号量 3，`sandbox.py` 每次调用新建 `AsyncMonty(max_processes=1)` 池 | 记录为已知行为：并发执行多个 `execute_python` 会串行化，不影响正确性 |
| P17 | 报告句子本身无结构化校验 | 两期比率调查的报告由程序拼接（`adaptive.py` 的 `lines`），通用表格模式最终文字仍由模型输出、只校验引用与数值 | 两期报告已程序化；通用模式保留模型文本 + 引用校验，写进边界 |
| P18 | 无成本计量，只能报 token | `usage.py` 只统计 token，无单价/金额字段 | 对照实验只报 token 与耗时，文档注明未计费 |

**已完成的工程项**：

- P10：`ModelClient` 对 408/409/425/429/5xx 和传输错误做指数退避重试（默认 2 次，`Retry-After` 生效），4xx 不重试；`request_turn` 的 `model.failed` 事件带错误消息。
- P11：`.github/workflows/ci.yml` 用 `uv sync --locked` + `unittest discover`；`backend/.env.example` 保留真实默认值并注明 `LLM_ALLOWED_BASES`。
- P12：`LLM_ALLOWED_BASES` 白名单放行容器/兼容端点；提供 `Dockerfile`（需显式环境变量，不打包密钥）。
