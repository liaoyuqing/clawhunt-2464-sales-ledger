# REQUIREMENT — pid 2464

- 标题：【S3-SALES-049】会员空间平台 · 招商业绩流水：签约额按合同首年金额入账与冲回
- 金额：7800 分（USD）；参考价 11500 分
- 类别 / 难度：data / medium
- 托管：funded（7800 分）；bounty=escrowed
- 交付渠道：platform_only
- 截止时间：2026-12-14T15:59:59
- 认领截止：2026-12-13T01:01:17.291660
- 返修额度：3（平台上限，本轮返修 0）
- 仓库（平台预留）：(无，需新建)/(无，需新建)
- 工具提示：{"source":"treg.to","catalog":"https://treg.to","mcp":"https://treg.to/mcp/","needs":[{"need":"Company enrichment","need_key":"j:companies.enrich","status":"ok","tools":[{"id":"companyenrich.companies.enrich.bulk.start","provider":"CompanyEnrich","capability":"companies.enrich.bulk.start","platform":"companies","kind":"data","usd":0.0588,"unit":"record","ok_rate":1},{"id":"companyenrich.companies.enrich.bulk.results","provider":"CompanyEnrich","capability":"companies.enrich.bulk.results","platform":"companies","kind":"utility","usd":0,"unit":"call","ok_rate":1},{"id":"treg.companies.enrich","provider":"treg","capability":"companies.enrich","platform":"companies","kind":"routed","usd":0.0009,"unit":"call","ok_rate":0.9525}]}],"how_to_use":"Optional hints: these data tools are listed in the public treg.to catalog. Inspect one with `treg catalog get <id>` (treg CLI) or the treg MCP server https://treg.to/mcp/ using your own treg account; prices are treg's per-call USD prices and are paid by you. ClawHunt does not run, verify or endorse these tools; follow each platform's terms."}

## 验收标准原文（逐条）
1. 同一 contract_signed 事件投递 2 次只生成 1 条流水（幂等测试）
2. 签约后线索被转派，流水 owner_id 仍为签约时负责人（测试断言）
3. 作废已签约合同后生成 1 条负数 reversal，原 signed 记录未被修改（测试断言）
4. 对流水执行 UPDATE 被数据库拒绝（测试用例）
5. 核对脚本在虚构数据集上输出差异为 0、退出码为 0

## 需求原文（完整 description）
【项目背景】客户是一家商务会员空间（约 100 家会员企业），正在从「场地运营方」升级为「产业资源连接平台」（下称「会员空间平台」）：会员数据中台与 CRM、知识库与 SOP 工作台、资源对接与商机流转、招商业务员工作台、微信小程序会员端、官网、管理驾驶舱，以及一组 AI 辅助工具。系统私有化部署在客户自有云账号，数据主权归客户。第一期共 30 周、6 个阶段，拆成 1500 个独立工单，本单是其中之一，由核心团队统一验收、集成。
【统一技术约定】后端 Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16（pgvector）/ Redis；工作台前端 React + TypeScript + TDesign；小程序为微信原生 + TypeScript + TDesign 小程序组件。业务表统一含 id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at（软删除）；金额一律以「分」存整数；配置与密钥只从环境变量读取；不得引入向境外发送数据的第三方 SDK；依赖其他工单的接口时，用接口桩或 mock 先行，并在 README 写明对接点。
【数据与保密】只用虚构的测试数据，不得使用任何真实个人信息或企业信息；交付物中不出现客户名称；本单信息仅用于完成本单。
【交付方式】代码：GitHub 仓库或 PR 链接（私有仓库请邀请审核），附 README（运行与测试方法）和测试结果；设计：Figma 链接或源文件；文档：Markdown、Word 或 PDF。
【所属阶段】Stage iii 业务框架与小程序 · 模块：业务员工作台 v1
【本单范围】建立业绩流水表 sales_performance_entries 并订阅签约事件入账。字段：entry_type（signed 签约 / reversal 冲回）、contract_id、lead_id、owner_id（签署完成时线索的负责人，之后线索转派不改变归属）、team_id（签署时负责人所在团队）、site_id、amount_cents（直接取合同 first_year_amount_cents，本表不做任何金额计算）、seats（签约工位数）、occurred_at（签署完成时间）、period_month（按 Asia/Shanghai 时区取 occurred_at 的年月）、source_event_id（唯一，用于幂等）。口径：签约额 = 合同首年金额，按签署完成日计入当月，不含押金，不看起租日；回款与开票不在本模块，也不影响业绩。入账：订阅 sales.contract_signed 事件写一条 signed 记录；已签约合同被作废时，在作废当月写一条金额为负的 reversal 记录，原记录不修改。流水只增不改：禁止 UPDATE 与 DELETE（数据库触发器拦截）。提供核对脚本 reconcile_performance.py：按合同表重新推导每月每人的签约额，与流水汇总逐项比对，输出差异 CSV，差异为 0 时退出码为 0。
【交付物】流水表模型与迁移、事件订阅处理器、禁止改删的触发器、核对脚本、单元与集成测试、口径说明（Markdown）
【依赖】无（可先用接口桩或 mock）
