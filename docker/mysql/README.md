# DataAgent Docker MySQL

所有建库、建表、账号授权和样例数据都在项目根目录的 [compose.yaml](../../compose.yaml)。启动 Docker Desktop 后，在项目根目录执行：

```bash
docker compose up -d --wait
```

已有配置请继续使用原 .env，保留原始密码、项目名 dataagent-demo 和 mysql_data 卷。新环境首次启动前，根据 [.env.example](../../.env.example) 设置数据库参数。为 DEMO_MYSQL_ROOT_PASSWORD、DATA_AGENT_DB_PASSWORD、DATA_AGENT_MEMORY_PASSWORD 各生成一份不同的随机密码，可分别运行 `openssl rand -hex 32`。请勿提交 .env。账号已经存在时，修改环境变量不会重置数据库密码。

| 数据库 | 表 | 应用账号 |
|---|---|---|
| dataagent_demo | customers、products、orders | data_agent 只读 |
| dataagent_memory | agent_threads、agent_memories、agent_run_snapshots | dataagent_memory_app 仅可读写这三张表 |

MySQL 8.0 仅映射本机 127.0.0.1，默认端口 3308。每次容器启动都会检查并创建缺失的库和表。只有三张业务表全部为空时才在一个事务中写入 4 个客户、4 个商品和 12 笔订单。9 笔已支付，合计 35,750 元。记忆表不填充样例。启动不会修改已有表的列定义。旧版 SQLite 记忆的可选导入见[MySQL 记忆表与迁移](../../docs/服务与配置.md#memory)。

```bash
docker compose ps
docker compose exec mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "SHOW TABLES FROM dataagent_demo; SHOW TABLES FROM dataagent_memory;"'
PYTHONPATH=src .venv/bin/python -m data_agent.evaluate
```

运行 `docker compose stop` 暂停，使用上方启动命令恢复。排障用 `docker compose logs --tail=60 mysql`。请勿用 down -v 重建，删除卷会丢失业务数据和历史记忆。
