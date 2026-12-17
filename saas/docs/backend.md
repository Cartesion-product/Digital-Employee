# SaaS 后端专项设计

[总任务书](../../HERMES-SAAS-DEV.md) · [管理端页面](web-admin.md) · [桌面接入](desktop.md) · [现有服务运行说明](../api/README.md)

基线为 `tenant-dev@0c941294`。第 1 节列出现有实现。后续章节是 M04 至 M24 的开发设计，待实现的接口以 `/api/v1` 为建议前缀。实际状态由总任务书第 2 节维护。

## 1. 可继续使用的 M01 至 M03

- 服务目录 `saas/api/` 独立管理 Python 3.14、uv 依赖、FastAPI、SQLAlchemy、Alembic 和 PostgreSQL 17。开发库、测试库分别使用 55432 和 55433 端口。手动启动示例使用 8010，`start-desktop.cmd` 的本机百炼联调服务使用 `http://127.0.0.1:8012`。
- [应用工厂](../api/saas_api/app.py) 注册账号路由及存活、就绪探测。数据库离线或迁移版本不匹配时就绪返回 503。M03 的迁移为 `0003_browser_auth`。M09 使用 `0010_resources`，模型服务配置和按次调用审计使用 `0011_model_calls`。M10 发布和目录已升级到 `0012_releases`。
- 已有 [用户与认证模型](../api/saas_api/models.py) 和 [浏览器相关模型](../api/saas_api/auth/browser_models.py)。`users.id` 是稳定用户标识，邮箱归 `password_identities`，`personal_workspaces.user_id` 唯一。保留个人空间主键和现有会话关系，新增表通过增量迁移引入。
- [JSON 路由](../api/saas_api/auth/routes.py) 提供 `POST /auth/register`、`POST /auth/login`、`GET /auth/me`、`POST /auth/refresh`、`POST /auth/logout` 和 `POST /auth/desktop/token`。注册与查询账号返回 `id`、`email`、`personal_workspace_id`。保持该结构兼容已有桌面类型。
- 桌面在启动、窗口获焦及定期校验时复用 `/auth/me`，访问令牌失效后尝试 `/auth/refresh`。在线退出复用 `/auth/logout`，仅退出本机只清除本机凭据。M04b 无新增接口或迁移。
- [浏览器路由](../api/saas_api/auth/browser.py) 提供 `/account/*` 表单和 `/oauth/authorize`。浏览器通过 Cookie 识别用户。当前 Web 会话有效期为 15 分钟，桌面和 API 登录的访问有效期为 15 分钟、会话上限为 30 天，见[会话服务](../api/saas_api/auth/service.py)。
- [统一错误结构](../api/saas_api/errors.py) 为 `{"error":{"code":"…","message":"…"},"request_id":"…"}`。`X-Request-ID` 是单次 HTTP 请求的追踪号。跨请求的订单、计费与重试需要持久的业务标识。

**Web 页面契约 · 2026-12-16**　`GET /` 通过 303 进入 `/account`，未登录再转至 `/account/login`。普通登录与运营登录使用相同的邮箱密码校验，登录失败保留邮箱、已登记的运营去向与错误状态码。桌面授权单独签发授权码。短信与第三方入口均不提交数据，无新增认证接口、密钥或数据库迁移。

登录与授权页不运行脚本。[管理端](../api/saas_api/organizations/console.py)仅允许内容摘要匹配的本地界面脚本，处理导航、显示偏好与窄屏表格。账号与权限来自服务端。运营审计页将动作码显示为中文，保留原记录和 API 字段。

**授权恢复契约**　可重试错误保留原 HTTP 状态，在同一授权表单提供重试和取消。`GET /oauth/authorize/{flow}` 只允许仍有效、未结束且绑定当前浏览器 Cookie 的流程恢复。注册与找回通过 `desktop_flow` 保留返回路径。普通网页登录的重定向保持兼容。

**本机工作区契约**　桌面以 SaaS 源地址和 `/auth/me` 返回的稳定用户及个人空间标识识别本机数据归属，采用现有注册、授权、刷新和退出接口。旧 Profile 的关联记录和磁盘路径由桌面维护。

## 2. 运行边界与接口规则

先在现有 `saas/api/saas_api/` 内按业务建立模块。路由负责输入输出，业务服务负责权限和事务，持久化层负责数据库约束。Web 和桌面共用业务逻辑。控制面部署在服务端，Agent 与本地工具留在用户设备，模型供应商与支付渠道通过服务端适配器接入。

### M05 首个跨端契约

`GET /api/v1/context` 已就绪。Web 通过现有登录 Cookie，桌面通过现有桌面会话读取同一份业务上下文。响应不缓存，显式传入 Authorization 时用 Bearer 校验。浏览器的写操作复用同源请求校验。`GET /auth/me` 维持当前语义。返回字段示例如下，标识为示意值。

```json
{
  "user_id": "u1",
  "personal_workspace_id": "p1",
  "platform_permissions": [],
  "memberships": [
    {
      "membership_id": "m1",
      "tenant_id": "t1",
      "tenant_name": "甲企业",
      "status": "active",
      "role": "employee",
      "departments": [{"id": "d1", "name": "销售部"}],
      "permissions": ["catalog.read", "model.invoke"],
      "billing_department_id": "d1"
    }
  ]
}
```

个人用户的 `memberships` 可为空。成员与租户状态在每次访问企业资源时复核。上下文用于界面导航，权限决策由服务端执行。URL 中的企业标识仅选择目标。Web 与桌面不得提交可直接决定付款人的任意账户编号。

M08a 使用现有 `GET /api/v1/context` 和 `POST /api/v1/tenants/{id}/memberships/me/leave` 管理桌面的空间偏好与退出。M08b1 在任务入口重新确定成员、部门与付款归属。

### 通用写入与查询

- 写入业务记录和相应审计事件放在同一事务。审计包含用户、有效角色、企业、操作类型、对象、结果、时间和请求编号，避免记录工作文件内容和凭据。
- 创建租户、邀请、发布、支付和补偿等可重试操作携带 `Idempotency-Key`。作用域包含执行者、租户或个人空间、动作和业务键。相同内容返回原结果，内容不一致返回 409。更新草稿、配额和产品时带版本条件防止覆盖并发修改。
- 列表分页用游标和稳定排序。输入错误 422，需重新登录 401，权限不足 403，资源不可见 404，状态或版本冲突 409，限流 429，依赖暂不可用 503。稳定的 `error.code` 驱动客户端行为。
- 文件上传、邀请邮件、支付回调和模型上游跨越进程边界。先持久化业务事件，再由可重试任务处理外部动作。保留失败原因和可查询状态，外部网络等待期间释放数据库事务。

## 3. 企业、成员与管理后台 · M05 至 M08

### 推荐数据关系

| 表或关系 | 关键数据和约束 |
| --- | --- |
| `platform_roles` | 运营用户与平台权限。通过受控初始化授予首位运营人员，保留授予记录 |
| `tenants` | 企业标识、名称、状态、版本。首位管理员尚未接受时可标为待激活 |
| `memberships` | 企业、用户、角色、状态、加入与退出时间。同一用户和企业只有一条有效关系，退出记录保留 |
| `departments` | 企业、上级部门、名称、状态。同企业同级约束，根部门单独处理空上级语义，禁止循环 |
| `member_departments` | 企业、成员、部门、可选主部门。用企业标识参与外键，避免关联其他企业记录 |
| `invitations` | 目标企业、接收邮箱、角色、部门、截止时间、接受者和状态。接受、撤回与过期互斥 |
| `task_owners` | 同一账号与创建请求标识只对应一个任务。保存个人空间，或企业、成员与部门的原始归属 |\n| `audit_events` | 记录管理行为，按租户、对象与时间查询。平台操作与企业操作分别授权 |

**首版成员策略**　每个账号至多一家有效企业，保留个人空间。迁移 `0004_org_context` 在 PostgreSQL 用部分唯一索引约束有效成员关系，并用复合外键限制部门层级及成员部门关联的企业范围。停用企业暂停权限，原成员关系继续保留。只有一个已分配且有效的部门时返回 `billing_department_id`。多部门员工开始企业任务时选择已授权的计费部门，运行中保持原归属。

**邀请事务**　迁移 `0005_org_invites` 添加邮件验证时间、邀请、邀请部门和审计记录。邀请码只通过配置的 SMTP 发送，服务端保存摘要，有效期 7 天。预览及接受均核对邮箱和邀请码。只有已验证邮箱的账号可直接查询本人待处理邀请。接受时锁定账号、企业及邀请，核对状态后原子写入成员、部门和审计。同一接收人重复确认返回原成员关系。最后一名管理员退出、降级或移除前须先提升接任者。加入、调岗和退出均保留个人空间。

**邮件重试**　创建员工邀请要求 `Idempotency-Key`，相同内容的重试返回原邀请。SMTP 投递在事务提交后进行，`delivery` 区分待发送、已发送和失败。首位管理员可从运营页重发，同一业务键只发送一次。新的重发请求复用邀请记录并更新有效期，旧邀请码失效。已接受的邀请禁止重发。员工邀请的重发页面见 M07。

**运营开通**　迁移 `0006_tenant_provision` 保存运营人员与业务键对应的开通结果。创建租户、首位管理员邀请和审计在同一事务提交。相同业务键与相同表单重试返回原租户，变更表单返回 409。创建完成后按原有邮件机制发送邀请。首位运营角色仅由服务器交互命令初始化，需核对现有账号口令并留下审计记录。

**全局账号与平台审计**　迁移 `0007_platform_ops` 增加账号停用状态、企业停用原因和重发记录。全局停用在同一事务撤销 Web 与桌面会话、刷新凭据和未兑换桌面授权码，保留个人空间和成员关系。恢复后重新授权。运营账号禁止从本入口停用。运营审计按时间与标识倒序分页，可按企业或对象筛选。

### 接口划分

以下路径均相对 `/api/v1`。`T` 仅为本表和后续表中的 `/tenants/{tenant_id}` 路径缩写。

| 任务 | 建议接口 | 范围与验收 |
| --- | --- | --- |
| M05 | `GET /context`、`GET /invitations`、`POST /invitations/preview`、`POST /invitations/{id}/accept` | 当前用户、可用空间和本人邀请。验证邮箱归属、过期、撤销、重复接受和并发接受 |
| M05 | `POST T/invitations`、`POST T/invitations/{id}/revoke`、`PATCH T/members/{id}`、`POST T/memberships/me/leave`、`GET T/audit`、`PATCH /ops/tenants/{id}` | 企业管理员管理本企业成员与邀请，员工可退出，运营可停用或恢复企业。写入和审计同事务 |
| M06a | `GET/POST /ops/tenants`、`GET/PATCH /ops/tenants/{id}` | 搜索、开通及邀请首位管理员、企业详情、停用和恢复。重复提交返回同一租户 |
| M06b | `POST /ops/tenants/{id}/admin-invitations` | 通过幂等键重发首位管理员邀请，区分发送中、已发送和发送失败 |
| M06 | `GET /ops/users`、`PATCH /ops/users/{id}`、`GET /ops/audit` | 用户状态和运营审计。区分全局账号状态与企业成员状态 |
| M07 | `GET/POST T/departments`、`PATCH T/departments/{id}`、`GET T/members`、`PATCH T/members/{id}` | 企业管理员维护本企业部门和成员。校验同企业引用、调岗和最后一人交接 |
| M07、M08 | `GET/POST T/invitations`、`POST T/invitations/{id}/resend`、`POST T/invitations/{id}/revoke`、`POST T/members/{id}/transfer-admin`、`POST T/memberships/me/leave` | 本企业员工邀请、重发、撤回与交接。交接同事务提升接任者、更新原管理员角色和写审计。变更后刷新上下文，下一次企业调用按新权限处理 |
| M08b1 | `POST /tasks`、`GET /tasks/{task_id}` | 桌面 Bearer 会话登记和检查任务归属。每次读任务和重试登记均验证原企业、成员和部门当前可用 |

**任务归属**　迁移 `0008_task_owners` 新增仅追加的归属记录。创建时提交 UUID 形式的 `request_id` 和 `space`。企业空间携带企业、成员、计费部门三个标识。服务端校验当前账号和资格，从个人空间或企业推导 `payer_id`，返回 `task_id`、`user_id`、`space` 和 `payer_id`。同账号并发重试收敛为同一任务，按原键指定不同空间返回 409。其他账号读取任务返回 404。调岗、停用和退出返回 403，原记录由服务端保留供后续按原归属结算。M14 将付款主体映射到积分账户，M16 在请求事务内复用归属校验。

**部门层级与停用**　M07a 复用现有部门表。写入持有企业行锁，验证同企业上级、同级名称与无循环层级。停用前须迁移有效成员及有效子部门，并撤回未过期待接受的邀请。部门变更与审计同事务。成员上下文继续只返回有效部门，改名后刷新即可看到新名称。

**成员管理**　M07b 的 `GET T/members` 可按邮箱和部门筛选。员工邀请重发沿用首位管理员邮件的幂等机制，新码使旧码失效。企业管理员的员工邀请管理只涵盖本企业员工邀请。交接目标须为同企业有效且账号正常的其他成员。离职与全局账号停用各自独立。

## 4. 模板发布与连接器 · M09 至 M13

M09 已落地的数据结构和输入校验见[实际契约](#m09-实际契约--2026-12-15)。[M10 发布和目录](#m10-发布契约)已交付。M13 已增加员工 MCP 授权、企业代理凭据与在线工具权限复核，契约见本节末尾。

| 对象 | 数据与状态 | 接口 |
| --- | --- | --- |
| 技能和连接器 | `enterprise_resources` 保存当前状态，`resource_versions` 追加技能文件、允许工具、授权方式与连接定义 | `T/skills`、`T/connectors`、`T/connectors/{id}/test` |
| 模板 | 共用上述两张表。草稿按版本引用技能和连接器，记录角色、步骤、默认模型和可见部门 | `GET/POST T/agents`、`PATCH T/agents/{id}`、`POST T/agents/{id}/preview` |
| 发布 | `releases` 记录不可变版本、摘要、签名和存储标识，`release_departments` 决定部门可见范围 | `POST T/agents/{id}/releases`、`GET T/releases`、`POST T/releases/{id}/withdraw` |
| 员工目录 | 过滤已撤回、已停用、无权读取的资源。每次下载重查成员与部门 | `GET T/catalog`、`GET T/releases/{id}/manifest`、`GET T/releases/{id}/download` |
| MCP 调用 | 维护成员授权和可调用工具。动态检查服务状态和调用权限 | `GET T/connectors/{id}/status`、`POST T/connectors/{id}/authorize`，按部署选用受控代理 |

发布流程依次为草稿校验、生成临时包、核验内容、写入私有存储、提交可见版本及部门范围。失败时清理未引用的临时产物，旧版本仍可下载。已发布内容发生修改时生成新版本。撤回阻止新的在线获取，对个人设备上的副本明确提示其保留边界。

**发布清单 v1**　双方共用 `schema_version`、`tenant_id`、`template_id`、`release_id`、`version`、`min_client_version`、`files[]`、`skills[]`、`connectors[]`、`model_preference`。每个文件包含相对路径、字节数、SHA-256 摘要。签名覆盖规范化的清单及包摘要，记录签名密钥标识。服务端与客户端共用一份合法样例和错误样例。明确允许发布的文件类型与工具权限，排除个人资料、凭据、工作区、未授权脚本与定时任务。桌面安装和回滚见[桌面接入](desktop.md)。

## 5. 计费、模型与支付 · M14 至 M21

**2026-12-15 临时开发接入**　最初 `saas/api/saas_api/inference.py` 只接受阿里云 MaaS 的 HTTPS 兼容入口，已由下文的多服务商配置替代。密钥与地址通过未入库的 `saas/api/.env.local` 加载，见 `.env.example`。最初通过认证的 `GET /api/v1/models` 读取上游目录与服务端许可清单的交集，现已改用平台目录，默认 `deepseek-v4.1-flash`，另提供 `qwen-plus`、`qwen-flash`。每次 `POST /api/v1/tasks/{task_id}/chat/completions` 重新验证账号和任务所属空间，支持流式返回。上游凭据、地址和原始错误不回传。M14 已建立积分账户与流水，M15 已完成企业额度和独立预占、结算基础。当前推理入口尚未调用预占函数，由 M16 接入预算控制和实际计费。

| 业务 | 数据关系与唯一性 | 建议入口 |
| --- | --- | --- |
| 账户 | `credit_accounts` 归个人空间或企业，两种归属互斥且各自唯一。`credit_lots` 保存来源、批次和有效期，`ledger_entries` 保存追加式流水 | `GET /credits/balance`、`GET /credits/entries`，按已校验空间读取 |
| 配额与预占 | `quota_policies` 按企业、部门或员工、周期配置。`quota_usage` 和 `reservations` 记录在途和已结算数量 | `GET/PUT T/limits`、`GET T/usage`。预占和结算为服务端内部动作 |
| 模型 | 已使用 `platform_models` 和 `model_rates`。M16 补充请求记录，分别保存供应商请求号、费率快照、计费归属、用量和最终状态 | `GET /api/v1/models`、`POST /api/v1/tasks/{task_id}/chat/completions`。`/ops/models` 维护目录和费率 |
| 商品与支付 | `products`、`orders`、`payment_events`、`subscriptions`、`grant_events`。渠道事件唯一、订单快照固定。会员每个订阅周期只赠一次，积分包每笔有效订单只发一次 | `/ops/products`、`GET /products`、`POST /orders`、`GET /orders/{id}`、支付渠道回调 |
| 对账与审计 | 将业务事件、订单号、模型请求号和流水关联。补偿通过新流水与原事件关联 | `/ops/orders`、`/ops/reconciliation`、`/ops/audit` |

### M14 · 积分账户与不可变账本 · 迁移 0014

`credit_accounts` 对个人空间和企业各自建立一个账户。迁移回填既有空间，并使用数据库触发器为以后注册的个人空间或平台开通的企业建立账户。一个账户只绑定一种归属。企业余额为所有有效成员共用的池。

积分统一按整数最小单位储存，1 积分 = 10,000 单位，接受最多四位小数。支付金额与积分是不同的数值域，不直接互换，后续由商品定义固定的积分发放数。`credit_lots` 按来源保留入账批次、剩余单位和过期时间。`credit_ledger_entries` 只追加入账及冲正记录。数据库触发器拒绝流水更新和删除。入账来源、账户内幂等键和每笔原始入账的冲正引用均有唯一约束，并用复合外键阻止跨账户引用批次或冲正记录。

迁移、用户注册和企业开通都在数据库事务中创建账户。`grant_credits` 仅作为支付发放、开发种子或运营补偿等可信服务端事务的函数提供，不开放任意积分的用户或 Web API。入账先锁定账户，重放相同业务来源和相同金额返回原流水，复用任一唯一键但改变金额、来源或请求键返回冲突。测试冲正只能全额撤回尚未消费的原批次，新增负流水而不修改既有记录。并发重复入账与并发冲正分别只落一条流水。月会员赠分与积分包发放由 M18 的有效订单事件调用此函数。

认证用户可读取 `GET /api/v1/credits/balance` 和 `GET /api/v1/credits/entries`。默认是当前账号个人空间。传 `tenant_id` 时，服务端实时读取当前有效企业成员关系后再查该企业共享池。无关企业统一返回 404。流水按创建时间和 UUID 稳定倒序分页，其他账户的游标返回空页。响应中的余额均为整数单位。`available_units` 是未过期批次中尚未被有效预占的余额。

Web 账号页 `/account/credits` 显示个人账户。选择 `/account/credits?tenant_id={uuid}` 查看本人可访问的企业共享池。页面展示账户余额、扣除有效预占后的未过期可用余额及只读的入账、冲正和扣费流水，不提供手工充值。M14 暂无面向客户的赠分或充值入口，模型推理扣费仍待 M16 接入。

**M14 验收**　[`test_credits.py`](../api/tests/test_credits.py) 在隔离 PostgreSQL 覆盖 0013 升级、重复执行迁移、既有与新建空间回填、0.0001 积分精度与溢出拒绝、过期批次可用额、重复入账、键冲突、并发重放、冲正、流水更新和删除拒绝、跨账户批次及冲正外键、个人与企业账本隔离、外企业拒绝和 Web 账号账页。M15 的 `0015_credit_reservations` 将扣费流水扩展为追加式 `spend` 记录，并保存与入账批次的分配关系。货币金额和积分不直接换算，M18 商品快照负责分别固定金额、币种与整数发分数，当前不配置尚未确认的兑换比率。

### M15 · 部门与员工限额、预占与结算 · 迁移 0015

`credit_quota_policies` 允许企业共享池、部门和有效成员分别配置每个 UTC 自然月的上限。未创建策略或 `monthly_limit_units IS NULL` 表示不设限，明确设置为零会拒绝任何正数预占。`credit_quota_usage` 按策略和月保存已结算与在途预占。管理员可降低上限，已发生的用量与在途请求不被回滚；可用额度最低显示为零，新请求根据已用、在途和新预占的总和判定。

`GET /api/v1/tenants/{tenant_id}/limits` 和 `PUT` 仅限本企业管理员，列出企业、有效部门及有效成员策略。`GET /api/v1/tenants/{tenant_id}/usage` 仅返回当前有效成员本人、其有效部门和企业策略的额度与用量。管理页面位于 `/enterprise/{tenant_id}/limits`。普通成员不能读取全体员工策略或修改额度。其他企业统一返回 404。

`reserve_credits`、`settle_reservation`、`release_reservation` 和 `mark_reservation_unknown` 是受信任的服务端事务函数，不公开给用户作为任意扣款入口。预占锁定企业、共享账户、所有适用的当月用量和将消耗的未过期积分批次。相同账户、请求键和参数返回原预占；参数变化返回冲突。成功结算创建一条不可变 `spend` 账本记录，按批次顺序保存扣减分配并释放预占差额。重复结算仅在实际单位完全相同时返回原扣款。超出预占的用量不会自动补扣，原预占保留等待核对。

结果未知时状态保留在 `unknown`，资金与适用额度继续占用，可在用量明确后结算。只有确认请求从未发送才可释放。重复释放幂等，已结算请求不能释放。预占使用开始时的 UTC 周期，即使跨月后才结算也回写原周期。预占前已过期的批次不可用；在有效期内成功锁定的批次，即便结算时已过期仍可完成扣减。企业停用、成员离职或权限撤销会阻止新预占，M16 负责把预占接入模型调用生命周期。

**M15 验收**　[`test_quotas.py`](../api/tests/test_quotas.py) 使用隔离 PostgreSQL 验证企业、部门、员工各 1,000、300、80 分时预占 50 分后余 950、250、30 分，结算 12 分后余 988、288、68 分；还验证并发预占、重复和并发结算、并发释放、未知结果、超额拒绝、跨月结算、批次过期、降低上限、零值、未设限、租户隔离、停用企业和成员/部门权限。2026-12-17 实测专项 7 项通过，API 全量 78 项通过、1 项跳过。开发数据库版本为 `0015_credit_reservations`，`alembic check` 无差异。额度页的管理员读取、零额度表单保存及员工拒绝已由 FastAPI TestClient 验证。M15 不代表现有推理请求已计费，模型接入属于 M16。

### 每次模型调用

1. 查验身份、当前空间及服务端保存的任务归属，确定账户、部门、员工、模型和费率版本。个人请求只使用个人账户。企业请求取池内可用余额、部门剩余额度、员工剩余额度的最小值。各数值均扣除有效预占，跳过未设限项。
2. 在同一事务内按固定顺序更新账户和适用的限额记录，写入唯一请求和预占。余额不足拒绝调用，不能切到个人支付。上游发送前记录可追溯状态，按预算限制最大输出。
3. 上游成功后按实际用量和锁定费率记一笔扣分，释放多余预占。部门和员工用量用于统计限额。确认未调用可释放。断流、超时或未知用量进入待核对，避免自动重发已可能消费的请求。
4. 已发生用量依原归属结算。调岗、离职或空间切换后，新请求重新校验。在途预占沿用原周期。实际消耗意外超过预占时记录差额交由对账处理，禁止自动转扣其他账户。

**回归样例**　企业、部门、员工分别余 1,000、300、80 分。并发两笔各预占 50 分，最多一笔成功。成功请求结算 12 分后应分别余 988、288、68 分。重复通知后仍只扣一次 12 分。

### 会员和订单

订单记录购买人、受益账户、商品版本、金额和币种。支付状态与积分发放状态分开。支付确认和待发放事件在同一事务写入。首次开通与周期任务共用订阅周期唯一键。积分包按订单发放。重复或乱序事件按原业务身份核对。退款、用量未知和已部分消费的批次保留可追溯记录。具体有效期、支付金额与积分兑换比例、扣减顺序、周期时区、退款规则和真实渠道仍待确定。

## 6. 迁移与验收

1. 从当前迁移头顺序增量升级。重用现有用户与个人空间标识。每次迁移同时核对 [Alembic 环境](../api/migrations/env.py)、[就绪测试](../api/tests/test_health.py) 中的目标版本、API 说明和接口契约。覆盖空库、旧数据升级、重复执行和迁移落后。
2. M05 优先跑甲乙两家企业、两个部门、普通用户、管理员和平台运营的权限矩阵。M10 覆盖私有发布、部门变更和撤回。M15 已在 PostgreSQL 上验证并发预占、重复结算与释放、跨账期、失败回滚。M16 继续验证断流后用量核对。
3. 沿用 [独立后端测试命令](../api/README.md)。每轮记录相应版本、接口、测试和实际完成状态。M22 运行跨端回归，M23 区分模拟与真实渠道证据，M24 演练迁移、恢复和账务核对。

## 2026-12-15 平台模型目录与企业权限

迁移 `0009_model_catalog` 的 `platform_models` 以稳定 UUID 和唯一平台标识关联 `model_rates`。输入输出分别按每百万 Token 设置非负积分，保留四位小数和版本，未结算。目录不再请求上游。`GET /api/v1/models` 可按 `tenant_id` 或已绑定的 `task_id` 获取当前上架、企业与成员范围的交集。默认模型受限时取标识排序首项。空集合禁止推理。推理根据持久化任务归属重新检查。

## M09 实际契约 · 2026-12-15

迁移 `0010_resources` 将三类资源共用的当前状态放在 `enterprise_resources`，把技能、连接定义和助手草稿逐版追加到 `resource_versions`。租户与资源组合外键、版本唯一约束、同一企业的写锁和事务内审计共同保护历史。M09 的技能为受限文本，小文件与版本一起保存在 PostgreSQL。发布物仍由 M10 单独生成和签名。

- `T = /api/v1/tenants/{tenant_id}`，资源路径为 `T/skills`、`T/connectors`、`T/agents`。所有读取和写入要求有效的 `tenant.resources.manage`。同源 Cookie 写入须带 CSRF，桌面可使用 Bearer。
- 集合 GET 接受 q、cursor 和 limit。POST 提交定义。详情 GET 支持 version_id。PATCH 发送 `{revision, definition}`，以最新修订为前提追加新版本。创建与编辑须带 Idempotency-Key，作用域是租户、管理员、种类和资源。重复提交相同内容返回原版本，冲突返回 409。
- 技能定义含 name、description、version、entry、manifest 文件名数组、files 文件名到文本的映射、dependencies 版本 UUID 列表和 changes。助手的 skills 同样引用版本 UUID，必须包含完整依赖。只允许单层 Markdown 和 txt，共 16 个文件、512 KiB。禁止脚本、凭据、越界路径和清单差异。凭据过滤使用常见格式规则，发布前仍需复核。
- 连接定义含 name、url、authorization（employee 或 proxy）和 tools 名单。助手中 tools 为 `{version_id, tool}` 列表。引用的版本和最新定义均须允许该工具，授权方式与地址变更要求重选版本。连接测试 `POST T/connectors/{id}/test` 只探测白名单 HTTP 可达性，网络等待期间不持有数据库事务。
- 草稿定义含 name、role、steps、model_preference、skills、tools、departments。可不指定默认模型。指定值必须在企业上架范围。预览 `POST T/agents/{id}/preview` 重新校验并返回文件摘要、允许工具、授权要求和目标成员的模型权限统计。成员跨部门去重。默认模型不能扩大成员权限。测试、预览、停用 `POST T/{kind}/{id}/disable` 均提交 revision。
- 预览不会生成发布版本。M10 已在发布时再次校验，保留每个依赖的 version_id，签名清单与实际下载文件一致。

## 模型路由和调用审计 · 2026-12-16

迁移 `0011_model_calls` 给 `platform_models` 增加服务商、上游模型名、根地址、密钥密文、超时和推理参数。原有模型沿用环境配置，保持标识、默认项、上下架、员工权限、模板引用和费率历史。新模型独立设置地址与密钥。运营提交采用版本检查和同事务审计。凭据和审计正文分别按用途与对应标识做 AES-256-GCM 加密，主密钥来源见 [API 说明](../api/README.md#平台模型与企业资源库)。

平台选择兼容 OpenAI Chat Completions 的上游，通过 HTTPS 连接公开地址，不跟随重定向。本地模拟服务只允许服务端明确列出的回环地址。桌面请求不能覆盖上游地址和密钥。通过账号、任务、模型权限与消息校验后，平台按当前配置组装实际请求。运营试运行单独校验运营权限、模型版本与表单，建立个人任务并标记试运行，可测试未上架模型。

每次调用独立写入 `model_calls`，主键对应 HTTP 请求号，与任务归属、模型和配置版本关联。发起前持久化请求及进行中状态，网络等待期间释放事务，结束后写入成功、失败或中断、耗时及上游响应。超时、非成功状态、异常响应、未结束的流与客户端取消各自记录。流式转发保持原始顺序，按多次网络读取拼接后解析事件。进程被强制终止可能保留进行中记录，后续 M16 结合用量核对处理。鉴权头不进入日志，正文中直接出现的当前供应商密钥会替换为遮罩。其余请求和响应按敏感内容保护，详情页只给平台运营，查看事件记入 `audit_events`。

范围限于通过平台转发的调用及运营试运行。上游未提供的 Token 统计和隐藏指令无法还原。未通过权限校验、未触发推理的请求不计入模型调用。当前以单次请求为单位在内存中汇集响应，生产化需补存储容量、保留策略和异常退出处理。积分预占和结算仍属 M16。

## M10 发布契约

2026-12-16 · `4484208d` · [迁移 0012_releases](../api/migrations/versions/0012_releases.py) · [路由](../api/saas_api/organizations/release_routes.py) · [业务逻辑](../api/saas_api/organizations/releases.py) · [签名与打包](../api/saas_api/organizations/packages.py)。下表的 T 为 `/api/v1/tenants/{tenant_id}`。沿用桌面 Bearer 或同源 Web 会话，Cookie 写请求需 CSRF 校验。

| 调用 | 实际约定 |
| --- | --- |
| `POST T/agents/{template_id}/releases` | 需 `tenant.resources.manage`。带 `Idempotency-Key`，正文示例 `{"revision":1,"version":1,"changes":"销售部首版"}`。草稿修订须为当前修订，发布号从 1 连续递增，摘要 1 至 500 字。同租户、执行人、模板和请求键重试返回原结果，换内容或过期版本返回 409 |
| `GET T/releases`、`POST T/releases/{id}/withdraw` | 管理员按 `template_id` 或 `department_id` 查历史，含发布人、摘要、可见范围和撤回时间。撤回作用于整个版本，重复操作返回原时间。部门页按有未撤回版本的模板去重计数，停用前须撤回关联版本 |
| `GET T/catalog` | 需 `catalog.read`。返回授权范围内各未撤回版本的 `items` 和 `next_cursor`，可按 `template_id`、`department_id` 过滤，`include_manifest=true` 时附带签名清单。两个列表均支持 `cursor` 和 `limit`，默认 30，最大 100。按 `created_at DESC, id DESC` 稳定排序，游标定位到同租户发布记录后续位置。无效或其他租户的游标返回空页。员工列表不包含发布人 |
| `GET T/releases/{id}/manifest`、`GET T/releases/{id}/download` | 可带 `department_id`，分别返回签名 JSON 和私有 ZIP。下载响应带 `X-Content-SHA256`、附件名和禁止缓存标记。无权、停用或撤回的版本返回 404，已停用企业返回 403。校验失败返回 503，不发送内容 |
| `GET T/release-keys` | 有效成员通过已认证的服务连接获取公钥表。键为原始公钥的 SHA-256 小写十六进制，值为原始 Ed25519 公钥的标准 Base64。生产使用可信 HTTPS 服务地址 |

发布在租户写锁内重新执行 M09 校验，只取指定版本的技能和勾选的工具。ZIP 在内存生成并核验，`releases.archive` 私有 BYTEA、签名清单、`release_departments` 和审计同事务落库，读取列表延迟加载二进制。业务接口只追加版本或标记撤回，不改写发布内容。目录、清单和下载分别重查企业、有效成员、有效部门交集、模板与技能状态、当前连接地址、授权方式和工具白名单。读时租户共享锁与调岗、停用和撤回互斥。修改草稿不影响旧包。发布、撤回及通过校验的下载记入审计，下载记录表示服务器允许发送，无法证明客户端已落盘。

清单与 ZIP 分离。清单除签名外的所有字段按键递归排序，保留 Unicode、无空白分隔符，使用 UTF-8 编码，与 Python `json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))` 一致。Ed25519 签名以标准 Base64 保存到 `signature`。签名覆盖 ZIP 的 `bytes`、`sha256`、文件清单、标识与权限。根文件只允许 `SOUL.md` 与 `TASKS.md`，其余只允许 `skills/{技能资源 UUID}/{单层文件名}` 的 Markdown 和 txt。连接信息只存在于清单。服务端不读取个人 Profile。凭据格式过滤不能辨认任意自然语言中的私人信息，发布人仍需审核上传内容。

[测试](../api/tests/test_releases.py)与 [Electron 验证器测试](../../apps/desktop/electron/saas-release.test.ts)共用[合法和错误样例](fixtures/release-v1.json)。2026-12-16 全量 55 项、专项 7 项通过，含并发重放、写入后回滚、乙企业隔离、成员调岗和移除、撤回、依赖失效、密钥轮换及文件篡改。游标回归固定发布时间并逐条翻页，防止排序键与游标键不一致导致漏项或重复。部署密钥和迁移见 [API 说明](../api/README.md#助手发布与签名)。

## M11 部门目录与下载

2026-12-16 · `763ac724` · 沿用 `0012_releases`。桌面在目录、清单及下载请求中传当前计费部门的 `department_id`。服务端先从有效成员关系计算可见部门，再与请求值取交集。指定无关部门返回空目录，读取该范围外的清单或 ZIP 返回 404。省略部门时保留原有员工 Web 目录的可见范围。

`GET T/catalog?department_id={id}&include_manifest=true&limit=30` 在各条摘要的 `manifest` 字段附带已授权的签名清单，省去逐条请求。默认不附带，列表不包含 ZIP。预览不授予下载权限，获取清单和下载时各自重新校验。客户端在暂存后重新读取有效身份、清单、公钥和模型目录，授权或内容变化则停止安装。安装记录在设备上，服务端下载审计仍只证明允许发送。

[发布回归](../api/tests/test_releases.py)核对部门范围、内嵌清单与独立读取的一致性，以及错误部门的目录、清单和下载。隔离 PostgreSQL 下 API 全量 56 项通过。签名与实际落盘另见[桌面验收](desktop.md#m11-桌面安装验收)。

## M12 桌面更新权限复核

2026-12-17 · M12 沿用 `0012_releases`，没有新增后端迁移或新的服务端存储。桌面更新使用已有的 `GET T/catalog`、`GET T/releases/{id}/manifest`、`GET T/releases/{id}/download`、`GET T/release-keys` 和 `GET /api/v1/models`。服务端仍按当前 Bearer 身份、租户、有效成员和计费部门过滤目录、清单和 ZIP。

客户端下载完成后再次调用清单、公钥和模型目录。更新提交前确认发布 ID、清单摘要、模板、版本、部门和 Profile 仍然匹配，成员仍可使用所选模型。空间切换、成员撤权、企业停用、发布撤回、清单变化和模型撤权都会阻止 Profile 替换。回退同样重新读取历史发布的在线清单并验证签名、部门范围和模型权限，历史包已撤回或员工已失去部门权限时返回 `release_rollback_missing`。服务端不接收本地文件内容，也不保存本机会话、记忆或工作目录。

因此，M12 的更新和回退不需要新的 API 表或迁移。服务器的撤回和权限变化继续以现有目录、清单和下载接口为准，设备上保留的文件不能绕过下一次在线授权检查。M13 已把连接器授权接入同一套成员和工具权限复核。


## M13 · 企业 MCP 实时授权

迁移为 `0013_connector_authorizations`，新增 `connector_grants` 和 `connector_proxy_credentials`。凭据使用独立上下文的服务端 AES-GCM 密封。员工授权与在职成员和有效部门关联。每次查询授权状态或调用前，服务端读取指定 `release_id`，验证 Ed25519 清单、租户、签名密钥、发布撤回状态、部门成员关系以及该助手连接器中的工具列表。发布或连接版本改变时员工需重新授权，已签名且仍可见的兼容历史发布仍可按原工具子集使用。

在 `T=/api/v1/tenants/{tenant_id}` 增加 `GET connectors/{id}/status`、`POST connectors/{id}/authorize`、`POST connectors/{id}/revoke`、`POST connectors/{id}/proxy` 与 `POST connectors/{id}/mcp`。状态、员工授权、撤权和 MCP 请求均须提供 `membership_id`、`department_id`、`release_id`。桌面接口用登录后的服务端用户身份验证这些参数。Web 授权链接不携带客户凭据，登录恢复只在同源固定路由内传递随机 UUID。过期授权可以重新生成。成员调岗、角色变更、移除和离职在成员变更事务内清空授权密文并撤销。停用企业、停用连接器或撤回发布会由每次在线调用复核拦截。

MCP 接口完成标准 JSON-RPC initialize 和 capabilities 协商，按每次 HTTP 请求独立建立短期 MCP 会话，支持 tools/list、tools/call、ping 与 initialized 通知。上游可返回 `application/json` 或 `text/event-stream`，代理在匹配当前请求 ID 后结束 SSE 读取。只使用组织管理员批准的连接 URL，协议版本、请求大小、工具 schema、内容类型、响应关联 ID 和返回内容均校验，SSE 总响应也限制为 2 MiB。不跟随重定向，不转发浏览器或 Agent 的认证头。员工授权仅查看或调用所选助手清单允许的工具。企业代理适用于管理员批准的连接器发布子集。客户系统的 401/403 会只撤销本次调用实际使用的凭据版本，防止晚返回覆盖新授权。成功、失败和拒绝调用写入审计，读取工具清单和执行工具时会记录结果类别及耗时（毫秒）。不储存上游输入和输出正文。凭据无效时错误响应不含密文或客户系统原文。

开发环境通过显式 `SAAS_MCP_URLS` 完整 URL 白名单允许本机测试。生产须通过部署配置批准地址；若地址未获批准，代理拒绝连接。运行时不额外提供 IP、域名或端口探测入口。数据库开发环境迁移 `alembic upgrade head` 后为 `0013_connector_authorizations`，`alembic check` 无差异。

桌面 Profile 不保存企业凭据、远端服务 URL 或账号令牌。现有安装回执中的签名清单投影出本地 MCP 工具名称及范围。Electron 主进程提供仅绑定 loopback 的 MCP ticket 与转发端点，并按每次调用刷新 SaaS 账号会话。撤权后的已启动 MCP 客户端再次调用相同在线检查。凭据不进入本机模型配置文件。隔离 PostgreSQL API 全量 66 项、连接器专项 10 项和真实 Agent 本机跨运行时测试验证了完成一次跟进、移除成员后下一次调用被拒。为保护客户原文，此任务阶段只审计工具标识、结果分类和请求关联号。完整逐次输入输出审计沿用前序 M16 模型调用要求，不将客户系统凭据写入审计。
