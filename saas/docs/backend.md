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

**2026-12-15 临时开发接入**　最初 `saas/api/saas_api/inference.py` 只接受阿里云 MaaS 的 HTTPS 兼容入口，已由下文的多服务商配置替代。密钥与地址通过未入库的 `saas/api/.env.local` 加载，见 `.env.example`。最初通过认证的 `GET /api/v1/models` 读取上游目录与服务端许可清单的交集，现已改用平台目录，默认 `deepseek-v4.1-flash`，另提供 `qwen-plus`、`qwen-flash`。每次 `POST /api/v1/tasks/{task_id}/chat/completions` 重新验证账号和任务所属空间，支持流式返回。上游凭据、地址和原始错误不回传。M14 建立积分账户与流水，M15 增加企业额度，M16 已把预占和实际计费接入推理。M17 的 `/api/v1/credits/calls` 为桌面提供当前账号的非原文调用摘要。

| 业务 | 数据关系与唯一性 | 建议入口 |
| --- | --- | --- |
| 账户 | `credit_accounts` 归个人空间或企业，两种归属互斥且各自唯一。`credit_lots` 保存来源、批次和有效期，`ledger_entries` 保存追加式流水 | `GET /api/v1/credits/balance`、`/entries` 与 `/calls`，按已校验付款空间读取 |
| 配额与预占 | `quota_policies` 按企业、部门或员工、周期配置。`quota_usage` 和 `reservations` 记录在途和已结算数量 | `GET/PUT T/limits`、`GET T/usage`。预占和结算为服务端内部动作 |
| 模型 | 已使用 `platform_models` 和 `model_rates`。M16 补充请求记录，分别保存供应商请求号、费率快照、计费归属、用量和最终状态 | `GET /api/v1/models`、`POST /api/v1/tasks/{task_id}/chat/completions`。`/ops/models` 维护目录和费率 |
| 商品与支付 | `products`、`orders`、`payment_events`、`subscriptions`、`grant_events`。渠道事件唯一、订单快照固定。会员每个订阅周期只赠一次，积分包每笔有效订单只发一次 | `/ops/products`、`GET /products`、`POST /orders`、`GET /orders/{id}`、支付渠道回调 |
| 对账与审计 | 将业务事件、订单号、模型请求号和流水关联。补偿通过新流水与原事件关联 | `/ops/orders`、`/ops/reconciliation`、`/ops/audit` |

### M14 · 积分账户与不可变账本 · 迁移 0014

`credit_accounts` 对个人空间和企业各自建立一个账户。迁移回填既有空间，并使用数据库触发器为以后注册的个人空间或平台开通的企业建立账户。一个账户只绑定一种归属。企业余额为所有有效成员共用的池。

积分统一按整数最小单位储存，1 积分 = 10,000 单位，接受最多四位小数。支付金额与积分是不同的数值域，不直接互换，后续由商品定义固定的积分发放数。`credit_lots` 按来源保留入账批次、剩余单位和过期时间。`credit_ledger_entries` 只追加入账及冲正记录。数据库触发器拒绝流水更新和删除。入账来源、账户内幂等键和每笔原始入账的冲正引用均有唯一约束，并用复合外键阻止跨账户引用批次或冲正记录。

迁移、用户注册和企业开通都在数据库事务中创建账户。`grant_credits` 仅作为支付发放、开发种子或运营补偿等可信服务端事务的函数提供，不开放任意积分的用户或 Web API。入账先锁定账户，重放相同业务来源和相同金额返回原流水，复用任一唯一键但改变金额、来源或请求键返回冲突。测试冲正只能全额撤回尚未消费的原批次，新增负流水而不修改既有记录。并发重复入账与并发冲正分别只落一条流水。月会员赠分与积分包发放由 M18 的有效订单事件调用此函数。

认证用户可读取 `GET /api/v1/credits/balance` 和 `GET /api/v1/credits/entries`。默认是当前账号个人空间。传 `tenant_id` 时，服务端实时读取当前有效企业成员关系后再查该企业共享池。无关企业统一返回 404。流水按创建时间和 UUID 稳定倒序分页，其他账户的游标返回空页。响应中的金额均为整数单位。`available_units` 是未过期批次中扣除有效预占后的余额；`reserved_units` 单独返回当前尚未结算且仍在有效批次上的预占数。`balance_units - available_units` 还可能包含已过期余额，不能用作预占数。

Web 账号页 `/account/credits` 显示个人账户。选择 `/account/credits?tenant_id={uuid}` 查看本人可访问的企业共享池。页面展示账户余额、扣除有效预占后的未过期可用余额及只读的入账、冲正和扣费流水，不提供手工充值。M14 不提供赠分或充值入口，模型推理预占和扣费已由 M16 接入。

**M14 验收**　[`test_credits.py`](../api/tests/test_credits.py) 在隔离 PostgreSQL 覆盖 0013 升级、重复执行迁移、既有与新建空间回填、0.0001 积分精度与溢出拒绝、过期批次可用额、重复入账、键冲突、并发重放、冲正、流水更新和删除拒绝、跨账户批次及冲正外键、个人与企业账本隔离、外企业拒绝和 Web 账号账页。M15 的 `0015_credit_reservations` 将扣费流水扩展为追加式 `spend` 记录，并保存与入账批次的分配关系。货币金额和积分不直接换算，M18 商品快照负责分别固定金额、币种与整数发分数，当前不配置尚未确认的兑换比率。

### M15 · 部门与员工限额、预占与结算 · 迁移 0015

`credit_quota_policies` 允许企业共享池、部门和有效成员分别配置每个 UTC 自然月的上限。未创建策略或 `monthly_limit_units IS NULL` 表示不设限，明确设置为零会拒绝任何正数预占。`credit_quota_usage` 按策略和月保存已结算与在途预占。管理员可降低上限，已发生的用量与在途请求不被回滚；可用额度最低显示为零，新请求根据已用、在途和新预占的总和判定。

`GET /api/v1/tenants/{tenant_id}/limits` 和 `PUT` 仅限本企业管理员，列出企业、有效部门及有效成员策略。`GET /api/v1/tenants/{tenant_id}/usage` 仅返回当前有效成员本人、其有效部门和企业策略的额度与用量。管理页面位于 `/enterprise/{tenant_id}/limits`。普通成员不能读取全体员工策略或修改额度。其他企业统一返回 404。

`reserve_credits`、`settle_reservation`、`release_reservation` 和 `mark_reservation_unknown` 是受信任的服务端事务函数，不公开给用户作为任意扣款入口。预占锁定企业、共享账户、所有适用的当月用量和将消耗的未过期积分批次。相同账户、请求键和参数返回原预占；参数变化返回冲突。成功结算创建一条不可变 `spend` 账本记录，按批次顺序保存扣减分配并释放预占差额。重复结算仅在实际单位完全相同时返回原扣款。超出预占的用量不会自动补扣，原预占保留等待核对。M16 将上述操作接入真实模型推理。

结果未知时状态保留在 `unknown`，资金与适用额度继续占用，可在用量明确后结算。只有确认请求从未发送才可释放。重复释放幂等，已结算请求不能释放。预占使用开始时的 UTC 周期，即使跨月后才结算也回写原周期。预占前已过期的批次不可用；在有效期内成功锁定的批次，即便结算时已过期仍可完成扣减。企业停用、成员离职或权限撤销会阻止新预占，原有预占仍按已锁定的付款账户和周期处理。

**M15 验收**　[`test_quotas.py`](../api/tests/test_quotas.py) 使用隔离 PostgreSQL 验证企业、部门、员工各 1,000、300、80 分时预占 50 分后余 950、250、30 分，结算 12 分后余 988、288、68 分；还验证并发预占、重复和并发结算、并发释放、未知结果、超额拒绝、跨月结算、批次过期、降低上限、零值、未设限、租户隔离、停用企业和成员/部门权限。M15 完成时 API 全量 78 项通过、1 项跳过。`test_model_calls.py` 和 API 全量结果见 [M16](#m16-模型调用与费率结算--迁移-0016)。

### M16 · 模型调用与费率结算 · 迁移 0016

迁移 `0016_model_billing` 允许预占分别归属企业成员或个人工作空间，并在 `model_calls` 上保存费率 ID 与版本、输入输出每百万 Token 单位费率、估算预占、实扣积分、预占关联 ID 和计费状态。旧有模型调用回填为 `unbilled`，不会推算历史费用。费率以 0.0001 分为整数单位保存。每次调用先锁定当前费率版本，再以请求中有效的输出 Token 上限估算预占。

`POST /api/v1/tasks/{task_id}/chat/completions` 校验模型与服务端任务归属后，确定个人空间或企业共享账户。预占不足时不上游，并写入 `denied` 调用状态。个人空间只使用个人账户，企业任务只使用企业池，同时受企业、部门和员工额度约束。预占成功后再向上游发起普通或流式请求。

输入输出费率按一百万 Token 加权后，对整个请求总费用向上取整至一个最小积分单位，避免分别舍入造成额外扣费。例如输入 130、输出 15 Token，输入输出费率分别为每百万 1 分、2 分，合计向上取整后扣 2 个最小单位。费率配置变更不影响已保存的请求快照。供应商返回实际 Token 数时按快照结算并释放预占差额。超过预占的实际费用拒绝自动补扣，保留待核对状态。

上游失败若不能确定服务商是否已处理请求，或响应缺少有效 Token 用量，则计费状态为 `unknown`，积分批次及额度继续预占。运营端 `/ops/calls/{call_id}` 可依据供应商账单录入输入、输出 Token 并结算，或在确认请求未发送时释放。成功调用不能以“未发送”理由释放，任何已解决的请求不能二次操作。超额核对返回可读说明，不改变待核对预占。企业或成员之后停用不会改变原请求绑定的付款归属。试运行不扣客户积分。

**M16 验收**　隔离 PostgreSQL 下 [`test_model_calls.py`](../api/tests/test_model_calls.py) 5 项通过，API 全量 `79 passed, 1 skipped`。覆盖个人与企业扣款隔离、余额不足不请求上游、费率快照、累计向上取整、上游限流结果待核对、人工按真实 Token 核对、超额拒绝后维持冻结、明确未发送后释放、重复核对冲突，以及原有成功、流式、中断、审计原文和供应商密钥遮罩回归。迁移 `0016_model_billing` 已应用，`alembic check` 无差异。

### M17 本人模型调用摘要接口

`GET /api/v1/credits/calls` 复用余额和账本的付款空间选择。省略 `tenant_id` 时只读取当前账号个人空间任务；指定企业 `tenant_id` 时，先检查有效成员和 `model.invoke` 权限。查询再以 `TaskOwner.user_id` 限定发起人为当前账号，因此企业员工只能看到本人在企业池扣款的调用，不能浏览同事记录。对其他企业请求统一返回 404。响应设置 `Cache-Control: no-store`。

响应字段为调用 ID、任务 ID、平台模型标识、推理状态、计费状态、实扣积分单位、供应商实际返回的 Token 计数、开始时间、总耗时、首 Token 延迟和经过服务端清理的错误摘要。不包含原始请求体、系统提示词、工具定义、鉴权头或原始响应。运营端 `/ops/calls` 保留单次调用原文及访问审计，二者权限不可互换。余额响应同时提供 `balance_units`、`available_units` 和独立统计的 `reserved_units`，桌面不通过余额差值估算预占。

支持 `limit` 1–100（默认 50）与 UUID `cursor`，按 `started_at DESC, id DESC` 稳定分页。游标记录须属于同一用户和当前付款空间，否则返回空页。接口读取最近模型记录而不新增计费状态或数据库迁移。

**M17 API 验收**　模型调用专项覆盖个人/企业空间筛选、其他用户记录排除、其他企业 404、实际 Token 与计费状态返回，以及提示词和原始响应字段不外泄。桌面以当前空间为源分别加载余额、10 条流水和 50 条调用摘要。

**M17 双空间结算验收 · 2026-12-18**　[并发与撤权回归](../api/tests/test_model_calls.py)让个人和企业同时持有预占后再返回上游响应，按模型调用的 `reservation_id` 核对原付款账户与唯一消费流水。企业池为空或部门限额为零时在发送前拒绝。企业上游失败保留企业待核对预占。调岗后原任务、退出后新部门任务及原模型目录均拒绝访问，个人会话仍可继续。企业失败和撤权期间个人余额无变化。

付款失败保留既有错误码。个人或企业余额不足返回 402，分别为 `insufficient_personal_credits` 和 `insufficient_enterprise_credits`。月额度不足返回 409 和 `quota_exceeded`，`X-Quota-Scope` 标明 `enterprise`、`department` 或 `employee`。拒绝记录的中文摘要写明适用的月限额和处置建议。未发送的预算拒绝没有消费流水。桌面仅显示授权摘要，调用原文留在运营审计。无新增迁移，仍为 `0016_model_billing`。

[真实 Electron 对账](desktop.md#m17--当前空间余额与模型调用摘要)使用两个独立随机验证值确认本机工具执行成功。每个付款空间初始 100 积分，模拟单次输入 130、输出 15 Token，费率各为每百万 Token 1 和 2 积分。每次向上取整至 2 个最小单位，实测每个空间各结算 3 次，余额均为 99.9994 积分。

### 每次模型调用

1. 查验身份、当前空间及服务端保存的任务归属，确定账户、部门、员工、模型和费率版本。个人请求只使用个人账户。企业请求取池内可用余额、部门剩余额度、员工剩余额度的最小值。各数值均扣除有效预占，跳过未设限项。
2. 在同一事务内按固定顺序更新账户和适用的限额记录，写入唯一请求和预占。余额不足拒绝调用，不能切到个人支付。上游发送前记录可追溯状态，按预算限制最大输出。
3. 上游成功后按实际用量和锁定费率记一笔扣分，释放多余预占。部门和员工用量用于统计限额。确认未调用可释放。断流、超时或未知用量进入待核对，避免自动重发已可能消费的请求。
4. 已发生用量依原归属结算。调岗、离职或空间切换后，新请求重新校验。在途预占沿用原周期。实际消耗意外超过预占时记录差额交由对账处理，禁止自动转扣其他账户。

**回归样例**　企业、部门、员工分别余 1,000、300、80 分。并发两笔各预占 50 分，最多一笔成功。成功请求结算 12 分后应分别余 988、288、68 分。重复通知后仍只扣一次 12 分。

### M18a 运营商品目录

`0017_platform_products` 保存商品 SKU、版本、修订号、适用账户、名称、权益说明和有效天数。售价用 `NUMERIC(18,4)` 与三位币种代码记录。积分用每分 10,000 单位的整数记录。月会员的包内积分为零，月赠必须为正。积分包必须有正的包内积分，可另设赠分。商品不隐式规定货币兑换比例。

只有运营账号能保存草稿、发布及下架。相同 SKU 的版本号唯一，部分唯一索引限制最多一个草稿和一个在售版本。发布事务先将旧在售版本改为 `retired`，再上架草稿。下架记为 `disabled`。仅草稿可原地编辑，已发布内容保留。行锁与修订号拒绝过期写入。创建、修订、编辑、发布、下架分别写入操作审计。见 [test_products.py](../api/tests/test_products.py)。

### M18b 订单、测试支付与回调

迁移 `0018_purchase_orders` 保存买方、受益的积分账户和企业、商品版本、不可变 JSON 快照、固定售价及币种。订单不依赖商品当前版本展示，数据库拒绝更改定价条款和删除订单。付款通知编号唯一，收据只追加不可修改。订单状态初始为 `pending`，可取消，独立成功的有效收据可将取消恢复为 `paid`。已支付不能再转换。签名、订单、渠道流水、金额与币种全部匹配后，在同一事务写入唯一的 `pending` 发放事件。服务进程重启后可由数据库读取。实际入账和月会员周期归 M19 处理。

登录 API 使用 `GET /api/v1/products` 查询个人目录，可通过 `tenant_id` 查询受益企业目录。个人及企业下单都使用 `POST /api/v1/orders` 并提交已发布的 `product_id` 与客户端生成的 UUID `request_key`。选填 `tenant_id` 由服务端重新核对。重复请求返回原订单。用户可以用 `GET /api/v1/orders` 查询当前获准空间的最近 50 笔订单，用 `GET /api/v1/orders/{id}` 查询单笔。企业购买权限 `tenant.purchase` 仅授予当前有效企业管理员，员工请求被拒绝。下单价格始终从锁定的已发布商品读取，客户端不能提交价格、金额或受益账户。订单详情核验空间和买方，跨账户读取按 404 拒绝。

本机测试渠道用 `POST /api/v1/orders/{id}/test-payment?result=paid|cancelled` 模拟付款，不连接支付供应商且不产生实际收费。外部测试通知用 `POST /api/v1/payments/test/callback`，请求体上限 8 KiB，`X-Payment-Signature` 为 HMAC-SHA256 十六进制签名，待签名正文按原始字节计算。测试支付密钥 `SAAS_TEST_PAYMENT_KEY` 至少 32 个字符。回调验签依赖此密钥。单独配置密钥不启用用户支付模拟。只有额外设置 `SAAS_TEST_PAYMENT_MODE=1` 才显示和启用本机模拟成功与取消按钮。部署环境不得设置模拟标记，正式支付渠道由 M23 单独联调。

账号 Web 商品与订单入口为 `/account/orders`，包含空间切换、权益快照、金额、测试支付与可恢复订单状态。平台运营在 `/ops/orders` 按订单号查看最近 100 笔购买人、受益账户和渠道流水。支付成功的发放状态明确显示“待发放”，直到 M19 入账流程完成。专项验收见 [test_orders.py](../api/tests/test_orders.py) 和 [M18a 商品目录](#m18a-运营商品目录)。

### M20 桌面购买与企业用量

`GET /api/v1/purchases` 为当前账号返回指定空间的已发布商品、最近订单、会员、积分批次及测试支付开关。可选 `order_id` 会优先返回当前买方在该受益空间的订单，以便从较早订单恢复。最近 50 笔之外的待支付订单和待履约订单也保留在恢复集合中。所有查询均不缓存，购买资格与受益账户由服务端复核。

桌面主进程仅根据已认证账号和当前有效空间接受购买动作。个人空间可购买，企业空间每次操作均检查有效管理员的 `tenant.purchase` 权限。客户端只能传商品 ID、幂等请求 ID 和已存在的订单 ID。商品价格和受益账户由 API 读取。显式确认订单展示受益方后才创建订单；已支付但履约未完成时按订单号限次轮询，重启后从服务端恢复。支付与发放状态分开显示。只有服务器开启测试支付时才显示模拟付款按钮。

企业 Web 同源页面为 `/enterprise/{tenant_id}/billing` 和 `/enterprise/{tenant_id}/usage`。前者展示共享积分池、会员、订单和批次，后者按日期、部门、员工、模型和任务筛选。用量汇总来自实际 `spend` 账本与仍有效的预占，不信任调用摘要中的重复金额。明细不返回提示词或模型请求正文。两页及 `GET /api/v1/tenants/{tenant_id}/usage/calls` 仅允许当前企业管理员读取，员工只能在桌面查看本人获准的用量摘要。

专项测试为 `tests/test_purchases.py`，覆盖个人与企业订单恢复、积分流水一致性、跨空间与角色隔离、筛选及预占。真实 Electron 验收通过 `tests/test_desktop_billing.py` 和[桌面驱动脚本](../../apps/desktop/scripts/test-saas-billing.mjs)，逐空间操作选购、确认受益账户、模拟支付和到账，并核对随后模型消费。测试支付为本地模拟，不等价于支付供应商沙箱。

### M19a 订单履约、会员周期与积分到账

迁移 `0019_membership_fulfillment` 为待发放事件增加尝试次数、最近错误类别和更新时间。每个已验签的成功支付由一个数据库事务完整履约。积分包本体和赠分各建立独立积分批次与账本流水，按订单 ID 幂等，过期时间取订单快照中的有效天数。数据库故障回滚时余额、批次、账本和事件状态一起回滚。瞬时数据库错误保留为 `pending` 并由后续轮询重试；支付权益冲突、永久约束错误和意外异常转为 `review`，供后续人工核对。

`membership_subscriptions` 保存受益账户、当前会员状态、商品快照、账期序号和起止时间。每个账户同时最多存在一条尚未结束的订阅，取消续期仍保留当前已付期限。`membership_credit_cycles` 对订阅周期、订单分别设置唯一约束，记录月赠积分和 `scheduled`/`issued` 状态。首期赠分与已开始的账期即时发放，续期账期到开始日后才发放；每批赠分在对应账期结束时过期。续费、周期任务先锁同一账户，再锁订阅和周期，保持统一并发顺序。暂停后恢复、服务重启以及同一订单或周期重复执行都由数据库持久身份和流水幂等键保护。

API `GET /api/v1/memberships` 读取个人账户或通过 `tenant_id` 读取当前有 `tenant.purchase` 权限的企业订阅。`POST /api/v1/memberships/{subscription_id}/cancel` 可关闭续期。个人订阅只有原购买者可取消；企业共享订阅由当前有购买权限的企业管理员管理，服务端每次重新验证。成功支付的事件由 API lifespan worker 每 5 秒扫描一次。启用环境变量 `SAAS_FULFILLMENT_WORKER=1` 后启动 worker；本机 `start-desktop.cmd` 会自动设置。`GET /health/fulfillment` 返回 `enabled` 或 `disabled`，`/health/ready` 仍检查数据库和迁移头。

账号 `/account/orders` 展示当前会员、账期期限、月赠到账状态和关闭续期操作。购买详情显示其对应周期，即使这是较早期续费。运营 `/ops/orders` 沿用每笔订单的发放状态。规则确定前不得通过公开接口自动撤回已使用积分，后续 M19b 进入人工核对。

### M19b 退款人工核对与幂等冲正 · 迁移 `0020_refund_review`

`purchase_refund_reviews` 以 `(channel, external_refund_id)` 唯一保存运营登记的退款渠道、外部编号、金额、币种、原因、解析后的业务字段、当前状态、尝试次数和处理请求号。重复提交相同内容返回同一记录，编号用于不同订单、金额或币种时返回冲突。状态为 `review`、`credits_reversed` 或 `rejected`，没有支付渠道凭据，也不代表系统已经向外部渠道退款。

平台运营使用 Bearer API `POST /api/v1/ops/refunds` 登记，`GET /api/v1/ops/refunds` 按状态、订单和游标查询，`GET /api/v1/ops/refunds/{id}` 查看详情，`POST /api/v1/ops/refunds/{id}/resolve` 提交 `confirm` 或 `reject`。同源运营页面为 `/ops/refunds`，订单查询页提供入口。每次登记、驳回和冲正都写入 `audit_events`，原登记请求号和处理请求号分别保存。

登记处于 `review` 时，履约 worker 不领取该订单的待发放事件，也不发放关联的会员周期赠分。驳回后待发放事件恢复扫描。运营确认渠道已全额退款时，只有积分包且订单金额、币种完全匹配，且所有包内和赠送批次均尚未消费、预占或部分发放，才在同一事务中对每个原始 grant 调用 `reverse_grant`。重复确认按退款案例和原流水的幂等键返回原结果。积分批次已消费、仍有预占或未知结算，发放数据不完整，部分退款和会员退款均保留 `review`，记录失败原因并不撤回权益。未发放的积分包在确认后转为不可重试的履约核对状态。

该阶段不接入真实支付渠道，不自动判断渠道事实。正式退款策略、部分退款权益、会员撤销和外部支付回调仍留给 M23 及业务确认。

### M21 · 平台运营对账与费率生效 · 迁移 0021 至 0023

运营使用同源页面 /ops/reconciliation。每种业务队列独立计数和分页。搜索关联订单号、买方、受益邮箱、付款流水、支付事件和回调请求号；模型请求、供应商请求号、任务、账号、预占、扣款流水和请求号；或运营操作请求号。对账结果链接订单页、留痕的调用原文和对象审计。

迁移 0021 创建 payment_callback_failures。支付回调先验签并结构化校验，再在单独事务保存签名有效但订单、付款流水、金额或币种不匹配的字段。记录不包含通知原文、签名头和支付凭据。支付事务仍按订单和支付事件保持幂等。

迁移 0022 在 model_rates 增加 effective_at。升级时以既有 created_at 回填。费率查询按生效时间倒序、版本倒序，预约费率只影响新开始的请求，已创建的模型调用始终读取已锁定的费率快照。同一生效时间选最高版本。

迁移 0023 在 payment_receipts 保存首次请求号，并新增 payment_receipt_replays。重复事件通过 PostgreSQL 原子 upsert 更新重放数量、最近请求编号和接收时间。首张收据保持不可覆盖，重放不重复创建履约事件。历史收据的首次请求编号保持空值。

对账展示从信用账本关联积分包、购包赠分、会员周期赠分和退款冲正。模型实扣从 reservation_id 对应的 spend 流水计算，不读取 model_calls.charged_units 作为账务事实。预占、实际输入输出 Token、锁定费率版本、异常和结算差额同时可见。/ops/calls/{id} 仍负责敏感提示词和上游原始响应的访问审计。

人工模型结算使用 POST /ops/calls/{id}/preview 计算报价，不写账。调用方需结束且保留未知或预占状态。超额返回冲突并保持预占。确认请求须复算费率与 Token，校验预览得到的结算单位后在原账本事务结算。释放仅限已失败、结束且无 HTTP 状态、供应商请求号和响应字节的调用，并要求人工确认从未发送。审计动作保存费率版本、Token 数、扣分或释放额度和请求号。

订单人工发放重试先锁 purchase_orders，再锁 fulfillment_events，顺序和 worker 一致。要求已支付、存在 paid 收据、履约状态 review、退款检查没有 review 或 credits_reversed，且没有任何既有积分入账或会员周期。退款冲正后不能重新发放。人工说明和操作人请求号写入审计。企业账号没有跨企业读取权限。

隔离测试使用 tests/test_reconciliation.py。覆盖跨编号搜索、精确计数与分页、支付重复和差异、并发补发、已确认退款后禁止补发、断流后的预占结算、运行中请求限制、费率历史与同刻优先级、跨租户拒绝，以及账本与模型摘要不一致。商品、退款、支付和供应商请求依然为测试数据或本地模拟。

### 会员和订单

订单记录购买人、受益账户、商品版本、金额和币种。支付状态、订单履约状态和月赠周期状态分别持久化。支付确认和待发放事件在同一事务写入。积分包分批到账，会员周期按唯一键排程。重复或乱序支付事件按原业务身份核对。退款规则、正式支付渠道和真实商品价格仍待业务确认。积分单位、积分批次有效天数和当前自然日周期由已发布商品快照决定。

## 6. 迁移与验收

1. 从当前迁移头顺序增量升级。重用现有用户与个人空间标识。每次迁移同时核对 [Alembic 环境](../api/migrations/env.py)、[就绪测试](../api/tests/test_health.py) 中的目标版本、API 说明和接口契约。覆盖空库、旧数据升级、重复执行和迁移落后。
2. M05 优先跑甲乙两家企业、两个部门、普通用户、管理员和平台运营的权限矩阵。M10 覆盖私有发布、部门变更和撤回。M15 已验证并发预占、重复结算与释放、跨账期、失败回滚。M16 已在 PostgreSQL 上验证模型调用计费与人工核对。
3. 沿用 [独立后端测试命令](../api/README.md)。每轮记录相应版本、接口、测试和实际完成状态。M22 运行跨端回归，M23 区分模拟与真实渠道证据，M24 演练迁移、恢复和账务核对。

### M22 隔离测试数据与跨端回归

在仓库根目录运行 `scripts/run_m22_acceptance.ps1`。API 测试 fixture 为每项测试创建随机命名的独立 PostgreSQL 数据库，迁移至 `head` 后填入合成账号和组织数据。场景包含甲乙企业、销售与财务部门及平台运营权限。测试结束时只删除对应随机数据库，不读写开发账号、正式业务行或用户主目录。`test_health.py` 和 `test_credits.py` 分别覆盖旧迁移到当前版本、重复升级及既有空间回填。

真实 Electron 跨进程测试使用隔离用户数据和独立 Hermes Home。`test_desktop_billing.py` 在同一个隔离账号中分别执行个人与企业订单、模拟支付、模型工具调用和积分账本核对。`test_connector_agent.py` 使用回环 CRM 与模型，验证成员撤权后下一次调用被拒。两者通过本机模拟服务，不构成真实供应商验收。脚本要求 Node、pnpm、uv、Docker、已验证的 Electron、Hermes Python 和 Git for Windows Bash。验收结果只输出到当前终端，不将含失败详情的报告写入磁盘。

运营和企业页面的认证、CSRF、角色边界、表单动作、筛选与账本数据由对应 API 页面测试覆盖。真实浏览器运营对账的回归证据延续 M21，手动 Web 入口见 [管理端 M22 复跑说明](web-admin.md#m22-个人企业与平台运营回归)。

### M23a · 阿里云 MaaS 模型真实联调

M23a 在不改变平台目录和桌面权限边界的前提下，使用运营端配置的兼容 OpenAI Chat Completions 根地址、独立密钥、上游模型名和推理参数连接获授权的阿里云 MaaS HTTPS 端点。桌面仍只读取平台模型标识，主进程通过任务桥转发请求，服务端重新校验账号、任务空间、模型上架状态和费率快照。密钥不进入桌面、Profile 或 Agent 子进程。

真实验收使用 [`test_m23_live_provider.py`](../api/tests/test_m23_live_provider.py) 和 [`run_m23_model_acceptance.ps1`](../../scripts/run_m23_model_acceptance.ps1)。脚本从 `saas/api/.env.local` 读取本机配置，创建随机 PostgreSQL 测试库和临时账号，禁止写入凭据文件。Electron 流程确认账号恢复、工作区打开、模型目录读取和流式对话，再查询 `model_calls` 与 `credit_ledger_entries`。最近一次运行记录了桌面产生的一次流式和一次普通调用，均为 HTTP 200、`success`，保存实际请求/原始响应、输入输出 Token、首字节和总耗时，每次预占均与对应 `spend` 流水一致。冷启动测试先等待连接遮罩挂载，再等待其退出，避免尚未挂载的节点被误判为已隐藏。

本次只证明阿里云 MaaS 的授权配置和协议兼容性，供应商控制台账单尚未核对。邮件服务、正式支付和外部企业 MCP 没有授权沙箱，仍按 M23b 待验证记录处理。模拟上游测试继续保留，用于失败、断流、权限和结算边界回归，不能替代真实供应商证据。

### M23b1 · SMTP relay 认证准备

`RecoveryMail` 支持服务端配置 SMTP AUTH。`SAAS_SMTP_USERNAME` 与 `SAAS_SMTP_PASSWORD` 必须同时提供，且开启 `SAAS_SMTP_STARTTLS=1`。密码使用 `SecretStr`，认证字段不出现在配置对象 repr，投递失败日志不写凭据。凭据从服务端环境或密钥管理器注入，不进入桌面、数据库或邮件正文。本机无认证 Mailpit 仍可通过 `SAAS_SMTP_STARTTLS=0` 使用。

[`test_recovery_mail.py`](../api/tests/test_recovery_mail.py) 创建短期本地证书，并将其作为受信 CA 验证 STARTTLS、AUTH 顺序和实际 SMTP 投递；也验证凭据必须成对设置以及认证 relay 禁止明文传输。该测试证明客户端协议和配置边界，不证明供应商接收、域名认证或收件箱投递。真实 SMTP provider 尚待授权配置并从收件箱验证找回密码与企业邀请。

M23b1 首次阶段回归记录为 `43 passed, 1 skipped`，当时唯一跳过项是未设置 `SAAS_AGENT_PYTHON` 的 `tests/test_connector_agent.py`。随后设置本机桌面 Agent Python，重跑恢复邮件、账号恢复、企业邀请、订单、退款、Connector 授权、Connector Agent 和 M24 发布演练 8 个测试文件，结果为 `37 passed`，没有跳过项。该组结果使用本地隔离服务，不代表真实邮件、支付或客户 MCP 供应商验收。

M23b2 仍需分别获得邮件 relay、支付通知与退款沙箱、客户 MCP 测试端点及授权凭据。已有支付、退款、MCP 的隔离回归可复用，不能作为这些外部服务已联通的证据。

### M24 · 发布演练、备份恢复与回滚边界

发布参数和迁移顺序集中记录在 [`saas/deploy/release-manifest.json`](../deploy/release-manifest.json)。当前发行头为 `0023_payment_replays`，上一发行头为 `0022_rate_activation`。服务器必须提供 `SAAS_DATABASE_URL`、稳定的 `SAAS_DATA_KEY` 和 `SAAS_RELEASE_KEY`，本机测试支付开关和本地模型地址不进入正式环境。密码恢复 SMTP 属于可选接入，认证凭据必须由服务端注入且在 STARTTLS 后使用。就绪检查仍以 `/health/live`、`/health/ready` 和 `/health/fulfillment` 为准，迁移头不匹配时只允许存活探针返回成功。

[`test_m24_release_rehearsal.py`](../api/tests/test_m24_release_rehearsal.py) 使用隔离 PostgreSQL 实际执行自定义格式 `pg_dump` 与 `pg_restore`。样例库包含已支付订单和履约事件、积分批次与不可变 grant、运行中的 `model_calls`、`reserved` 的模型预占、企业成员及部门、模型费率和已签名的桌面发布归档。恢复后先回退到 `0022_rate_activation`，再升级到 head 并重复执行升级，随后以新的应用实例检查三个健康探针，并将这些业务行与备份前快照逐项比较。

演练脚本 [`run_m24_release_rehearsal.ps1`](../../scripts/run_m24_release_rehearsal.ps1) 还检查 8012 的首页、运营和账号入口，以及 5174 Desktop 渲染器。恢复期间不释放在途预占，不重发已支付订单，已发布包和成员部门关系保持不变。真实上线仍需在获授权的邮件、正式支付和外部企业 MCP 环境重复同一顺序，并由业务确认最终回滚窗口。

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

每次调用独立写入 `model_calls`，主键对应 HTTP 请求号，与任务归属、模型和配置版本关联。发起前持久化请求及进行中状态，网络等待期间释放事务，结束后写入成功、失败或中断、耗时及上游响应。超时、非成功状态、异常响应、未结束的流与客户端取消各自记录。流式转发保持原始顺序，按多次网络读取拼接后解析事件。进程被强制终止可能保留进行中记录，相关预占按待核对处理。鉴权头不进入日志，正文中直接出现的当前供应商密钥会替换为遮罩。其余请求和响应按敏感内容保护，详情页只给平台运营，查看事件记入 `audit_events`。

范围限于通过平台转发的调用及运营试运行。上游未提供的 Token 统计和隐藏指令无法还原。未通过权限校验、未触发推理的请求不计入模型调用。当前以单次请求为单位在内存中汇集响应，生产化需补存储容量、保留策略和异常退出处理。积分预占和结算见 [M16](#m16-模型调用与费率结算--迁移-0016)。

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
