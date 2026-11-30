# Olist 多表分析与十题验收

默认示例为[自主调查销售降幅](sales-investigation.md)。它会核验多条查询，展示计划变化和可切换指标的月度对比图。下文的十道独立题目继续使用普通多表模式。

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
