# Hermes SaaS API

后端使用 Python 3.14、FastAPI、SQLAlchemy、Alembic 和 PostgreSQL 17。依赖由本目录的
`uv.lock` 锁定并安装到本目录的 `.venv`。桌面端继续使用自身的依赖环境。

## 本地运行

准备 Python 3.14、uv 和运行 Linux 容器的 Docker Compose。在仓库根目录打开 PowerShell，
执行以下命令。已有 `.env` 时保留自己的配置。

```powershell
Set-Location saas/api
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
uv sync --locked --python 3.14
docker compose up -d --wait postgres
uv run --locked --env-file .env alembic upgrade head
uv run --locked --env-file .env alembic current
$env:SAAS_FULFILLMENT_WORKER = '1'
uv run --locked --env-file .env uvicorn saas_api.app:create_app --factory --host 127.0.0.1 --port 8010 --no-access-log
```

若 Python 3.14 需要用绝对路径指定，把上面的 `--python 3.14` 换成
`--python 'D:\Anaconda_envs\envs\Digital-Employee\python.exe'`。Compose 使用固定的本地开发
账号，仅绑定回环地址。开发库端口为 `55432`，数据在命名卷中保留。测试库端口为 `55433`，
数据随容器停止而清空。部署环境应另行注入 `SAAS_DATABASE_URL`。

另开一个终端验证。

```powershell
curl.exe -i http://127.0.0.1:8010/health/live
curl.exe -i http://127.0.0.1:8010/health/ready
```

`/health/live` 检查 HTTP 进程是否响应。`/health/ready` 实时检查数据库和当前 Alembic
迁移标记，连接失败或版本不符时返回 503。响应的 `X-Request-ID` 可用于关联一次请求，
错误响应也包含同一个 `request_id`。浏览器授权阶段的迁移为 `0003_browser_auth`。`0002_auth` 在用户标识表基础上新增邮箱凭据、
个人空间和会话。已有用户标识会保留。升级前已存在且没有邮箱凭据的标识不可登录。

## 账号与会话 API

以下接口使用 JSON。认证成功返回的访问和刷新令牌只在响应中交给客户端，数据库保存摘要。
邮箱校验格式并统一大小写。密码找回使用后文配置的 SMTP 中继。正式对外开放前需验证注册邮箱所有权。

| 方法与路径 | 请求 | 成功响应 |
| --- | --- | --- |
| `POST /auth/register` | `email` 和 `password`，密码最少 12 个字符 | 201，返回 `id`、`email`、`personal_workspace_id` |
| `POST /auth/login` | `email` 和 `password` | 200，返回 `token_type`、`access_token`、`refresh_token`、`access_expires_at` 和 `session_expires_at` |
| `GET /auth/me` | `Authorization: Bearer <access_token>` | 200，返回当前用户和个人空间 |
| `POST /auth/refresh` | `refresh_token` | 200，返回轮换后的两个令牌，原访问令牌立即失效 |
| `POST /auth/logout` | `Authorization: Bearer <access_token>` | 204，撤销当前登录会话 |

访问令牌有效期 15 分钟，会话从登录起最多 30 天。刷新只延续访问有效期。在客户端为
每个会话串行发送刷新请求，并原子替换两枚令牌。重用已使用的刷新令牌会撤销对应会话
并返回 `refresh_replayed`，客户端应清理本次登录状态并重新登录。访问令牌已到期时，
当前令牌仍可用于退出并撤销会话。所有认证错误沿用统一 JSON 格式，客户端可以用
`error.code` 区分 `invalid_credentials`、`access_expired`、`session_expired`、
`session_revoked`、`refresh_replayed` 与 `rate_limited`。限流返回 429 和
`Retry-After`，登录计数按来源 IP、账号和两者组合生效，窗口为一分钟。

## SaaS 网页与桌面授权

API 单独启动后打开 [首页](http://127.0.0.1:8010/)。使用 `start-desktop.cmd` 时打开 [8012 首页](http://127.0.0.1:8012/) 或 [平台运营](http://127.0.0.1:8012/ops)。注册、登录、退出和找回密码页面由同一 FastAPI 进程提供。首页登录和桌面授权默认使用邮箱密码。短信验证码、GitHub、微信、QQ 入口暂未开放。Web 登录使用 HttpOnly 会话 Cookie，桌面登录使用单独的 PKCE 会话。

桌面开发版首次启动会显示「数字员工账号」，也可从「设置 → 数字员工账号」打开。选择「在浏览器中登录」。在浏览器完成授权后，点「返回桌面客户端」。本地默认连接 `http://127.0.0.1:8010`，部署时在 Electron 进程中设置 `HERMES_SAAS_ORIGIN` 为服务的 HTTPS 源地址。本机系统安全存储加密桌面令牌。

桌面协议使用 `client_id=hermes-desktop`、`S256` 和随机端口的 `http://127.0.0.1:<port>/auth/callback`。客户端验证回调 `state`，向 `POST /auth/desktop/token` 提交 `client_id`、`redirect_uri`、`code` 和 `code_verifier`。授权码可用 2 分钟，仅可成功兑换一次。

本地测试找回密码时，启动邮件箱并在 `.env` 中启用样例的 `SAAS_SMTP_*` 和 `SAAS_PUBLIC_ORIGIN`，然后重启 API。

```powershell
docker compose --profile mail up -d mailpit
```

邮件可在 http://127.0.0.1:8025 查看。重置凭据有效 30 分钟，仅能使用一次。重置成功会撤销已有登录和未兑换的授权码。部署时请避免在反向代理访问日志中保存重置链接的查询参数。

外部 SMTP relay 通过服务端 `SAAS_SMTP_HOST`、`SAAS_SMTP_PORT`、`SAAS_SMTP_FROM` 和 `SAAS_PUBLIC_ORIGIN` 配置。需要认证的 relay 同时设置 `SAAS_SMTP_USERNAME` 与 `SAAS_SMTP_PASSWORD`，两个值必须成对提供，且必须启用 `SAAS_SMTP_STARTTLS=1`。认证凭据只从服务端环境或密钥管理器读取，`RecoveryMail` 不在 repr 和日志中暴露凭据。无需认证的本机 Mailpit 可继续使用 `SAAS_SMTP_STARTTLS=0`。真实 relay 的凭据、发件域名和投递结果须在获授权的服务商环境验证。

## 初始化平台运营账号

先迁移数据库并用目标环境的账号页注册一个专用运营账号。在服务端进入 `saas/api` 后执行以下命令，按提示输入该账号口令。账号初始化只允许进行一次，同一账号重跑会返回已有结果。

```powershell
uv run --locked --env-file .env python -m saas_api.bootstrap_operator ops@example.com
```

浏览器打开同一 SaaS 地址的 `/ops`，使用刚初始化的账号登录。开通企业之前配置 SMTP，接收首位管理员邀请的邮箱通过 `/join` 领取角色。

## 测试与收尾

启动专用测试库。测试每次创建一个空的随机命名数据库，结束后只清理该数据库。
`SAAS_TEST_DATABASE_URL` 应指向专用测试库并授予创建测试数据库的权限。

```powershell
docker compose --profile test up -d --wait postgres-test
uv run --locked --env-file .env python -m pytest -q
docker compose --profile test stop postgres-test
```

按 Ctrl+C 结束 API，然后可用 `docker compose stop postgres` 停止开发库并保留数据。

M14 至 M17 的专项目标可单独验证。测试会在隔离 PostgreSQL 中执行迁移、并发账本和额度预占结算、模型推理计费、本人调用摘要、运营核对、权限检查及管理页面请求。

```powershell
uv run --locked --env-file .env python -m pytest -q tests/test_credits.py
uv run --locked --env-file .env python -m pytest -q tests/test_quotas.py
uv run --locked --env-file .env python -m pytest -q tests/test_model_calls.py
```

M20 购买、企业用量筛选与权限隔离可使用 `tests/test_purchases.py` 单独回归。它会创建独立 PostgreSQL 测试库，不触碰本机开发账号的订单。

```powershell
uv run --locked --env-file .env python -m pytest -q tests/test_purchases.py
```

余额、只读流水与本人调用摘要接口分别为 `GET /api/v1/credits/balance`、`GET /api/v1/credits/entries` 和 `GET /api/v1/credits/calls`。可用 `tenant_id` 查询当前成员获准访问的企业共享池。金额以整数单位返回，1 积分为 10,000 单位。余额分别返回 `balance_units`、扣除有效预占后的未过期可用额 `available_units` 及仍锁定在有效积分批次上的 `reserved_units`。用户不能通过 Web 或公开 API 创建积分。账号页面入口为 `/account/credits`。

`/credits/calls` 返回当前账号本人在指定付款空间发起的模型调用摘要。个人空间通过省略 `tenant_id` 查询，企业空间必须是当前有效成员并具备 `model.invoke` 权限。其他企业按 404 处理，企业空间响应也会排除同事的调用。支持 `limit`（1–100，默认 50）和 `cursor` 稳定分页。摘要包括模型、调用与计费状态、实际 Token、扣费单位、开始时间、耗时、首 Token 延迟和清理后的错误摘要，不含提示词、工具定义、鉴权头或原始响应。响应为 `Cache-Control: no-store`。桌面账号设置当前读取首 50 次本人调用与首 10 笔流水，并按任务折叠显示。完整请求/响应原文只在运营端受审计保护的模型调用详情中查看。

## 平台模型与企业资源库

执行 `uv run --locked --env-file .env alembic upgrade head`，确认 `alembic current` 与当前迁移头一致（当前为 `0023_payment_replays`）。本机桌面联调使用 [平台模型管理](http://127.0.0.1:8012/ops/models)、[模型调用](http://127.0.0.1:8012/ops/calls)、[运营对账](http://127.0.0.1:8012/ops/reconciliation)、[企业账号入口](http://127.0.0.1:8012/account)、[积分与账本](http://127.0.0.1:8012/account/credits) 和企业额度管理 `/enterprise/{tenant_id}/limits`。平台目录和企业额度由服务端数据库维护，实际推理按供应商用量和请求开始时保存的费率结算。

1. 运营登录后打开「模型管理 → 添加模型」。输入服务商、兼容 OpenAI Chat Completions 的 HTTPS 根地址、API 密钥、平台标识、展示名称和上游模型名，按需调整超时和推理参数。平台标识保存后不变，模型地址与密钥可独立更新。迁移前的百炼模型可继续读取 `SAAS_MODEL_ORIGIN` 与 `SAAS_MODEL_KEY`，填写独立密钥后切换到模型自身的配置。
2. 保存默认下架。点击「试运行 → 确认试运行」会向已配置的服务商发起一次最多 16 个输出 Token 的请求，可能产生上游费用。返回调用详情后可回到目录上架。只有服务端明确设置 `SAAS_MODEL_LOCAL_ORIGINS` 的本机 HTTP 地址可用于模拟联调。多个完整的 `http://127.0.0.1:端口/路径` 用英文逗号分隔。
3. 打开「模型调用」查看请求和结果。每次查看原文都会留下运营审计记录。正文可能包含用户输入、上下文和工具数据。服务端只保存请求体和响应体，不保存鉴权请求头。生产启用前需确定告知、访问范围、保留期限和清理策略，目前没有自动清除原文的任务。

费率支持填写北京时间生效时间。留空立即生效，已安排版本不影响在途调用。保存前会显示生效时间与样例费用。费率按照生效时间、版本依次选取。

**密钥管理**　部署时通过密钥管理服务提供 `SAAS_DATA_KEY`，其值是 32 个随机字节的标准 Base64 编码。多进程和多个实例必须使用同一密钥。未设置且使用本机数据库时，首次写入在运行账号的 `~/.zeroth/saas-data.key` 创建本地开发密钥。密钥必须独立备份，丢失或直接替换会导致已有密钥和审计原文无法解密。不要把加密密钥、上游密钥或真实调用正文提交到 Git。

连接测试默认关闭。在服务端设置 `SAAS_MCP_TEST_URLS`，按空格分隔批准的完整 HTTPS 地址。隔离开发环境可使用 127.0.0.1 的 HTTP 测试服务。重启后生效。测试发送不含凭据的 HEAD 请求，不跟随跳转。2xx、401、403、405 表示端点有响应，员工授权与工具运行另行验证。

员工授权和企业代理 MCP 调用使用独立的 `SAAS_MCP_URLS` 地址白名单，按空格分隔完整 HTTPS 地址。空值会拒绝远程连接。客户系统访问令牌通过 `SAAS_DATA_KEY` 在服务端加密。桌面只需 `HERMES_SAAS_ORIGIN` 指向 API 源地址，不把账号或客户系统令牌写入 Profile。代理接受 JSON 或 Streamable HTTP SSE 响应，限制请求和响应均为 2 MiB。桌面 Agent 的隔离联调测试可执行 `uv run --locked --env-file .env python -m pytest -q tests/test_connector_agent.py`，并设置 `SAAS_AGENT_PYTHON` 为提供 mcp、openai 和 uvicorn 的 Hermes Python 解释器。测试使用隔离数据库、本机 HTTP 客户系统和模拟模型。


## 助手发布与签名

M10 发布功能从迁移 `0012_releases` 开始。部署先将数据库升级至当前迁移头，再重启 API。管理员由「助手模板 → 下载前预览」发布，员工通过「账号设置 → 工作空间 → 部门助手目录」获取签名清单和 ZIP。私有包与版本数据一起备份。运行 `uv run --locked --env-file .env python -m pytest -q tests/test_releases.py` 使用隔离 PostgreSQL 和一次性测试签名密钥。

部署时通过密钥管理服务单独提供 `SAAS_RELEASE_KEY`，值为 32 字节 Ed25519 私钥的标准 Base64 编码，所有实例共享。它与 `SAAS_DATA_KEY` 分开。使用本机数据库且未设置时，首次需要签名密钥会在服务账号目录创建 `~/.zeroth/saas-release.key`，请单独保存。轮换前保留旧的原始公钥，在 `SAAS_RELEASE_PUBLIC_KEYS` 中用空格分隔各个旧公钥的 Base64 值，确保仍需下载的历史版本能验签。密钥缺失或验签失败会中止获取。详见[发布契约](../docs/backend.md#m10-发布契约)。

### 商品、订单和测试支付

在忽略的 `.env.local` 中设置独立随机 `SAAS_TEST_PAYMENT_KEY`（至少 32 个字符）和 `SAAS_TEST_PAYMENT_MODE=1`，再运行 `start-desktop.cmd`。不要在桌面前端或浏览器存放该密钥。服务端移除该变量后，测试购买和模拟支付随即关闭。此密钥只用于 HMAC 签名的测试回调，支付模拟不连接真实收单服务也不会扣费。

登录账号通过 `/account/orders` 选购当前空间的已发布商品并恢复历史订单。个人和企业使用同一接口，企业目录、订单及模拟支付均重新校验当前有效的 `tenant.purchase` 管理员权限。运营人员从 `/ops/orders` 按 UUID 对账商品快照、购买人、受益账户、支付流水和发放状态。只有服务端已验签的成功通知才生成数据库中的待发放事件。

M19a 迁移 `0019_membership_fulfillment` 实现订单积分入账和月会员周期。积分包本体与赠分创建独立批次和流水。会员每个付款订单创建一个订阅账期，首期即时发放月赠，后续周期到期排程并按 `(subscription_id, period)` 幂等。`GET /api/v1/memberships` 查询当前个人或获准的企业订阅，`POST /api/v1/memberships/{subscription_id}/cancel` 关闭续期而不缩短已付期限。个人限原购买者操作，企业订阅可由当前有 `tenant.purchase` 权限的管理员管理。退款仍未启用，策略确认前不自动冲正。

本机 `scripts/start-zeroth-api.ps1` 和 `start-desktop.cmd` 通过 `SAAS_FULFILLMENT_WORKER=1` 启用 5 秒轮询的持久履约 worker。`GET /health/fulfillment` 显示 worker 是否已启用。单独运行 API 时也须显式设置该变量。重启后 worker 继续处理数据库内待发放订单。瞬时数据库错误可重试，永久数据错误进入 `review` 待核对状态。

API 单测命令为 `uv run --locked --env-file .env python -m pytest -q tests/test_orders.py tests/test_products.py`。

M19a 专项命令为 `uv run --locked --env-file .env python -m pytest -q tests/test_fulfillment.py tests/test_orders.py tests/test_health.py`。开发环境升级后执行 `uv run --locked --env-file .env alembic current` 和 `uv run --locked --env-file .env alembic check`。

### 退款人工核对与冲正

迁移 `0020_refund_review` 新增 `purchase_refund_reviews`。运营人员使用 `POST /api/v1/ops/refunds` 登记已由外部渠道提供的退款编号和金额，使用 `GET /api/v1/ops/refunds` 查询队列，使用 `POST /api/v1/ops/refunds/{review_id}/resolve` 选择 `confirm` 或 `reject`。这些接口只接受平台运营 Bearer 会话。相同渠道编号和相同内容可重放，内容冲突返回 409。

系统仅在运营确认全额退款、订单商品是积分包、币种与金额匹配，且积分批次完全未消费或预占时，才追加全额 `reversal` 流水。多批次冲正使用一个数据库事务。待核对期间 worker 跳过订单履约和会员周期赠分，驳回后继续扫描。部分退款、月会员、已消费或预占积分、未知结算和发放不完整均保持 `review`，不自动撤回权益。`/ops/refunds` 提供同源页面和 CSRF 防护。每个动作写入运营审计，解析记录只保存规范化业务字段，不保存支付鉴权头。

专项验证命令为 `uv run --locked --env-file .env python -m pytest -q tests/test_refunds.py`，覆盖重复登记和编号冲突、履约暂停与恢复、双批次并发冲正、会员和部分退款保留、预占与消费拦截，以及运营页面。真实支付退款渠道和正式退款政策仍待 M23 与业务确认。

### 运营商品目录

桌面联调入口为[套餐与积分包](http://127.0.0.1:8012/ops/products)。升级数据库后重启本地 API，确认 `/health/ready` 就绪。用运营账号保存草稿，确认价格、积分及适用空间后再发布。修改在售商品会生成新草稿。联调不预置正式商品和价格。隔离验证使用 `uv run --locked --env-file .env python -m pytest -q tests/test_products.py`。

订单开发测试覆盖付款不等于真实收款。与商品目录及账号页不同，测试渠道必须明确配置服务器密钥。全量和权限回归还需执行以下命令：

```powershell
uv run --locked --env-file .env python -m pytest -q tests/test_orders.py tests/test_products.py tests/test_organizations.py tests/test_credits.py tests/test_platform.py
uv run --locked --env-file .env alembic current
uv run --locked --env-file .env alembic check
```

### 运营对账、支付通知与费率预约

运营页面为同源 Cookie 表单，所有读取和写入仅限平台运营角色。使用 [运营对账](http://127.0.0.1:8012/ops/reconciliation) 搜索订单、支付事件、服务商请求号、模型请求、任务、预占、账户或积分账本流水。结果分类显示订单发放、模型用量、已验签通知差异和重复支付通知，各分类分别分页，分页保留筛选条件。

迁移 0021 追加保存验签成功但支付与订单数据不符的规范化记录，不存原通知正文或签名。迁移 0022 回填原费率创建时间，加入生效时间索引。迁移 0023 为新收据保留首次请求编号，以独立表统计相同事件号的重放次数、最近请求号和接收时间，不修改收据。查询可以从事件和请求号回到订单。

模型详情保留原始提示词及上游响应，仅平台运营在受审计的 /ops/calls/{id} 查看。模型账单核对填写服务商实报 Token 后必须先查看差额预览，再提交确认。结算读取不可变积分流水作为实际扣款。超出预占不自动补扣。运行中的请求不可结算或释放；释放仅适用于没有 HTTP 状态、上游请求号和响应正文的失败调用，并要求明确确认从未发送。

订单发放人工重试需填写核对说明，要求订单已付款、有有效的 paid 收据、发放状态为 review、未处于退款核对或已冲正状态，且没有原入账或会员周期。操作与请求号写入审计。发放 worker 和人工重试统一先锁订单、再锁事件。该流程不执行真实退款或付款。

独立验收命令：

```powershell
uv run --locked --env-file .env python -m pytest -q tests/test_reconciliation.py tests/test_orders.py tests/test_fulfillment.py tests/test_refunds.py tests/test_model_calls.py tests/test_model_catalog.py tests/test_health.py
```

这些测试创建隔离 PostgreSQL 数据库。模型和支付使用本地模拟，不产生真实费用。
