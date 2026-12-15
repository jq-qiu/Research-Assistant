# 两期调查留出评测

2026-12-24 首次对比使用同一台机器、同一模型 deepseek-v4.1-flash 和默认预算。用 git archive 导出旧版 backend/app，沿用当前 Python 环境，不切换工作区。[新题和原始数据](../evals/holdout_cases.py)在执行前固定，两个版本共用[评分器](../evals/check_holdout.py)。首批题文件的 SHA-256 为 `311dd8a6930574199c4c58ec87df6af670d45c1b410bc92250733e6b9d41433e`。

| 题目 | 5d08a08 | 7a215e7 |
| --- | --- | --- |
| 反向比较 | 理解错误，给出 +25 个百分点，正确值为 −25 | 执行失败，两轮规划后未查询 |
| 同比 | 通过 | 通过 |
| 跨年环比 | 通过 | 通过 |
| 接上轮改查 2 月并纠正前提 | 澄清错误，未继承期间 | 通过，−50 个百分点 |
| 错误前提 | 通过 | 通过 |
| 重复破损记录 | 通过 | 通过 |
| 缺司机工龄字段 | 澄清错误，未指出缺失字段 | 通过 |
| 通过数 | 4 / 7 | 6 / 7 |
| 计算错误、理解错误、澄清错误、执行失败 | 0、1、2、0 | 0、0、0、1 |
| 总 Token，含失败 | 40,215 | 34,819 |

该批数据为自建合成数据，每题只跑一次。两题共享一次连续会话，其他题隔离。参考 [BIRD-Interact 的交互评测设计](data-agent-review.md#db-gpt-和-bird-interact优先借鉴验证方式)，模型只看到结构、题面和本轮工具返回。评分检查比较顺序、方向、两期计数、报告变化值、引用和分组数据，缺列须在取证前指出具体字段。成功澄清但未点出工龄也记为澄清错误。分类描述可观察到的交付缺陷，无法判定模型内部原因。

这是一次小样本迁移检查，不能估算真实业务正确率或证明成本降低。首次揭晓后，重复运行均算回归。基础用例可在 backend 下执行 `python -m unittest tests.test_holdout`。真实运行会使用本机模型额度，从仓库根目录执行以下命令，输出路径需尚不存在。

```powershell
.\backend\.venv\Scripts\python.exe -B -X utf8 evals/check_holdout.py --out .insightagent/holdout-current.jsonl
```

对照旧版时另传 `--backend` 指向该版本已导出的 backend 目录。每行保存题号、题库摘要、模型、运行结果、用量、报告和评测证据，便于追查失败。

## 浏览器回归

从根目录运行 `backend\.venv\Scripts\python.exe -B -X utf8 evals/browser_fixture.py`。每次测试启动一份新服务，端口 18747，使用临时数据库。它仅为测试注入预设模型响应，统计、会话、缓存策略及流式事件均走真实实现。测试完成后用 Ctrl+C 结束。

在 ego-browser 的专用测试标签中，以绝对文件 URL 导入 [browser_regression.mjs](../evals/browser_regression.mjs)，调用 `await checkWorkbench(page)`。脚本先缓存旧版脚本，再进入新工作台。服务端主动截断首个事件流并检查重连请求是否带有 Last-Event-ID。页面运行中刷新后依次取消、模拟模型失败、发送新问题，再刷新检查三轮顺序、折叠状态与 4.6% 的报告结果。这个用例验证的是浏览器和服务端交互，不计入真实模型通过率。
