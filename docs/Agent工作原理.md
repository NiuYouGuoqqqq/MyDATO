# Agent 工作原理

[返回首页](../README.md) · [服务与配置](服务与配置.md)

以下命令从项目根目录运行。离线示例使用 SQLite，带 `--mysql` 的示例需要先配置业务库。

## 一次提问如何执行

[运行时](../src/data_agent/agent/runtime.py) 使用 LangGraph 编排规划、模型请求和工具调用。

```mermaid
flowchart LR
    START --> planner
    planner -->|简单问题或计划已生成| model
    planner -->|需要澄清| END
    model -->|尚有任务未完成，提醒一次| model
    model -->|有工具请求且预算充足| tools
    tools -->|返回每个调用的结果| model
    model -->|有最终回答| END
```

- Agent 初始化时编译一次图，每次 run 通过 graph.invoke 创建独立任务。AgentState 保存消息、查询任务、模型轮数、已用调用 ID 和 SQL 拒绝次数。RunContext 携带本次请求的工具定义与 trace 回调。
- model 节点复用 ChatClient。在执行整批工具前检查预算与重复 ID。tools 节点通过 ToolRegistry 顺序分发，保留原始参数字符串，让校验失败信息可以交回模型。节点只返回新增消息，LangGraph 用 operator.add 追加到历史。
- 系统提示词和统一 Skill 仍在每次提问时放入首条消息。会话层使用独立的 LangGraph Checkpointer。调试时可在 _call_model、route_after_model、_execute_tools 设置断点，或通过 agent.graph.get_graph().draw_mermaid() 查看编译后的图。

[主循环](../src/data_agent/agent/runtime.py) 默认每个问题最多请求模型 8 轮、调用工具 16 次，最后一轮须给出回答。单轮可请求多个工具，顺序执行并按调用 ID 回传。SQL 校验失败后可修正 3 次，可修复的数据库错误也会交回模型，权限错误终止当前问题。模型请求超时配置为 45 秒，SDK 最多重试 1 次。命令行和 API 将模型预算设为 12 轮，工具仍为 16 次。

### 分解复杂问题

运行 `.venv/bin/python manual_query.py --demo-plan`，无需密钥。脚本模拟模型生成两项有依赖的计划，真实查询 SQLite 示例订单，预期已支付总额为 12500，明细为两笔。

要使用真实模型，启动 `.venv/bin/python manual_query.py --mysql --agent --session q1`，逐行输入：

```text
分别统计 2026 年第一季度各地区和各品类的已支付金额
/tasks
/plan 先查已支付金额最高的地区，再查询该地区的订单明细
/tasks
```

[Planner](../src/data_agent/agent/planner.py) 根据本轮问题的关键词识别多指标、趋势、对比与先后步骤。简单问题不增加模型请求。输入 /plan 加问题可强制进入规划。规划调用只提供 create_plan 结构定义，目标明确时生成 1 到 5 个查询任务，存在歧义时可返回澄清问题。规划消耗一次模型预算，默认总上限仍为 8 轮模型请求、16 次业务工具请求。

[运行时](../src/data_agent/agent/runtime.py) 在计划模式下为 query_sql 增加 task_id 参数，分发前移除该字段。任务按顺序从 1 编号，依赖只能引用前序编号。独立任务可以同轮提交，仍按顺序执行。有依赖的任务须等上轮结果。0 表示辅助查询。没有任务计划时仍使用原来的工具参数。

- 终端实时显示待处理、执行中、已完成、失败。SQL 校验失败后可用同一任务编号和新的调用 ID 修正。执行成功仅证明关联查询运行成功，不保证业务语义正确。
- 模型提前提交报告时，预算允许则提醒一次。仍有遗漏时终止并列出未完成项。规划失败、执行异常和预算不足不会作为成功问答写入历史。
- /tasks 展示本会话最近一次成功返回的提问所对应的任务快照。简单问题和澄清会清空快照。命名会话重启后可恢复快照，/clear 会一并清除。失败轮次通过终端查看，网页任务的暂停和恢复见[服务与配置](服务与配置.md#runs)。

### 加载分析指令

[分析 Skill](../src/data_agent/skills/data-analysis/SKILL.md) 定义查数、核对口径和生成报告的步骤。

[提示词模块](../src/data_agent/agent/prompts.py) 在导入时读取包内资源，校验名称并去掉 YAML 元数据，将正文与全局安全规则组成一条系统消息。每个问题构建一次系统消息，随后接入最近的历史问答。修改运行版后需重启进程。没有额外的 Skill 选择或加载请求。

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
