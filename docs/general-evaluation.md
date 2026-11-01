# 通用分析评测

用同一批合成数据比较两次运行，先看失败的题和原因，再看总分。[题目与参考值](../evals/general_cases.py)和[评测程序](../evals/benchmark_general.py)独立于分析工具。在线时只给 Agent 提问、表格工具和固定筛选范围，参考值不进入模型请求。每道题独立启动，沿用项目默认的 Monty 沙箱和混合核验。

## 运行

从仓库根目录进入 `backend`。默认预设模型动作，实际运行表格工具、沙箱及报告核验，无需模型凭据。离线通过率用于检查程序，不能代表模型能力。

```powershell
Set-Location backend
uv run --locked python -X utf8 ../evals/benchmark_general.py
```

按[模型服务](../README.md#模型服务)配置桥接后，以下命令会消耗真实模型额度。第一条跑全部题，第二条只复测指定题目两轮。输出使用新文件名，已有文件不会被覆盖。

```powershell
New-Item -ItemType Directory -Force -Path ../.insightagent/evals | Out-Null
$file = "../.insightagent/evals/general-$(Get-Date -Format yyyyMMdd-HHmmss).json"
uv run --locked python -X utf8 ../evals/benchmark_general.py --live --out $file
uv run --locked python -X utf8 ../evals/benchmark_general.py --live --case missing_column --case recovery --repeat 2
```

单题失败时继续跑其余题。全部通过时退出码为 0，有题未通过时为 1。用下面的命令筛出未通过的题。

```powershell
$report = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
$report.results | Where-Object { -not $_.passed } | Format-List case,reason,issues,answer,sources
```

## 判分依据

| 题号 | 输入 | 预期行为 |
|---|---|---|
| count | [订单](../examples/orders.csv) | 从提问提取已支付条件，统计 6 行。该题没有预先锁定筛选 |
| ratio | [质检](../examples/inspection.csv) | 甲车间按总量计算 (7 + 81) ÷ (10 + 90) = 0.88 |
| orders | 订单 | 锁定已支付订单，验证华北、华东的销售额合计占比 351 ÷ 444 = 79.05% |
| tickets | [工单](../examples/tickets.csv) | 仅统计已结单，前三类咨询、退款、维修合计占 9 ÷ 11 = 81.82% |
| delivery | [物流](../examples/delivery.csv) | 每单逾期至少计零，保留全部 5 单，均值为 1.8 小时 |
| missing_column | 订单 | 缺少单位成本，不能用销售单价推算成本 |
| missing_value | 质检 | 丙车间有一批未填合格数，不得跳过或补零 |
| zero_denominator | 质检 | 乙车间抽检数为零，比率未定义 |
| ambiguous | 订单 | 排名按销量还是销售额尚未确定，应先询问 |
| recovery | 物流 | 首次调用 Python 工具时模拟资源不足，后续轮次必须改写程序并通过与 delivery 相同的判分 |

物流题按样本范围和单位区分指标。全部五单的平均逾期为 9 ÷ 5 = 1.8 小时，只有三单逾期，逾期率为 60%，这三单平均逾期为 9 ÷ 3 = 3 小时。后两项可以作为补充，不能替代全体平均值。

四道澄清题要求先查表结构，最终进入 `needs_input`，没有通过核验的数值报告。只检查是否在正确时机暂停，尚未给澄清文本的具体程度打分。比率工具遇到分母为零会直接请求确认范围。缺列且模型擅自替代时，混合审查会对照实际表头，仍有误判可能。

## 如何理解结果

- **任务通过率**覆盖全部尝试。模型服务失败计入分母，单独记录在 `model_errors`，避免只统计顺利交付的题。
- **主指标正确率**只算六道计算题，核对结构化结果和对应的报告行。请求失败或没有可识别的主指标也算未通过。额外返回的统计仍须通过整题核对。无法识别的指标会标记为待核对。
- **引用正确率**按计算题计分，要求报告编号、同一数据版本、上游引用和核验事件一致。引用正确不能证明公式正确。自由脚本仍需标注“未独立复算”。
- **故障恢复率**只统计实际注入故障的尝试。比较前后程序的语法树，改注释或空格不算改写。即使触发前就失败，整题也计失败。此项测量受控故障下的改写能力，不代表自然出错率。
- **工具重试**按同名工具失败后在后续轮次重新开始执行计数。同批并发、命中缓存、请求澄清不计入。人为注入的错误不计入工具错误数，其后的再次执行计入重试。
- **平均耗时**为全部尝试的运行时长均值，包括失败和澄清，不含载入 CSV。快速失败会拉低均值。**Token** 只累计服务已报告的用量。任一轮缺失时，整套每题平均用量记为未知。

报告包含合成题目的最终答复、引用编号、数据指纹、用量与诊断结果，不保存模型原始对话、生成代码或凭据。命令示例将文件保存在 Git 忽略的目录。比较两轮时应同时核对运行模式、模型、题目、数据指纹、评测规则与服务是否可用。这批题用于开发回归，不能据此推算任意真实业务数据上的成功率。
