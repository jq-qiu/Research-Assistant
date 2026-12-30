# 第一阶段 · 原生异步 Agent Runtime

[启动命令](../README.md) · [执行循环](../backend/app/runtime/loop.py) · [模型客户端](../backend/app/models/client.py) · [真实模型验收](../evals/check_agent.py)

本文的运行实例保留第一阶段的历史行为。当前 CLI 已接入[单张调度图](../backend/app/runtime/loop.py)，增加[任务规划](../backend/app/planner/conversion.py)、[模型审查](../README.md#转化率报告核验)和可选[断点恢复](../README.md#断点恢复)。运行事件的 `stage` 区分规划、执行与审查，三者均计入轮次和 Token。

## 用一次归因任务理解运行过程

用户询问 7 月整体转化率下降的原因。模型能看到问题和授权工具的参数定义，本地程序持有已通过行校验的 CSV 快照。一次真实运行产生以下顺序。模型可以根据情况选用不同的工具组合。

| 轮次 | 模型动作 | 程序可核对的结果 |
|---|---|---|
| 1 | `profile_dataset` | 两个月，四行，按月份和访客类型汇总 |
| 2 | 两次 `calculate_conversion_rate` 与一次 `group_by_analysis` 并行 | 整体从 840 / 10,000 降至 460 / 10,000。新访客从 2% 升至 3%，老访客从 10% 升至 11% |
| 3 | `decompose_metrics` | 按 6 月构成代入 7 月组内表现得到 9.4%。组内变化 +1.0、构成变化 −4.8，合计 −3.8 个百分点 |
| 4 | 基于结果回答 | 新访客自身表现有改善。现有数据无法证明投放、渠道等业务原因 |

[工具定义](../backend/app/tools/data_tools.py)限制了操作范围，模型选择动作。程序用精确分数判断方向，单独复算各月合计和构成项，最后才舍入显示。任务不能指定表外文件、任意 SQL 或 Python。输入应为授权的小型电商汇总表，每个访问最多转化一次，且各组互斥。

## 一轮如何执行

1. [Agent](../backend/app/runtime/agent.py) 为每次运行创建新的 ID、消息列表、时间预算和证据列表。并发运行互不共享对话。
2. [策略](../backend/app/runtime/policy.py)从注册表选择允许的只读工具。模型只能提交函数名与参数。执行器再检查一次权限，即使模型猜中隐藏工具名也不能调用。
3. [消息解析](../backend/app/runtime/messages.py)先验证整批函数调用的结构和 ID。重复 ID、截断回复会中止执行。参数错误按单个工具返回，模型下一轮可以修正。
4. [执行器](../backend/app/runtime/executor.py)用 TaskGroup 管理一批任务，信号量限制并发。所有工具只读，依赖上一轮计算的动作需要等待结果回填。运行事件记录真实完成顺序，回填消息保持原始调用顺序并关联 `tool_call_id`。
5. 模型不再提出调用时，已有成功的分析证据才能交付回答。只有表结构或错误结果时，不采纳无依据的数字。程序只验证计算结果，尚未逐句核查模型最终生成的文字。

这个设计借鉴 Pi 的 [runLoop](https://github.com/earendil-works/pi/blob/94a7f805321d14ee61412d13f5d990d988c39d08/packages/agent/src/agent-loop.ts#L172) 与[并行执行逻辑](https://github.com/earendil-works/pi/blob/94a7f805321d14ee61412d13f5d990d988c39d08/packages/agent/src/agent-loop.ts#L592)。第一阶段直接使用 Python，第三阶段通过 LangGraph 节点复用了模型调用、注册表和执行器。

## 事件和停止条件

`await agent.run(question, on_event=callback)` 返回含运行 ID、回答、终态、轮次、调用次数和成功计算证据的 `RunResult`。`async for event in agent.stream(question)` 可异步消费同一执行过程，提前停止消费时用 `aclose()` 关闭事件流。命令行的 `--jsonl` 按行输出同一事件流，包含按时间片合并后的 `model.delta` 增量；增量为合并块而不是逐 token 落库，但保留生成顺序。

| 终态事件 | 退出码 | 含义 |
|---|---:|---|
| `run.completed` | 0 | 已取得计算证据，模型给出答案 |
| `run.failed` | 1 | 模型调用、协议出错或没有计算证据 |
| `run.needs_input` | 2 | 需补字段或确认口径，当前任务结束，补齐后重新运行 |
| `run.stopped` | 3 | 轮次、时间、调用次数超限，或连续两轮请求相同批次 |
| `run.cancelled` | 130 | 命令行中断正在运行的任务 |

每项事件含 `run_id`、`seq`、`turn`、`elapsed_ms`、`kind`、`data`。不记录模型内部思考和原始异常信息。公开事件仍会包含业务摘要和答案，分享前需自行检查数据范围。命令行参数错误、文件读取或 CSV 校验失败会在进入循环前退出，退出码也是 2，此时没有运行事件。

默认限制见 [budget.py](../backend/app/runtime/budget.py)。单次最多 8 轮模型请求、12 个工具请求、3 个并发工具，模型单轮输出上限 1536 个 token。工具超时 10 秒，总运行时间 120 秒。单项工具回填超过 12,000 字符时请求缩小查询。次数统计包含被拒绝的单项请求，整批超限则整批不执行。总时限从进入循环开始，线程中已经开始的同步计算可能继续到结束。当前未提供操作系统级沙箱或强制终止 DuckDB 工作线程的能力。

## 可用于面试的三个实验

- **模型真的在选工具吗？** 对比只问 7 月转化率与询问变化原因的事件。两次输入同一张表，前者无需分解。用同方向样例对照，见[数据场景测试](../backend/tests/test_data_agent.py)。
- **并发结果能否错配？** 让第二个工具先完成。检查事件里的完成顺序与下一轮模型收到的调用 ID。参见[运行时测试](../backend/tests/test_runtime.py)。
- **模型重复调用怎么办？** 试用 `--max-calls 1` 观察超限停止。同一次运行中按工具名和规范化参数复用结果。整批都已执行且无法重试时提前停止。允许安全重试的超时最多再执行一次，当前 DuckDB 查询超时后不重复启动。
