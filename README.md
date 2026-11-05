# InsightAgent · 自主数据分析与深度研究

用户想知道，为什么新老访客的转化率都提高了，整体转化率却从 8.4% 降到 4.6%。InsightAgent 将从原始记录复算指标，根据新发现追加分析，并让报告中的每个数字都能追溯到计算依据。

**当前进度** 已有本地分析模块、对话与检索模型客户端、合成数据和自动化测试。暂未实现自然语言规划、LangGraph 任务执行、断点恢复、研究工具和交互界面。下图是目标设计。

[开发计划与验收场景](docs/roadmap.md) · [可放大架构图](docs/insightagent-architecture.svg) · [分析模块](backend/app/tools/analysis.py) · [回归测试](backend/tests/test_analysis.py)

![InsightAgent 目标架构](docs/insightagent-architecture.png)

## 在本地验证

在仓库根目录打开终端。项目使用 Python 3.15 和 uv，依赖由 `uv.lock` 锁定。首次同步可能需要联网下载依赖。以下用例不需要模型密钥。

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
| [backend/tests](backend/tests) | 后端回归测试 |
| [backend/app/models](backend/app/models) | 对话、工具调用请求、向量生成和重排序，以及可选的连通性检查 |
| [backend/app](backend/app) 中的其余包 | 已预留 API、运行时、规划、MCP、记忆、上下文、研究和检索位置 |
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
