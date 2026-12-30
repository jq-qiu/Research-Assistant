# InsightAgent · 自主数据分析与深度研究

[![ci](https://github.com/jq-qiu/Research-Assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/jq-qiu/Research-Assistant/actions/workflows/ci.yml) [![license: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE) [![release](https://img.shields.io/github/v/release/jq-qiu/Research-Assistant?color=blue)](https://github.com/jq-qiu/Research-Assistant/releases)

为什么新老访客的转化率都提高了，整体转化率却从 8.4% 降到 4.6%？InsightAgent 读取本地汇总表，让对话模型按需选择分析工具。工具用 DuckDB 计算指标，模型根据返回结果继续调查或给出回答。

**当前进度** 默认模式对转化率汇总表做任务规划、补查和双层核验。[通用表格分析](#通用表格分析)支持不同表头的 CSV，常用指标由程序计算，自定义分析在沙箱里运行。报告会标明哪些结果未经独立复算。两种模式共用 LangGraph 调度、[断点恢复](#断点恢复)、[会话追问](#会话追问)、[用量统计](#查看模型用量)和[执行追踪](#查看执行耗时)。[本地工作台](#本地工作台)可演示后台执行、实时进度、澄清和证据回放。公开资料研究仍在计划中。

[面试导读：5 分钟看懂这个项目](docs/interview-guide.md) · [运行时设计与面试问题](docs/runtime-v1.md) · [第二阶段源码审查](docs/runtime-audit.md) · [开发计划](docs/roadmap.md) · [可放大架构图](docs/insightagent-architecture.svg) · [分析模块](backend/app/tools/analysis.py)

> 第一次看这个仓库？先读 [docs/interview-guide.md](docs/interview-guide.md)（5 分钟导读：定位、架构、端到端例子、怎么验证）。开发过程记录在 [docs/optimization-plan.md](docs/optimization-plan.md)，已知边界在 [docs/limitations.md](docs/limitations.md)。

## 成果速览

| 项目 | 结果 | 出处 |
|---|---|---|
| 单元测试 | 426 项全部通过（`unittest discover -s tests`，约 4 分钟；`coverage` 行覆盖率 92%，CI 门槛 90%；前端 35 项） | 仓库现状 |
| 陌生业务迁移（7 题，两版对照） | 4/7 → 6/7，同一模型、同一评分器 | [holdout.md](docs/holdout.md) |
| 修复后真实模型复测 | 两期自主调查 5/5，留出集 7/7（已暴露题目的回归，非盲测） | [holdout.md](docs/holdout.md) |
| 第三批独立留出题（3 新库 18 题，`deepseek-flash`） | 14/18（餐厅 6/6、包裹 6/6、借阅 2/6；借阅 4 题模型把「窗口」误解为时间窗口返回空 `axes`，判执行失败）；规划器补候选取值与重试纠错后回归 18/18（已揭晓题目，非盲测） | [holdout.md](docs/holdout.md) |
| 裸 Text2SQL 同题对比（7 题，`deepseek-flash`） | 两组均 7/7；链路约 3.2 倍 token、多 2.2 倍模型调用；同一批题另一次链路复跑 6/7（一对多重复记录口径错） | [comparison-bare-sql.md](docs/comparison-bare-sql.md) |
| 核验机制 | 口径登记 → 可编译 SQL → 原始明细独立复算 → 模板拼报告并逐条比对证据 | [docs/interview-guide.md](docs/interview-guide.md) |
| 许可证 | MIT | [LICENSE](LICENSE) |

## Olist 电商多表分析

选择“Olist 电商多表”，直接问“帮我调查一下为什么 8 月销售额下降了”。按现有记录，2018 年 8 月比 7 月下降 3.38%。但 8 月最后两天的订单全部取消，两个月都只算到 29 日时，销售额反而增长 6.75%。系统会并列展示两个结果，暂停整月归因。再问“为什么 2018 年 6 月销售额下降？”，可以看到系统如何核对品类、买家与地区。[查看调查过程和验收命令](docs/sales-investigation.md)。

按照 [Olist 导入与验收指南](docs/olist.md)准备本地公开数据后，工作台提供 4 个调查示例和 10 个普通查询示例。还可以直接提问，查看每次计算的只读 SQL、数据表和结果。CSV 上传仍然按单表处理。

在工作台选择“Olist 两期比率调查”，或在命令行使用 `--mode olist --adaptive`，可以调查两期订单占比。例如“7 月比 6 月多件订单占比是否下降，剔除贡献最大的州后还成立吗？”实际提问请给出年份、样本范围和命中条件。程序核对比较方向、分母和命中，报告按结论、统计口径、关键证据和限制展示。过程中的证据表格与 SQL 可以展开。[查看完整示例、陌生业务对照结果和停止条件实验](docs/adaptive-investigation.md)。

自主调查支持原会话追问“反过来比较”“只看 SP 州”“取消地区筛选”。按先前明确的同比、环比移动月份，重新取证。预置订单计数核对商品件数与支付笔数的来源、单位和关联粒度，其他自定义指标仍属实验功能。[独立留出评测](docs/holdout.md)记录了失败和修复后的回归结果。

两期比率调查还可以核对已登记的单个数值条件。例如“2018 年 7 月比 6 月，已签收且有明细的订单中，每单商品额超过 100 雷亚尔的占比上升了吗？按买家州调查。”程序把门槛换算为 10,000 分，按订单号逐一检查命中。客服工单和仓库包裹的测试复用同一套核对逻辑。[查看字段登记、换算边界和重复评测](docs/reliability.md)。

支持将这些修改组合成一句，例如“改成同比，只看 SP 州，改查下降，不用复查”。完整识别后会一起更新口径。需要补充比较基准时，本轮其他条件会保留到补答后执行。

试试“查 2018 年 7 月已签收订单的订单数、商品额和支付额”。普通多表查询会检查商品、支付、评价明细之间的关联是否导致重复求和。[金额核验](docs/olist.md#金额为什么会被重复计算)展示了一组去重订单数正确、支付额却多算 27.17% 的反例。

同一会话可以同时改月份和分组，例如“那 6 月按州呢”。假如上次只指定了“8 月比 7 月”，系统会先询问新基准。可以在暂停的任务里回复“环比”，也可以指定“以后都跟 2018 年 4 月比”。

试试“为什么 2018 年 8 月物流延迟率上升了？”，在同一会话追问“那 6 月呢？”。系统重新查询后会指出 6 月实际下降了 5.399 个百分点，随后停止追查上升原因。[查看比率分解、复购与留存口径和多轮验收](docs/olist.md#月度调查)。

也可以输入“请验证 2018 年 8 月物流延迟率上升主要来自州构成还是州内延迟率变化”。系统检索业务口径，按两种解释分别核算贡献并给出证据编号。再问“那剔除贡献最大的州后，趋势还成立吗？”会重新查两期剩余订单。换过话题后，可在同一会话输入“沿用之前的物流调查，改成 6 月”。详见[假设验证、可选混合检索和陌生数据库评测](docs/investigation-evaluation.md)。

## 本地工作台

前端是 Vue 3 + Vite 应用，源码在 `frontend/src/`，构建产物输出到 `frontend/dist/`，由同一个 Python 服务提供。仓库已包含构建产物，直接启动即可；修改前端后重新构建一次。

```powershell
# 可选：修改 frontend/src/ 后重新构建（需要 Node.js 20+）
Set-Location frontend
npm ci
npm run build

Set-Location ../backend
uv run --locked python -X utf8 -m app.api
```

前端开发时也可以 `npm run dev` 另起 5173 端口，`/api` 会代理到本机 8000 的 Python 服务；生产路径仍然是上面的单服务方式。

1. **离线体验**　在问题框左下角选择“离线演示”，点击“开始分析”。该模式固定问题和工具调用顺序，使用真实访客表、DuckDB 和规则核验，不调用模型。观察计划发现趋势反转后加入贡献分解，展开证据核对组内 +1.0 和结构 −4.8 个百分点。
2. **上传与预览**　点击“上传 CSV”，选择有权处理的 UTF-8 表格。工作台显示前 6 行，按全表统计每列的数据类型和空值数。只上传和预览不会请求模型。同名文件会得到不同编号，刷新后可在“我的数据表”中重新选择。
3. **分析与追问**　配置[模型服务](#模型服务)后，选择已上传的表、内置样例或已导入的 Olist 数据。上传表统一走通用分析。可用 [orders.csv](examples/orders.csv) 试问“只看已支付订单，按单价乘以数量求销售额合计，一共是多少？”，得到 444 后在报告下追问“那只看华南呢？”，应得到 93。追问直接追加在原会话下，Enter 发送，Shift + Enter 换行。每轮按提问、可展开的分析过程和报告排列。分析完成后过程自动收起。展开可查看计划、工具调用结果、核验和证据，报告里的数字引用可以定位到本轮证据。
4. **验证断线**　分析中刷新页面，或把当前地址复制到另一个标签页。两个页面可以接着看同一轮进度。关闭页面后任务继续运行，通过“最近会话”可以重看完整对话。点击“停止分析”才会主动取消，已发出的模型请求可能仍会计费。
5. **继续计算**　等待澄清时直接在底部输入框填写补充说明。服务中断或模型请求失败时，先恢复服务，再点击“恢复分析”。原预算继续生效。未保存到检查点的请求可能重发。若连初始检查点都未写入，需要新建分析。

**文件限制**　单表最多 1 MiB、40 列、10,000 行和 100,000 个数据单元格。表头不可重名或留空。开始分析后，问题、相关历史、字段信息和计算结果会发给配置的模型服务。分组字段或计算结果可能包含原表中的值。涉及敏感数据时先脱敏。

**存储与移除**　工作台限本机单进程使用，没有多用户隔离。原表、问答、进度、报告、证据和检查点以明文保存在仓库的 `.insightagent/web/`，关掉页面不会清除。侧栏按会话归并后显示最近 30 个会话。选择“移除原表”只删除工作台中上传的 CSV 副本，保留历史问答、报告和检查点，原有任务只可回放。运行中的任务需要先停止或等待完成。请勿转发端口或公开部署。

### 任务接口

| 接口 | 用途 |
|---|---|
| `GET /api/datasets` | 返回内置样例和已上传文件的清单。上传表的内容只在单独读取时返回 |
| `POST /api/datasets` | 请求体为原始 UTF-8 CSV，设置 `Content-Type: text/csv` 和经过 URL 编码的 `X-File-Name`，返回 201、数据编号、预览和列统计 |
| `GET /api/datasets/{id}` 和 `DELETE /api/datasets/{id}` | 读取上传表的预览和统计，或移除本机上传副本 |
| `POST /api/runs` | 提交 `{"dataset":"segments","question":"只查 7 月整体转化率"}`，返回 202 和服务分配的 `run_id` |
| `GET /api/sessions` | 最近会话，包含首轮提问、首轮编号、最新执行编号与状态、对话轮数。离线演示各自独立 |
| `GET /api/runs/{run_id}/conversation` | 从任意一轮打开所属会话，按创建顺序返回全部轮次和已保存事件。运行中的轮次从 `last_seq` 接续订阅 |
| `GET /api/runs` 和 `GET /api/runs/{run_id}` | 查询最近任务或单个任务状态及最新序号 |
| `GET /api/runs/{run_id}/events?after=3` | 从第 4 条开始回放并实时订阅。省略游标时从头读，重连请求的 `Last-Event-ID` 优先。超出最新序号返回 409 |
| `POST /api/runs/{run_id}/cancel` | 停止当前执行，重复取消返回当前状态 |
| `POST /api/runs/{run_id}/resume` | 等待补充时发送 `{"supplement":"只查 7 月整体"}`，服务中断或模型请求失败后发送 `{}` |
| `POST /api/runs/{run_id}/followup` | 对最近一份已完成的在线报告发送 `{"question":"那只看华南呢？"}`，由服务端沿用原表和会话，返回新的任务编号 |

每个在线会话共用一个 `session_id`，每轮提问分配独立的 `run_id`。页面展示整段对话，模型处理追问时最多载入最近 4 轮成功问答，受 6,000 字符的历史预算限制，每轮重新计算证据。首轮取消、失败或停止后仍可在原会话发送新问题。只有最新一轮可追问或恢复，旧页面重复提交返回 409。补充说明与失败重试沿用原任务编号和预算。离线演示仅运行预设问题。

[后台管理器](backend/app/api/runs.py)把事件和状态一起写入 `runs.sqlite3`。每个订阅者用独立序号读取，不重新进入 Agent。终态事件携带报告或错误信息，成功时附计算证据。一次回放可能经过历史暂停点，浏览器等到单独的 SSE `end` 通知才关闭连接。[计算检查点](backend/app/runtime/checkpoint.py)单独保存在 `web/checkpoints/`，只有明确继续时才加载。见[接口与断线测试](backend/tests/test_api.py)。

## 通用表格分析

从仓库根目录开始，先跑两份离线样例。无需模型凭据，首次同步依赖可能联网。

```powershell
Set-Location backend
uv run --locked python -X utf8 ../evals/check_general.py
```

[演示脚本](evals/check_general.py)预设了模型的工具调用和审查意见，实际执行筛选、计算、报错重试和报告生成。它检验程序能否正确处理这些步骤，无法衡量模型自主规划和纠错的成功率。

要评估模型在多种任务中的表现，使用[十题评测](docs/general-evaluation.md)。它分别核对主指标、证据来源、异常澄清和出错后的改写，支持重复运行并导出 JSON。

| 样例 | 执行过程 | 可以核对的结果 |
|---|---|---|
| [订单](examples/orders.csv) | 锁定已支付的 6 行，按区域汇总单价与数量的乘积。脚本先用错列名，收到错误提示后改用汇总值选出前两名 | 华北 181、华东 170、华南 93。程序按选中的组计算 351 ÷ 444 = 79.05% |
| [物流](examples/delivery.csv) | 取 5 条已签收记录，逐单计算逾期小时数，未逾期计零并保留在分母里 | (3 + 0 + 2 + 4 + 0) ÷ 5 = 1.8 小时。验收脚本核对已知答案，运行时标为“未独立复算” |

**接入真实模型**　在 `backend` 目录按[模型服务](#模型服务)配置 DeepSeek 密钥（或切回本机桥接）后执行以下命令，均会消耗模型额度。第一条分别检查两份样例，任何一份未通过都会返回非零退出码。第二条运行一次自定义提问并导出证据。

```powershell
uv run --locked python -X utf8 ../evals/check_general.py --live
uv run --locked python -X utf8 -m app --mode general --csv ../examples/orders.csv --filter '状态=已支付' --evidence-out orders.evidence.json "按区域汇总销售额（单价乘数量），再算前两名的合计占比"
```

**数据范围**　只有 `--mode general` 启用通用分析。对不能遗漏的条件，使用 `--filter 列=值` 固定范围，多列取交集。程序在工具运行前筛选，模型只能进一步缩小范围。仅在提问中描述条件时，仍依赖模型理解。恢复任务时沿用原来的模式、固定筛选、沙箱和核验配置。

**报告怎么读**　[通用工具](backend/app/tools/general.py)参考了 [Data Formulator 的分析工具](https://github.com/microsoft/data-formulator/blob/5477f0e236426dc8f74a498ec400414fba7fbc0f/py-src/data_formulator/analyst/tools.py#L20)和[派生数据记录](https://github.com/microsoft/data-formulator/blob/5477f0e236426dc8f74a498ec400414fba7fbc0f/py-src/data_formulator/datalake/workspace_metadata.py#L605)。本项目用当前任务的证据编号串联计算步骤，沙箱每次都从空白会话开始。

- `profile_csv` 提供行数、表头、推断类型、空值数和已固定的筛选范围。
- [`aggregate_csv`](backend/app/tools/tabular.py) 直接计算行数、非空去重数、求和、均值、最小值、最大值、中位数、逐行乘积求和及两列合计之比。支持按一列分组，最多 30 组。比率以小数表示，空值和无效数字不会自动补零。
- [`top_share`](backend/app/tools/shares.py) 接收上一轮分组证据的 `source_id` 和排名数量 `top_n`。程序按数值从高到低选组，数值并列时按组名升序取足 N 组。支持按组求和、乘积求和和计数，要求各组非负且总和大于零。分组不足时会提示模型核对口径。
- [`execute_python`](backend/app/tools/exploration.py) 默认读取筛选后的 `rows`，单元格均为字符串。也可在下一轮用 `source_id` 引用已完成的汇总，此时每行只有组名 `group` 与数值 `value`。脚本可返回数字或最多 30 项的数值字典，程序只检查格式和数值范围。
- 自定义选组脚本可返回 `selected_groups`。程序检查组名存在且不重复，并根据原汇总计算占比。对识别出的单个前 N 名合计占比请求，程序还会检查排名、拦截脚本直接给出的百分比，并在缺少选组证据时要求补算。识别规则只覆盖部分问法，不能保证理解所有复合问题。默认 `hybrid` 会另请模型审查筛选和指标口径，仍可能误判。`--verification rules` 跳过这次审查。
- `--evidence-out` 在任务成功后新建 JSON 文件，不覆盖已有文件。按报告中的编号查看 `facts`，其中 `data.check` 的 `aggregate`、`selection`、`structure_only` 分别表示程序统计、按选组计算、仅检查输出结构。`source_id` 指向上游汇总。

**两种执行环境**　默认 [Monty](backend/app/tools/sandbox.py) 使用独立进程，不提供宿主目录、网络、宿主函数或第三方包。每次计算限时 1 秒，会话分配上限 32 MiB，递归深度上限 64，打印最多 1 KiB。

如需 Pandas 和 NumPy，可在本机启用 Linux 容器后，在 `backend` 目录构建[分析镜像](backend/sandbox/Dockerfile)，再跑离线验收。正常提问时也可加 `--sandbox docker`。

```powershell
docker build -t insightagent-analysis:1 ./sandbox
uv run --locked python -X utf8 ../evals/check_general.py --sandbox docker
```

[容器执行器](backend/app/tools/docker_sandbox.py)通过标准输入传入代码和本次数据副本，禁用网络，不挂载宿主目录，使用非特权用户和只读根文件系统。限制为 1 个 CPU、384 MiB 内存、32 个进程、8 秒运行时间和 16 KiB 输出。镜像缺失或启动失败时直接报错，不自动拉取镜像或改用宿主 Python。

**数据注意事项**　只使用有权分析的小型 UTF-8 CSV，最多 1 MiB、10000 行、40 列及 10 万个数据单元格，读取时去掉首尾空白。表头、筛选值、分组标签和脚本返回的内容可能发给模型并出现在导出文件中。请先脱敏。检查点还会明文保存模型生成的代码、工具参数和结果。

## 转化率分析

在仓库根目录打开 PowerShell。首次使用请按下方“模型服务”配置模型服务，再执行以下命令。选择任意一条提问即可，每次都启动独立任务。

```powershell
Set-Location backend
uv sync --locked
uv run --locked python -X utf8 -m app --csv ../examples/segments.csv "只查 7 月整体转化率，给出分子和分母"
uv run --locked python -X utf8 -m app --csv ../examples/segments.csv "为什么 7 月整体转化率比 6 月低？是新访客表现变差了吗？"
uv run --locked python -X utf8 -m app --csv ../examples/missing_visits.csv "7 月整体转化率是多少？"
```

前两条应看到工具事件和最终回答。第三条应请求补充 `visits` 并以退出码 2 结束，补齐后可用完整 CSV 重新运行。加 `--jsonl` 可逐行读取事件。只处理有权使用的小型本地表，输入表头为 `month,visitor_type,visits,conversions`。问题、汇总数值和分组标签会随对话发送给对话服务，原始文件路径和完整 CSV 不作为工具参数发送。

在 `backend` 目录执行 `uv run --locked python -X utf8 ../evals/check_agent.py` 可一次验收 12 道题，覆盖上述三类场景、否定与排除表达、枚举和连续月份、定量分解。这会真实调用对话模型，消耗额度。评测核对本组合成样例的月份、分子分母、分组趋势、带符号的贡献项、工具路径和计划完成状态。

## 计划如何修订

[规划模型](backend/app/planner/conversion.py)确定目标，[步骤生成器](backend/app/planner/steps.py)根据当前转化率场景的依赖规则拆分任务。执行模型选择工具，运行时检查授权和步骤依赖。任务分解和更新步骤状态不额外请求模型。

以“为什么 7 月整体转化率比 6 月低”为例，执行过程可能如下。

| 时机 | 可执行 | 等待 | 完成 |
|---|---|---|---|
| 第 1 版计划 | 总体、分组 | 报告核验 | 无 |
| 分组数据出现趋势反转，生成第 2 版 | 贡献分解 | 报告核验 | 总体、分组 |
| 取得两期贡献数据 | 报告核验 | 无 | 总体、分组、贡献分解 |

分组工具会复算两期总体，因此一次查询就可能完成两个步骤。若用户明确要求分解，计划从第一版就包含分解步骤，前置数据未齐时该步骤被阻止。若只是询问变化原因且未发现反转，计划可直接进入核验。开放探索可根据审查意见逐步增加分组和分解。纯规则模式下开放探索采用归因路径。

使用 `--jsonl` 查看 `plan.created`、`plan.updated`、`plan.revised`、`plan.completed`。每项的 `steps[].depends_on` 是前置步骤 ID，`steps[].evidence_ids` 是本次计算的证据序号，`status` 表示可执行、等待或完成。见[计划回归用例](backend/tests/test_steps.py)。

## 转化率报告核验

输入缺字段时直接请求补充，避免发送无效的模型请求。字段完整时，[规划节点](backend/app/planner/conversion.py)先调用一次模型，用问题、历史和可用月份确定分析类型及目标月份。程序核对明确日期与数据范围。模型据此选择工具，工具多查的数据不会自动扩大交付范围。

默认 `--verification hybrid`，分两步核验。使用 `--verification rules` 只跳过第二步的模型审查，仍需要模型规划和执行。

1. [Python 规则](backend/app/tools/verification.py)检查本次计算证据。查询要覆盖指定月份，转化归因要有两期分组对比。明确询问贡献或归因中出现趋势反转时，还要有相同月份的构成分解。用工具字段生成候选报告。
2. [模型审查](backend/app/tools/semantic.py)单独调用当前对话模型，发送原问题、受限历史问答、候选报告和与报告对应的汇总数据。审查请求没有工具权限。模型检查月份指代、问题覆盖和因果边界，只能返回预设判定和证据编号。通过时，程序核对编号后交付原候选报告，审查模型无法改写数字。

例如，只有 7 月整体转化率时，无法判断新访客是否拖累整体。核验器可要求补查分组，再次审查更新后的报告。如果问题要求证明投放因果，当前汇总表无法提供这类证据，应请求补充信息。审查与执行使用同一个模型，判断仍可能出错。

规划、执行和审查共享默认 8 轮模型请求、12 次工具请求和 120 秒运行时间。缺少证据时，`plan.revised` 记录修订版本、补查原因和依赖的本次证据序号。先用已有证据重建候选，能满足新要求则直接复审。已用完工具次数也可以复用已有证据，审查请求仍占模型轮次。通过事件中的 `fact_sources` 按报告事实列出对应的计算证据序号，从 1 开始。无证据时以 `no_evidence` 结束。退回后缺口仍未解决或重复提交同一份报告时以 `insufficient_evidence` 结束。审查服务失败、判定格式非法、引用编号不符或预算不足，均不会自动退回规则模式交付。只有成功交付的问答会写入可选会话。

## 查看模型用量

命令行显示每轮输入和输出 Token，以及本次运行的已知合计。`--jsonl` 的 `model.usage` 事件只包含服务返回的有效计数，按 `run_id` 和 `turn` 关联。终态事件的 `data.usage` 和 Python 的 `RunResult.usage` 提供相同的汇总字段。

`reported_turns` 和 `missing_turns` 分别表示有计数和缺失的请求数。缺失时只统计已知部分，全部缺失时数量为 `null`。截断响应若附有用量仍计入。当前只统计对话服务，未折算实际费用。模型和轮次事件中的 `data.stage` 区分规划（`planner`）、执行（`agent`）和审查（`verifier`），总计已包含三者。

## 查看执行耗时

在 `backend` 下执行 `uv run --locked python -X utf8 -m app --trace july.trace.jsonl --csv ../examples/segments.csv "只查 7 月整体转化率"`。指定新文件名，已有文件不会被覆盖。可以同时使用 `--jsonl` 输出包含业务信息的完整公开事件。

追踪文件每行是一条指标事件，省略问题、回答、参数、工具摘要、会话名和模型返回的调用 ID。按 `run_id`、`turn` 和本轮的 `tool_index` 定位调用。模型和已启动的工具在结束时记录 `duration_ms`，工具另记等待并发名额的 `queue_ms` 与成功结果的 `result_chars`。总耗时取最后一条事件的 `elapsed_ms`，并行操作耗时可能重叠。

## 断点恢复

在 `backend` 下执行。第一条使用缺少访问量的样例，预期退出码为 2。第二条启动新进程，自动沿用第一条的运行 ID，并换用完整表。

```powershell
$events = uv run --locked python -X utf8 -m app --jsonl --checkpoint --csv ../examples/missing_visits.csv "只查七月整体转化率" | ForEach-Object { ConvertFrom-Json -InputObject $_ }
$runId = $events[0].run_id
uv run --locked python -X utf8 -m app --resume $runId --csv ../examples/segments.csv
```

预期得到 `2026-07 整体转化率 4.6%（460 / 10000）`。再执行最后一行会读取原结果，观察 `checkpoint.replayed`。如果任务等待澄清，可在恢复命令末尾附上补充说明。恢复时使用原会话名及核验方式，保留原任务的已用轮次、工具次数、Token 和时间预算。等待用户的时间不计入计算。

- 恢复时的补充文字作为最新问题，之前的问题及澄清提示放入历史。模型在同一数据版本下会区分替换、追加、移除和保留月份，程序检查新旧目标是否一致。例如表中只有 6、7 月，首次问“只查 8 月”后，取该暂停任务自己的运行 ID，可以用 `--resume $runId --csv ../examples/segments.csv "说错了，改查7月"` 更正。重复提交同一确认会读取上次结果。
- SQLite 的 `run_events` 表在节点外记录轮次、用量、已用时间和事件序号。请求发出前占用轮次，收到用量后立即记账。请求失败也不会退回轮次。未收到服务用量的轮次保持未知。此前没有用量记录的旧检查点不能直接恢复，需要新开运行。
- [调度图](backend/app/runtime/loop.py)将规划、决策、工具执行、核验、修订和等待输入拆成独立节点。暂停前已经落盘的同版本证据可以复用。当前所有计算依赖一份 CSV，更换文件后原表相关的证据和工具缓存全部失效。
- [检查点](backend/app/runtime/checkpoint.py)默认关闭。开启后，仓库的 `.insightagent/checkpoints/` 按运行 ID 明文保存问题、消息、工具参数及结果、报告、数据指纹和预算。只在可信本机使用。该目录被 Git 忽略，和只存性能指标的 Trace 分开。
- 同一运行只允许一个进程推进。成功结果重新读取时不会再次调用模型，命名会话对完全相同的提交只写一次。如果进程在外部请求已发出、节点尚未落盘时退出，恢复可能重复该请求，产生额外用量。

## 会话追问

在 `backend` 目录执行以下两条命令。指定同一个 `--session` 名称即可跨进程继续。省略这个选项时，程序独立运行，不读写会话库。

```powershell
uv run --locked python -X utf8 -m app --session 经营分析 --csv ../examples/segments.csv "只查 2026 年 7 月的整体转化率，附分子和分母。"
uv run --locked python -X utf8 -m app --session 经营分析 --csv ../examples/segments.csv "那上个月同一指标呢？也要分子和分母。"
```

首次应得到 7 月的 460 / 10,000，第二次应重新查询 6 月，得到 840 / 10,000。每次都有新的运行 ID 和独立的证据、预算。加 `--jsonl` 后可查看 `session.loaded` 事件中的会话名、先前成功问答总数 `revision` 和本次载入组数 `history_pairs`。

- **保存范围** 命令行成功后在仓库的 `.insightagent/sessions.sqlite3` 明文保存会话名、问题、最终回答、运行 ID、数据指纹和问答序号。工作台使用 `.insightagent/web/sessions.sqlite3`。Olist 月度调查在同一次事务中保存比较月份、指标、范围、已核实的变化方向和证据编号。该目录已被 Git 忽略。会话库不保存工具调用原文或模型内部推理。
- **追问范围** 默认最多发送最近 4 组完整问答，合计不超过 6000 个字符。能从结构化范围完整还原的 Olist 时间追问跳过旧问答并重新计算。其他追问若最近一组超限，优先使用可提取的范围，无法确认则请求用户明确问题。
- **数据变化** 会话首次成功后绑定 CSV 的 SHA-256。即使文件名相同，内容变化也会在调用模型前停止。分析新数据时请换一个会话名。两个追问基于同一版本同时提交时只保存先完成写入的一次，另一次会提示重新提交。

![InsightAgent 目标架构](docs/insightagent-architecture.png)

## 在本地验证

从仓库根目录开始。项目使用 Python 3.12+ 和 uv，依赖由 `uv.lock` 锁定。首次同步可能需要联网下载依赖。以下用例不需要模型密钥。

```powershell
Set-Location frontend
npm ci
npm test
npm run build

Set-Location ../backend
uv sync --locked
uv run --locked python -X utf8 -m unittest discover -s tests -v
uv run --locked python -X utf8 ../evals/check_general.py
uv run --locked python -X utf8 ../evals/benchmark_general.py
uv run --locked python -X utf8 ../evals/check_examples.py
uv run --locked python -X utf8 ../evals/audit_runtime.py
```

转化率测试直接调用 DuckDB 分析模块。[独立复算脚本](evals/check_examples.py)使用 Python 标准库计算参考答案，供核对聚合与分解结果。以上验证不涉及在线模型。

[通用分析验收](evals/check_general.py)按证据编号追溯销售额的分组、分子和分母，允许额外返回正确的总体销售额。物流样例要求给出五单平均逾期小时数，可以附加已签收单数、逾期单数或总逾期小时数。每项都要符合样例的已知答案。遇到无法识别的指标，脚本会提示核对，避免只凭某个数字相同就判为通过。

| 样例 | 核验目标 |
|---|---|
| [电商转化](examples/segments.csv) | 7 月整体转化率为 460 / 10,000。固定 6 月权重计算得到 9.4%，组内变化贡献 +1.0 个百分点，构成贡献 −4.8 个百分点 |
| [四个月的汇总表](examples/month_range.csv) | 逐月查 6 月至 8 月，必须包含 7 月，不带出 9 月 |
| [删除访问量](examples/missing_visits.csv) | 缺失 `visits` 时返回字段缺口，不猜测分母 |

## 目录与职责

| 目录 | 用途 |
|---|---|
| [backend/app/tools](backend/app/tools) | 已实现的表格校验、汇总、趋势反转识别和构成分解 |
| [backend/app/runtime](backend/app/runtime) | 模型循环、工具执行、事件、权限、状态与预算 |
| [backend/app/memory](backend/app/memory) 和 [backend/app/context](backend/app/context) | 持久化成功问答，按上下文预算选择近期完整问答 |
| [backend/tests](backend/tests) | 后端回归测试 |
| [backend/app/models](backend/app/models) | 对话、工具调用请求、向量生成和重排序，以及可选的连通性检查 |
| [backend/app/planner](backend/app/planner) | 解析和校验结构化任务范围 |
| [backend/app/api](backend/app/api) | 单进程任务管理、实时订阅、任务回放和静态资源服务 |
| [frontend](frontend) | Vue 3 + Vite 工作台（`src/` 源码，构建到 `dist/`） |
| [backend/app](backend/app) 中的其余包 | 已预留 MCP、研究和检索位置 |
| [examples](examples) 与 [evals](evals) | 合成输入和独立复算，避免将参考答案传给模型 |
| [skills](skills) | 预留的任务技能目录 |
| [docs](docs) | 架构和开发计划 |

## 模型服务

[异步客户端](backend/app/models/client.py)从环境变量或 `backend/.env` 读取配置，环境变量优先。首次在新电脑上使用时，复制[配置模板](backend/.env.example)到 `backend/.env`，仅在本地填写密钥。已配置的电脑无需覆盖。三个接口按需调用，运行离线测试不需要任何凭据。

| 功能 | 默认模型 | 凭据 |
|---|---|---|
| 对话与工具选择 | `deepseek-flash` | DeepSeek 官方 API，`LLM_API_KEY` |
| 对话可选审查模型 | `deepseek-v4-pro`（设置 `LLM_REVIEW_MODEL` 后仅审查阶段使用） | 同一把 `LLM_API_KEY` |
| [生成向量](https://docs.siliconflow.cn/docs/api/embeddings-post) | `Qwen/Qwen3-Embedding-0.6B` | 硅基流动 `SILICONFLOW_API_KEY` |
| [文档重排序](https://docs.siliconflow.cn/docs/api/rerank-post) | `BAAI/bge-reranker-v2-m3` | 同一把硅基流动密钥 |

开发阶段使用原检索组合，向量默认维度为 1024。完整流程开发完成后，再按[检索模型对照计划](docs/roadmap.md#检索模型对照计划)评估升级。

对话默认直连 DeepSeek 官方 `https://api.deepseek.com/v1`，模型为 `deepseek-flash`，流式返回开启（`stream: true`）。模型正文、思考过程和工具参数的增量通过 `model.delta` 事件进入 SSE 事件流，按时间片合并后再落库，回放时保留同样的生成顺序。可选地设置 `LLM_REVIEW_MODEL`（例如 `deepseek-v4-pro`），让审查阶段（`verifier`）单独使用另一个模型，执行与规划保持不变；未设置时两者共用 `LLM_MODEL`。

也保留原先的本机 WorkBuddy 桥接方式：将 `LLM_BASE_URL` 改为 `http://127.0.0.1:8790/v1`，密钥来源换成 `LLM_API_KEY_FILE` 指向的令牌文件。客户端按地址隔离凭据：官方两个地址（`https://api.deepseek.com` 及其 `/v1`）只读取 `LLM_API_KEY`，本机桥接只读取令牌文件，两者不会互发；其它兼容端点须通过 `LLM_ALLOWED_BASES` 显式加入白名单。本机桥接如果尚未运行，可在单独的 PowerShell 窗口启动：

```powershell
Set-Location "$env:USERPROFILE\workbuddy-to-dsh"
node .\dashboard\server.mjs
```

在 `backend` 目录按需运行以下命令。检查会发送少量固定的合成文本，可能消耗服务额度。选择 `chat` 只验证模型能否给出正确的工具名和月份参数，不执行工具。选择 `all` 也会验证向量生成和重排序。

```powershell
uv run --locked python -X utf8 -m app.models.check chat
uv run --locked python -X utf8 -m app.models.check all
```
