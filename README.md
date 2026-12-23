# DataAgent

DataAgent 让你用自然语言查询 MySQL。你可以问“上季度营收是多少？”，再追问“按地区拆分”。回答附带图表、执行过的 SQL 和查询结果，方便核对数字和业务口径。

[离线演示](#demo) · [启动网页版](#web-ui) · [服务与权限](docs/服务与配置.md) · [Agent 工作原理](docs/Agent工作原理.md) · [评测系统](docs/评测系统使用说明.md)

## 快速上手

在项目根目录使用 Python 3.11 或更高版本安装依赖。以下命令适用于 macOS 和 Linux。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

<a id="demo"></a>
### 离线演示

无需模型密钥或 Docker。脚本模拟模型决策，实际调用工具并查询内置的 SQLite 示例库。

```bash
.venv/bin/python manual_query.py --demo
```

看到“已支付订单总金额为 12500。”即表示演示成功。要查看多步查询如何执行，可将参数换成 `--demo-plan`。

<a id="web-ui"></a>
### 启动网页版

网页版使用真实模型、MySQL 和 Redis。先启动 Docker，并确认本机端口 3308、6379 和 8000 可用。

**第一步，准备配置。** 复制[配置模板](.env.example)，已有的 `.env` 会保留。

```bash
cp -n .env.example .env
```

编辑 `.env`，填写以下配置。使用本地演示库时，其余项可保留默认值。

| 配置项 | 填写内容 |
|---|---|
| `OPENAI_API_KEY`、`DATA_AGENT_MODEL` | 模型密钥和支持工具调用的模型名 |
| `OPENAI_BASE_URL` | 可选，使用兼容服务时填写 API 根地址 |
| `DEMO_MYSQL_ROOT_PASSWORD`、`DATA_AGENT_DB_PASSWORD`、`DATA_AGENT_MEMORY_PASSWORD` | 首次建库时分别运行 `openssl rand -hex 32` 生成三个不同的密码。已有库请沿用原密码 |

**第二步，启动数据库和网页服务。**

```bash
docker compose up -d --wait
.venv/bin/python start_web.py
```

打开[本地工作台](http://127.0.0.1:8000/)，在「连接设置」中输入访问令牌。默认使用终端打印的临时令牌。已配置固定令牌或角色权限时，使用对应的访问令牌。请勿在网页中填写模型密钥。

**第三步，核对一次查询。** 新建对话，依次提问。

> 2026 年第一季度已支付订单的总金额是多少？
>
> 按地区拆分，从高到低排序，用柱状图展示。

首次初始化的 MySQL 演示库中有 9 笔已支付订单，合计 **35,750 元**。展开报告中的证据可查看 SQL 和原始结果。离线演示和网页版使用不同的数据集。

## 一次提问如何执行

1. **理解问题**。LangGraph 编排模型和工具。复杂问题可拆成多个任务，遇到歧义时可追问。
2. **确认口径**。Agent 查看 M-Schema 和业务词典，必要时查询字段的实际取值。
3. **执行查询**。系统校验只读 SQL 和表列白名单。启用 RBAC 后，系统通过 sqlglot 改写 SQL，限制用户可见的行和列。
4. **返回报告**。网页通过 SSE 接收进度和报告。断线后可补收事件，主动暂停后可从快照继续执行。

> **接入真实数据前**，请确认模型服务可以接收问题、表结构和查询结果。当前版本不会自动脱敏。多用户使用前请[配置角色权限](docs/服务与配置.md#rbac)。本地 CLI 不经过网页鉴权。

## 开发与评测

运行测试套件。BIRD 对照实验、业务问答评分和失败诊断的命令见[评测系统使用说明](docs/评测系统使用说明.md)。

```bash
.venv/bin/python -m pytest -q
```

| 想做什么 | 从哪里开始 |
|---|---|
| 初始化示例库、检查账号和端口 | [Docker 建库说明](docker/mysql/README.md) |
| 接入业务库、配置权限、迁移会话 | [服务与配置](docs/服务与配置.md) |
| 调用 API、断线重连、暂停和恢复 | [任务接口与事件游标](docs/服务与配置.md#runs) |
| 调试工具、规划、记忆和图表 | [Agent 工作原理与源码导航](docs/Agent工作原理.md) |
| 比较 SQL 准确率、回查失败题目 | [评测系统使用说明](docs/评测系统使用说明.md) |
