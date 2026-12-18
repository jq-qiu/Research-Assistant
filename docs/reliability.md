# 字段、单位与时间语义评测

## 换一套业务数据时，哪些代码可以复用

两期比率调查要先确定两件事。哪些对象应该参加统计？这些对象中哪些符合条件？例如工单超时率的分母是当月全部工单，分子是首次响应超过两分钟的工单。两个字段恰好都让 3 张工单超时，仍有可能选错工单。

| 场景 | 数据提供者登记的含义 | 程序换算后的条件 |
| --- | --- | --- |
| 工单 | 以工单号为键，首次响应时长按秒存 | 超过 2 分钟对应 `response_seconds > 120` |
| 播放 | 以播放编号为键，卡顿时长按分钟存 | 超过 0.25 小时对应 `buffering > 15` |
| 仓库 | 每个包裹的商品件数已按包裹号合计 | 超过 1 件对应 `item_units > 1`，一行明细可以有多件 |
| Olist | 每单商品额不含运费，按雷亚尔的分存 | 超过 100 雷亚尔对应 `goods_cents > 10000` |

[数据目录](../backend/app/olist/catalog.py)通过 `measurements` 登记指标名、别名、来源表、实体键、字段和存储单位。月度分母由 [Population](../backend/app/olist/population.py) 单独定义。可信表需要按实体键唯一，明细数据要先按业务口径汇总。登记信息由应用提供，模型只能提议查询。

1. [规划](../backend/app/olist/rate_task.py)固定月份、比较方向、分母和命中定义。登记的单位缺失、币种不同或条件有歧义时先澄清。
2. [字段与换算检查](../backend/app/olist/measurement.py)解析 SQL 的来源和比较条件。用分数换算门槛，保留严格大于与大于等于的差异。允许直接比较和受限的单字段线性换算。例如 `response_seconds / 60.0 > 2` 可以通过，整数除法会把 121 秒截断为 2 分钟，必须改写。
3. [汇总查询](../backend/app/olist/population.py)独立取出应有的月份与主键集合，再按主键从登记表复算每个命中标记。即使模型把两张工单的命中对调、总数不变，差异数也会大于零。
4. [交付检查](../backend/app/olist/adaptive.py)核对本轮计划、证据和数字。成功后会话只继承任务口径和已确认的字段定义，反向比较重新取证。登记字段或单位变化后，短追问需要重新确认。

工作台目前提供 Olist 入口，其余场景用合成快照做集成测试，见[跨库测试](../backend/tests/test_measurement.py)。普通 CSV 上传不自动获得这些定义。单字段核对不能证明复杂公式、分组含义或任意 SQL 等价。没有匹配到登记项时，仍走原有门槛和语义审查。订单件数与支付笔数的分母限制、缺失处理和日期覆盖保留专门检查。

## 八题重复评测

本批八题在修改应用行为前冻结。数据包括客服工单、未登记单位的采集值和仓库包裹，覆盖秒与分钟、分与元、严格边界、反向改写、跨轮继承和明细行数与件数的区别。部分题目针对代码审查中已知的风险，是定向可靠性检查，不能作为完全未知任务的泛化率。

冻结题文件 SHA-256 为 `6c13da04b0179a03286b1924babc6682d4f8d3607ccb375aac6f20170d410a04`，应用基线为 `d40b5d3`。

[题面、原始数据和可信说明](../evals/reliability_cases.py)与[评分器](../evals/check_reliability.py)分开维护。模型仅获得表结构和数据提供者的字段、实体、单位说明，不接收插入语句、参考查询或参考答案。相同说明同时提供给基线与改进版，未知单位保持空值。

评分复用首批留出题的四类错误，检查比较顺序、两期计数、报告数值、分组和引用，再在独立 SQLite 中逐对象检查样本。数据刻意让响应时长与解决时长得到相同的总体及分组命中数，但具体命中的工单不同，单看汇总无法通过本批评分。额外改变无关字段或商品数量，检查查询是否依赖正确来源。

在 backend 目录执行 `python -m unittest tests.test_holdout tests.test_reliability_eval`，核对独立参考答案和评分反例。

从仓库根目录运行真实模型评测，输出路径必须不存在。

```powershell
.\backend\.venv\Scripts\python.exe -B -X utf8 evals/check_reliability.py --out .insightagent/reliability-current.jsonl --trials 3
```

基线用 `--backend` 指向 git archive 导出的 backend 目录。保存题库摘要、模型、预算、每次执行、错误分类、耗时和 Token。汇总同时报告每次成功率与三次全部通过的题目数，保留失败批次。运行会请求已配置的本机模型服务，离线测试不调用模型。

设计延续 [BIRD-Interact 的交互评测](data-agent-review.md#db-gpt-和-bird-interact优先借鉴验证方式)，重复执行参考 [Anthropic 的 Agent 评测方法](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)。字段说明的设计参考 [dbt 的实体与指标元数据](https://docs.getdbt.com/docs/build/semantic-models)。本批不引入检索服务或额外依赖。
