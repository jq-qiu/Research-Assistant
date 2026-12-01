# InsightAgent 开发计划

[仓库首页](../README.md) · [目标架构](insightagent-architecture.svg)

## 当前起点

当前程序可以读入 CSV、校验行粒度、汇总月份和分组、识别整体与组内趋势反转，并用两种方法核对构成变化贡献。不同月份出现新增或消失的分组时，计算会明确要求先确认口径。数据表的内容指纹可用于版本校验。

后端位于 [backend](../backend)。[命令行入口](../backend/app/__main__.py)已通过[LangGraph 调度图](../backend/app/runtime/loop.py)连接本地 WorkBuddy 桥接和 DuckDB 分析工具。向量与重排保留硅基流动开发配置，第一阶段分析不调用检索服务。

## 第一阶段 · 单次任务执行

四个工具由模型自主选择。下面三类路径和九个额外问法可以通过[在线验收脚本](../evals/check_agent.py)重复检查，工具顺序可随模型输出变化。

| 场景 | 预期行为 | 验收 |
|---|---|---|
| 只查 7 月转化率 | 验证原始行，按月聚合，核对结果 | 输出 4.6% 和 460 / 10,000，不调用研究或分解 |
| 为什么整体下降 | 先看总体与分组，根据反转信号追加构成分解 | 记录新增步骤和依据，核验 +1.0 − 4.8 = −3.8 个百分点，不推断投放原因 |
| 删除访问量 | 分析工具报告字段缺失，运行时以 `needs_input` 结束 | 明确要求补充访问量，不编造数字 |

[离线数据测试](../backend/tests/test_data_agent.py)还覆盖两期分组集合变化和同方向变化的反例。

## 第二阶段 · 运行时增强

以 OpenCode 的[指定会话继续提问](https://opencode.ai/docs/cli/commands/)和[近期上下文保留](https://opencode.ai/docs/compaction/)为设计参考，复用现有 Python 执行循环。

- **已完成** [命名会话](../backend/app/memory/session.py)按 CSV 指纹隔离，[上下文选择](../backend/app/context/history.py)按字符和问答组数限制历史。每次追问新建运行，历史仅用于理解指代，当前结论必须有本次计算证据。见[运行示例](../README.md#会话追问)和[回归测试](../backend/tests/test_session.py)。
- **已完成** [模型用量](../backend/app/models/usage.py)按运行隔离并标明缺失轮次。[执行追踪](../backend/app/runtime/trace.py)记录模型耗时、工具等待时间和结果长度。
- **已完成** [转化率核验](../backend/app/tools/verification.py)检查指定月份和归因证据，用结构化字段生成报告。[语义审查](../backend/app/tools/semantic.py)独立调用同一模型，核对原问题、候选报告和证据，必要时在原预算内补查。对照[在线验收](../evals/check_agent.py)、[规则反例](../backend/tests/test_data_agent.py)和[模型审查测试](../backend/tests/test_semantic.py)。

[第二阶段源码审查](runtime-audit.md)记录的八组用例已完成修复。新增[任务范围规划](../backend/app/planner/conversion.py)、超时重试限制、会话提交保护和超长问答压缩。可用[离线脚本](../evals/audit_runtime.py)重放反例。

## 第三阶段 · 计划修订与断点恢复

已在[一张主图](../backend/app/runtime/loop.py)内拆分规划、决策、批次执行、核验、修订和等待补充节点。模型确定查询目标，[步骤生成器](../backend/app/planner/steps.py)拆分依赖、标记前置条件和证据。补查时记录计划版本和依赖证据编号，审查意见和趋势反转都可引发修订。使用 [SQLite 检查点](../backend/app/runtime/checkpoint.py)恢复原任务。见[演示命令](../README.md#断点恢复)和[恢复测试](../backend/tests/test_checkpoint.py)。

- 每次模型请求先占用轮次。独立事件记录保留异常开销，首轮失败也可以从原始输入重试。详见[异常恢复用例](../backend/tests/test_checkpoint.py)。
- 缺字段时暂停，补充完整文件后以原运行 ID 继续。文件变化后所有依赖原 CSV 的计算失效。
- 同版本恢复时可以复用所需证据。重复确认读取已完成结果，不重复请求模型或追加会话。同一时间只允许一个进程推进任务。
- CSV 模式按单表内容指纹管理依赖。Olist 模式使用整个导入快照的版本，尚未按每项计算实际读取的源表分别判断失效范围。

## 第四阶段 · 通用表格分析

已提供[通用分析命令](../README.md#通用表格分析)。程序先锁定用户指定的筛选条件，再把常用统计交给 [aggregate_csv](../backend/app/tools/tabular.py)。模型用 [execute_python](../backend/app/tools/exploration.py) 分析筛选后的行，或按编号引用上一轮汇总。报告和可选的 JSON 文件记录计算来源，区分程序统计、根据脚本选组计算的占比和未经独立复算的探索结果。

[订单与物流演示](../evals/check_general.py)在离线模式使用预设模型回复，覆盖报错修正、跨轮引用和自定义指标。[回归测试](../backend/tests/test_general.py)还覆盖筛选范围和中断恢复。默认执行环境为 Monty，可选 Docker 镜像提供 Pandas 和 NumPy。[模拟 Docker 客户端](../backend/tests/test_docker_sandbox.py)只验证进程调用与清理逻辑，需另用 `--sandbox docker` 验证真实容器。

真实模型评测已接入 `--live`。前 N 名合计占比可由 [top_share](../backend/app/tools/shares.py) 根据已完成的分组汇总直接计算。订单验收检查选组及上游引用，物流验收逐项检查平均值和可识别的附加指标。两份样例分别判分。

[十题评测](general-evaluation.md)已覆盖四份合成表、数值与引用核对、缺列、空值、零分母、需求澄清和故障恢复。它支持按题复跑，记录模型服务失败、工具重试、耗时和 Token。开发题已参与调试，后续应另留新题检验泛化能力。

接入能写文件或访问外部系统的工具前，补充允许、询问、拒绝三种策略。

## Olist 多表分析

[十题任务、数据导入及评测](olist.md)已接入工作台和命令行。使用真实订单、支付、卖家和评价等七张表，先识别数据粒度，再执行受限 SQL 并保存证据。[销售降幅调查](sales-investigation.md)和[物流、复购、留存调查](olist.md#月度调查)共用跨轮范围、证据调度和报告核验。[八道回归题](../evals/check_monthly.py)覆盖改写、追问、错误前提和不完整观察期。当前范围是固定的 Olist 数据字典，仍需用未参与开发的数据和问题检验泛化能力。

## 第五至第八阶段

5. **端到端演示**。已接入[本地工作台](../README.md#本地工作台)。参考 [OpenCode 提交与等待分离](https://github.com/anomalyco/opencode/blob/dev/packages/protocol/src/groups/session.ts#L402)和 [LangGraph 的事件续读协议](https://docs.langchain.com/langsmith/agent-server-api/thread-runs/join-run-stream)，在现有 Agent 外管理单进程后台任务。使用 [FastAPI 的 SSE 支持](https://fastapi.tiangolo.com/tutorial/server-sent-events/)推送进度。刷新页面只读 SQLite 事件，明确继续才恢复计算。[回归测试](../backend/tests/test_api.py)覆盖双订阅、取消、重启、模型错误和补充问题。
6. **研究分支**。先从附件查指标口径，授权后再搜索公开资料，分别核验计算证据和方法出处。先验证单 Agent，再决定是否增加研究子 Agent。
7. **上下文、MCP、Skill 与记忆**。已接入本地业务知识检索、确定性时间追问、查询分页和检查点大结果外置。[实测记录](investigation-evaluation.md)说明当前工具延迟和 Token 变化。后续依据跨客户端工具复用需求评估 MCP，依据任务可并行性评估多 Agent。
8. **评测与交付**。固定数据版本和调用预算，用未参与开发的样例比较固定计划和动态规划，记录正确率、重复执行次数、引用支持率、延迟与模型消耗。

### 工作台的数据与会话

参照 [Dify 的文件编号传递方式](https://github.com/langgenius/dify-docs/blob/main/en/api-reference/guides/workflow.mdx#L64)，[上传接口](../backend/app/api/datasets.py)把小型 CSV 存入本地 SQLite。浏览器用服务生成的编号选择原表，文件名只用于显示。命令行和网页共用[表格解析与列统计](../backend/app/tools/tabular.py)。[会话](../backend/app/memory/session.py)按数据指纹核对历史，追问沿用会话，单独分配运行编号和计算预算。见[上传与跨重启追问测试](../backend/tests/test_api.py)。

## 检索模型对照计划

项目功能全部完成、端到端流程可运行后，先测开发配置，再切换到 `Qwen/Qwen3-Embedding-8B` 和 `Qwen/Qwen3-Reranker-8B` 复测。保持对话模型、语料、分块、查询与检索条数一致。两套向量分别建索引，避免混用 1024 维与 4096 维向量。

用[六道中文检索样例](../evals/retrieval_cases.json)做回归。文档索引从 0 开始。向量检索对全部文档排序，重排单测使用每题固定的 `candidate_indices`，端到端评测使用真实召回结果。`relevant_index` 只用于判分。正式评测另加未参与开发的题目，记录召回命中率、重排首位命中率、引用正确率、耗时和实际费用。

## 对照源码

- [Pi 的执行循环](https://github.com/earendil-works/pi/blob/94a7f805321d14ee61412d13f5d990d988c39d08/packages/agent/src/agent-loop.ts#L172) 可用于梳理一轮工具调用和结果回填。
- [LangGraph 中断恢复测试](https://github.com/langchain-ai/langgraph/blob/7e673f6171dc7550f0b357f24ac5dcb645ed4c62/libs/langgraph/tests/test_interrupt_state.py#L199) 可用于设计重启和重复恢复用例。
- [DataSTORM 的探索过程](https://github.com/stanford-oval/DataSTORM/blob/29ba2031290e40a388ce548582d4e43bbac05d72/knowledge_storm/datastorm/modules/tree_simulator.py#L1304) 可用于理解已有结果如何引出新的研究问题。
- [Data Formulator 的派生记录](https://github.com/microsoft/data-formulator/blob/5477f0e236426dc8f74a498ec400414fba7fbc0f/py-src/data_formulator/datalake/workspace_metadata.py#L605) 可用于设计计算证据和上游数据的关联。
- [Deep Agents 的研究工具](https://github.com/langchain-ai/deepagents/blob/8f80408d33d1056f3c857bab314bf28bc1aefb3b/examples/deep_research/research_agent/tools.py#L39) 可用于拆分公开搜索与网页读取。
- [DataAgentBench 的判定逻辑](https://github.com/ucbepic/DataAgentBench/blob/bf0751f801daf90ccf8bcc2b7910313a5e66e4f6/common_scaffold/validate/validate.py#L6) 可用于组织独立的输入与验收标准。
