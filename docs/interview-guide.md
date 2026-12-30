# 面试导读：5 分钟看懂 InsightAgent

[仓库首页](../README.md) · [架构图](insightagent-architecture.svg) · [局限清单](limitations.md) · [评测记录](holdout.md) · [开发记录](optimization-plan.md)

> 这份文档写给第一次打开仓库的人（面试官 / 合作者）。目标：5 分钟内知道**这是什么、解决了什么问题、怎么验证它真的有效**。

---

## 1. 一句话定位

**一个面向"指标异动归因"的可核验数据分析 Agent**：用户用自然语言问「7 月比 6 月多件订单占比下降了吗？按买家州调查」，模型负责规划与选工具，**程序负责算数、核验和判停**——模型说出的每个数字都能被独立复算，证据不足就继续调查，够了就停。

一句话区分它和「让 LLM 写 SQL」：
**模型不掌握最终解释权**。SQL 可以完全由程序按已登记的统计口径编译；命中条件按订单号逐单复算；报告里的数字必须与证据一致，否则核验失败。

---

## 2. 它解决什么问题

| 常见做法 | 问题 | InsightAgent 的做法 |
|---|---|---|
| 模型直接写 SQL 并解释 | 算错、口径漂移、编造数字 | 统计口径登记在 `semantics.json`；样本查询可确定性编译；每个数字过程序核验 |
| 一次问答 | 追问要重头来，上下文爆炸 | 多轮会话：结构化记忆上次口径，支持「反过来比较」「只看 SP 州」「改成同比」 |
| 无限调查 / 浅尝辄止 | 要么烧 token，要么不看就下结论 | 显式停止判据：同向且 ≥ 总变化一半才算「主要因素」；`explicit_stop` 防止提前收尾 |
| 只给结论 | 无法判断可信度 | 每条证据四档核验：`passed / failed / not_available / not_applicable` |

---

## 3. 架构（一张图）

```
                 ┌──────────────────────────────────────────────┐
 用户提问 ──────▶│ runtime/  LangGraph 调度（状态机 + 检查点）    │
                 │   model 节点 ⇄ tool 节点 ⇄ verify 节点        │
                 └───────────────┬──────────────────────────────┘
                                 │ 业务层（olist/）
        ┌────────────────────────┼────────────────────────────┐
        ▼                        ▼                            ▼
   rate_task.py            experiments.py                progress.py
   任务约束 / 方向 /        样本 SQL / compare_rate /     证据遍历 walk()
   停止判据                 test_factor / test_dimension   完成判断
        │                        │                            │
        ▼                        ▼                            ▼
   semantics.json          dimensions.py                checks.py
   指标/维度/因子声明       候选维度（groupable/aggregate）  独立复算 / 对账
```

通用层（`runtime/`、`planner/`、`memory/`、`tools/`）**零业务名**；业务规则集中在 `olist/`。第二个业务（客服工单）用同一套通用层跑通，见 `evals/support_probe.py` 与 `evals/support_probe_declared.py`。

---

## 4. 一个端到端例子

问题：「2025 年 6 月比 5 月，按时交付订单占比上升了吗？按区域和渠道调查。」

1. **规划**：`rate_planner` 解析出比较期、方向、两个分组维度，写入 scope（锁定字段）。
2. **取数**：`compare_rate` 返回两期计数；命中条件按订单逐单复算（不是模型口算）。
3. **核验**：`checks.py` 核对样本期内唯一、hit ∈ {0,1}、分组加总 = 汇总。
4. **调查**：`test_factor` 对维度做贡献分解（构成贡献 / 组内变化贡献）；两个维度都不足以解释时，模型可 `test_dimension` 追加一个候选维度。
5. **判停**：`progress.walk()` 遍历证据；满足停止判据才允许 `completed`。
6. **报告**：报告正文由程序按模板拼接，引用证据编号；`verify` 校验数字与证据一致。

---

## 5. 怎么验证（可复现）

```bash
# 全量离线测试（426 项，不调模型）
cd backend
.venv/Scripts/python.exe -B -X utf8 -m unittest discover -s tests

# 前端单元测试（35 项，Vitest + happy-dom）
cd ../frontend
npm ci
npm test

# 离线端到端（真实 SQLite + 脚本模型）
cd ../backend
python -X utf8 ../evals/check_general.py
python -X utf8 ../evals/support_probe.py

# 真实模型评测（需要 DeepSeek 密钥或本机桥接，见 backend/.env.example）
python -X utf8 ../evals/check_adaptive.py --arm adaptive --out out.jsonl
python -X utf8 ../evals/check_holdout.py --batch batch1 --out out.jsonl
```

已记录的真实模型结果（详见 `docs/holdout.md`，样本量小，不作泛化率）：
- `check_adaptive --arm adaptive`：10 / 10
- `check_holdout --batch batch1`：7 / 7；`batch2`（6 题版）：5 / 6（缺字段题模型把已有列当工龄）；4 题版曾 4 / 4（复测 3 / 4）；`batch3`（3 个新库 18 题，生成后首次运行）：14 / 18（餐厅 6/6、包裹 6/6、借阅 2/6），借阅 4 题因模型把题面「窗口」误解为时间窗口、返回空分组维度被判执行失败；随后规划器补充候选维度样例取值与重试字段纠错，已揭晓题目的回归复测不再计入盲测成绩
- `check_branching`：4 / 4

评测体系：留出集（31 题：7 + 6 + 18，合成库 + 独立期望值）+ 扰动集（`test_perturbation.py`）+ 四列归因（理解 / 执行 / 路径 / 报告）。

---

## 6. 面试可能被问到的 10 个问题

**Q1：模型写错 SQL 怎么办？**
三层：① 登记口径时走 `compile_sample` 确定性编译，模型可以完全不写 SQL；② 写 SQL 时 `sample_sql` 做结构校验（列别名、分组列、hit ∈ {0,1}、期内唯一）；③ 事后独立复算（`audit_sql` 从原始明细表重算）对不上就判 `failed`。

**Q2：怎么防止模型编数字？**
报告正文由程序模板拼接（`report.py`），数字必须来自证据；`verify` 逐条比对报告断言与证据数据，不一致返回 `task_mismatch` / `missing_evidence`。

**Q3：为什么不用向量库 / Multi-Agent / MCP？**
当前瓶颈是**口径与核验**，不是检索。语义层是结构化声明（`semantics.json`），不需要向量召回；工具调用链是线性的，单 Agent + 状态机足够。加这些只会增加不可核验的自由度。局限清单里明确列为不做。

**Q4：`sufficient()` 阈值为什么是 50%？**
是业务判据（同向且 ≥ 总变化一半才算「主要因素」），集中在 `rates.major()` 一处，`sufficient` 与 `hypotheses.assess` 共用；`test_dimension` 的展示阈值用 `major_either`，不参与 `explicit_stop`。

**Q5：正则解析中文句式，换说法就失效？**
是已知局限（`docs/limitations.md` L2）。缓解：规划器声明优先补位、冲突记录（`declared_conflicts`）；不假装覆盖所有表达。这也是下一步迁移方向。

**Q6：评测样本量为什么这么小？**
自建合成库 + 独立期望值，保证答案可复算；31 题（7 + 6 + 18）覆盖上升/下降/反向/同比/跨年/错误前提/缺字段；第三批 14/18，失败定位到模型对「窗口」一词的理解并在规划器补样例取值与纠错，但不拿已揭晓题重复计分。样本量小是事实，文档写明「不能估算真实业务正确率」，不夸大。

**Q7：模型波动导致 3/4 怎么处理？**
保留失败记录，不挑最好成绩；`check_holdout` 输出四列归因定位是理解/执行/路径/报告哪一层。`docs/holdout.md` 记录每次失败与修复。

**Q8：怎么保证多轮追问不丢口径？**
`rate_memory.remember` 记结构化口径（期间、方向、维度、追加维度），追问「反过来比较」「只看 SP 州」在记忆上改写；`TaskProgress` / `walk` 共用同一遍历。

**Q9：性能如何？**
`dimensions` 候选维度冷启动约 2.3s（原 3.16s，扫描合并后）；SQLite 单连接子进程，每次查询独立连接。

**Q10：通用层真的通用吗？**
`runtime/`、`planner/`、`memory/`、`tools/` 无业务名；第二业务（客服工单）用同一套层跑通 `support_probe` 与 `support_probe_declared`（自定义分母用库内 `populations` 表声明）。

---

## 7. 已知边界（诚实声明）

- 只支持 SQLite；多方言不做。
- 只覆盖登记了口径的指标（`measurements` / `order_count`）；未登记的新业务指标只能记 `consistency`。
- 中文句式正则覆盖常见表达，不保证所有歧义句。
- 评测样本量小（自建合成数据），不作泛化率承诺。
- 真实模型结果依赖外部对话服务（默认 DeepSeek 官方 API，可切回本机桥接），未做在线服务化部署。

完整清单见 [docs/limitations.md](limitations.md)。
