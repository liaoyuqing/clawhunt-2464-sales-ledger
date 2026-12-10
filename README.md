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
tests/                               25 个用例，覆盖 5 条验收标准
docs/metrics_definition.md           口径说明
docs/checks/                         逐条验收的原始执行日志
docker-compose.yml                   本地 PostgreSQL 16（仅复选用，含仅供该卷使用的临时口令）
```

## 用 Docker 起一个 PostgreSQL 16

不想手工装库就用仓库自带的 compose（只起一个 PG16，无其他组件）：

```bash
docker compose up -d db                    # 等健康检查通过，约 5–10 秒
export DATABASE_URL="postgresql+psycopg://sales_perf:sales_perf_dev_only@db:5432/sales_perf"
```

> 上面串里的口令只属于这份 compose 的临时数据卷，不是任何真实环境的凭据。
> 从宿主机直连容器时，把主机名 `db` 换成 `$(docker compose port db 5432 | cut -d: -f2)` 所在主机的地址即可；
> 用 compose 网络内的其他容器连则保持 `db`。

```bash
docker compose exec db pg_isready -U sales_perf -d sales_perf   # 输出 accepting connections
docker compose down -v                      # 收工，连数据卷一起删
```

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
# 业务表默认建在 public，无需设置 PERF_SCHEMA；只有 pytest 会把表建到用例级临时 schema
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
预期输出：`25 passed`。

## 演示与核对

```bash
python scripts/seed_demo.py                        # 3 份虚构合同，其中 1 份作废
python scripts/reconcile_performance.py --out diff.csv
echo $?                                            # 0
```

`seed_demo.py` 用固定的 uuid5 生成事件 id，重复执行会走幂等分支（输出 `duplicate`）。
`reconcile_performance.py` 只读运行，差异为 0 时退出码 0、`diff.csv` 只有表头；
人为制造差异后退出码 1，`diff.csv` 逐行给出差额。

## 验收对照

| AC | 内容 | 用例 |
| --- | --- | --- |
| 1 | 同一 `contract_signed` 投递两次只生成 1 条 | `tests/test_ac1_idempotency.py` |
| 2 | 转派后 `owner_id` 仍为签约时负责人 | `tests/test_ac2_ownership.py` |
| 3 | 作废生成 1 条负数 reversal，原记录未改 | `tests/test_ac3_reversal.py` |
| 4 | 对流水 UPDATE 被数据库拒绝 | `tests/test_ac4_immutability.py` |
| 5 | 核对脚本差异 0、退出码 0 | `tests/test_ac5_reconcile.py` |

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
