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
uv run --locked --env-file .env uvicorn saas_api.app:create_app --factory --host 127.0.0.1 --port 8010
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
错误响应也包含同一个 `request_id`。当前迁移为 `0002_auth`，在 `0001_user_ids` 的用户标识表上新增邮箱凭据、
个人空间和会话。已有用户标识会保留。升级前已存在且没有邮箱凭据的标识不可登录。

## 账号与会话 API

以下接口使用 JSON。认证成功返回的访问和刷新令牌只在响应中交给客户端，数据库保存摘要。
邮箱校验格式并统一大小写，邮件验证与找回入口在 M03 接入。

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

## 测试与收尾

启动专用测试库。测试每次创建一个空的随机命名数据库，结束后只清理该数据库。
`SAAS_TEST_DATABASE_URL` 应指向专用测试库并授予创建测试数据库的权限。

```powershell
docker compose --profile test up -d --wait postgres-test
uv run --locked --env-file .env python -m pytest -q
docker compose --profile test stop postgres-test
```

按 Ctrl+C 结束 API，然后可用 `docker compose stop postgres` 停止开发库并保留数据。
