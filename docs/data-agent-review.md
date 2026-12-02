# InsightAgent 架构复盘与复用建议

**先让系统能识别错误答案，再让它自主选择更多调查步骤。** 保留现有执行框架、订单汇总和验证工具。第一轮集中解决三个问题。两期能不能比？多表关联后金额有没有重复计算？报告的结论能否由证据推出？

本次检查基于提交 `4ab44fa` 和 Olist 快照 `51c48f49e8c1`（版本前缀）。数值来自只读复算，规则实验直接调用项目函数，没有请求在线模型。外部实现和测试按下文链接中的提交核对，未运行第三方测试套件，未复制第三方代码或引入依赖。

## 一、四个能复现的问题

### 1. 原表有 31 天，已签收订单只有 29 天

按下单日统计已签收订单，商品额取商品明细价格合计，不含运费。金额单位为巴西雷亚尔。

| 比较范围 | 2018 年 7 月 | 2018 年 8 月 | 8 月相对变化 |
| --- | ---: | ---: | ---: |
| 库内当月全部符合条件的订单 | 867,953.46 | 838,576.64 | −3.38% |
| 两月各取 1 至 29 日 | 785,542.48 | 838,576.64 | +6.75% |
| 两月各取 1 至 28 日 | 756,088.87 | 837,030.60 | +10.71% |

8 月 30 日有 4 单，31 日有 1 单，五单均已取消。最后一笔已签收订单下单于 29 日 15:00:37。原表每天都有记录，签收子集却有两个空日。仅凭这两点，既不能确认源数据有缺失，也不能确认整月数据已齐。

复盘时的汇总查询只检查明细和月份顺序，缺少下单日覆盖信息。第二阶段增加了[下单日覆盖与同期复算](../backend/app/olist/coverage.py)。这份快照仍没有来源声明的最终截止时间或订单状态稳定性保证。当前报告并列展示三行结果，暂停整月归因，不能把 29 日自动当成最后一个完整日。详见[验证步骤](sales-investigation.md#怎样验证)。

### 2. 去重订单数正确，支付总额仍能多算 27.17%

限定 2018 年 7 月下单且已签收的订单。分别查询商品和支付，结果与已有的 [order_totals](../backend/app/olist/catalog.py#L48) 一致。

| 方法 | 去重订单 | 商品额 | 支付额 |
| --- | ---: | ---: | ---: |
| 分别核算，或使用订单汇总表 | 6,159 | 867,953.46 | 1,027,903.86 |
| 商品和支付明细直接关联后求和 | 6,159 | 897,484.91 | 1,307,228.18 |
| 多算金额 | 0 | 29,531.45 | 279,324.32 |

这批订单有 6,963 行商品和 6,370 行支付，直接关联产生 7,199 行。举例说，一笔订单有两行商品、三笔支付，关联后会出现六行。每行商品被算三次，每笔支付被算两次。给订单号去重只修正了订单数。

复盘时，把两条查询的实际结果分别送入普通 SQL 规则核验，两份都返回 `sql_result`。第三阶段加入了[金额检查](../backend/app/olist/amounts.py)。[订单粒度验收](../evals/check_order_grain.py)用独立明细核算七月金额，直接关联求和返回 `repeated_amount`，使用订单汇总表和两边各自汇总都通过。若要求把整单支付分摊到品类，必须先明确分摊规则。

### 3. 两个日期无法完整表达比较意图

输入明确月份，调用[时期解析](../backend/app/olist/periods.py#L123)和[追问逻辑](../backend/app/olist/periods.py#L88)。

| 首轮问题 | 追问 | 复盘时的还原结果 | 建议 |
| --- | --- | --- | --- |
| 8 月环比 | 那 6 月呢 | 6 月比 5 月 | 保留一个月的间隔 |
| 8 月比 7 月 | 那 6 月呢 | 6 月比 7 月，后续顺序检查拒绝 | 比较意图不明确且冲突时，确认是否改成 6 月比 5 月 |
| 以上任一问法 | 那 6 月按买家州看呢 | 结构化追问未命中 | 同时提取目标月和维度，更新后再校验 |

第三阶段已[区分三种比较意图](olist.md#换月时沿用什么)。用户明确说“以后都跟 7 月比”时保留固定基准。只说“8 月比 7 月”时记录本次指定的两个日期，换目标月时先确认比较方式。[暂停恢复测试](../backend/tests/test_comparison.py)通过新建 Agent 实例验证只补充“环比”也能保留此前请求的 6 月和州分组。

### 4. 原评分函数会放过写反的报告

在 `4ab44fa` 版本中，用库内物流汇总和州分组结果，固定正确的调查目标，仅替换交给月度评分函数的模拟报告。7 月为 208/6,156，8 月为 393/6,351。

| 模拟文字 | 当时评分 | 期望 |
| --- | --- | --- |
| 3.379% 升至 6.188%，引用两份证据 | 通过 | 通过 |
| 6.188% 降至 3.379%，引用相同证据 | 通过 | 拒绝 |
| 3.379% 升至 6.188%，漏掉分组引用 | 拒绝 | 拒绝 |

[实际比率报告](../backend/app/olist/rates.py#L108)使用原始计数计算和渲染变化。本实验检验的是评分函数能否独立发现回归。即使结构化结果正确，渲染时把新旧两期写反也应判错。

**后续进展**　[月度评测](../evals/check_monthly.py#L64)现已检查完整报告的实际文字。上述短句仅用于说明旧评分漏洞。新测试保留完整报告和正确证据，逐个修改方向、数值等字段，详见[报告核验方法](investigation-evaluation.md#报告核验方法)。

## 二、外部项目的设计与取舍

### DB-GPT 和 BIRD-Interact，优先借鉴验证方式

**DB-GPT** 的[报告字段核对](https://github.com/eosphoros-ai/DB-GPT/blob/95e9ea01b2e6250d387f4219fdc1f22c9f22f422/packages/dbgpt-app/src/dbgpt_app/openapi/api_v1/tools/report_binding.py#L476-L521)会按执行结果标识和选择条件定位真实值。[一项回归测试](https://github.com/eosphoros-ai/DB-GPT/blob/95e9ea01b2e6250d387f4219fdc1f22c9f22f422/packages/dbgpt-app/src/dbgpt_app/openapi/api_v1/tests/test_report_prose_provenance.py#L84-L94)把证据中的 45–60 写成 45–90，共享一个端点也不能通过。可把已有的 [Review.facts 和 sources](../backend/app/tools/registry.py#L18)细化到“哪次查询、哪个月份、哪一列”。涨跌方向仍须由本项目独立计算。保留文本报告，省去移植 HTML 报告引擎的成本。[MIT 许可](https://github.com/eosphoros-ai/DB-GPT/blob/95e9ea01b2e6250d387f4219fdc1f22c9f22f422/LICENSE)。

**BIRD-Interact** 的[交互环境](https://github.com/bird-bench/BIRD-Interact/blob/a0c1eedf9ed47e735687308311ea3d6cd2f32514/bird_interact_agent/src/envs/user_simulator/us_env_bird_interact.py#L461-L520)允许主动澄清、提交 SQL，首问通过后可切换到追问。[数据库判题](https://github.com/bird-bench/BIRD-Interact/blob/a0c1eedf9ed47e735687308311ea3d6cd2f32514/bird_interact_agent/src/envs/bird_interact_env/sql_env.py#L547-L573)区分任务阶段，另有[交互测试](https://github.com/bird-bench/BIRD-Interact/blob/a0c1eedf9ed47e735687308311ea3d6cd2f32514/BIRD-Interact-ADK/orchestrator/test_harness.py#L72-L113)和[SQLite 评测实现](https://github.com/bird-bench/BIRD-Interact/blob/a0c1eedf9ed47e735687308311ea3d6cd2f32514/mini_interact/knowledge_based/mini_interact_conv/evaluation/single_instance_eval_sqlite.py#L96-L150)。可直接参考双轮题和成功条件，在本地用预设的用户回答测试澄清。先自建只读题，不在应用中执行外部题目提供的测试代码。[代码为 MIT](https://github.com/bird-bench/BIRD-Interact/blob/a0c1eedf9ed47e735687308311ea3d6cd2f32514/LICENSE)，[项目列出的数据集许可为 CC BY-SA 4.0](https://github.com/bird-bench/BIRD-Interact/blob/a0c1eedf9ed47e735687308311ea3d6cd2f32514/README.md#L257-L265)。采用具体题集前还需核对对应数据卡。

### WrenAI 和 MetricFlow，优先借鉴业务建模

**WrenAI** 的[关系样例](https://github.com/Canner/WrenAI/blob/3aa34050e3429cd041b61d37d896c0e49cdf79f4/core/wren-context-loader/tests/fixtures/jaffle-wren/relationships.yml#L1-L7)显式声明关联方向、键和多对一关系。[路径实现](https://github.com/Canner/WrenAI/blob/3aa34050e3429cd041b61d37d896c0e49cdf79f4/core/wren-core/core/src/logical_plan/analyze/relation_chain.rs#L107-L146)和[回归测试](https://github.com/Canner/WrenAI/blob/3aa34050e3429cd041b61d37d896c0e49cdf79f4/core/wren-core-py/tests/test_relationship_identity_regression.py#L107-L146)涉及一对多时使用哪个标识去重，以及关联对象缺失时如何保留源记录。建议给现有表目录补充订单、商品、支付之间的关系和聚合粒度，先限制高风险的重复求和。声明关系后仍需实际对账。主线与[旧版聊天产品](https://github.com/Canner/WrenAI#readme)用途不同。[许可按目录划分](https://github.com/Canner/WrenAI/blob/3aa34050e3429cd041b61d37d896c0e49cdf79f4/LICENSE#L9-L19)，本次看的核心代码为 Apache-2.0，文档为 CC BY 4.0。

**MetricFlow** 在[时间序列关联节点](https://github.com/dbt-labs/metricflow/blob/4dd212bdeac462b70c968410666d0f3ffc815ce8/metricflow/dataflow/nodes/join_to_time_spine.py#L24-L51)区分偏移窗口和按时间粒度对齐，禁止在同一节点同时设置二者。[按月偏移集成测试](https://github.com/dbt-labs/metricflow/blob/4dd212bdeac462b70c968410666d0f3ffc815ce8/tests_metricflow/integration/query_output/test_offset_metrics.py#L208-L233)联合查询本期、一个月前及月度变化。可借鉴它显式保存时间运算的方式，固定基准和对话歧义由本项目处理。[标准使用方式](https://github.com/dbt-labs/metricflow#readme)依赖 dbt 项目及适配器。当前只有五种深度调查指标，先在已有 SQLite 查询上验证语义，暂不迁移完整编译器。[所查版本为 Apache-2.0](https://github.com/dbt-labs/metricflow/blob/4dd212bdeac462b70c968410666d0f3ffc815ce8/LICENSE#L1-L4)。

### SQLGlot 和 Looker，检查明细关联后的金额

[Looker 的对称聚合说明](https://docs.cloud.google.com/looker/docs/best-practices/understanding-symmetric-aggregates)强调主键、关联关系和金额归属。这里已有整单汇总表，优先让模型重查正确的订单粒度，避免自行改写金额表达式。[SQLGlot 的作用域实现](https://github.com/tobymao/sqlglot/blob/main/sqlglot/optimizer/scope.py)和[作用域测试](https://github.com/tobymao/sqlglot/blob/main/tests/test_optimizer.py#L3535-L3592)区分子查询、公共表表达式和当前层引用的表。这使程序可以保留安全的预聚合查询，避免见到两个表名就拒绝。项目通过 [MIT 许可的软件包](https://github.com/tobymao/sqlglot/blob/main/LICENSE)引入 SQLGlot，未引入完整的语义查询服务。别名与已知表粒度能覆盖常见情况，复杂表达式仍须结合实际数据复核。

### dbt-expectations、Vanna 和 PandasAI，按需求局部采用

**dbt-expectations** 先[构建预期日期](https://github.com/metaplane/dbt-expectations/blob/991651f0afa725e32834d0ee51bb0c08f385e418/macros/schema_tests/distributional/expect_row_values_to_have_data_for_every_n_datepart.sql#L13-L53)，再[左关联实际日期并查找空档](https://github.com/metaplane/dbt-expectations/blob/991651f0afa725e32834d0ee51bb0c08f385e418/macros/schema_tests/distributional/expect_row_values_to_have_data_for_every_n_datepart.sql#L112-L129)。[集成测试](https://github.com/metaplane/dbt-expectations/blob/991651f0afa725e32834d0ee51bb0c08f385e418/integration_tests/models/schema_tests/schema.yml#L239-L250)包括明确起止日期和例外日期。要检查月底，预期终点应独立给出，只取库里最后一天会漏掉末尾空档。可在 SQLite 上分别检查原表和已签收子集。[Apache-2.0 许可](https://github.com/metaplane/dbt-expectations/blob/991651f0afa725e32834d0ee51bb0c08f385e418/LICENSE#L1-L4)。

**Vanna** 记录[问题、工具和参数](https://github.com/vanna-ai/vanna/blob/365d0617c1a4567ffee1b19b40c27feb4206bfcf/src/vanna/tools/agent_memory.py#L60-L89)，支持[相似经验搜索](https://github.com/vanna-ai/vanna/blob/365d0617c1a4567ffee1b19b40c27feb4206bfcf/src/vanna/tools/agent_memory.py#L132-L151)，并有[保存、搜索和过滤测试](https://github.com/vanna-ai/vanna/blob/365d0617c1a4567ffee1b19b40c27feb4206bfcf/tests/test_agent_memory.py#L98-L183)。保存工具本身会传入成功标记，本项目只应在独立核验通过后保存经验。保留[会话恢复](../backend/app/memory/session.py#L78)，将来按数据版本和口径复用分析方法，重新取数。该[仓库已归档](https://github.com/vanna-ai/vanna)，不新增运行时依赖。[MIT 许可](https://github.com/vanna-ai/vanna/blob/365d0617c1a4567ffee1b19b40c27feb4206bfcf/LICENSE)。

**PandasAI** 的[执行重试](https://github.com/Sinaptik-AI/pandas-ai/blob/bbbb771d31062d81f6fa19bafb40620d5cbe48f4/pandasai/agent/base.py#L197-L216)会在异常后重新生成代码，并有[重试上限和成功路径测试](https://github.com/Sinaptik-AI/pandas-ai/blob/bbbb771d31062d81f6fa19bafb40620d5cbe48f4/tests/unit_tests/agent/test_agent.py#L269-L320)。适合借鉴错误分类，无法自动发现一条成功执行但多算金额的查询。所查提交的[Python 版本范围](https://github.com/Sinaptik-AI/pandas-ai/blob/bbbb771d31062d81f6fa19bafb40620d5cbe48f4/pyproject.toml#L14-L18)为 `>=3.8,<3.12`，本项目[要求 Python 3.15 及以上](../backend/pyproject.toml#L5)。保留当前沙箱和预算机制。[根许可](https://github.com/Sinaptik-AI/pandas-ai/blob/bbbb771d31062d81f6fa19bafb40620d5cbe48f4/LICENSE#L3-L9)对一般代码采用 MIT Expat，[企业部分另有许可](https://github.com/Sinaptik-AI/pandas-ai/blob/bbbb771d31062d81f6fa19bafb40620d5cbe48f4/ee/LICENSE#L1-L9)。

## 三、下一版的边界与顺序

[OpenAI 数据分析助手的工程复盘](https://openai.com/index/inside-our-in-house-data-agent/)介绍了如何结合数据生产代码理解业务语义，以及如何用独立编写的参考 SQL 持续评测。对本项目最值得采用的一点，是把“必须满足的证据条件”和“下一步选择哪个调查方向”分开。

| 部分 | 处理方式 | 理由 |
| --- | --- | --- |
| [运行循环](../backend/app/runtime/loop.py#L210)、[只读查询](../backend/app/olist/reader.py#L33)、预算、会话、检查点 | 直接复用 | 已能调度任务、保存和恢复证据 |
| [表目录](../backend/app/olist/catalog.py#L48)和[指标目录](../backend/app/olist/semantics.py#L120) | 增加粒度、可用关联、日期字段、观察窗口要求 | 让普通查询和预设调查共享口径 |
| [调查目标](../backend/app/olist/investigation.py#L19)和[追问](../backend/app/olist/investigation.py#L146) | 分开保存比较意图与本轮解析后的年月 | 每次可同时修改时间、分组，统一检查冲突 |
| [销售](../backend/app/olist/sales.py#L89)与[比率调度](../backend/app/olist/rates.py#L82) | 保留已验证的计算函数，逐步开放下一步的选择 | 模型可以提出假设和选择维度，程序负责证据要求和停止条件 |
| 散落在提示词、正则和各模式中的相同约束 | 新旧路径通过相同测试后再删重复分支 | 先确认替代逻辑覆盖，避免同时维护两套不同定义 |

### 每一步怎样验收

1. **先修评分。** 固定原始证据，分别替换时间、数值、单位、分子分母、方向和引用。每个错误版本都要失败。正确的同义表达和合规舍入应通过。参考值由独立 SQL 或小样本手算给出，避免用生成报告的同一函数给自己打分。
2. **验证数据是否够用。** 用已确认零成交、原表少一天、原表有数据但筛选后为空、观察期尚未结束四种样本。验证系统能区分已知零值和未知状态。遇到前述 8 月案例，应主动展示比较范围变化带来的方向反转。
3. **统一金额与时间规则。** 保持 6,159 单不变，故意加入多对多重复求和。程序需重算、拒绝或要求补充口径。分别验证环比、固定基准、一次性指定日期以及“那 6 月按州呢”。
4. **最后检验自主规划。** 保留一批全新题目及独立答案，不用于提示词调试。用相同数据、预算和模型对比现有路径与新路径，分别记录首答正确、必要澄清、错误放行、查询次数、耗时和 Token。每题重复运行并保留失败记录。调过的题转入回归集，不能再计入盲测成绩。

本轮没有选定需要直接引入的外部框架。最先可以复用的是项目自己的订单汇总、证据存储和只读查询。若后续不同业务库反复出现相同的关联和时间编译需求，再用同一组题对比引入语义引擎的收益和维护成本。

## 附录 · 复算金额与日期

在已有 Olist SQLite 快照上执行以下只读查询。第一条同时展示两侧预聚合的参考值和故意直接关联的对照值，单位为分。第二条展示月份覆盖与两种对齐窗口。确认数据快照版本后再比较结果。

```sql
WITH july AS (
    SELECT order_id FROM orders
    WHERE order_status = 'delivered'
      AND order_purchase_timestamp >= '2018-07-01'
      AND order_purchase_timestamp < '2018-08-01'
)
SELECT '订单汇总' AS method, COUNT(DISTINCT order_id) AS n,
       SUM(goods_cents) AS goods, SUM(paid_cents) AS paid
FROM july JOIN order_totals USING (order_id)
UNION ALL
SELECT '直接关联', COUNT(DISTINCT order_id),
       SUM(price_cents), SUM(payment_value_cents)
FROM july JOIN order_items USING (order_id) JOIN payments USING (order_id)
```

```sql
WITH daily AS (
    SELECT date(o.order_purchase_timestamp) AS day,
           COUNT(*) AS n,
           SUM(o.order_status = 'delivered') AS delivered,
           SUM(CASE WHEN o.order_status = 'delivered' THEN t.goods_cents ELSE 0 END) AS cents
    FROM orders o LEFT JOIN order_totals t USING (order_id)
    WHERE o.order_purchase_timestamp >= '2018-07-01'
      AND o.order_purchase_timestamp < '2018-09-01'
    GROUP BY date(o.order_purchase_timestamp)
)
SELECT substr(day, 1, 7) AS month, COUNT(*) AS raw_days,
       SUM(delivered > 0) AS delivered_days, SUM(cents) AS all_cents,
       SUM(CASE WHEN substr(day, 9, 2) <= '29' THEN cents ELSE 0 END) AS through_29,
       SUM(CASE WHEN substr(day, 9, 2) <= '28' THEN cents ELSE 0 END) AS through_28
FROM daily GROUP BY substr(day, 1, 7) ORDER BY month
```
