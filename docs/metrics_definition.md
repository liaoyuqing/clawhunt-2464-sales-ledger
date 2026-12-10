# 招商业绩口径说明

本文件是业绩流水 `sales_performance_entries` 的唯一口径来源。代码注释、测试断言、核对脚本
与本文冲突时，以本文为准并同步修正代码。

## 1. 四条口径

1. **签约额 = 合同首年金额**（`contracts.first_year_amount_cents`，单位：分）。流水表直接
   复制该值，不做折扣、不做按期分摊、不做乘除；合同的 `deposit_cents`（押金）不进入
   业绩，本模块也不读取它。
2. **按签署完成日计入当月**（`occurred_at` = 签署完成时间），不看起租日、不看付款日。
3. **月份按 Asia/Shanghai 时区取年月**，不是 UTC、不是数据库会话时区。即使用时区变更
   （例如 2026-03-31T16:30Z = 2026-04-01 00:30 北京时间），也计为 2026-04。
4. **回款与开票不属于本模块**，既不产生流水，也不修改既有流水。

冲回口径：已签约合同被作废时，在**作废当月**写一条金额为**负数**的 `reversal` 流水，
原 `signed` 流水一个字段都不改。作废与签约的差额即两条流水之和，正常情况下为 0。

## 2. 表结构

| 字段 | 类型 | 语义 |
| --- | --- | --- |
| `id` | uuid | 主键，`gen_random_uuid()` |
| `org_id` / `site_id` | uuid | 统一字段，租户与场地 |
| `entry_type` | text | `signed` 签约 / `reversal` 冲回 |
| `contract_id` | uuid | 合同主键（外键，`ON DELETE RESTRICT`） |
| `lead_id` | uuid | 线索主键，入账时快照 |
| `owner_id` | uuid | **签署完成时**线索负责人；之后转派不改变归属 |
| `team_id` | uuid | **签署时**负责人所在团队 |
| `amount_cents` | bigint | 直接取合同首年金额；冲回为负值 |
| `seats` | int | 签约工位数 |
| `occurred_at` | timestamptz | 签约：签署完成时间；冲回：作废时间 |
| `period_month` | varchar(7) | `occurred_at` 在 Asia/Shanghai 的年月，形如 `2026-04` |
| `source_event_id` | uuid | 事件主键，**唯一**，用于幂等 |
| `created_at` / `created_by` | timestamptz / text | 落库时间与写入方 |

本表**不设** `updated_at` / `deleted_at`：一条流水一旦写下就没有“更新”或“软删除”的语义。

约束：`entry_type` 取值受限；`signed` 金额非负、`reversal` 金额非正；`period_month`
必须匹配 `YYYY-MM`；`source_event_id` 唯一。

## 3. 入账规则

- 订阅 `sales.contract_signed`：写一条 `signed` 流水，`owner_id` / `team_id` 取事件携带的
  签署时快照。事件若缺少快照，处理器拒绝入账（抛 `MissingSnapshotError`）——回查线索表
  会把“已经转派后的负责人”写成签约人，属于错误归属，宁可让事件重试。
- 订阅 `sales.contract_voided`：读取该合同最早一条 `signed` 流水，写一条 `reversal`：
  金额取相反数、负责人/团队/线索/场地沿用该 `signed` 行（不重新查线索表）、
  `occurred_at` 取作废时间、`period_month` 取作废当月。若该合同没有 `signed` 流水，
  返回 `ignored`（`no_signed_entry_for_contract`），不写负数。
- 其他事件类型一律忽略（返回 `ignored` / `unsupported_event_type`），不抛错，避免堵住事件队列。
- 幂等：以事件 id 为幂等键，`INSERT ... ON CONFLICT (source_event_id) DO NOTHING`。
  重放返回 `duplicate`，表里仍只有一条。

**为什么幂等键是事件而不是合同**：重放是投递层的常态，必须被吸收；而“同一合同两条 signed”
是业务异常（重复签约），不应被静默合并，所以留给核对脚本报出来。

## 4. 只增不改（数据库层）

| 对象 | 类型 | 作用 |
| --- | --- | --- |
| `trg_perf_entries_immutable` | BEFORE UPDATE OR DELETE，行级 | 拒绝改动任何一行 |
| `trg_perf_entries_immutable_statement` | BEFORE UPDATE OR DELETE，语句级 | 即使 `WHERE` 不命中任何行也拒绝 |
| `trg_perf_entries_immutable_truncate` | BEFORE TRUNCATE，语句级 | 拒绝清空 |
| `trg_perf_entries_period_month` | BEFORE INSERT，行级 | `period_month` 与 `occurred_at` 的上海年月不一致时拒绝 |

拒绝由 PL/pgSQL `RAISE EXCEPTION` 完成，SQLSTATE `P0001`，消息固定包含
`sales_performance_entries is append-only`。应用层没有、也不需要“先查再改”的兜底：
任何直连数据库的 UPDATE / DELETE / TRUNCATE 同样失败。

## 5. 核对脚本

`scripts/reconcile_performance.py` 只读运行（`SET TRANSACTION READ ONLY`），
按合同表独立重算：

- 合同 `status in ('signed','voided')`：按 `signed_at` 的上海年月 + `owner_id` 汇总
  `first_year_amount_cents`；
- 合同 `status = 'voided'`：再按 `voided_at` 的上海年月 + `owner_id` 汇总相反数；
- 与流水 `SUM(amount_cents)` 按 `(period_month, owner_id)` 全外连接逐项比对，差额写
  `diff.csv`（`period_month, owner_id, derived_amount_cents, ledger_amount_cents, diff_cents`）。

退出码：差异为 0 → `0`；有差异或同一合同多条 `signed` → `1`；参数/连接错误 → `2`。

核对脚本从合同表重算，不调用入账服务，因此能抓住入账侧的漏写、多写、串月、串人。

## 6. 边界与取舍

- **同一合同多条 signed**：事件键幂等，不阻止两条不同事件为同一合同入账；核对脚本以
  `duplicate_signed_contracts` 统计并计入退出码 1。
- **作废未入账的合同**：返回 `ignored`，不产生负数流水，避免凭空出现负业绩。
- **事件金额与合同当前值不一致**：以事件携带的金额为准（业绩是时点快照，不能被事后改价
  回溯修改），核对脚本会因此报差异，属于预期行为。
- **时区**：全部按 Asia/Shanghai，不接受数据库会话时区或 UTC 直出。
- **软删除**：本表没有 `deleted_at`，历史不可删除是设计目标而非遗漏。
