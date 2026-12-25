# DataAgent

用自然语言查询 MySQL，连续追问，并在报告里核对 SQL、原始结果和图表。

> **提问**　2026 年第一季度已支付订单有多少笔，合计多少元？<br>
> **追问**　按地区拆分，从高到低排序，用柱状图展示。

| 你想做什么 | 需要准备 | 可以验证什么 |
| --- | --- | --- |
| [离线跑通一次查询](#demo) | Python 3.11+ | 查看工具调用和 SQLite 查询结果 |
| [在网页里连续提问](#web-ui) | Python 3.11+、Docker Compose、支持工具调用的模型 | 核对 MySQL 示例数据、图表和 SQL |
| [接入自己的业务库](docs/服务与配置.md) | 只读账号、表列白名单、业务指标 | 检查可见字段、指标口径和用户权限 |

## 安装

在项目根目录运行以下命令（macOS / Linux）。网页由 FastAPI 托管，无需单独安装前端依赖。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

<a id="demo"></a>

## 离线演示

无需模型密钥或 Docker。脚本模拟模型决策，实际调用工具并查询内置的 SQLite 示例库。

```bash
.venv/bin/python manual_query.py --demo
```

终端会依次显示 `list_tables`、`describe_table`、`get_metric` 和 `query_sql` 的调用。最后一行应为「已支付订单总金额为 12500。」离线示例只有 3 笔订单，与下方 MySQL 演示库的数据不同。

<a id="web-ui"></a>

## 启动网页版

网页版使用真实模型、MySQL 和 Redis。先启动 Docker，并确认本机端口 3308、6379 和 8000 可用。

### 1. 配置模型和数据库

复制[配置模板](.env.example)，已有的 `.env` 会保留。

```bash
cp -n .env.example .env
```

编辑 `.env`，填写以下配置。使用本地演示库时，其余项可保留默认值。

| 配置项 | 填写内容 |
|---|---|
| `OPENAI_API_KEY`、`DATA_AGENT_MODEL` | 模型密钥和支持工具调用的模型名 |
| `OPENAI_BASE_URL` | 可选，使用兼容服务时填写 API 根地址 |
| `DEMO_MYSQL_ROOT_PASSWORD`、`DATA_AGENT_DB_PASSWORD`、`DATA_AGENT_MEMORY_PASSWORD` | 首次建库时分别运行 `openssl rand -hex 32` 生成三个不同的密码。已有库请沿用原密码 |

### 2. 启动 MySQL、Redis 和网页服务

```bash
docker compose up -d --wait
.venv/bin/python start_web.py
```

打开[本地工作台](http://127.0.0.1:8000/)，在「连接设置」中输入访问令牌。默认使用终端打印的临时令牌。已配置固定令牌或角色权限时，使用对应的访问令牌。请勿在网页中填写模型密钥。

### 3. 核对查询和追问结果

新建对话，依次输入页首的两个问题。使用 [Compose 初始数据](compose.yaml) 时，第一问应得到 **9 笔已支付订单，合计 35,750 元**。追问后，柱状图应按以下顺序展示。

| 地区 | 华东 | 华北 | 华南 | 西南 |
| --- | ---: | ---: | ---: | ---: |
| 已支付金额（元） | 13,000 | 12,500 | 6,000 | 4,250 |

展开报告下方的证据，检查两次查询是否都按支付时间 `paid_at` 筛选第一季度，并且只统计 `status = 'paid'` 的订单。四个地区的金额相加应等于第一问的总额。详见[营收指标定义](src/data_agent/catalog/metrics.yaml)。

### 启动排查与停止

- **网页打不开**　检查启动终端的报错，用 `curl http://127.0.0.1:8000/health` 确认 API 是否运行。
- **令牌失效**　使用临时令牌时，每次重启服务都要复制新令牌。刷新网页后需重新填写。
- **数据库连接失败**　运行 `docker compose ps` 检查服务状态。已有数据卷请沿用原密码，修改 `.env` 不会重置已有账号。详见 [Docker 建库说明](docker/mysql/README.md)。
- **停止本地服务**　在网页服务终端按 `Ctrl+C`，再运行 `docker compose stop`。保留数据卷即可保留订单和会话。

## 一次提问如何执行

1. **理解问题**。单个 LangGraph Agent 加载[数据分析 Skill](src/data_agent/skills/data-analysis/SKILL.md)。简单问题直接查数，复杂问题由 Agent 调用 `todoWrite` 建立并更新任务清单，遇到歧义时可追问。
2. **确认口径**。Agent 查看 M-Schema 和业务词典，必要时查询字段的实际取值。
3. **执行查询**。系统校验只读 SQL 和表列白名单。启用 RBAC 后，系统通过 sqlglot 改写 SQL，限制用户可见的行和列。
4. **返回报告**。网页通过 SSE 接收进度和报告。断线后可补收事件。后台任务在每次模型和工具调用后保存 LangGraph 检查点，主动暂停或执行节点离线后可[手动继续执行](docs/服务与配置.md#runs)。

> **接入真实数据前**，请确认模型服务可以接收问题、表结构和查询结果。当前版本不会自动脱敏。多用户使用前请[配置角色权限](docs/服务与配置.md#rbac)。本地 CLI 不经过网页鉴权。

## 开发与评测

日常回归运行 `.venv/bin/python -m pytest -q`。如需同时生成测试报告，使用以下命令。

```bash
PYTHONPATH=src .venv/bin/python -m data_agent.evaluation.runner --suite engineering
```

终端会打印本次运行的目录。打开其中的 `report.md` 查看汇总，或在 `engineering/summary.json` 中查找失败用例。

## 文档导航

| 想做什么 | 从哪里开始 |
|---|---|
| 初始化示例库、检查账号和端口 | [Docker 建库说明](docker/mysql/README.md) |
| 接入业务库、配置权限、迁移会话 | [服务与配置](docs/服务与配置.md) |
| 调用 API、断线重连、暂停和恢复 | [任务接口与事件游标](docs/服务与配置.md#runs) |
| 调试工具、规划、记忆和图表 | [Agent 工作原理与源码导航](docs/Agent工作原理.md) |
| 比较 SQL 准确率、回查失败题目 | [评测系统使用说明](docs/评测系统使用说明.md) |
