# 招商业绩流水：签约额入账、冲回与只增不改

会员空间平台招商业务员工作台 v1 的业绩底座。本仓库交付：业绩流水表模型与迁移、
签约/作废事件订阅处理器、禁止改删的数据库触发器、核对脚本、单元与集成测试、口径说明。

对接点：`sales.contract_signed`、`sales.contract_voided` 两个事件（由合同模块发出，
本仓库只消费）。合同与线索在本仓库内是接口桩表，真实系统替换为对应模块的表即可，
字段沿用 `first_year_amount_cents`、`signed_at`、`voided_at`、`owner_id`、`team_id`。

## 技术栈

- Python 3.11+，SQLAlchemy 2，Alembic，PostgreSQL 16（需要真实数据库：唯一约束、
  触发器、`timestamptz` 与 `AT TIME ZONE` 语义都在数据库里验证）
- 测试：pytest，直连 PostgreSQL，不 mock 数据库

## 目录

```
app/models/sales_performance.py      流水表模型（含约束）
app/services/performance_ledger.py   只增写入器：幂等插入、冲回
app/events/subscribers.py            事件分派与快照校验
migrations/versions/0001_sales_perf.py  建表 + 四个触发器 + downgrade
scripts/reconcile_performance.py     核对脚本，差异写 CSV
scripts/seed_demo.py                 虚构数据演示（可重复执行，验证幂等）
tests/                               30 个用例，覆盖 5 条验收标准（含直连 SQL 写入的月份校验）
docs/metrics_definition.md           口径说明
docs/checks/                         逐条验收的原始执行日志
```

## 起一个 PostgreSQL 16

仓库自带 `docker-compose.yml`，其中只有 postgres:16 一个服务，库名 / 用户 / 口令 / 端口
都写在它的 `environment` 与 `ports` 里（当前是 sales_perf / sales_perf / 见该文件 / 5432，
仅用于本机临时卷，不是任何真实环境凭据）。起库并连接：

```bash
docker compose up -d db
docker exec sales-perf-db pg_isready -U sales_perf -d sales_perf   # 退出码 0 = 就绪

# 宿主机上跑测试时的连接串：四段分别对应 compose 里的 POSTGRES_USER / POSTGRES_PASSWORD
# / POSTGRES_DB，地址用回环口、端口用 ports 映射出来的宿主机端口
export DATABASE_URL="postgresql+psycopg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@<回环地址>:<宿主机端口>/<POSTGRES_DB>"
```

能连上的值就是 compose 里那一组（用户 sales_perf、库 sales_perf、宿主机端口 5432、
口令见文件里的 `POSTGRES_PASSWORD`）；换成托管实例时这四段按对方的实际值填。

没有 compose 插件（`docker compose` 报 unknown command）时，用等价的单条命令，
库名 / 用户 / 口令 / 端口与 compose 文件保持同一组值：

```bash
docker run -d --name sales-perf-db -p 5432:5432 \
  -e POSTGRES_DB=sales_perf -e POSTGRES_USER=sales_perf \
  -e POSTGRES_PASSWORD="$(awk '/POSTGRES_PASSWORD:/{print $2}' docker-compose.yml)" \
  postgres:16
```

口令不在命令里写死，而是从 compose 文件里读出来，两边永远同源。

**连接串只从环境变量读取**，代码与测试里没有任何硬编码地址或口令。已有 PostgreSQL 16
（托管实例或本机服务）时，直接把 `DATABASE_URL` 指向它即可，其余步骤不变；用完
`docker compose down -v` 或 `docker rm -f sales-perf-db` 清理临时卷。

## 安装

```bash
python -m venv .venv
. .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

预期输出：`Successfully installed SQLAlchemy-... alembic-... psycopg-... pytest-...`。

## 配置

只从环境变量读取连接信息，仓库内不含任何地址、账号或口令。

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 是 | SQLAlchemy 连接串，形如 `postgresql+psycopg://...`，由部署环境注入 |
| `PERF_SCHEMA` | 否 | 表所在 schema，默认 `public`；测试用一个独立 schema，避免污染公共库 |

```bash
export DATABASE_URL   # 值由部署方的密钥管理提供，不写入仓库、不写进日志
export PERF_SCHEMA=sales2464_demo
```

## 迁移

```bash
python -m alembic upgrade head
```

预期输出（末尾两行）：

```
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_sales_perf, sales performance ledger: ...
```

`downgrade` 会先 `DROP TRIGGER`、再 `DROP FUNCTION`、最后 `DROP TABLE`，顺序不可颠倒。
应用迁移的 schema 会被自动创建。

## 测试

```bash
python -m pytest -q
```

每个用例自动重建一个独立 schema 并跑一遍迁移，结束时不需要清理数据（触发器禁止删除流水）。
预期输出：`30 passed`。

## 演示与核对

```bash
python scripts/seed_demo.py                        # 4 份虚构合同，其中 2 份作废（含一份跨年作废）
python scripts/reconcile_performance.py --out diff.csv
echo $?                                            # 0
```

`seed_demo.py` 用固定的 uuid5 生成事件 id，重复执行会走幂等分支（输出 `duplicate`）。
`reconcile_performance.py` 只读运行，两层核对（月度层 + 合同层）差异为 0 时退出码 0，
`diff.csv` 里只有 `contract` 审计行与 `contract_row` 明细行；人为制造差异后退出码 1，
差异行逐条给出差额，stderr 还会给出不平衡合同的原因。逐字段含义见 `docs/metrics_definition.md` 第 5 节。

## 验收对照

| AC | 内容 | 用例 |
| --- | --- | --- |
| 1 | 同一 `contract_signed` 投递两次只生成 1 条 | `tests/test_ac1_idempotency.py` |
| 2 | 转派后 `owner_id` 仍为签约时负责人 | `tests/test_ac2_ownership.py` |
| 3 | 作废生成 1 条负数 reversal，原记录未改 | `tests/test_ac3_reversal.py` |
| 4 | 对流水 UPDATE 被数据库拒绝 | `tests/test_ac4_immutability.py` |
| 5 | 核对脚本差异 0、退出码 0（含跨月冲回的合同层核对） | `tests/test_ac5_reconcile.py` |

时区边界与数据库侧月份校验见 `tests/test_period_month_guard.py`，迁移升降级见
`tests/test_migration.py`。逐条原始日志在 `docs/checks/`。

## 设计要点

- **归属快照**：`owner_id` / `team_id` 在入账瞬间写死，与线索表无级联更新；事件缺快照时
  拒绝入账而不是回查线索表。
- **幂等键是一次事件**：重放被唯一约束吸收；同一合同两条 `signed` 属业务异常，由核对脚本
  报差异，而不是静默合并。
- **只增不改在数据库里**：行级 + 语句级触发器拦 UPDATE/DELETE，语句级拦截 TRUNCATE，
  SQLSTATE `P0001`，应用层没有旁路。
- **上海时区**：`period_month` 由处理器按 `Asia/Shanghai` 计算，数据库再校验一次，
  两侧不一致即拒绝写入。

## 数据与保密

仓库内全部为虚构数据（虚构合同号、虚构线索名），不含任何真实个人或企业信息，
不含客户名称；连接信息只从环境变量注入。
