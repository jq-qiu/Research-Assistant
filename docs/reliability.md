# 字段、单位与时间语义评测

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
