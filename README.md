# DataAgent 产品说明

[启动网页对话与可视化](#web-ui)

[Docker 建库和初始化](docker/mysql/README.md) · 已配置 .env 时运行 `docker compose up -d --wait`。

## 1. 产品概述

DataAgent 是面向业务人员的数据分析助手。用户用自然语言提出查数、趋势、排名、占比或原因分析问题，系统会结合业务库表结构和指标口径生成查询，经过安全校验后执行，并将结果整理成可读的分析报告。当前输出 Markdown 或 JSON 报告。

当前项目使用 Python 3.11+ 实现，采用 FastAPI 提供流式对话接口，并使用 Pydantic 校验配置与数据模型、sqlglot 校验 SQL、PyMySQL 执行数据库查询。产品能力以项目代码和数据分析流程为准；需要外部服务或配置开关的能力会在文中注明。

## 2. 目标用户与价值

| 用户 | 典型需求 | DataAgent 提供的价值 |
|---|---|---|
| 业务人员、管理者 | 快速查看业务指标、趋势和排名 | 用自然语言提问，获得有结论、有数据依据的报告 |
| 数据分析人员 | 探索数据、拆解指标变化 | 自动查看表结构、按口径编写查询，并支持归因计算 |
| 系统管理员 | 控制不同用户能查看的数据和敏感信息 | 可配置角色和行过滤，未实现脱敏 |

## 3. 主要使用场景

- **查数**：查询某个时间段的金额、数量或对象明细。
- **趋势**：查看指标随日期或月份的变化。
- **排名和构成**：比较部门、地区、品类等维度，或查看占比。
- **原因分析**：确认指标变化后，按业务维度或指标因子拆解变化贡献。
- **明细钻取**：先通过汇总定位对象，再根据对象主键查询明细。

现有数据分析说明覆盖系统用户、角色、部门数据及 Sakila 电影租赁示例业务数据。实际可查询范围以部署时连接的数据源和工具返回的表结构为准。

## 4. 用户使用流程

1. 用户通过命令行或已鉴权的 API 提出数据问题。
2. DataAgent 判断数据范围和问题是否明确；如果时间、指标或对象存在会影响结果的歧义，会先询问用户。
3. 对于多指标、多时间窗口或需要多次查询的任务，系统展示任务清单并跟踪进度。
4. Agent 检查可用数据表、字段和业务术语口径，再确定查询方案。
5. SQL 先经过只读与安全规则校验，通过后执行查询。
6. 系统按需做复杂计算、归因拆解。
7. Agent 通过 SSE 推送任务进度和最终报告，并在报告附录提供口径和查询 SQL。

## 5. 功能说明

### 5.1 自然语言分析

用户无需直接编写 SQL。Agent 会根据问题判断查询类型：汇总问题优先用聚合查询；明细问题选择主表并分页；需要总览和明细时先给总览，再按需钻取。多指标问题拆成独立查询，避免把无关内容塞进一个复杂 SQL。

### 5.2 数据发现与业务口径

- 查询可用表及表间关系。
- 查看字段类型、主键、约束、注释、外键和示例值。
- 查询术语表中的业务定义和 SQL 片段，按已有口径计算指标。
- 对不确定的枚举值按需查询真实字段值，减少因猜字段值而漏数的情况。

Agent 按需调用以下工具，BIRD 单轮基线仍使用原始 DDL。

| 工具 | 参数示例 | 行为 |
|---|---|---|
| get_schema | `{"table_names":["orders"]}` | 从授权目录生成 M-Schema，最多指定 10 张表，不读取样本行 |
| lookup_term | `{"term":"销售额"}` | 按 glossary.yaml 的别名或指标标识精确匹配，返回当前目录可用的 metrics.yaml 口径 |
| probe_values | `{"table_name":"orders","column":"status","keyword":"PAID"}` | 通过只读查询按片段匹配，返回最多 10 个去重候选、截断标志及 unique、ambiguous 或 no_match 状态 |

探查词不能含 SQL 通配符 % 或 _。候选值来自数据库，按现有表字段白名单控制访问，未脱敏。多候选或截断时应缩小范围或追问。修改词典后重启服务。

### 5.3 SQL 安全与查询保护

- 仅允许只读 `SELECT` / `WITH` 查询；阻止写入和危险语句。
- 校验 SQL 标识符、语句结构、连接数量及行数限制，并按配置强制或补充结果上限。
- 尚未实现 EXPLAIN 预检查。角色模式支持带 ON 的内连接、左右外连接以及 UNION。
- 查询执行设置超时和结果条数上限；大结果集按预览或分页方式返回。
- SQL 出错时，Agent 可根据错误信息调整并重试，最多 3 次；资源或权限类错误按失败处理。

### 5.4 数据权限与敏感信息

Web API 可选启用 RBAC。未设置 DATA_AGENT_RBAC_FILE 时仍为单令牌模式，只使用只读账号和表字段白名单。CLI、手工脚本和 BIRD 由受信任的本地操作者运行，不经过 Web 鉴权。没有敏感列脱敏，避免授权敏感字段。

1. 参考 [rbac.example.yaml](rbac.example.yaml) 创建角色和账号。示例中 alice 可看华东订单、华东客户及所有产品，bob 可看三个表的全部授权列和行。
2. 在 .env 设置 `DATA_AGENT_RBAC_FILE=rbac.example.yaml`，分别为 `DATA_AGENT_TOKEN_ALICE` 和 `DATA_AGENT_TOKEN_BOB` 配置不同的随机令牌（至少 24 个可打印 ASCII 字符，无空格）。可分别运行 `openssl rand -hex 32` 生成。只向本人提供对应令牌，不要提交 .env。
3. 重启所有节点。启用后原 DATA_AGENT_API_TOKEN 不再生效，缺少令牌、未知角色或非法配置会中止启动。用户在网页中输入自己的令牌，无需向模型说明身份。各节点须配置一致。

未授予的表不可见。多个角色对同表的授权取并集，`all` 代表该表全部行，仍受列白名单限制。行规则使用 `{column: region, values: [华东, 华北]}`，整型列用整数，文本列用字符串，匹配遵循 MySQL 的列排序规则。每张业务表需独立配置，不通过外键自动继承。sqlglot 在每个物理表读取处投影允许列并添加过滤，适用于别名、子查询、非递归 CTE、UNION 和多表 JOIN。探针共用执行器。标准指标仍按单表规则校验。

用户和有效授权范围参与记忆与任务命名空间计算。切换角色会切换历史与可恢复任务范围。策略在服务启动时加载。

### 5.5 指标计算与归因

- `calculate` 用于基于 SQL 汇总结果计算环比、占比、加权平均等最终数值；总和、平均值、计数等基础聚合仍由 SQL 计算。
- `contribution` 支持加法维度拆解、乘法因子分解和比值结构分解，用于定位指标变化贡献来源。
- 归因流程要求先确认变化，再按术语口径选择分解方式，并通过数据证据形成结论。

### 5.6 图表与报告

- Markdown 报告附带执行 SQL 和校验提示，JSON 报告还包含原始结果、任务状态和工具追踪。网页支持交互式折线图、柱状图、饼图、散点图和数据表。
- 归因型报告突出变化原因、贡献度结果和用于支撑结论的查询证据。
- 报告中的数值必须来自实际查询结果，不应由模型编造。

## 6. 交互与会话能力

命令行支持多轮追问、查看与清空当前上下文，以及 MySQL 或本地 SQLite 会话恢复。API 支持 SSE 进度流。网页展示执行进度和任务状态。进行中的任务恢复和多进程会话协调尚未实现。

## 7. 当前范围与限制

- 数据覆盖取决于实际配置的数据源、Schema 提供方式和权限配置；产品不会凭空查询未接入的数据。
- 查询能力依赖模型服务和数据库连接。
- 复杂归因依赖术语表提供指标口径、因子或可拆解维度。缺少定义时，系统应说明限制或向用户澄清。
- 大结果集不会完整塞入模型上下文；明细结果需要分页，汇总和分析问题应使用聚合查询。
- Docker 样例使用 dataagent_demo。相对时间默认按上海当天解析，查询样例建议指定 2026 年第一季度。

## 8. 关键产品原则

1. **先确认问题，再查数据**：关键口径不明确时先澄清，避免生成看似精确但定义错误的结果。
2. **先看真实 Schema，再写 SQL**：不根据记忆猜测表名和字段。
3. **先校验，再执行**：所有查询经过安全策略，权限过滤在执行链路中由系统处理。
4. **结论有证据**：报告的指标、归因和图表都来自可追溯的查询结果。
5. **业务语言优先**：面向用户呈现中文业务字段和解释，SQL 等技术细节放入附录。

## 9. 主要模块映射

| 产品能力 | 当前实现位置 |
|---|---|
| Python 应用入口与流式对话接口 | [FastAPI](src/data_agent/api/main.py) |
| Agent 运行时编排 | [单次提问与工具循环](src/data_agent/agent/runtime.py) |
| LLM 调用与流式事件 | [Chat Completions 客户端](src/data_agent/llm/client.py)（模型整轮返回） |
| SQL 校验和只读查询执行 | `src/data_agent/query/`（已实现基础查询，使用 sqlglot 和 PyMySQL） |
| 数据权限 SQL 改写 | `src/data_agent/query/row_policy.py` |
| 敏感字段脱敏 | `src/data_agent/query/sensitive.py`（待实现） |
| 用户权限上下文 | `src/data_agent/access.py` |
| 表结构目录 | [`src/data_agent/catalog/schema.py`](src/data_agent/catalog/schema.py) |
| 指标口径与术语表 | [`src/data_agent/catalog/metrics.py`](src/data_agent/catalog/metrics.py)、[`src/data_agent/catalog/metrics.yaml`](src/data_agent/catalog/metrics.yaml) |
| 报告与证据 | [Report](src/data_agent/reporting/evidence.py) |

## 10. 资料来源

- 项目构建与依赖配置：[`pyproject.toml`](pyproject.toml)
- Python 表结构目录实现：[`src/data_agent/catalog/schema.py`](src/data_agent/catalog/schema.py)
- Python 指标口径实现：[`src/data_agent/catalog/metrics.py`](src/data_agent/catalog/metrics.py)、[`src/data_agent/catalog/metrics.yaml`](src/data_agent/catalog/metrics.yaml)

## 11. 第一阶段查询示例

在项目根目录使用 Python 3.11+ 虚拟环境，运行 `python -m pip install -e '.[dev]'` 和 `python -m pytest -q`。默认测试使用内存 SQLite 验证示例订单汇总，并模拟 PyMySQL 连接。

连接 MySQL 8 时，请使用仅有目标库所需表 SELECT 权限的专用账号。应用会开启只读事务，不会创建账号、建表或修改数据。示例要求已有 `orders(id, amount, status, paid_at)`，字段白名单见 `catalog/schema.py`。

```bash
export DATA_AGENT_DB_HOST=127.0.0.1
export DATA_AGENT_DB_PORT=3306
export DATA_AGENT_DB_DATABASE=business
export DATA_AGENT_DB_USER=data_agent
# 通过环境变量 DATA_AGENT_DB_PASSWORD 提供密码
DATA_AGENT_TEST_MYSQL=1 python -m pytest -q tests/test_executor.py::test_mysql
```

```python
from data_agent.query.executor import execute_sql

result = execute_sql("SELECT SUM(amount) AS revenue FROM orders WHERE status = 'paid'")
print(result.model_dump())
```

默认上限为 100 行，MySQL 查询超时为 5 秒，可用 `DATA_AGENT_DB_MAX_ROWS` 和 `DATA_AGENT_DB_TIMEOUT_SECONDS` 调整。支持单条 SELECT、非递归 CTE、子查询、常用聚合与分组排序。单令牌模式拒绝 JOIN 和联合查询。所有模式均拒绝跨库引用、注释和未列入白名单的函数。只执行重新生成的 SQL，校验失败抛出 `SQLValidationError`。业务口径由调用方指定，尚未实现 EXPLAIN 预检查、权限改写和脱敏。

## 12. 第二阶段 Agent 工具系统

运行 `.venv/bin/python manual_query.py --tools`，逐行输入以下命令。默认使用 SQLite 示例订单，营收应为 12500，删除操作应返回 `sql_rejected`。输入 `schemas` 查看工具定义，输入 `q` 退出。增加 `--mysql` 可使用第 11 节的数据库配置。

```text
list_tables
describe_table {"table_name":"orders"}
get_metric {"metric_name":"revenue"}
query_sql {"sql":"SELECT SUM(amount) AS revenue FROM orders WHERE status='paid'"}
query_sql {"sql":"DELETE FROM orders"}
```

[工具注册表](src/data_agent/tools/registry.py) 统一校验参数并分发调用。[内置工具](src/data_agent/tools/builtin.py) 在 SQLite 示例模式下使用静态目录，在 MySQL 模式下使用动态目录。默认查询执行器使用第一阶段的 MySQL 校验与执行流程。注入自定义执行器时，执行器也必须先调用 validate_sql，再执行返回的 SQL。

```python
from data_agent.tools import build_registry

registry = build_registry()
tools = registry.schemas()  # 可传给 Chat Completions 的 tools 参数
result = registry.execute("get_metric", {"metric_name": "revenue"})
message = registry.execute_call("call_1", "list_tables", "{}")
```

execute 接受字典或 JSON 字符串，成功返回 ok 和 data，失败返回 ok 和 error（含 code、message）。execute_call 生成带 tool_call_id 的工具消息。第三阶段主循环使用该消息将每个工具结果交回模型。

## 13. 第三阶段 Agent 主循环

在项目根目录运行离线演示，无需密钥。脚本模拟模型的决策，实际执行四个工具和 SQLite 查询。示例中只统计已支付订单，预期合计 12500。

```bash
.venv/bin/python manual_query.py --demo
```

要自由提问，请使用支持 Chat Completions 工具调用的模型。在项目根目录的 `.env` 中填写 `OPENAI_API_KEY` 和 `DATA_AGENT_MODEL`。若文件不存在，可从 `.env.example` 复制。使用兼容服务时取消 `OPENAI_BASE_URL` 的注释并填写服务商提供的 API 根地址。终端或 PyCharm 中的同名环境变量优先。不要提交密钥。

```bash
.venv/bin/python manual_query.py --agent
```

可以输入“全部已支付订单的总金额是多少？”观察调用和回答，输入 q 退出。同一次启动中可连续追问。默认查询 SQLite 示例库。只有在允许模型服务接收问题、表结构、业务口径和查询结果时才连接业务库。按第 11 节配置只读账号后，运行 `.venv/bin/python manual_query.py --agent --mysql`。终端会显示工具参数及 SQL，请注意日志中的敏感信息。

[主循环](src/data_agent/agent/runtime.py) 默认每个问题最多请求模型 8 轮、调用工具 16 次，最后一轮须给出回答。单轮可请求多个工具，顺序执行并按调用 ID 回传。SQL 校验失败后可修正 3 次，可修复的数据库错误也会交回模型，权限错误终止当前问题。模型请求超时配置为 45 秒，SDK 最多重试 1 次。命令行和 API 将模型预算设为 12 轮，工具仍为 16 次。

## 14. MySQL 动态 Catalog

在项目根目录的 `.env` 中按 [.env.example](.env.example) 填写 MySQL 只读账号及目标库。命令行环境变量优先。配置示例允许读取订单表和商品表的指定字段。

```dotenv
DATA_AGENT_DB_ALLOWED_COLUMNS='{"orders":["id","amount","status","paid_at"],"products":["id","price"]}'
DATA_AGENT_DB_CATALOG_TTL_SECONDS=300
```

运行 `.venv/bin/python manual_query.py --mysql --tools` 后逐行输入：

```text
list_tables
describe_table {"table_name":"orders"}
get_metric {"metric_name":"revenue"}
query_sql {"sql":"SELECT COUNT(*) AS n FROM orders"}
refresh
```

- [MySQL Catalog](src/data_agent/catalog/mysql.py) 通过只读连接读取当前库 information_schema 中的表、字段、注释、主键和外键。可见范围取数据库实际返回结果与显式白名单的交集，按名称精确匹配。默认仅允许示例 orders 的四列，空对象禁止全部表。不会自动开放新增列。外键仅显示两端都可见的字段。
- 同一份快照供工具和 SQL Guard 使用。仅加载时间字段可见、表达式及过滤条件通过校验的 [YAML 指标](src/data_agent/catalog/metrics.yaml)。数据库元数据不可用时查询失败，不回退到示例库。
- 缓存按 DatabaseSettings 实例隔离，首次访问加载，默认 300 秒后下次访问刷新，0 表示每次读取。修改表结构或 YAML 后可用 refresh 立即刷新。修改环境变量或白名单需重启进程。Python 中复用同一个 settings，调用 build_registry(settings=settings)、execute_sql(sql, settings) 和 settings.catalog.get(refresh=True)。
- 不带 --mysql 的手动测试仍使用 SQLite。仅在允许将表注释、字段信息和查询结果发给模型服务时使用 --mysql --agent。

## 15. 第四阶段 · 统一数据分析 Skill

[运行版 SKILL.md](src/data_agent/skills/data-analysis/SKILL.md) 是查询流程的唯一加载入口。原始 [src/SKILL.md](src/SKILL.md) 保留为设计参考，其中未实现的工具和特定样本库规则不会发送给模型。

[提示词模块](src/data_agent/agent/prompts.py) 在导入时读取包内资源，校验名称并去掉 YAML 元数据，将正文与全局安全规则组成一条系统消息。每个问题构建一次系统消息，随后接入最近的历史问答。修改运行版后需重启进程。没有额外的 Skill 选择或加载请求。

运行 `.venv/bin/python manual_query.py --mysql --agent`，可用“2026 年第一季度各区域的已支付金额从高到低是多少？”检查工具调用和结果。Skill 指导模型选择流程，实际权限、SQL 校验和调用次数限制仍由代码执行。离线 `--demo` 使用固定决策，无法检验真实模型是否遵循指令。

## 16. LangGraph 运行时

[Agent](src/data_agent/agent/runtime.py) 使用 LangGraph 1.x 的 StateGraph。已有环境可运行 `uv pip install --python .venv/bin/python 'langgraph>=1.0,<2'`。启动参数保持不变，运行 `.venv/bin/python manual_query.py --demo` 即可离线验证。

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

- Agent 初始化时编译一次图，每次 run 通过 graph.invoke 创建独立任务。AgentState 保存消息、查询任务、模型轮数、已用调用 ID 和 SQL 拒绝次数。RunContext 只携带本次请求的工具定义与 trace 回调。
- model 节点复用 ChatClient。在执行整批工具前检查预算与重复 ID。tools 节点通过 ToolRegistry 顺序分发，保留原始参数字符串，让校验失败信息可以交回模型。节点只返回新增消息，LangGraph 用 operator.add 追加到历史。
- 系统提示词和统一 Skill 仍在每次提问时放入首条消息。会话层使用独立的 LangGraph Checkpointer，详见第 17 节。调试时可在 _call_model、route_after_model、_execute_tools 设置断点，或通过 agent.graph.get_graph().draw_mermaid() 查看编译后的图。

## 17. 第六阶段 · Memory 与多轮会话

已有环境可用 `uv pip install --python .venv/bin/python 'langgraph-checkpoint-sqlite>=3.2,<4'` 补齐依赖。配置第 25 节的 MySQL 记忆库并使用 --mysql 时优先写入 MySQL。其他模式默认 `--agent` 以 InMemorySaver 保存本次进程内的问答。需要退出后继续时指定会话名。

```bash
.venv/bin/python manual_query.py --mysql --agent --session revenue-q1
```

先问“2026 年第一季度已支付订单的总金额是多少？”，接着输入“按地区拆分”。输入 `/history` 查看当前可用问答，`q` 退出。重新运行同一命令可继续提问。换一个会话名可以独立讨论其他问题，`/clear` 会删除当前会话的检查点。

- [会话层](src/data_agent/agent/memory.py) 通过 thread_id 分区。CLI 同时按模型服务、模型、数据源、数据库账号及字段白名单区分。Python 调用者应自行按用户和数据源隔离 thread_id，单进程内复用 Agent。未传 thread_id 的调用保持独立，传入时使用 `agent.run(question, thread_id="demo")`。
- 每次提问重新注入一份系统指令，加载最近最多 6 组完整问答，历史正文合计不超过 12000 个字符。可通过 Agent 的 max_history_turns 和 max_history_chars 调整。按最新到最旧选取，遇到超出预算的整组即停止；若最近一组本身过长，下次提问通过摘要读取要点。该限制不计系统消息、本次问题或当前工具调用，也不是 Token 计量。
- 原始工具消息只在内层执行图中使用。历史上下文仅使用已完成的问答。每次提问重置模型轮数、工具调用 ID 和 SQL 修正次数。查询失败不会作为成功问答加入历史。
- SQLite 模式下，命名会话在项目目录 `.dataagent/sessions.sqlite` 明文保存检查点，可能包括回答里的 SQL 和数据。历史窗口限制模型输入，旧检查点仍可留在磁盘，直到清空会话。请勿上传该目录。多个进程不要同时操作同一个会话。历史问答会随追问发给配置的模型服务。

## 18. 滚动摘要与 LangGraph Store 长期记忆

```bash
.venv/bin/python manual_query.py --agent --mysql --user alice --session q1
```

1. 输入 `/remember 金额单位=万元`，再问“按地区统计 2026 年第一季度营收”。输入 `/memories` 检查偏好和成功查询的方法。普通聊天不自动修改偏好。
2. 连续追问超过 6 轮后，输入 `/history` 查看近期原文，`/summary` 查看移出窗口的早期要点。
3. 退出后改用 `--session q2`，其他参数保持相同。输入 `/memories` 可查看共享的偏好与分析方法。新会话不携带 q1 的问答和摘要。询问相似问题时模型可参考历史 SQL 模板，但仍需按当前目录和口径发起新查询。
4. 用 `/forget pref:金额单位` 或 `/forget case:实际编号` 删除指定记忆。用 `/forget-all` 清空本用户在当前配置下的长期记忆；用 `/clear` 删除当前会话检查点及摘要。两类删除彼此独立。

[本地摘要](src/data_agent/agent/summary.py) 提取移出窗口的问题和回答开头，去除完整代码块，保留初始目标与最近移出的问答要点，最多 1600 字符。该预算独立于最近 6 轮和 12000 字符的原文窗口。摘要不额外调用模型，可能遗漏早期细节。新近明确更正优先。

[长期记忆](src/data_agent/agent/long_term.py) 使用 LangGraph BaseStore，按用户标识、模型与数据源权限范围隔离。默认用户为 local。MySQL 模式使用第 25 节的 agent_memories 表。其他模式下，命名会话使用本地 SqliteStore，存储在 `.dataagent/memory.sqlite`，会话检查点仍在 sessions.sqlite。无 --session 时使用 InMemoryStore，退出即失效。用户标识仅用于本地分区，不提供身份认证。升级前未分区的旧检查点不会自动合并。

偏好最多 8 项，同名覆盖。成功查询后记录分析主题、工具步骤、聚合与分组字段，最多保留 50 个去重案例，每例最多 3 条 SQL 模板。SQL 数值与字符串字面量替换为 ?，模板仍含表名、列名和别名。按主题关键词重合度最多召回 2 例，无匹配不注入。执行成功不保证口径正确，模板仅是参考，不自动重放。原始结果行和完整问答不进入 Store，但可能出现在会话检查点中。两类本地文件均为明文，相关上下文会发送给所选模型服务。

Python 中可用 `Agent(model, registry, long_term=LongTermMemory(store, user_id, scope))`，从 data_agent.agent.long_term 导入 LongTermMemory。由调用方传入受信任的用户和权限范围标识，并在同一用户的不同会话间共享 Store。未传 long_term 时保持原有独立会话行为。

## 19. 第七阶段 · Planner 与查询任务状态跟踪

运行 `.venv/bin/python manual_query.py --demo-plan`，无需密钥。脚本模拟模型生成两项有依赖的计划，真实查询 SQLite 示例订单，预期已支付总额为 12500，明细为两笔。

要使用真实模型，启动 `.venv/bin/python manual_query.py --mysql --agent --session q1`，逐行输入：

```text
分别统计 2026 年第一季度各地区和各品类的已支付金额
/tasks
/plan 先查已支付金额最高的地区，再查询该地区的订单明细
/tasks
```

[Planner](src/data_agent/agent/planner.py) 根据本轮问题的关键词识别多指标、趋势、对比与先后步骤。简单问题不增加模型请求。输入 /plan 加问题可强制进入规划。规划调用只提供 create_plan 结构定义，目标明确时生成 1–5 个查询任务，存在歧义时可返回澄清问题。规划消耗一次模型预算，默认总上限仍为 8 轮模型请求、16 次业务工具请求。

[运行时](src/data_agent/agent/runtime.py) 在计划模式下为 query_sql 增加 task_id 参数，分发前移除该字段。任务按顺序从 1 编号，依赖只能引用前序编号。独立任务可以同轮提交，仍按顺序执行；有依赖的任务须等上轮结果。0 表示辅助查询。没有任务计划时仍使用原来的工具参数。

- 终端实时显示待处理、执行中、已完成、失败。SQL 校验失败后可用同一任务编号和新的调用 ID 修正。执行成功仅证明关联查询运行成功，不保证业务语义正确。
- 模型提前提交报告时，预算允许则提醒一次。仍有遗漏时终止并列出未完成项。规划失败、执行异常和预算不足不会作为成功问答写入历史。
- /tasks 展示本会话最近一次成功返回的提问所对应的任务快照。简单问题和澄清会清空快照。命名会话重启后可恢复快照，/clear 会一并清除。失败轮次通过终端查看，暂不支持从中断步骤继续。

## 20. 第 08–13 阶段 · 指标校验、证据与分析报告

- 08 · `query_sql` 支持 `metric_name` 和 `period_text`。当前标准指标为 `revenue`，检查 orders 单表、SUM(amount)、已支付过滤和 paid_at 时间范围。明确传入统计周期时核对起止日期。省略周期时仅尝试识别问题中的单个月份或季度。直接调用底层 execute_sql 只执行安全校验。
- 09 · 每轮查询和分析证据从 E1 开始编号。查询保留提交 SQL 和实际 SQL。执行时多取一行检测截断，额外行不进入结果。空结果、NULL、截断、未知引用及部分未匹配数字会产生提示。数字匹配仅供复核，无法保证结论正确。
- 10 · 同轮重复失败 SQL 会被拦截。字段或表不存在时刷新目录并让模型修正。MySQL 连接丢失时重试一次。
- 11 · time_range 返回左闭右开的日期范围，最近 N 个月包括当月。calculate 根据本轮查询列计算差值、增长率、占比、比值和加权平均。
- 12 · contribution 支持分组加法及双因子乘法、比值拆解。加法按缺失分组为零处理，拒绝截断、分页和去重计数。调用方仍须核对两期统计范围和可加性。贡献值不能证明因果关系。
- 13 · 使用 Agent.run_report 获取 Report，调用 markdown() 或 model_dump(mode="json") 输出。Agent.run 保留纯文本返回方式。

运行 `.venv/bin/python manual_query.py --mysql --tools`，在同一工具会话中逐行输入以下命令。样例库应返回 -36.00%。

```text
query_sql {"metric_name":"revenue","period_text":"2026年1月","sql":"SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' AND paid_at >= '2026-01-01' AND paid_at < '2026-02-01'"}
query_sql {"metric_name":"revenue","period_text":"2026年2月","sql":"SELECT SUM(amount) AS revenue FROM orders WHERE status='paid' AND paid_at >= '2026-02-01' AND paid_at < '2026-03-01'"}
calculate {"operation":"growth_rate","source":"E2.revenue","other":"E1.revenue"}
```

## 21. 第 14 阶段 · 本地 FastAPI 服务

在 .env 配好 MySQL 和模型。使用单进程启动，令牌至少 24 个字符。令牌与模型密钥分开管理。

```bash
export DATA_AGENT_API_TOKEN="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"
.venv/bin/python -m uvicorn data_agent.api.main:app --app-dir src --host 127.0.0.1 --port 8000
```

在具有相同令牌的终端请求。也可以在两个终端分别将 DATA_AGENT_API_TOKEN 设为同一随机值。

```bash
curl -N http://127.0.0.1:8000/agent/stream \
  -H "Authorization: Bearer $DATA_AGENT_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"question":"2026年第一季度营收是多少？","thread_id":"demo"}'
```

### 任务订阅、暂停与恢复

安装 pyproject.toml 中的依赖后运行 `docker compose up -d --wait`。已有部署也需要更新 MySQL 服务，初始化脚本会创建 agent_run_snapshots 表并授权给独立记忆账号。将 `DATA_AGENT_REDIS_URL=redis://127.0.0.1:6379/0` 加到 .env 并重启 API。多节点需使用相同的 Redis、MySQL 记忆库、业务配置、模型、代码版本及固定访问令牌。Redis 仅绑定本机，跨主机请使用受保护的专用服务。

省略 Redis URL 时使用进程内 FakeRedis，只适合单进程调试，重启会丢失事件与任务索引。没有配置 MySQL 记忆账号时，快照仅存于事件后端。任务、事件和暂停保留期约 24 小时，过期 MySQL 快照在后续保存时清理。数据包含对话、SQL、结果与工具参数，按敏感数据保护。

所有任务接口使用相同的 Bearer 鉴权。以下路径以 /agent/runs 为前缀。

| 方法与相对路径 | 用途 |
|---|---|
| POST / | 向 /agent/runs 提交 question、thread_id，取得 run_id |
| GET /{run_id} | 查看状态 running、stopping、paused、completed 或 failed |
| GET /{run_id}/stream | 以 Last-Event-ID 请求头传入最后处理的 Redis Stream ID，默认 0-0，从下一条开始补发并实时订阅 |
| POST /{run_id}/stop | 请求协作式暂停。收到 paused 事件后才能恢复 |
| POST /{run_id}/resume | 沿用原 run_id，从快照指定的节点恢复，重新订阅时携带原游标 |

网页短暂断线后自动重连，重试用尽可手动连接。刷新后在同一标签页重新设置令牌，按 sessionStorage 中的任务 ID 重放。暂停会保留会话，其他提交返回 409，直到恢复完成或保留期结束。模型请求和单次工具执行不会被强杀。Redis 锁租期 60 秒，每 20 秒续租。执行线程随服务进程退出，进程崩溃不会自动生成快照或由其他节点接管。同步 /agent/query 共用会话锁，不提供续传。

GET /health 用于存活检查。POST /agent/query 返回完整 JSON。POST /agent/stream 依次发送 start、进度 progress、report 或 error、done，等待期间有心跳。模型正文整轮返回。默认单令牌模式下持有令牌者可访问本地用户的会话。thread_id 用于续聊，启用 MySQL 记忆后可跨重启恢复。事件与报告可能包含 SQL 和原始数据。

## 22. 第 15 阶段 · 回归评测和执行追踪

```bash
.venv/bin/python -m pytest -q
PYTHONPATH=src .venv/bin/python -m data_agent.evaluate
```

第二条命令使用 .env 指定的 dataagent_demo 案例库与固定模型决策，运行真实 LangGraph、目录、只读查询和分析工具。验证季度营收、两个月营收、环比、变化额和归因残差。样例数据被修改后基准值可能失效。该评测不衡量真实模型选工具的准确率。Report.trace 记录各次工具调用的 ID、状态、耗时、错误码和证据编号。

<a id="web-ui"></a>
## 23. 网页对话与可视化

在项目根目录配置好 .env 中的数据库和模型参数后运行以下命令。若已经启动过第 21 节的服务，请先停止旧进程，或直接用更新后的服务访问根路径。

```bash
.venv/bin/python start_web.py
```

1. 打开 [本地工作台](http://127.0.0.1:8000/)。网页由 FastAPI 托管，无需安装 Node。首次展示的三份示例来自 Docker 初始化数据快照。
2. 在「连接设置」输入 DATA_AGENT_API_TOKEN。未配置时启动脚本在本机终端显示一次性生成的临时令牌，服务重启后会变化。请勿粘贴模型密钥。终端日志和导出的 JSON 需妥善保管。
3. 点击「新建对话」或直接提问。示例不会进入真实会话。可尝试“按区域汇总 2026 年第一季度已支付营收，从高到低排序”，再追问“拆解一下各区域的变化”。真实问题、元数据和工具结果将提交给配置的模型服务。
4. 点击图表右上角切换可用图表和表格视图。折线和柱状图按查询返回顺序等距排列，散点图使用数值坐标。多指标可切换数值列。单行、超过 500 行或缺少可用数值列时显示表格。分期汇总可按指标名和周期合并展示，请核对各期 SQL 的过滤条件。图表按浏览器数值精度显示，精确值请查看数据表。
5. 展开报告下方的证据和执行过程查看 SQL、任务及调用耗时。导出 JSON 包含当前对话已完成报告和原始数据。

访问令牌仅保存在页面内存，刷新后需要重新填写。开启 MySQL 记忆后，连接成功会载入最近会话列表。点击暂停会请求在下一安全位置保存进度，网络断开时后台继续执行。多用户访问请启用第 5.4 节的角色策略。

## 24. 通过查询证据生成图表

在网页选择「商品品类销售分布」可以直接预览环形饼图。真实对话可尝试以下问题。

- 按区域汇总 2026 年第一季度已支付营收，用饼图显示构成。
- 查询已支付订单的购买数量与金额，用散点图展示两者的关系。

Agent 可以调用 `charts`，传入本轮查询的证据 ID、图表类型、横纵轴和标题。示例参数如下。

```json
{"source":"E1","kind":"pie","x":"region","y":"revenue","title":"区域营收构成"}
```

后端检查查询来源、列名与数值，生成引用原始证据的绘图配置。网页优先使用指定配置，否则按问题关键词和结果列选择视图。同一查询仅展示最后一次成功配置的图，原始数据仍可切回表格查看。用户可切换可用坐标轴和指标，点击图表右上角的下载按钮保存当前 SVG。命令行和 JSON 报告保留配置与证据，图像在浏览器本地生成，无需图床。

每图支持 2 至 500 行。散点图需要两列数值。饼图按当前返回分组之和计算百分比，要求 2 至 10 个不同分组、非负数值、总和大于零且结果未截断。分组是否互斥、指标能否相加以及筛选范围仍需根据 SQL 核实。图表使用浏览器数值精度，精确值以查询结果为准。

## 25. MySQL 记忆表与迁移

[统一建库与初始化](compose.yaml) · [LangGraph 持久化实现](src/data_agent/agent/mysql_memory.py)

业务查询使用原有只读账号。单独的 dataagent_memory_app 仅对 dataagent_memory 下的两张表拥有查询、插入、修改和删除权限。两张表均使用 InnoDB 和 utf8mb4，应用时间戳为 UTC。

| 表 | 主键 | 内容 | 读取索引 |
|---|---|---|---|
| agent_threads | scope_id, thread_id | title、history 近期问答、summary 滚动摘要、tasks 任务、checkpoint_id、graph_state 和 metadata | scope_id, updated_at DESC |
| agent_memories | scope_id, kind, memory_key | prefs 的 payload 保存偏好，cases 保存主题、工具步骤和带占位符的 SQL 模板 | scope_id, kind, updated_at DESC |

scope_id 由用户标识、模型与服务地址、业务库地址、库名、只读账号和列白名单计算。更换这些配置会切换记忆范围。长期记忆跨会话共享，不依赖具体 thread_id，因此清空会话不会删除偏好或分析案例。未启用 RBAC 时网页默认与 CLI 的 local 用户共享范围，访问令牌持有人可读取该范围的历史问答。

### 在新的本机案例环境启用

项目根目录运行 `docker compose up -d --wait`。第 25 节和业务库共用同一个 [compose.yaml](compose.yaml)。已有项目 .env 配置可直接复用。新环境的密码配置与验证见 [Docker 说明](docker/mysql/README.md)。

如需迁移旧版 SQLite 记忆，先停止其他写入，确认本机 .dataagent 文件来自可信项目，再执行以下命令。只复制当前模型、业务库和指定用户范围内最新成功会话和长期记忆，已有键跳过，保留原文件。不同用户分别执行。

```bash
.venv/bin/python docker/mysql/import_memory.py --user local
```

外部 MySQL 8.0 可由管理员参考 compose.yaml 中的表结构与授权范围配置。在 .env 配置 DATA_AGENT_MEMORY_USER 和 DATA_AGENT_MEMORY_PASSWORD。主机与端口默认沿用业务库，可按 .env.example 覆盖。连接失败时请检查配置，应用不会自动退回临时记忆。

### 恢复与清理

- 重启 start_web.py 后，在「连接设置」保存访问令牌，点击「已保存的会话」继续。GET /agent/threads 返回最近 50 个会话，GET /agent/history?thread_id=local 返回近期问答，两者均需 Bearer 鉴权。
- 命令行运行 `.venv/bin/python manual_query.py --mysql --agent --session local`。使用 /history、/summary、/tasks 和 /memories 检查状态。/clear 删除当前会话，/forget-all 删除当前作用域长期记忆。未配置记忆库时继续使用原有内存或 SQLite 模式。
- 每个会话保留最新成功检查点，默认最近 6 轮且合计不超过 12000 字符，较早内容压缩为摘要。此存储仅支持外层对话图的退出保存，不支持任意节点恢复和历史版本回滚。每个范围最多 8 项偏好与 50 个分析案例。
- 问答和摘要以明文存储，可能包含业务信息。原始工具结果、图表和完整报告未单独归档。重开会话时如需原图，请提前导出报告或重新查询。记忆表跟随 MySQL 数据卷保存，删除卷会丢失记忆。

## BIRD Dev 单轮 Text-to-SQL 基线

解压 BIRD Dev，确保目录中有 dev.json 和 dev_databases/<db_id>/<db_id>.sqlite。
在仓库根目录执行以下命令，按实际情况修改数据路径。

```bash
BIRD="$HOME/Downloads/dev_20240627"
# 离线验证参考 SQL，不调用模型
PYTHONPATH=src .venv/bin/python -m data_agent.bird "$BIRD" --check --limit 120
# 真实模型调用，使用 .env 的模型配置，产生 API 用量
PYTHONPATH=src .venv/bin/python -m data_agent.bird "$BIRD" --limit 10 --seed 42 --out .dataagent/bird/dev10
```

按 difficulty 比例分层抽样。--limit 0 代表全量，改变规模或模型时请使用新输出目录。
每题一次请求，temperature=0，输入为 SQLite 建表语句、官方 evidence 和问题。无示例、工具、纠错或 Agent 循环。
标准 SQL 只在本地执行。独立的 SQLite 只读执行器允许 JOIN 等基准题所需语法，不改变业务 MySQL 的安全规则。

按 [BIRD EX 参考实现](https://github.com/AlibabaResearch/DAMO-ConvAI/blob/main/bird/llm/src/evaluation.py) 比较返回行集合，忽略重复行和行顺序，保留列顺序。
EX = 结果集合相同的题数 / 总题数。预测 SQL 错误或超时计错，每条 SQL 默认 30 秒，使用 SQLite 进度回调检查。
参考 SQL 或 API 异常会中止运行，可用相同命令续跑。manifest.json 保存配置和题号，results.jsonl 逐题保存预测及状态，
summary.json 汇总总体和各难度 EX。重复执行会复用已完成题目，独立复测请另选目录。
小样本结果仅用于验证链路，不能作为完整 Dev 成绩。

## 可复现的对照评测与错题诊断

[评测系统使用说明](docs/评测系统使用说明.md)涵盖环境准备、分组评测、结果读取和工程专项测试。

在项目根目录运行。所有模型请求使用 .env 配置并消耗 API 用量。BIRD 仅使用公开数据，业务评测必须连接独立的、未混入真实记录的合成演示库，禁止连接生产库。模型可见工具样本，裁判和诊断器可见参考数据。原始输出含问题、SQL、工具参数和结果，仅保存在本机受限目录，禁止公开上传。

```bash
export PYTHONPATH=src
BIRD="$HOME/Downloads/dev_20240627"
OUT=.dataagent/eval
.venv/bin/python -m data_agent.evaluation.bird_run "$BIRD" "$OUT/base" --mode baseline
for mode in schema probe agent; do
  .venv/bin/python -m data_agent.evaluation.bird_run "$BIRD" "$OUT/$mode" --mode "$mode"
done
# 以下端口对应独立测试库，若端口已被使用，先更换
DATA_AGENT_DB_PORT=13389 DATA_AGENT_REDIS_PORT=16389 docker compose -p mydato-evaluation up -d --wait
DATA_AGENT_DB_PORT=13389 .venv/bin/python -m data_agent.evaluation.business "$OUT/business100"
.venv/bin/python -m data_agent.evaluation.diagnose "$OUT/agent" --bird-root "$BIRD" --limit 3
.venv/bin/python -m data_agent.evaluation.diagnose "$OUT/business100" --limit 3
.venv/bin/python -m data_agent.evaluation.report "$OUT"
```

- 默认 BIRD 120 题，seed 42。四组使用同一份 dev.json 和题号。schema 使用全量 M-Schema，probe 加入按需探查，agent 再提供 SQL 试执行反馈。模型决定是否调用工具。试查只读、最多采样 5 行，评分执行最终 SQL。增强组是 SQLite 专用评测循环，与线上 MySQL 策略隔离。
- 业务组使用真实 LangGraph Agent 和 MySQL 工具，四个时间窗口、五个地区范围、四种聚合构成 80 道单值题，另有 20 道柱状图题。Gold SQL 独立执行。可用 --judge 指定同一服务的其他裁判模型。原始规则严格比较聚合表达式与数值，事后复核单列非空 COALESCE 等价结果。
- 每组 manifest.json 记录题号和配置，cases/ 按题号原子落盘，重复命令跳过已完成项。更换模型、代码、提示词或数据库后请使用新的 OUT。不要让两次执行同时写同一目录。--workers 控制并发。
- 评测 Trace 随 cases 保存，业务 run_id 为本地评测标识。诊断 CLI 可传 --id 题号或业务 run_id，检查轮次、首次出现、证据和 SQL。诊断只访问本次评测提供的 Trace，未开放线上用户日志接口。诊断结果是候选原因。
- report.md 汇总 EX、延迟、Token、业务评分与诊断，paired.json 保存逐题变化。模型采样、网络并发和数据库状态均可能影响结果。评测集未做人类评分校准。

### 综合业务场景评测

`--suite scenarios` 加载独立的综合题集，共 23 个场景，其中 7 个为多轮对话。覆盖趋势、排名、占比、环比、多指标、地区归因、术语、空结果、追问、澄清和更正。每个场景用独立 Agent 和会话，同一场景的后续问题共享会话历史。标准事实由合成演示库的查询结果和 Python 计算生成，只有评分器能看到标准答案。

```bash
DATA_AGENT_DB_PORT=13389 PYTHONPATH=src .venv/bin/python -m data_agent.evaluation.business .dataagent/eval/scenarios --suite scenarios
```

生成题集和标准答案时可加 `--gold-only`，并使用单独的输出目录。运行完成后，`dataset.json` 保存每轮问题和标准事实，`cases/` 保存逐轮报告、裁判分数和 Trace，`summary.json` 分别统计场景、轮次和类别。所有轮次通过才计为场景通过。澄清轮检查是否提前查数，图表轮核验类型和来源数据，其余题检查查询证据并由裁判核对文字答案和数值。前序 Agent 执行失败时，依赖该轮的后续问题记为阻断。

用 `data_agent.evaluation.diagnose` 可诊断场景的首个未通过轮次。综合结果位于默认的 `.dataagent/eval/scenarios` 时，`data_agent.evaluation.report .dataagent/eval` 也会汇总该题集。
