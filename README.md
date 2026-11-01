# InsightAgent · 自主数据分析与深度研究

用户想知道，为什么新老访客的转化率都提高了，整体转化率却从 8.4% 降到 4.6%。InsightAgent 将从原始记录复算指标，根据新发现追加分析，并让报告中的每个数字都能追溯到计算依据。

**当前进度** 已有可运行的本地分析模块、合成数据和自动化测试。暂未实现自然语言规划、LangGraph 任务执行、断点恢复、研究工具和交互界面。下图是目标设计。

[开发计划与验收场景](docs/roadmap.md) · [可放大架构图](docs/insightagent-architecture.svg) · [分析模块](spring-kit/insightagent/insightagent/analysis.py) · [回归测试](spring-kit/insightagent/tests/test_analysis.py)

![InsightAgent 目标架构](docs/insightagent-architecture.png)

## 在本地验证

在仓库根目录打开终端。项目使用 Python 3.15 和 uv，依赖由 `uv.lock` 锁定。首次同步可能需要联网下载依赖。以下用例不需要模型密钥。

```powershell
Set-Location spring-kit/insightagent
uv sync --locked
uv run --locked python -X utf8 -m unittest discover -s tests -v
uv run --locked python -X utf8 check_examples.py
```

测试直接调用 DuckDB 分析模块。`check_examples.py` 是独立的标准库复算脚本，输出两组样例的参考答案。两者都不代表在线模型的效果。

| 样例 | 核验目标 |
|---|---|
| [电商转化](spring-kit/insightagent/segments.csv) | 7 月整体转化率为 460 / 10,000。固定 6 月权重计算得到 9.4%，组内变化贡献 +1.0 个百分点，构成贡献 −4.8 个百分点 |
| [删除访问量](spring-kit/insightagent/missing_visits.csv) | 缺失 `visits` 时返回字段缺口，不猜测分母 |
| [日步数记录](spring-kit/insightagent/daily_steps.csv) | 独立脚本对照有记录日均值和缺测补零两种口径，用于后续研究任务 |

## 代码与资料

- [spring-kit/insightagent](spring-kit/insightagent) 是当前 Python 项目。继续开发时在这里运行命令。
- [spring-kit 下的健康样例](spring-kit/README.md) 保留了早期的合成档案、检索和提醒实验，与当前分析模块独立。
- Git 已忽略本地虚拟环境、密钥文件与检查点。用合成样例演示，私人数据另行存放。
