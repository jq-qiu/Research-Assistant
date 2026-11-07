# InsightAgent 第二阶段源码审查

[开发计划](roadmap.md) · [离线重放脚本](../evals/audit_runtime.py) · 审查基线 `2052023`

> 下文保留 `2052023` 的审查记录和当时的行号。后续修复已覆盖 A1–B4，当前运行方式见 [README](../README.md#断点恢复)。查看旧实现可执行 `git show 2052023:backend/app/runtime/loop.py`。离线重放固定规划回复，真实意图理解由[桥接验收](../evals/check_agent.py)另外检查。
>
> 新版 B1 在规划后查询两期总体，补查后直接复审。默认 8 轮可以交付，7 轮按预算停止。B3 使用可以还原月份的长问答。B4 提交前取消不写库，写入开始后按实际结果发布终态。

**当时建议保留现有执行循环和双层核验，先修判分和任务范围，再做断点恢复。** 当前样例的数值计算可靠，但同一个问题换种措辞，程序可能要求补查无关数据。即使报告多写了一句相互矛盾的结论，现有归因判分也可能通过。

本文把会放过错误答案或使验收失真的问题列为 P0，影响演示或恢复一致性的问题列为 P1，长任务扩展前应处理的限制列为 P2。以下均为当时的基线观察及修改建议。

## 怎样复现

在仓库根目录运行以下命令。前两条 Python 命令分别检查已有测试和独立复算，最后一条打印审查观察值。

```powershell
Set-Location backend
uv run --locked python -X utf8 -m unittest discover -s tests
uv run --locked python -X utf8 ../evals/check_examples.py
uv run --locked python -X utf8 ../evals/audit_runtime.py
```

基线 57 个测试通过。[独立复算](../evals/check_examples.py)得到 6 月 8.4%、7 月 4.6%，组内贡献 +1.00、构成贡献 −4.80，合计 −3.80 个百分点。审查脚本使用[合成表](../examples/segments.csv)、固定模型回复和临时会话库。A 组运行真实分析工具，B2 注入工具超时，B4 控制写入时序。脚本退出成功只说明重放完成。未发起真实模型请求，无法据此推算线上错误率。

| 编号 | 输入或操作 | 基线观察 | 修复后的验收条件 |
|---|---|---|---|
| A1 · P0 | “只查7月整体转化率”接不同否定表达 | “不用分析原因”得到 `overall`。换成“不需要分析原因”“不进行归因”“不需要分组或分解”均得到 `missing_groups` | 四种说法只交付 7 月总体，保留正向归因对照 |
| A2 · P0 | 只提供 7 月证据，问“所有月份”或“6、7月” | 两次均生成仅含 7 月的候选 | 补齐 6 月或明确告知缺口，无法直接交付 |
| A3 · P0 | 只问 7 月总体，额外传入一次分组结果 | 候选从 `overall` 变为 `comparison`，多出 6 月和分组 | 多查工具不扩大交付范围 |
| A4 · P0 | 在正确归因报告后加“7月整体转化率为99%，主要是投放失效导致。” | 文本判分仍为真，仅把 4.6% 改写成 4.60% 却为假 | 矛盾和无依据因果均拒绝，等值表示通过 |
| B1 · P1 | 固定两次补查，分别给 8 轮和 9 轮 | 两次均取到 3 份证据。前者 `turn_limit`，后者 `completed` | 默认配置下能完成代表性补查，确实超限时仍需拒绝交付 |
| B2 · P1 | 只读工具第一次超时，模型重复同一请求 | `repeated_batch`，实际执行 1 次，轮次开始 2 次、结束 1 次 | 明确区分可重试失败与重复成功，所有已开始轮次有终态 |
| B3 · P2 | 最近一组问答从 6,000 字符增至 6,001 | 保留组数从 1 变为 0，较早的短问答也未选入 | 依赖上文时保留必要指代或澄清，避免猜测 |
| B4 · P1 | 写入线程已启动、执行 INSERT 前取消 | 最后事件 `run.cancelled`，放行线程后 SQLite 版本由 0 变 1 | 取消与提交的先后有明确规则，事件、数据库和重试结果一致 |

## 1. 意图识别与证据范围

[月份提取](../backend/app/tools/verification.py#L15-L29)只匹配带完整单位的月份。“6、7月”只命中 7 月，“所有月份”没有显式月份，空集合的覆盖检查自然通过。[候选选择](../backend/app/tools/verification.py#L63-L100)用关键词判断是否归因，还允许已有的任意匹配分组触发比较。于是工具多查或少查都可能改变交付范围。

参考 WrenAI 的[意图输入](https://github.com/Canner/WrenAI/blob/24df98e21582b2b68f84a1cfeaf54bc23b718f39/wren-ai-service/src/pipelines/generation/intent_classification.py#L26-L37)、[结构化返回](https://github.com/Canner/WrenAI/blob/24df98e21582b2b68f84a1cfeaf54bc23b718f39/wren-ai-service/src/pipelines/generation/intent_classification.py#L321-L325)和[调用位置](https://github.com/Canner/WrenAI/blob/24df98e21582b2b68f84a1cfeaf54bc23b718f39/wren-ai-service/src/web/v1/services/ask.py#L236-L254)。它将当前问题、历史和库表信息用于理解问题，调用方可采用改写后的问题。这里值得借鉴的是先确定问题的范围，无需照搬它的 SQL 路由分类。

**建议** 让执行模型在规划时给出指标、目标月份、比较基准、分析粒度和明确排除项。程序根据[数据集可用月份](../backend/app/tools/data_tools.py#L42-L54)展开“全部”，校验月份和工具参数。保留原问，含糊的时间或粒度交给用户确认。优先复用已有决策轮，单独测量增加模型请求的收益。只查 7 月的任务即使拿到两个月的分组证据，输出仍限于 `460 / 10000 = 4.6%`。

## 2. Verifier 的职责

[执行循环](../backend/app/runtime/loop.py#L65-L103)先调用 Python 规则，只有 `review.answer` 非空才调用[模型审查](../backend/app/tools/semantic.py#L47-L69)。A1 在第一步就被退回。A2、A3 在纯规则模式可以交付错误范围的结果，默认混合模式仍有机会拦下。模型看到的是候选关联的事实，[数据概览](../backend/app/tools/data_tools.py#L109)不进入计算证据，因此不能靠模型凭空知道表中有哪些月份。

**保留** [独立复算](../backend/app/tools/analysis.py#L96-L119)、固定数值渲染、审查禁用工具、非法判定拒绝交付。执行和审查调用同一模型，分开请求只隔离了上下文。证据编号齐全也只能证明引用集合完整。

**调整** 让程序对照已确认的任务范围检查数据版本、月份覆盖、分母和贡献方向。让模型对照原问、范围、可用月份、候选和证据判断是否答题、是否过度归因。范围有歧义时允许澄清，确定的计算错误仍直接拒绝。审查要求补查时明确记录缺的是哪个指标、哪一期，不用“又多了一条证据”代表问题已解决。

## 3. Agent Loop 与预算

[轮次定义](../backend/app/runtime/loop.py#L22-L38)把执行与审查都计为模型请求。模型没有请求工具时进入核验。没有计算证据则停止，有缺口才允许补查。这个结束条件适用于当前限定的计算任务。[已有测试](../backend/tests/test_semantic.py#L59-L72)特意给了 9 轮，命令行沿用[默认 8 轮](../backend/app/runtime/budget.py#L8-L17)。

| 重放 B1 | 模型动作 | 累计轮数 |
|---|---|---|
| 第一次 | 查总体 → 表示结束 → 审查要求分组 | 3 |
| 第二次 | 查分组 → 表示结束 → 审查要求分解 | 6 |
| 第三次 | 查分解 → 表示结束 → 等待最终审查 | 8 |
| 交付 | 最终审查批准 | 9 |

当前触顶时拒绝交付是正确的。建议给最终审查预留预算。当上次审查明确指定的缺口已由工具补齐，且能重建候选时，可直接复审，省去仅表示结束的请求。保留总轮数、调用数和超时上限，同时记录执行与审查的用量。验收时同时跑默认预算和故意不足的预算，不能靠跳过审查提高完成率。

## 4. 工具调用与异常恢复

Pi 的[并行执行](https://github.com/earendil-works/pi/blob/94a7f805321d14ee61412d13f5d990d988c39d08/packages/agent/src/agent-loop.ts#L632-L654)和[顺序测试](https://github.com/earendil-works/pi/blob/94a7f805321d14ee61412d13f5d990d988c39d08/packages/agent/test/agent-loop.test.ts#L721)区分工具完成顺序和结果写入顺序。本项目的[并发执行器](../backend/app/runtime/executor.py#L26-L87)、[结果回填](../backend/app/runtime/loop.py#L113-L123)和[并发测试](../backend/tests/test_runtime.py#L96)已经体现这一点。`zip(calls, receipts)` 只配对当前批次，不重跑工具。执行前再次检查权限和参数也应保留。

B2 暴露了[整批去重](../backend/app/runtime/loop.py#L105-L112)的取舍。比较指纹时未看上次结果，超时和成功被同样处理。整批拒绝时还会跳过 `turn.finished`。这与工具能把超时信息返回模型并不矛盾。

建议按数据版本、工具和规范化参数关联回执。成功结果可以复用，参数错误必须修改参数。只对已确认前一次结束、可安全重复的瞬时失败开放一次有预算的重试。当前[同步查询](../backend/app/tools/data_tools.py#L65-L80)在线程中运行，协程超时后原查询可能仍在执行，应避免并发重试。为拒绝、异常、取消补上带原因的轮次终态。补测混合批次中成功项只执行一次、失败项受限重试，以及交替请求仍有总预算兜底。

## 5. Context 和 Session

**历史选择**　[最近问答选择](../backend/app/context/history.py#L4-L17)按完整问答截断。B3 是为了保持连续性产生的边界行为。它本身没有证明模型会答错，但“那上个月呢”可能失去指代对象。历史限额还不包含本轮模型消息、工具定义和多次回填。参考 OpenCode 的[摘要与近期消息](https://github.com/anomalyco/opencode/blob/ad95416b7a61d7aeb54c5c95bdc1efb7edbfd034/packages/core/src/session/compaction.ts#L108-L117)、[近期内容估算](https://github.com/anomalyco/opencode/blob/ad95416b7a61d7aeb54c5c95bdc1efb7edbfd034/packages/core/src/session/compaction.ts#L1167-L1172)和[上下文压缩说明](https://opencode.ai/docs/compaction/)。先记录截断原因，保留已确认的月份和指标并计入请求总量，仍无法确定时澄清。现阶段可暂缓长对话自动摘要。

**会话提交**　[会话库](../backend/app/memory/session.py#L45-L62)校验数据版本，用唯一键阻止并发覆盖，适合保存成功问答。[运行入口](../backend/app/runtime/agent.py#L34-L59)在总超时块外把写入交给线程，协程可以先发布取消。B4 用事件暂停写入线程，取消任务后放行，证明同一回答仍可进入下一次追问的历史。现有[并发冲突测试](../backend/tests/test_session.py#L132-L146)覆盖的是两个写入者竞争。

建议定义提交边界。进入提交前的取消不写入，提交开始后等待写入结果并按 `run_id` 核对终态。调用方断开和任务取消分开处理。验收时分别在提交前、提交中、提交后取消，并重复提交同一运行，检查最终事件和唯一记录一致。仅给异步等待加超时无法撤回已开始的写入。

## 6. 评测能否发现错误

[归因文本判分](../evals/check_agent.py#L16-L27)只检查开头和若干必备行，额外的矛盾句不影响判分。A4 单独追加错数或因果断言也会通过。[在线验收](../evals/check_agent.py#L29-L60)还检查工具及审查事件，A4 仅证明其中的文本判分有漏洞，并未观察到线上模型生成错误报告。

DataAgentBench 的[判定入口](https://github.com/ucbepic/DataAgentBench/blob/bf0751f801daf90ccf8bcc2b7910313a5e66e4f6/common_scaffold/validate/validate.py#L6-L36)读取每题的参考数据，并调用该题独立的判定函数。借鉴它的按题验收方式，本项目可直接使用受版本控制的样例与校验函数。保留独立计算路径，避免生产渲染函数自证。

- **事实**　逐项对照年月、分子分母、百分比、百分点符号及贡献归属，按显示精度处理等值数值。检查所有事实，遗漏与多余冲突均判错。
- **范围与含义**　区分总体、分组和分解。给每条正确报告生成反例，包括增添矛盾、交换贡献项、遗漏一期、加入无依据因果。保留等值改写作正例。
- **行为与成本**　单独判定是否补查、是否越权、是否未经审查交付、是否正确澄清。再统计轮次、Token 和延迟，缺失用量保留缺失标记。在线样例和未参与调试的留出题分开报告。

## 7. LangGraph 接入边界

[开发计划](roadmap.md)已经选择一张主图。主要风险在于把整个 `run_loop` 放进一个图节点。[当前状态](../backend/app/runtime/state.py#L25-L51)保存消息、证据和计数，但[上一批指纹、补查反馈、退回报告](../backend/app/runtime/loop.py#L59-L63)仍是局部变量。提示用户补充资料时，`needs_input` 结束本次运行。SQLite 会话只有成功问答，无法重建暂停现场。

**独立实验**　使用仓库锁定的 LangGraph 1.3.4 和 [SqliteSaver](https://reference.langchain.com/python/langgraph.checkpoint.sqlite/SqliteSaver/from_conn_string)，在临时库里做两组最小图。第一个 Python 进程执行至 `interrupt`，第二个进程使用同一 `thread_id` 和 `Command(resume=...)` 恢复。计算步骤只打印一次标记并返回固定样例值，未接入本项目运行时。该实验独立于 A、B 重放脚本。

| 节点划分 | 两个进程合计进入计算步骤 | 合计进入暂停节点 |
|---|---|---|
| 一个节点先计算再暂停 | 2 次 | 2 次 |
| 计算节点完成后进入独立暂停节点 | 1 次 | 2 次 |

结果符合[官方中断语义](https://docs.langchain.com/oss/python/langgraph/interrupts)。恢复会重新执行包含暂停点的节点。LangGraph 的[待回答中断测试](https://github.com/langchain-ai/langgraph/blob/7e673f6171dc7550f0b357f24ac5dcb645ed4c62/libs/langgraph/tests/test_interrupt_state.py#L94-L137)和[已完成任务只应用一次的测试](https://github.com/langchain-ai/langgraph/blob/7e673f6171dc7550f0b357f24ac5dcb645ed4c62/libs/langgraph/tests/test_interrupt_state.py#L149-L168)值得转成本项目的集成用例。拆节点能保护已落盘步骤，仍需处理写入成功、检查点尚未保存时的进程退出。

建议主图负责调度，沿用工具权限、参数校验、执行和数值复算。将模型决策、批次执行、核验、等待补充、会话提交拆为可单独恢复的步骤。

- `session_id` 关联跨次问答。`run_id` 标识一次任务，可作为图的 `thread_id`。同一会话的下一问使用新运行，恢复沿用原运行。用稳定步骤标识核对回执，重复恢复不追加第二条记录。
- 检查点保存任务范围、待补条件、必要的消息配对、证据引用、已用预算与计划版本。排除模型客户端、回调和密钥。恢复不得重置预算。
- Data Formulator 的[派生表来源](https://github.com/microsoft/data-formulator/blob/5477f0e236426dc8f74a498ec400414fba7fbc0f/py-src/data_formulator/datalake/workspace_metadata.py#L605-L615)记录上游表。这里可给结果附数据指纹和依赖步骤。补交新 CSV 时重验并使依赖旧表的结果失效，避免绕过现有会话版本校验。
- DataSTORM 的[追问参考上下文](https://github.com/stanford-oval/DataSTORM/blob/29ba2031290e40a388ce548582d4e43bbac05d72/knowledge_storm/datastorm/modules/tree_simulator.py#L783-L799)将追问与父问题关联。可记录哪条证据引出哪次补查，使计划变化可解释，暂缓引入多智能体。

## 建议提交顺序

1. 修复 A4 判分，先让错误报告稳定判错，等值改写通过。
2. 用 A1–A3 回归任务范围，分别验证纯规则与混合模式，保留真实归因需求的正例。
3. 处理 B1 的审查预算，再单独处理 B2 的工具回执和终态。默认配置与故意超限都要测。
4. 修复 B4 提交竞态，再接入检查点。以缺字段暂停、重启恢复、重复确认、换表失效作为第三阶段验收。B3 的完整上下文预算可随长任务建设推进。
