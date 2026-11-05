# InsightAgent 开发计划

[仓库首页](../README.md) · [目标架构](insightagent-architecture.svg)

## 当前起点

当前程序可以读入 CSV、校验行粒度、汇总月份和分组、识别整体与组内趋势反转，并用两种方法核对构成变化贡献。不同月份出现新增或消失的分组时，计算会明确要求先确认口径。数据表的内容指纹可用于版本校验。

后端位于 [backend](../backend)，已锁定 LangGraph、SQLite 检查点和 DuckDB 依赖。[分析工具](../backend/app/tools/analysis.py)和[模型客户端](../backend/app/models/client.py)可以独立验证。对话使用本地 WorkBuddy 桥接的 DeepSeek V4.1 Flash，向量与重排使用硅基流动。执行入口、模型规划、检索流程和持久化任务还需要开发。

## 第一个里程碑 · 用一个命令行程序跑通三个分支

在 `backend/app` 下按下面的职责实现第一版。文件名是开发建议。

| 模块 | 职责 |
|---|---|
| `__main__.py` | 提供创建、查看和恢复任务的命令，先接受明确的分析目标 |
| `runtime/graph.py` | 以一张 LangGraph 图管理检查、计算、追加分析、核验和结束 |
| `runtime/state.py` | 保存运行 ID、数据指纹、目标、计划修订号、证据引用、待澄清项和剩余预算 |
| `planner/rules.py` | 根据可用字段、任务目标和分组结果选择下一步，作为模型规划的对照 |
| `report.py` | 渲染带分子、分母、版本、分解顺序和结论边界的报告 |

| 场景 | 预期行为 | 验收 |
|---|---|---|
| 只查 7 月转化率 | 验证原始行，按月聚合，核对结果 | 输出 4.6% 和 460 / 10,000，不调用研究或分解 |
| 为什么整体下降 | 先看总体与分组，根据反转信号追加构成分解 | 记录新增步骤和依据，核验 +1.0 − 4.8 = −3.8 个百分点，不推断投放原因 |
| 删除访问量后重启 | 缺字段时持久化状态并等待补充。使用原运行 ID 恢复，重查文件指纹 | 缺列时没有数字报告。补齐后使用新版本，重复恢复不会生成第二份结果 |

再加两个反例。两个月的分组集合变化时，给出需要核对的口径。整体和各组同方向时，不触发反转归因。先用明确规则做基线，之后用同样的输入验证模型是否改善了决策。

## 后续顺序

1. **将模型客户端接入工具注册表**。允许模型提出结构化动作，后端校验参数、权限、依赖和调用次数。向模型提供表结构与结果摘要，保留规则基线。
2. **实现可演示的端到端任务**。用 FastAPI 提供任务接口和 SSE 进度，再用一个页面展示计划变化、待确认问题与结果证据。断线只续读事件，服务重启才涉及状态恢复。
3. **增加 MCP 与 Skill**。先把一个只读聚合工具接入 MCP，再将指标归因方法写成一个按需加载的 Skill。沿用同一套授权和回执检查。
4. **接入研究分支**。先从附件查指标口径，授权后再搜索公开资料，分别核验计算证据和方法出处。先保存用户确认的项目口径，后续按需要扩展长期记忆。
5. **评测与交付**。从第一阶段保留每次执行记录。用未参与开发的样例比较固定计划和动态规划，记录正确率、重复执行次数、引用支持率、延迟与模型消耗。先验证单 Agent，再决定是否增加研究子 Agent。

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
