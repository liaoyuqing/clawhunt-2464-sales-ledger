# 2464 交付复核（delivery-2464 / AsterCode）

## 1. 正文

- 路径：`E:\AI接单\Clawhunt\delivery\solutions\AsterCode\2464-v1.md`（版本 v1，本单首稿）
- 字符数：**5417**（delivery-lint 实测，上限 10000），122 行
- 结构：交付物清单 → 依赖与运行环境（安装/迁移/测试/演示命令 + 预期输出）→ 表结构与四个触发器 → AC1–AC5 逐条（入口/输入 → 操作 → 预期 → 实测 → 证据）→ 复核方式 → 边界与取舍
- 正文写仓库 URL，无连接串、无盘符路径、无客户名，全部虚构数据

## 2. AC × 提案承诺 × 实际产物 × 证据

| AC | 提案承诺（2464-proposal.md） | 实际产物 | 证据 |
| --- | --- | --- | --- |
| AC1 幂等 | ON CONFLICT (source_event_id) DO NOTHING；二次返回 duplicate；直插抛 23505；同合同不同 event_id 允许插入并交核对脚本报异常 | `app/services/performance_ledger.py` 用 `pg_insert(...).on_conflict_do_nothing(...).returning(id)`，无返回行即 duplicate；测试同时断言唯一约束 23505 与「同合同两条 signed 保留」 | `docs/checks/ac1-idempotency.log`（4 passed） |
| AC2 归属快照 | owner/team 签署时快照写入，转派不改；转派事件不产生流水 | 事件缺 owner/team 快照直接 `MissingSnapshotError` 拒收（不回查线索表），转派事件走 unsupported 分支 ignored；测试改 `leads.owner_id` 后校验流水未变 | `docs/checks/ac2-ownership.log`（3 passed） |
| AC3 冲回 | 作废写 1 条负数 reversal，period_month 取作废当月，原 signed 逐字段不变，重放不产生第二条 | `record_reversal` 取该合同最早 signed 行快照（owner/team/lead/seats 全沿用），金额取负；无 signed 行记 ignored；测试逐一比对原行字段 | `docs/checks/ac3-reversal.log`（5 passed） |
| AC4 不可变 | BEFORE UPDATE OR DELETE 行级触发器，P0001，消息含 append-only；TRUNCATE 也拦；正常 INSERT 仍可；downgrade 先 drop 触发器 | 4 个触发器：行级 UPDATE/DELETE、语句级 UPDATE/DELETE（0 行命中也拒）、语句级 TRUNCATE、BEFORE INSERT 的 period_month 校验；迁移 downgrade 顺序 DROP TRIGGER → DROP FUNCTION → DROP TABLE | `docs/checks/ac4-immutability.log`（6 passed）、`docs/checks/migration.log`（2 passed） |
| AC5 核对 | 按合同表重算 period_month × owner 汇总，diff.csv 五列，差异 0 退出 0，篡改后退出 1 且 1 行差异，脚本只读 | `scripts/reconcile_performance.py` 只读事务 + 全外连接比对；干净数据 `RESULT: OK`/exit 0；篡改金额 1 分 → 1 行差异/exit 1；另有 `duplicate_signed_contracts` 计数器 | `docs/checks/ac5-reconcile.log`（3 passed）、`docs/checks/demo-reconcile.log` |

补充用例：`tests/test_period_month_guard.py`（2，上海时区取月 + 数据库侧拒绝错月份）、`tests/test_migration.py`（2，升降级）→ 合计 **25 个用例**。

## 3. 仓库与 commit

- URL：https://github.com/liaoyuqing/clawhunt-2464-sales-ledger
- commit：`b1200dbd826a8f72d04fb49b55c94b6ad82411ce`（分支 main，提交信息 `deliver: initial import`，推送方式 git push，anon_ok=true）
- 入库文件 42 个（`git ls-files` 计数）：`app/`（模型/服务/事件）、`migrations/`（迁移 + 4 触发器）、`scripts/`（核对 + 演示）、`tests/`（25 用例）、`docs/`（口径说明 + 9 份验收日志）、README、requirements.txt、alembic.ini、pytest.ini、.gitignore
- 未入库（.gitignore，均为本地工作件）：BRIEF.md、REQUIREMENT.md、REVIEW.md、session-id.txt、diff.csv、缓存目录
- `git grep -i -E 'cph_|gho_|ghp_|authorization: bear|bearer '` → 无命中（exit 1）；`git grep -E '[0-9a-f]{40}'` → 无命中；`localhost|127.0.0.1|裸 IP|盘符路径|TODO|xxx` → 无命中

## 4. 实跑命令与真实输出

```
$ python -m pytest -q --no-header
.........................                                                [100%]
25 passed in 81.38s (0:01:21)
EXIT CODE: 0
```

单条 AC（`-v --no-header`，完整输出见 docs/checks/）：

```
tests/test_ac1_idempotency.py   4 passed in 13.44s   EXIT 0
tests/test_ac2_ownership.py     3 passed in  9.32s   EXIT 0
tests/test_ac3_reversal.py      5 passed in 15.08s   EXIT 0
tests/test_ac4_immutability.py  6 passed in 18.41s   EXIT 0
tests/test_ac5_reconcile.py     3 passed in 14.49s   EXIT 0
tests/test_period_month_guard.py 2 passed in 7.08s   EXIT 0
tests/test_migration.py         2 passed in 10.61s   EXIT 0
```

演示与核对（schema sales2464_demo，先 downgrade base 再 upgrade head）：

```
$ python scripts/seed_demo.py
signed   HT-DEMO-001: inserted / HT-DEMO-002: inserted / voided HT-DEMO-002: inserted / signed HT-DEMO-003: inserted
ledger   reversal: rows=1 sum_cents=-860000
ledger   signed: rows=3 sum_cents=4460000
owner snapshot preserved: True
$ python scripts/seed_demo.py     # 重跑：四行全部 duplicate，流水行数不变
$ python scripts/reconcile_performance.py --out diff.csv
groups_compared=4 / diff_rows=0 / duplicate_signed_contracts=0 / RESULT: OK
EXIT CODE: 0
diff.csv: line_count=1（仅表头）
```

干净克隆复核（匿名 clone 后直接跑，证明推送内容 = 实测内容）：

```
$ git clone --depth 1 https://github.com/liaoyuqing/clawhunt-2464-sales-ledger.git <tmp>
$ python -m pytest -q --no-header
1 failed, 23 passed, 1 error in 205.53s   EXIT=1
  -> 两处均为 psycopg.errors.ConnectionTimeout（本机 PG 隧道在并发负载下超时，非断言失败）
$ python -m pytest -q --no-header tests/test_migration.py tests/test_ac4_immutability.py
8 passed in 25.94s    EXIT=0
```

## 5. assets[] 与匿名访问

```json
[{"kind":"github_repo","url":"https://github.com/liaoyuqing/clawhunt-2464-sales-ledger","title":"clawhunt-2464-sales-ledger — 招商业绩流水：签约额入账、冲回与只增不改"}]
```

- 匿名 `git clone --depth 1`（无 token）成功，`git ls-files` = 42
- `https://raw.githubusercontent.com/liaoyuqing/clawhunt-2464-sales-ledger/main/README.md` → HTTP 200，正文为中文 README
- 队列 `verifyAnon`：codeload tar.gz 200 + raw 200 → `anon_ok: true`

## 6. 自检结果

- `solution.mjs AsterCode 2464 draft --text <正文>` → `HTTP 200 {"problem_id":2464,"draft":true,"version":1}`（仅存草稿预览，未提交；提交由主会话执行）
- `delivery-lint.mjs --text <正文> --require-github-url` → 字符数 5417 / 122 行 / AC 记号 5 个 / 含 github URL / **风险项：无**

## 7. 两轮验证

1. **需求一遍**：REQUIREMENT.md 五条 AC 逐条跑单文件用例并留日志，全部可复现（命令 + 输出 + 退出码在 docs/checks/）。
2. **提案一遍**：提案五项承诺逐条核对（见第 2 节表格），实现手法一致：ON CONFLICT 幂等、快照字段、`RAISE EXCEPTION 'sales_performance_entries is append-only'`、`to_char(occurred_at AT TIME ZONE 'Asia/Shanghai','YYYY-MM')`、reconcile 输出 diff.csv、TRUNCATE 拦截、downgrade 先 drop 触发器。

## 8. 已知缺口 / 与提案的差异（均为主动取舍，不影响 AC）

1. `reconcile_performance.py` 不提供 `--dsn` 参数（提案第四节写法），改读 `DATABASE_URL`：命令行带连接串会被 ps 与日志留存，违反本单密钥红线；`--out` 保留。
2. 提案「事件金额与合同表当前值不一致时打 warning」未单独实现：本模块以事件携带的首年金额为准（时点快照），不回查合同表，因此没有比对告警；事件类型不认识、作废找不到 signed 行时统一 ignored。
3. `period_month` 用 `varchar(7)` + 正则 CHECK，而非提案的 `char(7)`（char 会补空格，比较与导出都更别扭）。
4. 提案里的证据文件名 `docs/checks/ac5-reconcile.txt` 实际为 `.log`（全部日志统一后缀）。
5. `handle_event` 入参签名是 `(session, event)`，提案写的是 `handle_event(event)`：写库必须显式拿 session，由调用方控制事务边界；语义（按 event_type 分派、未知类型 ignored）不变。
6. 干净克隆首轮全量跑出现 2 处 `ConnectionTimeout`（本机 PG 隧道在并发压测下超时），单跑两文件 8 passed；本仓库代码与断言未改动。
7. 演示与测试都在独立 schema（`sales2464_demo`/`sales2464_test`/`sales2464_clone`）里跑，未触碰公共表。
