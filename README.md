# InsightAgent · 自主数据分析与深度研究

为什么新老访客的转化率都提高了，整体转化率却从 8.4% 降到 4.6%？InsightAgent 读取本地汇总表，让对话模型按需选择分析工具。工具用 DuckDB 计算指标，模型根据返回结果继续调查或给出回答。

**当前进度** 已实现基于 LangGraph 的单图调度、结构化任务规划、四个只读工具、补查与双层核验。可以[暂停并恢复原任务](#断点恢复)，或[开始同一会话的下一问](#会话追问)。支持[用量统计](#查看模型用量)和[执行追踪](#查看执行耗时)。当前支持本地转化率汇总表，通用分析、公开资料研究和前端仍在计划中。

[运行时设计与面试问题](docs/runtime-v1.md) · [第二阶段源码审查](docs/runtime-audit.md) · [开发计划](docs/roadmap.md) · [可放大架构图](docs/insightagent-architecture.svg) · [分析模块](backend/app/tools/analysis.py)

## 运行分析

在仓库根目录打开 PowerShell。首次使用请按下方“模型服务”配置本机桥接，再执行以下命令。选择任意一条提问即可，每次都启动独立任务。

```powershell
Set-Location backend
uv sync --locked
uv run --locked python -X utf8 -m app --csv ../examples/segments.csv "只查 7 月整体转化率，给出分子和分母"
uv run --locked python -X utf8 -m app --csv ../examples/segments.csv "为什么 7 月整体转化率比 6 月低？是新访客表现变差了吗？"
uv run --locked python -X utf8 -m app --csv ../examples/missing_visits.csv "7 月整体转化率是多少？"
```

前两条应看到工具事件和最终回答。第三条应请求补充 `visits` 并以退出码 2 结束，补齐后可用完整 CSV 重新运行。加 `--jsonl` 可逐行读取事件。只处理有权使用的小型本地表，输入表头为 `month,visitor_type,visits,conversions`。问题、汇总数值和分组标签会随对话经桥接发送给模型，原始文件路径和完整 CSV 不作为工具参数发送。

在 `backend` 目录执行 `uv run --locked python -X utf8 ../evals/check_agent.py` 可一次验收 12 道题，覆盖上述三类场景、否定与排除表达、枚举和连续月份、定量分解。这会真实调用对话模型，消耗额度。评测核对本组合成样例的月份、分子分母、分组趋势、带符号的贡献项、工具路径和计划完成状态。

## 计划如何修订

[规划模型](backend/app/planner/conversion.py)确定目标，[步骤生成器](backend/app/planner/steps.py)根据当前转化率场景的依赖规则拆分任务。执行模型选择工具，运行时检查授权和步骤依赖。任务分解和更新步骤状态不额外请求模型。

以“为什么 7 月整体转化率比 6 月低”为例，执行过程可能如下。

| 时机 | 可执行 | 等待 | 完成 |
|---|---|---|---|
| 第 1 版计划 | 总体、分组 | 报告核验 | 无 |
| 分组数据出现趋势反转，生成第 2 版 | 贡献分解 | 报告核验 | 总体、分组 |
| 取得两期贡献数据 | 报告核验 | 无 | 总体、分组、贡献分解 |

分组工具会复算两期总体，因此一次查询就可能完成两个步骤。若用户明确要求分解，计划从第一版就包含分解步骤，前置数据未齐时该步骤被阻止。若只是询问变化原因且未发现反转，计划可直接进入核验。开放探索可根据审查意见逐步增加分组和分解。纯规则模式下开放探索采用归因路径。

使用 `--jsonl` 查看 `plan.created`、`plan.updated`、`plan.revised`、`plan.completed`。每项的 `steps[].depends_on` 是前置步骤 ID，`steps[].evidence_ids` 是本次计算的证据序号，`status` 表示可执行、等待或完成。见[计划回归用例](backend/tests/test_steps.py)。

## 转化率报告核验

输入缺字段时直接请求补充，避免发送无效的模型请求。字段完整时，[规划节点](backend/app/planner/conversion.py)先调用一次模型，用问题、历史和可用月份确定分析类型及目标月份。程序核对明确日期与数据范围。模型据此选择工具，工具多查的数据不会自动扩大交付范围。

默认 `--verification hybrid`，分两步核验。使用 `--verification rules` 只跳过第二步的模型审查，仍需要模型规划和执行。

1. [Python 规则](backend/app/tools/verification.py)检查本次计算证据。查询要覆盖指定月份，转化归因要有两期分组对比。明确询问贡献或归因中出现趋势反转时，还要有相同月份的构成分解。用工具字段生成候选报告。
2. [模型审查](backend/app/tools/semantic.py)单独调用当前对话模型，发送原问题、受限历史问答、候选报告和与报告对应的汇总数据。审查请求没有工具权限。模型检查月份指代、问题覆盖和因果边界，只能返回预设判定和证据编号。通过时，程序核对编号后交付原候选报告，审查模型无法改写数字。

例如，只有 7 月整体转化率时，无法判断新访客是否拖累整体。核验器可要求补查分组，再次审查更新后的报告。如果问题要求证明投放因果，当前汇总表无法提供这类证据，应请求补充信息。审查与执行使用同一个模型，判断仍可能出错。

规划、执行和审查共享默认 8 轮模型请求、12 次工具请求和 120 秒运行时间。缺少证据时，`plan.revised` 记录修订版本、补查原因和依赖的本次证据序号。先用已有证据重建候选，能满足新要求则直接复审。已用完工具次数也可以复用已有证据，审查请求仍占模型轮次。通过事件中的 `fact_sources` 按报告事实列出对应的计算证据序号，从 1 开始。无证据时以 `no_evidence` 结束。退回后缺口仍未解决或重复提交同一份报告时以 `insufficient_evidence` 结束。审查服务失败、判定格式非法、引用编号不符或预算不足，均不会自动退回规则模式交付。只有成功交付的问答会写入可选会话。

## 查看模型用量

命令行显示每轮输入和输出 Token，以及本次运行的已知合计。`--jsonl` 的 `model.usage` 事件只包含服务返回的有效计数，按 `run_id` 和 `turn` 关联。终态事件的 `data.usage` 和 Python 的 `RunResult.usage` 提供相同的汇总字段。

`reported_turns` 和 `missing_turns` 分别表示有计数和缺失的请求数。缺失时只统计已知部分，全部缺失时数量为 `null`。截断响应若附有用量仍计入。当前只统计对话服务，未折算实际费用。模型和轮次事件中的 `data.stage` 区分规划（`planner`）、执行（`agent`）和审查（`verifier`），总计已包含三者。

## 查看执行耗时

在 `backend` 下执行 `uv run --locked python -X utf8 -m app --trace july.trace.jsonl --csv ../examples/segments.csv "只查 7 月整体转化率"`。指定新文件名，已有文件不会被覆盖。可以同时使用 `--jsonl` 输出包含业务信息的完整公开事件。

追踪文件每行是一条指标事件，省略问题、回答、参数、工具摘要、会话名和模型返回的调用 ID。按 `run_id`、`turn` 和本轮的 `tool_index` 定位调用。模型和已启动的工具在结束时记录 `duration_ms`，工具另记等待并发名额的 `queue_ms` 与成功结果的 `result_chars`。总耗时取最后一条事件的 `elapsed_ms`，并行操作耗时可能重叠。

## 断点恢复

在 `backend` 下执行。第一条使用缺少访问量的样例，预期退出码为 2。第二条启动新进程，自动沿用第一条的运行 ID，并换用完整表。

```powershell
$events = uv run --locked python -X utf8 -m app --jsonl --checkpoint --csv ../examples/missing_visits.csv "只查七月整体转化率" | ForEach-Object { ConvertFrom-Json -InputObject $_ }
$runId = $events[0].run_id
uv run --locked python -X utf8 -m app --resume $runId --csv ../examples/segments.csv
```

预期得到 `2026-07 整体转化率 4.6%（460 / 10000）`。再执行最后一行会读取原结果，观察 `checkpoint.replayed`。如果任务等待澄清，可在恢复命令末尾附上补充说明。恢复时使用原会话名及核验方式，保留原任务的已用轮次、工具次数、Token 和时间预算。等待用户的时间不计入计算。

- 恢复时的补充文字作为最新问题，之前的问题及澄清提示放入历史。模型在同一数据版本下会区分替换、追加、移除和保留月份，程序检查新旧目标是否一致。例如表中只有 6、7 月，首次问“只查 8 月”后，取该暂停任务自己的运行 ID，可以用 `--resume $runId --csv ../examples/segments.csv "说错了，改查7月"` 更正。重复提交同一确认会读取上次结果。
- SQLite 的 `run_events` 表在节点外记录轮次、用量、已用时间和事件序号。请求发出前占用轮次，收到用量后立即记账。请求失败也不会退回轮次。未收到服务用量的轮次保持未知。此前没有用量记录的旧检查点不能直接恢复，需要新开运行。
- [调度图](backend/app/runtime/loop.py)将规划、决策、工具执行、核验、修订和等待输入拆成独立节点。暂停前已经落盘的同版本证据可以复用。当前所有计算依赖一份 CSV，更换文件后原表相关的证据和工具缓存全部失效。
- [检查点](backend/app/runtime/checkpoint.py)默认关闭。开启后，仓库的 `.insightagent/checkpoints/` 按运行 ID 明文保存问题、消息、工具参数及结果、报告、数据指纹和预算。只在可信本机使用。该目录被 Git 忽略，和只存性能指标的 Trace 分开。
- 同一运行只允许一个进程推进。成功结果重新读取时不会再次调用模型，命名会话对完全相同的提交只写一次。如果进程在外部请求已发出、节点尚未落盘时退出，恢复可能重复该请求，产生额外用量。

## 会话追问

在 `backend` 目录执行以下两条命令。指定同一个 `--session` 名称即可跨进程继续。省略这个选项时，程序独立运行，不读写会话库。

```powershell
uv run --locked python -X utf8 -m app --session 经营分析 --csv ../examples/segments.csv "只查 2026 年 7 月的整体转化率，附分子和分母。"
uv run --locked python -X utf8 -m app --session 经营分析 --csv ../examples/segments.csv "那上个月同一指标呢？也要分子和分母。"
```

首次应得到 7 月的 460 / 10,000，第二次应重新查询 6 月，得到 840 / 10,000。每次都有新的运行 ID 和独立的证据、预算。加 `--jsonl` 后可查看 `session.loaded` 事件中的会话名、先前成功问答总数 `revision` 和本次载入组数 `history_pairs`。

- **保存范围** 成功后在仓库的 `.insightagent/sessions.sqlite3` 明文保存会话名、问题、最终回答、运行 ID、数据指纹和问答序号。该目录已被 Git 忽略。会话库不保存工具调用原文或模型内部推理。
- **追问范围** 默认最多发送最近 4 组完整问答，合计不超过 6000 个字符。超出部分保留在本地。若最近一组就超限，只从已核验报告中保留指标和月份，提取失败则请求用户明确问题。
- **数据变化** 会话首次成功后绑定 CSV 的 SHA-256。即使文件名相同，内容变化也会在调用模型前停止。分析新数据时请换一个会话名。两个追问基于同一版本同时提交时只保存先完成写入的一次，另一次会提示重新提交。

![InsightAgent 目标架构](docs/insightagent-architecture.png)

## 在本地验证

从仓库根目录开始。项目使用 Python 3.15 和 uv，依赖由 `uv.lock` 锁定。首次同步可能需要联网下载依赖。以下用例不需要模型密钥。

```powershell
Set-Location backend
uv sync --locked
uv run --locked python -X utf8 -m unittest discover -s tests -v
uv run --locked python -X utf8 ../evals/check_examples.py
uv run --locked python -X utf8 ../evals/audit_runtime.py
```

测试直接调用 DuckDB 分析模块。[独立复算脚本](evals/check_examples.py)使用 Python 标准库计算参考答案，供核对聚合与分解结果。以上验证不涉及在线模型。

| 样例 | 核验目标 |
|---|---|
| [电商转化](examples/segments.csv) | 7 月整体转化率为 460 / 10,000。固定 6 月权重计算得到 9.4%，组内变化贡献 +1.0 个百分点，构成贡献 −4.8 个百分点 |
| [四个月的汇总表](examples/month_range.csv) | 逐月查 6 月至 8 月，必须包含 7 月，不带出 9 月 |
| [删除访问量](examples/missing_visits.csv) | 缺失 `visits` 时返回字段缺口，不猜测分母 |

## 目录与职责

| 目录 | 用途 |
|---|---|
| [backend/app/tools](backend/app/tools) | 已实现的表格校验、汇总、趋势反转识别和构成分解 |
| [backend/app/runtime](backend/app/runtime) | 模型循环、工具执行、事件、权限、状态与预算 |
| [backend/app/memory](backend/app/memory) 和 [backend/app/context](backend/app/context) | 持久化成功问答，按上下文预算选择近期完整问答 |
| [backend/tests](backend/tests) | 后端回归测试 |
| [backend/app/models](backend/app/models) | 对话、工具调用请求、向量生成和重排序，以及可选的连通性检查 |
| [backend/app/planner](backend/app/planner) | 解析和校验结构化任务范围 |
| [backend/app](backend/app) 中的其余包 | 已预留 API、MCP、研究和检索位置 |
| [examples](examples) 与 [evals](evals) | 合成输入和独立复算，避免将参考答案传给模型 |
| [frontend](frontend) 与 [skills](skills) | 预留的界面和任务技能目录 |
| [docs](docs) | 架构和开发计划 |

## 模型服务

[异步客户端](backend/app/models/client.py)从环境变量或 `backend/.env` 读取配置，环境变量优先。首次在新电脑上使用时，复制[配置模板](backend/.env.example)到 `backend/.env`，仅在本地填写密钥。已配置的电脑无需覆盖。三个接口按需调用，运行离线测试不需要任何凭据。

| 功能 | 默认模型 | 凭据 |
|---|---|---|
| 对话与工具选择 | `deepseek-v4.1-flash` | 本机 WorkBuddy 桥接，每次调用时读取 `LLM_API_KEY_FILE` 指向的本地令牌 |
| [生成向量](https://docs.siliconflow.cn/docs/api/embeddings-post) | `Qwen/Qwen3-Embedding-0.6B` | 硅基流动 `SILICONFLOW_API_KEY` |
| [文档重排序](https://docs.siliconflow.cn/docs/api/rerank-post) | `BAAI/bge-reranker-v2-m3` | 同一把硅基流动密钥 |

开发阶段使用原检索组合，向量默认维度为 1024。完整流程开发完成后，再按[检索模型对照计划](docs/roadmap.md#检索模型对照计划)评估升级。

本机桥接如果尚未运行，在单独的 PowerShell 窗口启动，保留窗口运行。

```powershell
Set-Location "$env:USERPROFILE\workbuddy-to-dsh"
node .\dashboard\server.mjs
```

桥接使用 `http://127.0.0.1:8790/v1`，硅基流动使用 `https://api.siliconflow.cn/v1`。客户端限定了这两个服务地址。调整对话模型时，将 `LLM_MODEL` 改为桥接已经启用的模型标识，不会自动切换模型。

在 `backend` 目录按需运行以下命令。检查会发送少量固定的合成文本，可能消耗服务额度。选择 `chat` 只验证模型能否给出正确的工具名和月份参数，不执行工具。选择 `all` 也会验证向量生成和重排序。

```powershell
uv run --locked python -X utf8 -m app.models.check chat
uv run --locked python -X utf8 -m app.models.check all
```
