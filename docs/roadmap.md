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
- 当前按单个 CSV 的内容指纹管理依赖。以后支持多表查询时，再按每项计算实际读取的源表分别判断失效范围。

## 第四至第八阶段

4. **通用数据分析**。增加表结构识别、受控查询与图表。接入高风险工具前加入允许、询问、拒绝三种策略。模型生成的 Python 代码只能在有资源限制、输入只读且默认断网的隔离环境中执行。加入错误修正与结果复算。
5. **端到端演示**。用 FastAPI 提供任务接口和 SSE 进度，再用一个页面展示计划变化、待确认问题与结果证据。断线只续读事件，服务重启才涉及状态恢复。
6. **研究分支**。先从附件查指标口径，授权后再搜索公开资料，分别核验计算证据和方法出处。先验证单 Agent，再决定是否增加研究子 Agent。
7. **上下文、MCP、Skill 与记忆**。根据长任务用量和耗时评测决定何时增加摘要压缩和大结果外置。将一个聚合工具接入 MCP，按需加载指标归因方法，按项目记录用户确认的业务口径。
8. **评测与交付**。固定数据版本和调用预算，用未参与开发的样例比较固定计划和动态规划，记录正确率、重复执行次数、引用支持率、延迟与模型消耗。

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
