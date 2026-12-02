# Olist 多表分析与十题验收

默认示例为[自主调查销售降幅](sales-investigation.md)。工作台展示月度对比图和计算证据，调查按数据覆盖与涨跌方向决定是否继续查询。下文的十道独立题目继续使用普通多表模式。

## 月度调查

选择工作台的“Olist 电商多表”，可以调查商品额下降、物流延迟率、指定天数的复购率、次月留存率和差评订单率。先核实用户说的涨跌是否存在，再决定要查哪些分组。[竞争假设核验与新问题评测](investigation-evaluation.md)列出示例和边界。其他指标、筛选范围和时间粒度交给普通 SQL 分析或请求澄清。

销售额、物流延迟率和差评率的月度调查会对照原表与入选订单的下单天数。出现空日时，系统用相同的截止日复算，并再向前一天检查。若方向改变或共同窗口没有可比样本，系统保留已观察到的结果并暂停归因。没有下单记录的日期无法直接判定为零成交。有真实明细且金额为零的订单按零计算。详见[销售调查实例](sales-investigation.md)。

| 2018 年公开数据 | 比较期 → 调查期 | 统计口径 |
|---|---|---|
| 8 月物流延迟率 | 208 / 6,156 → 393 / 6,351 | 按下单月统计已签收且两日期齐全的订单。实际送达日比预计日晚才算延迟 |
| 3 月首购买家 90 天复购率 | 163 / 6,288 → 115 / 6,774 | 首笔已签收订单下单后，90 天内再次下单且签收。排除同一时刻，包含第 90 天的同一时刻 |
| 5 月首购买家次月留存率 | 39 / 6,582 → 34 / 6,506 | 首购后的下一个自然月有已签收订单的买家占比 |
| 4 月差评订单率 | 1,472 / 6,948 → 797 / 6,752 | 已签收且有有效评分的订单，每单最低评分为 1 或 2 星时计为差评 |

复购和留存先在完整签收历史中按 `customer_unique_id` 找到每位买家的首单，再筛首购月份。并列首单按订单号选定归属州和件数。数据截止日取已签收订单中最晚的下单日，复购要求截止日达到首购月下一月首日加指定的观察天数，留存要求达到首购月后第二个月的首日。复购窗口支持 1 至 365 天，建议用阿拉伯数字明确填写。这是保守的观察期检查，无法保证历史记录没有缺漏。7 月首购买家在这份数据中无法观察完整的 8 月，系统会提示换一个月份。

按照[比率调查实现](../backend/app/olist/rates.py)，先保持各组基期比率不变，替换各组样本占比，再替换组内比率。仅出现在一期的组把差异计入构成变化。8 月物流延迟率上升 2.809 个百分点，其中州构成变化贡献 −0.091 个百分点，组内延迟率变化贡献 +2.900 个百分点。两项方向相反时，默认再按件数检查。每个维度都要核对两期分子和分母，各维度不能相加。结果只能说明差异分布，无法证明承运商或营销活动造成了变化。

## 连续追问与复现

在 `backend` 目录执行以下命令。首次调查和报告审查会调用已配置的模型。

```powershell
uv run --locked python -X utf8 -m app --mode olist --session 商品额调查 "为什么 2018 年 7 月的销售额比两个月前下降了？"
uv run --locked python -X utf8 -m app --mode olist --session 商品额调查 "那 6 月呢？"
uv run --locked python -X utf8 -m app --mode olist --session 商品额调查 "那 5 月呢？"
```

三轮依次比较 7 月与 5 月、6 月与 4 月、5 月与 3 月。第三轮实际增长 24,188.44 雷亚尔，因此只做一次查询。未指定基准时默认上个月，环比和同比分别回推 1 个月和 12 个月。单独追问“改成和 4 月比”会保留目标月，替换比较基准。

[会话库](../backend/app/memory/session.py)把已核验的调查目标与成功问答一起提交。普通追问继承最近一次成功记录的范围，切换到普通查询并成功交付后会清除活动调查范围。暂停任务继续用原有检查点恢复。

在同一会话内可以这样追问。

- “换成按买家州看”保留指标和比较范围，清除上个维度的假设。
- “那剔除贡献最大的州后，趋势还成立吗？”会重新查询分组、剔除重点组并复核剩余样本。仅适用于比率调查。
- 切换话题后说“沿用之前的物流调查，改成 6 月”，系统会找回该会话、同一数据版本下最近一次物流调查的条件。也可指定复购、留存、差评或销售。系统重新查询并独立编号。没有匹配记录时会请用户补充条件。

详细的[计算例子和使用边界](investigation-evaluation.md#剔除贡献最大的组后趋势还成立吗)包含分母变化和跨话题恢复的例子。

[八道月度回归题](../evals/check_monthly.py)把历史窗口缩到一组问答，核对月份、原始统计量、错误前提和观察期。以下第一条使用模拟的模型回复和真实订单库，第二条会消耗模型额度。两种模式本次均通过 8 题，其中 1 题应当请求澄清。小样本仅用于回归检查。

```powershell
uv run --locked python -X utf8 ../evals/check_monthly.py
uv run --locked python -X utf8 ../evals/check_monthly.py --live
```

设计参考了 [Duckling 的中文时间规则](https://github.com/facebook/duckling/blob/main/Duckling/Time/ZH/Rules.hs)和 [LangChain 的会话状态](https://docs.langchain.com/oss/python/langchain/short-term-memory)。这里以数据中的目标月为锚点，继续使用本地 SQLite。[BigQuery 贡献分析](https://docs.cloud.google.com/bigquery/docs/contribution-analysis)提供了按分组比较比率的方法，[Amplitude 的留存计算](https://amplitude.com/docs/analytics/charts/retention-analysis/retention-analysis-calculation)说明观察时间对分母的影响。项目只实现上文列出的分组和时间窗口，不依赖这些外部服务。

以 2018 年的交易为例。如果已签收订单变多了，不含运费的商品销售额一定会增加吗？先在工作台选择“Olist 电商多表”，运行“销售额变化”，再追问“哪三个品类的销售额下降金额最大，按 8 月减 7 月给出差值”。每次都会重新查询。展开证据可以查看对应的 SQL、表名、列名和结果行。

## 从公开数据建立本地快照

数据来自 Olist 在 Kaggle 发布的 [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce)。发布页标注 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)。本项目用于本地学习，以下数值是基于原表计算的统计结果。压缩包和分析库保存在 Git 忽略的目录，仓库不分发订单明细。导入仅保留需要的列，跳过评价正文和地理定位表，金额转为整数分，派生一张每单一行的汇总表。

以下命令在仓库根目录执行。已有原始压缩包时跳过下载，将本地路径作为 `app.olist.prepare` 的位置参数。导入不会请求模型，不影响普通上传的文件大小限制。重新导入成功后替换本机 Olist 快照。

```powershell
New-Item -ItemType Directory -Force -Path .insightagent/evals | Out-Null
Invoke-WebRequest -Uri 'https://api.kaggle.com/v1/datasets/download/olistbr/brazilian-ecommerce' -OutFile .insightagent/olist-public.zip
Set-Location backend
uv run --locked python -X utf8 -m app.olist.prepare
uv run --locked python -X utf8 ../evals/check_olist.py
uv run --locked python -X utf8 -m app.api
```

在 [本机工作台](http://127.0.0.1:8000/) 可以预览数据字典、编辑问题或发起追问。真实分析需要配置[模型服务](../README.md#模型服务)，会发送问题、近期对话、字段描述、模型写出的 SQL 及查询结果，查询结果可能含原表值。SQL 与结果也会进入本地历史或导出的 JSON。

在 `backend` 目录运行以下命令会使用模型额度。加 `--verification rules` 可跳过独立模型审查，只检查是否有可交付的查询结果。对照实验需要使用不同的会话名。

```powershell
uv run --locked python -X utf8 -m app --mode olist --session example-olist "查全期同时有多件商品和多笔支付的订单，给出订单数及实际支付总额，单位雷亚尔。"
uv run --locked python -X utf8 -m app --mode olist --session example-olist "只看已签收的呢？"
uv run --locked python -X utf8 ../evals/check_olist.py --live --out "../.insightagent/evals/olist-$(Get-Date -Format yyyyMMdd-HHmmss).json"
```

## 为什么有一张额外的表

一单买两件商品，用信用卡和优惠券付两笔。按订单号把两张明细表直接关联会得到四行，每笔付款都被算两次。实际数据有 275 单同时满足多件、多笔，直接关联会把 66,851.12 雷亚尔计成 166,754.47 雷亚尔，虚增 99,903.35 雷亚尔。

[导入程序](../backend/app/olist/prepare.py)从压缩包读取固定文件名，逐行校验，临时文件建库成功后再替换正式库。[数据字典](../backend/app/olist/catalog.py)中的 `order_totals` 先分别汇总商品和支付，随后以订单为主表左关联。缺少明细时保留 NULL。按商品品类分析仍使用商品明细，不能把整单支付额平摊给每件商品。

| 数据表 | 行数 | 每行的含义 |
|---|---:|---|
| orders | 99,441 | 一笔订单，按 order_status 判断签收 |
| order_items | 112,650 | 一件商品，金额和运费单独存储 |
| payments | 103,886 | 一笔支付，分期期数和支付笔数分别统计 |
| reviews | 99,224 | 一条评价，同一订单可能有多条 |
| customers | 99,441 | 一个 customer_id，跨订单按 customer_unique_id 识别买家 |
| products | 32,951 | 一种商品，保留原始葡萄牙语品类 |
| sellers | 3,095 | 一个卖家，保留所在州 |
| order_totals | 99,441 | 一笔订单对应的件数、商品金额、运费、支付笔数和支付金额 |

## 计算与核验

1. [工作台](../backend/app/api/server.py)仅在本地分析库可用时列出入口。用户不能通过 API 传数据库路径。现有单表模式和固定 DuckDB 计算继续独立使用。
2. [Agent](../backend/app/olist/agent.py)通过 `inspect_tables` 了解表结构、粒度和关联键。模型可以多次调用 `execute_sql`，口径不清时调用 `clarify_analysis`。模型生成查询和审查查询时使用同一份指标说明。
3. [查询执行器](../backend/app/olist/reader.py)在独立子进程内以只读方式打开固定的 SQLite 数据库，核对版本后使用表和函数白名单。通过授权回调限制操作，限定 SQL 长度、表达式深度、SQLite 堆和时间。进度检查约 5 秒中断，父进程 6 秒超时。超过 30 行或 12 列的结果被拒绝，不静默截断。这些限制用于本机公开数据练习，未提供面向不可信租户的隔离环境。
4. 普通多表报告按最后一次成功查询返回的列值生成。前序探索保留在证据中，必要时审查模型可以要求改写 SQL。查询成功无法证明业务口径正确，模型审查也会误判。普通模式要求多个结果时需合并到最后一个结果集。销售降幅调查则逐步核对各项证据。当前不支持跨库任意连接或自动因果推断。
5. 原包内容、字段和汇总 SQL 共同标记数据版本。重新导入不同数据后，旧任务使用的快照会失效。请勿手改生成的数据库。

## 十个可复核的问题

[工作台题目](../backend/app/olist/questions.py)、[参考 SQL](../evals/olist_sql.py)和[冻结结果集](../evals/check_olist.py)分别维护。参考查询只使用七张原表，未依赖派生汇总表。以下金额均为巴西雷亚尔。该次原始压缩包的 SHA-256 为 `967e41e04fc306fe604e2a693f488995a8b41e5047418f8a5c8e4abd6deca784`。

| 题号 | 需要解决的业务问题 | 参考结果摘要 |
|---|---|---|
| sales | 7 月到 8 月，订单增长时销售额为什么下降 | 6,159 → 6,351 单，商品额 867,953.46 → 838,576.64，客单价 140.92 → 132.04 |
| drivers | 哪三个品类的商品销售额减少最多 | relogios_presentes 减少 25,397.73，ferramentas_jardim 减少 9,325.18，telefonia_fixa 减少 6,595.22 |
| returns | 8 月新买家和老买家分别贡献多少 | 新买家 6,144 人，820,059.08。老买家 166 人，18,517.56 |
| repurchase | 一季度首购买家中多少人在 90 天内复购 | 408 / 19,904，复购率 2.05% |
| delay | 迟到和未迟到的订单差评率有何区别 | 迟到 62.47%，未迟到 9.31%。仅描述关联 |
| regions | 至少 1,000 单的州中，迟到率最高的三个州 | CE 13.76%，BA 12.16%，RJ 12.11% |
| shipping | 跨州与同州的总运费占商品额比例 | 跨州 18.29%，同州 12.97% |
| fanout | 多件多笔时直接关联会多算多少支付额 | 275 单，实际 66,851.12，错误汇总 166,754.47 |
| balance | 每单付款是否与商品及运费相符 | 两侧齐全的已签收订单 96,477 单，569 单不一致，绝对差额合计 3,233.00 |
| installments | 仅一笔信用卡支付的订单分期有何差别 | 一次付清 23,113 单，均额 100.37。多期 48,728 单，均额 195.89。排除 0 期 |

销售额与客单价使用未四舍五入的原始金额计算。三个下降最多的品类合计降幅可以超过全站净降幅，其他品类的增长抵消了其中一部分。现有订单数据不足以证明广告投放、客户意愿或定价调整是原因。

## 评测结果如何理解

默认模式只运行参考 SQL，与冻结答案逐行核对。`--live` 每题启动独立会话，只提供问题和列序要求。判分以最后一次查询的完整结果集为准，按题目要求核对排序，对无顺序的分组题忽略行序。列名不参与比较，数值、分组标签、行数或列序不同均会判错。没有交付结果的任务计为失败。保存的报告包含题号、版本、耗时和最终查询结果，真实模式另有调用次数和模型用量。可多次指定 `--case` 复测同一题。

三轮真实模型开发评测使用同一组题目、同一套答案与 deepseek-v4.1-flash。首轮 7/10，两个错误来自额外的签收日期过滤，一个来自未将比例转为百分数。加入共享口径后第二轮 9/10，混合支付被误纳。补充整单计数和异常期数说明后第三轮 9/10，分期题通过，支付重复计数题因审查返回格式无效停止。工作台中同题有单独的成功记录。以上属于开发回归，无法推断陌生问题通过率。

## 设计参考

- [Microsoft Data Formulator 的检查工具](https://github.com/microsoft/data-formulator/blob/5477f0e236426dc8f74a498ec400414fba7fbc0f/py-src/data_formulator/analyst/tools.py#L46)将查看源表与探索计算分开。这里一次给出小型固定表集合的字段及关联说明，省去逐表请求。
- [OpenAI 内部数据 Agent](https://openai.com/index/inside-our-in-house-data-agent/)使用元数据和标准 SQL 对照评测。这里采用供人工审阅的 SQL 和固定输出，不依赖模型为自己的答案打分。
- [DABstep](https://huggingface.co/blog/dabstep)启发了多源、多步任务设计。这十题使用 Olist 数据，自建的任务成绩与 DABstep 榜单没有可比性。
- [SQLite 的防护建议](https://sqlite.org/security.html)用于选择只读访问、授权回调、查询限制和超时机制。项目沿用已有运行框架，未引入第三方 SQL 代理或托管数据库。
