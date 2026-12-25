# Agent 工作原理

[返回首页](../README.md) · [服务与配置](服务与配置.md)

以下命令从项目根目录运行。离线示例使用 SQLite，带 `--mysql` 的示例需要先配置业务库。

## 一次提问如何执行

[运行时](../src/data_agent/agent/runtime.py) 使用 LangGraph 实现单 Agent 工具循环。

```mermaid
flowchart LR
    START --> agent
    agent -->|选择 todoWrite、查询或分析工具| tools
    tools -->|还有待执行调用| tools
    tools -->|本批已完成| agent
    tools -->|BIRD 单独提交 SQL 成功| finish
    agent -->|清单未完成时提醒一次| agent
    agent -->|回答或澄清| finish --> END
```

- 业务问答的每轮请求使用同一份系统指令。Agent 根据问题和工具结果决定下一步。finish 是输出前的暂停检查点。
- 每次进入 tools 只执行一次调用。AgentState 保存消息、待执行调用、模型轮数、已用调用 ID 和 SQL 拒绝次数。后台任务还会把 Report 中的任务清单、证据、探查预算及失败 SQL 写入状态。
- 后台任务以 run_id 作为内层图的 thread_id，使用同步检查点。节点入口检测到暂停请求时调用 `interrupt()`，恢复时用 `Command(resume=True)` 重入该节点。外层会话图仍只提交完整问答。
- 可在 `_agent` 和 `_execute_tool` 设置断点，或用 `agent.graph.get_graph().draw_mermaid()` 查看图。

[主循环](../src/data_agent/agent/runtime.py) 在 API、命令行和业务评测中默认每次提问最多调用模型 100 轮。前 99 轮可请求多个工具，顺序执行，默认不设工具总次数上限。第 98、99 轮提醒收尾，第 100 轮关闭工具，仅根据已有证据回答。可用 max_steps 和 max_calls 显式缩小预算，达到显式调用上限时整批拒绝。BIRD 沿用相同的默认轮数。

SQL 校验或可修复的执行错误允许首次失败后再修正 3 次，连续第 4 次失败终止，成功的 query_sql 重置计数。权限错误等不可恢复异常会立即中止。模型提前作答或异常终止时不会继续空跑。

### 分解复杂问题

运行 `.venv/bin/python manual_query.py --demo-plan`，无需密钥。脚本模拟模型生成两项有依赖的计划，真实查询 SQLite 示例订单，预期已支付总额为 12500，明细为两笔。

要使用真实模型，启动 `.venv/bin/python manual_query.py --mysql --agent --session q1`，逐行输入：

```text
分别统计 2026 年第一季度各地区和各品类的已支付金额
/tasks
/plan 先查已支付金额最高的地区，再查询该地区的订单明细
/tasks
```

[数据分析 Skill](../src/data_agent/skills/data-analysis/SKILL.md) 指导 Agent 在复杂问题中先调用 [todoWrite](../src/data_agent/tools/todo.py)。简单问题可以跳过。/plan 是给模型的提示，是否调用由模型决定。每次更新都占用工具预算。

- 每次提交完整的 todos 列表。任务按位置从 1 编号，最多一项执行中。依赖只能引用前序编号，开始或完成时检查依赖状态。
- 查询工具参数保持固定。任务完成后由 Agent 更新清单，引用本轮证据编号。工具只校验证据存在，业务结论仍需核对。失败项须填写原因。
- 清单未完成就提交报告时提醒一次，常规轮次重复提前结束会报错。最后一轮只允许回答，未确认项会保留原状态并随回答列出。遇到原始 DSML 标记时不执行文本，重复出现或最终轮异常会报错。
- /tasks 展示本会话最近一次成功返回的提问所对应的任务快照。简单问题和澄清会清空快照。命名会话重启后可恢复快照，/clear 会一并清除。失败轮次通过终端查看，网页任务的暂停和恢复见[服务与配置](服务与配置.md#runs)。

### 工具调用与上下文开销

- 每轮由 Tool Registry 根据本次提问的成功记录筛选工具。业务查询取得证据后开放图表和计算工具，取过表清单后隐藏 list_tables。新提问重置，暂停恢复沿用原记录。权限仍由数据库执行层校验。
- `get_schema({})` 在 MySQL 下只返回授权表及列名索引。指定 `table_names` 获取相关表的类型、注释和主外键。已知表名可直接指定。
- Skill 要求将无依赖的调用放入同一轮。后端按顺序执行，每次调用仍单独计数并保留暂停边界。依赖查询结果的计算留到下一轮。
- 每个业务问题最多执行三次不同的字段探查。重复条件直接提示复用结果。已用预算写入暂停快照，新的提问独立计数。
- 仅压缩发给模型的历史工具消息。相同的大段结果引用后一次调用，规则一致的多行数据按 columns 顺序编码。最新一批消息、错误信息、原始证据和快照保持完整。
- BIRD 可单独调用 submit_sql。SQL 执行成功直接结束并复用结果评分，失败回到模型修正。业务问答继续使用 query_sql 取得证据并撰写报告，避免提前结束图表和分析任务。

### 加载分析指令

线上问答、业务评测和 BIRD 增强组共用一个 [LangGraph Agent](../src/data_agent/agent/runtime.py) 和一份[数据分析 Skill](../src/data_agent/skills/data-analysis/SKILL.md)。后端选择运行配置和注册工具。模型根据当前指令发起调用，执行结果作为工具消息返回，直到模型生成回答或达到预算。

| 入口 | 工具与数据源 | 执行与输出 |
|---|---|---|
| Web 与业务评测 | 授权范围内的 MySQL 工具 | 按需规划，支持会话，输出分析报告 |
| BIRD baseline | 原始 SQLite DDL、问题和 Evidence，无工具 | 单轮模型直接生成 SQL |
| BIRD agent | [SQLite 适配器](../src/data_agent/evaluation/sqlite_agent.py) 提供 list_tables、get_schema、lookup_term、probe、verify 和 submit_sql | 首轮只传问题，通过工具读取 M-Schema 和本题 Evidence 词典，最终输出 SQL |

运行配置由后端创建。BIRD 不注册 todoWrite，关闭记忆，每题独立绑定只读连接，评分器单独执行标准 SQL。业务权限仍由 MySQL 执行层控制。

[提示词模块](../src/data_agent/agent/prompts.py) 在启动时校验章节标记并缓存组合后的指令。业务问答使用统一的业务章节，最后一轮切换到只含基本约束和报告要求的指令。BIRD Agent 使用同一 Skill 的 SQL 章节和 SQLite 专用输出约束。修改 Skill 后重启进程。

运行 `.venv/bin/python manual_query.py --mysql --agent`，可用“2026 年第一季度各区域的已支付金额从高到低是多少？”检查工具调用和结果。Skill 指导模型选择流程，实际权限、SQL 校验和调用次数限制仍由代码执行。离线 `--demo` 使用固定决策，无法检验真实模型是否遵循指令。

## 查找表、指标和字段值

Agent 按需调用以下工具，BIRD 单轮基线仍使用原始 DDL。

| 工具 | 参数示例 | 行为 |
|---|---|---|
| get_schema | `{"table_names":["orders"]}` | 从授权目录生成 M-Schema，最多指定 10 张表，不读取样本行 |
| lookup_term | `{"term":"销售额"}` | 按 glossary.yaml 的别名或指标标识精确匹配，返回当前目录可用的 metrics.yaml 口径 |
| probe_values | `{"table_name":"orders","column":"status","keyword":"PAID"}` | 通过只读查询按片段匹配，返回最多 10 个去重候选、截断标志及 unique、ambiguous 或 no_match 状态 |

探查词不能含 SQL 通配符 % 或 _。候选值来自数据库，按现有表字段白名单控制访问，未脱敏。多候选或截断时应缩小范围或追问。修改词典后重启服务。

### 手动调用工具

运行 `.venv/bin/python manual_query.py --tools`，逐行输入以下命令。默认使用 SQLite 示例订单，营收应为 12500，删除操作应返回 `sql_rejected`。输入 `schemas` 查看工具定义，输入 `q` 退出。增加 `--mysql` 可使用下文的 MySQL 配置。

```text
list_tables
describe_table {"table_name":"orders"}
get_metric {"metric_name":"revenue"}
query_sql {"sql":"SELECT SUM(amount) AS revenue FROM orders WHERE status='paid'"}
query_sql {"sql":"DELETE FROM orders"}
```

[工具注册表](../src/data_agent/tools/registry.py) 统一校验参数并分发调用。[内置工具](../src/data_agent/tools/builtin.py) 在 SQLite 示例模式下使用静态目录，在 MySQL 模式下使用动态目录。默认查询执行器使用 MySQL 校验与执行流程。注入自定义执行器时，执行器也必须先调用 validate_sql，再执行返回的 SQL。

```python
from data_agent.tools import build_registry

registry = build_registry()
tools = registry.schemas()  # 可传给 Chat Completions 的 tools 参数
result = registry.execute("get_metric", {"metric_name": "revenue"})
message = registry.execute_call("call_1", "list_tables", "{}")
```

execute 接受字典或 JSON 字符串，成功返回 ok 和 data，失败返回 ok 和 error（含 code、message）。execute_call 生成带 tool_call_id 的工具消息。主循环使用该消息将每个工具结果交回模型。

### 在终端自由提问

要自由提问，请使用支持 Chat Completions 工具调用的模型。在项目根目录的 `.env` 中填写 `OPENAI_API_KEY` 和 `DATA_AGENT_MODEL`。若文件不存在，可从 `.env.example` 复制。使用兼容服务时取消 `OPENAI_BASE_URL` 的注释并填写服务商提供的 API 根地址。终端或 PyCharm 中的同名环境变量优先。不要提交密钥。

```bash
.venv/bin/python manual_query.py --agent
```

可以输入“全部已支付订单的总金额是多少？”观察调用和回答，输入 q 退出。同一次启动中可连续追问。默认查询 SQLite 示例库。只有在允许模型服务接收问题、表结构、业务口径和查询结果时才连接业务库。配置只读账号后，运行 `.venv/bin/python manual_query.py --agent --mysql`。终端会显示工具参数及 SQL，请注意日志中的敏感信息。

## 校验指标与生成报告

- `query_sql` 支持 `metric_name` 和 `period_text`。当前标准指标为 `revenue`，检查 orders 单表、SUM(amount)、已支付过滤和 paid_at 时间范围。明确传入统计周期时核对起止日期。省略周期时仅尝试识别问题中的单个月份或季度。直接调用底层 execute_sql 只执行安全校验。
- 每轮查询和分析证据从 E1 开始编号。查询保留提交 SQL 和实际 SQL。执行时多取一行检测截断，额外行不进入结果。空结果、NULL、截断、未知引用及部分未匹配数字会产生提示。数字匹配仅供复核，无法保证结论正确。
- 同轮重复失败 SQL 会被拦截。字段或表不存在时刷新目录并让模型修正。MySQL 连接丢失时重试一次。
- time_range 返回左闭右开的日期范围，最近 N 个月包括当月。calculate 根据本轮查询列计算差值、增长率、占比、比值和加权平均。
- group_share 基于完整、互斥、非负的分组求和或计数结果计算各组百分比，拒绝截断、分页和零总额。
- contribution 支持分组加法及双因子乘法、比值拆解。加法按缺失分组为零处理，拒绝截断、分页和去重计数。调用方仍须核对两期统计范围和可加性。贡献值不能证明因果关系。
- 使用 Agent.run_report 获取 Report，调用 markdown() 或 model_dump(mode="json") 输出。Agent.run 保留纯文本返回方式。

运行 `.venv/bin/python manual_query.py --mysql --tools`，在同一工具会话中逐行输入以下命令。样例库应返回 -36.00%。

```text
query_sql {"metric_name":"revenue","period_text":"2026年1月","sql":"SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' AND paid_at >= '2026-01-01' AND paid_at < '2026-02-01'"}
query_sql {"metric_name":"revenue","period_text":"2026年2月","sql":"SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' AND paid_at >= '2026-02-01' AND paid_at < '2026-03-01'"}
calculate {"operation":"growth_rate","source":"E2.revenue","other":"E1.revenue"}
```

### 从查询证据生成图表

在网页选择「商品品类销售分布」可以直接预览环形饼图。真实对话可尝试以下问题。

- 按区域汇总 2026 年第一季度已支付营收，用饼图显示构成。
- 查询已支付订单的购买数量与金额，用散点图展示两者的关系。

Agent 可以调用 `charts`，传入本轮查询的证据 ID、图表类型、横纵轴和标题。示例参数如下。

```json
{"source":"E1","kind":"pie","x":"region","y":"revenue","title":"区域营收构成"}
```

后端检查查询来源、列名与数值，生成引用原始证据的绘图配置。网页优先使用指定配置，否则按问题关键词和结果列选择视图。同一查询仅展示最后一次成功配置的图，原始数据仍可切回表格查看。用户可切换可用坐标轴和指标，点击图表右上角的下载按钮保存当前 SVG。命令行和 JSON 报告保留配置与证据，图像在浏览器本地生成，无需图床。

每图支持 2 至 500 行。散点图需要两列数值。饼图按当前返回分组之和计算百分比，要求 2 至 10 个不同分组、非负数值、总和大于零且结果未截断。分组是否互斥、指标能否相加以及筛选范围仍需根据 SQL 核实。图表使用浏览器数值精度，精确值以查询结果为准。

## 多轮会话

配置 MySQL 记忆库并使用 `--mysql` 时优先写入 MySQL。使用 SQLite 演示库时，指定会话名可在退出后继续。

```bash
.venv/bin/python manual_query.py --mysql --agent --session revenue-q1
```

先问“2026 年第一季度已支付订单的总金额是多少？”，接着输入“按地区拆分”。输入 `/history` 查看当前可用问答，`q` 退出。重新运行同一命令可继续提问。换一个会话名可以独立讨论其他问题，`/clear` 会删除当前会话的检查点。

- [会话层](../src/data_agent/agent/memory.py) 通过 thread_id 分区。CLI 同时按模型服务、模型、数据源、数据库账号及字段白名单区分。Python 调用者应自行按用户和数据源隔离 thread_id，单进程内复用 Agent。未传 thread_id 的调用保持独立，传入时使用 `agent.run(question, thread_id="demo")`。
- 每次提问重新注入一份系统指令，加载最近最多 6 组完整问答，历史正文合计不超过 12000 个字符。可通过 Agent 的 max_history_turns 和 max_history_chars 调整。按最新到最旧选取，遇到超出预算的整组即停止。若最近一组本身过长，下次提问通过摘要读取要点。该限制不计系统消息、本次问题或当前工具调用，也不是 Token 计量。
- 原始工具消息只在内层执行图中使用。历史上下文仅使用已完成的问答。每次提问重置模型轮数、工具调用 ID 和 SQL 修正次数。查询失败不会作为成功问答加入历史。
- SQLite 模式下，命名会话在项目目录 `.dataagent/sessions.sqlite` 明文保存检查点，可能包括回答里的 SQL 和数据。历史窗口限制模型输入，旧检查点仍可留在磁盘，直到清空会话。请勿上传该目录。多个进程不要同时操作同一个会话。历史问答会随追问发给配置的模型服务。

### 滚动摘要与长期记忆

```bash
.venv/bin/python manual_query.py --agent --mysql --user alice --session q1
```

1. 输入 `/remember 金额单位=万元`，再问“按地区统计 2026 年第一季度营收”。输入 `/memories` 检查偏好和成功查询的方法。普通聊天不自动修改偏好。
2. 连续追问超过 6 轮后，输入 `/history` 查看近期原文，`/summary` 查看移出窗口的早期要点。
3. 退出后改用 `--session q2`，其他参数保持相同。输入 `/memories` 可查看共享的偏好与分析方法。新会话不携带 q1 的问答和摘要。询问相似问题时模型可参考历史 SQL 模板，但仍需按当前目录和口径发起新查询。
4. 用 `/forget pref:金额单位` 或 `/forget case:实际编号` 删除指定记忆。用 `/forget-all` 清空本用户在当前配置下的长期记忆。用 `/clear` 删除当前会话检查点及摘要。两类删除彼此独立。

[本地摘要](../src/data_agent/agent/summary.py) 提取移出窗口的问题和回答开头，去除完整代码块，保留初始目标与最近移出的问答要点，最多 1600 字符。该预算独立于最近 6 轮和 12000 字符的原文窗口。摘要不额外调用模型，可能遗漏早期细节。新近明确更正优先。

[长期记忆](../src/data_agent/agent/long_term.py) 使用 LangGraph BaseStore，按用户标识、模型与数据源权限范围隔离。默认用户为 local。配置 MySQL 记忆库后使用 agent_memories 表。其他模式下，命名会话使用本地 SqliteStore，存储在 `.dataagent/memory.sqlite`，会话检查点仍在 sessions.sqlite。无 --session 时使用 InMemoryStore，退出即失效。用户标识仅用于本地分区，不提供身份认证。升级前未分区的旧检查点不会自动合并。

偏好最多 8 项，同名覆盖。成功查询后记录分析主题、工具步骤、聚合与分组字段，最多保留 50 个去重案例，每例最多 3 条 SQL 模板。SQL 数值与字符串字面量替换为 ?，模板仍含表名、列名和别名。按主题关键词重合度最多召回 2 例，无匹配不注入。执行成功不保证口径正确，模板仅是参考，不自动重放。原始结果行和完整问答不进入 Store，但可能出现在会话检查点中。两类本地文件均为明文，相关上下文会发送给所选模型服务。

Python 中可用 `Agent(model, registry, long_term=LongTermMemory(store, user_id, scope))`，从 data_agent.agent.long_term 导入 LongTermMemory。由调用方传入受信任的用户和权限范围标识，并在同一用户的不同会话间共享 Store。未传 long_term 时保持原有独立会话行为。

## 源码导航

| 产品能力 | 当前实现位置 |
|---|---|
| Python 应用入口与流式对话接口 | [FastAPI](../src/data_agent/api/main.py) |
| Agent 运行时编排 | [单次提问与工具循环](../src/data_agent/agent/runtime.py) |
| 模型调用 | [Chat Completions 客户端](../src/data_agent/llm/client.py)（模型整轮返回） |
| SQL 校验和只读查询执行 | `src/data_agent/query/`（已实现基础查询，使用 sqlglot 和 PyMySQL） |
| 数据权限 SQL 改写 | `src/data_agent/query/row_policy.py` |
| 用户权限上下文 | `src/data_agent/access.py` |
| 表结构目录 | [`src/data_agent/catalog/schema.py`](../src/data_agent/catalog/schema.py) |
| 指标口径与术语表 | [`src/data_agent/catalog/metrics.py`](../src/data_agent/catalog/metrics.py)、[`src/data_agent/catalog/metrics.yaml`](../src/data_agent/catalog/metrics.yaml) |
| 报告与证据 | [Report](../src/data_agent/reporting/evidence.py) |

[返回首页](../README.md)
