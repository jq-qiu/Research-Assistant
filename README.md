# InsightAgent · 自主数据分析与深度研究

为什么新老访客的转化率都提高了，整体转化率却从 8.4% 降到 4.6%？InsightAgent 读取本地汇总表，让对话模型按需选择分析工具。工具用 DuckDB 计算指标，模型根据返回结果继续调查或给出回答。

**第一阶段** 已支持命令行提问、原生异步 Agent 循环、四个只读分析工具、实时运行事件和调用预算。目前按轮选择动作。多步计划的持久化、重启恢复、研究工具和前端在后续阶段实现。下图是目标架构。

[运行时设计与面试问题](docs/runtime-v1.md) · [开发计划](docs/roadmap.md) · [可放大架构图](docs/insightagent-architecture.svg) · [分析模块](backend/app/tools/analysis.py)

## 运行第一阶段

在仓库根目录打开 PowerShell。首次使用请按下方“模型服务”配置本机桥接，再执行以下命令。选择任意一条提问即可，每次都启动独立任务。

```powershell
Set-Location backend
uv sync --locked
uv run --locked python -X utf8 -m app --csv ../examples/segments.csv "只查 7 月整体转化率，给出分子和分母"
uv run --locked python -X utf8 -m app --csv ../examples/segments.csv "为什么 7 月整体转化率比 6 月低？是新访客表现变差了吗？"
uv run --locked python -X utf8 -m app --csv ../examples/missing_visits.csv "7 月整体转化率是多少？"
```

前两条应看到工具事件和最终回答。第三条应请求补充 `visits` 并以退出码 2 结束，补齐后可用完整 CSV 重新运行。加 `--jsonl` 可逐行读取事件。只处理有权使用的小型本地表，输入表头为 `month,visitor_type,visits,conversions`。问题、汇总数值和分组标签会随对话经桥接发送给模型，原始文件路径和完整 CSV 不作为工具参数发送。

在 `backend` 目录执行 `uv run --locked python -X utf8 ../evals/check_agent.py` 可一次验收以上三条路径。这会真实调用对话模型，消耗额度。评测只检查关键数字和工具路径，不评定整段解释是否正确。

![InsightAgent 目标架构](docs/insightagent-architecture.png)

## 在本地验证

从仓库根目录开始。项目使用 Python 3.15 和 uv，依赖由 `uv.lock` 锁定。首次同步可能需要联网下载依赖。以下用例不需要模型密钥。

```powershell
Set-Location backend
uv sync --locked
uv run --locked python -X utf8 -m unittest discover -s tests -v
uv run --locked python -X utf8 ../evals/check_examples.py
```

测试直接调用 DuckDB 分析模块。[独立复算脚本](evals/check_examples.py)使用 Python 标准库计算参考答案，供核对聚合与分解结果。以上验证不涉及在线模型。

| 样例 | 核验目标 |
|---|---|
| [电商转化](examples/segments.csv) | 7 月整体转化率为 460 / 10,000。固定 6 月权重计算得到 9.4%，组内变化贡献 +1.0 个百分点，构成贡献 −4.8 个百分点 |
| [删除访问量](examples/missing_visits.csv) | 缺失 `visits` 时返回字段缺口，不猜测分母 |

## 目录与职责

| 目录 | 用途 |
|---|---|
| [backend/app/tools](backend/app/tools) | 已实现的表格校验、汇总、趋势反转识别和构成分解 |
| [backend/app/runtime](backend/app/runtime) | 模型循环、工具执行、事件、权限、状态与预算 |
| [backend/tests](backend/tests) | 后端回归测试 |
| [backend/app/models](backend/app/models) | 对话、工具调用请求、向量生成和重排序，以及可选的连通性检查 |
| [backend/app](backend/app) 中的其余包 | 已预留 API、规划、MCP、记忆、上下文、研究和检索位置 |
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
