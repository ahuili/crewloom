# Crewloom 云端：单服务器 Docker Compose（第二阶段适配器收敛）

本目录提供 Crewloom 云端单服务器 Docker Compose 配置与部署说明。

> **当前状态**：已完成第二阶段最小可运行适配边界——PostgreSQL `TeamBackend` 持久化适配器、Redis `JobQueue` 适配器（支持 PostgreSQL 最终状态镜像）、MinIO `AWS4-HMAC-SHA256`（S3v4）与阿里云 OSS `OSS4-HMAC-SHA256`（OSS V4）真实分片初始化、服务端分片完成和短期预签名 URL 适配器。**尚未接入正式桌面 UI**，本机主机模式仍是当前唯一正式可用的产品入口。

## 可选云端依赖

桌面端打包依赖保留在项目根目录 `requirements.txt`，不增加云端队列依赖。云端镜像与服务端运行使用可选依赖文件 `requirements-cloud.txt`：

```sh
pip install -r requirements-cloud.txt
```

其中包含 `psycopg[binary]` 与 `redis`。在未安装 `redis` 包的极简环境中，`RedisJobQueue` 也自带标准库 RESP2 TCP 客户端回退；本地单测可通过 `--memory` 或 `CREWLOOM_CLOUD_INMEMORY=1` 显式使用内存适配器。

## 服务拓扑

| 服务 | 角色 | 对外端口 | 持久化卷 |
| --- | --- | --- | --- |
| `reverse-proxy` | Nginx 反向代理（唯一对外入口） | `${PROXY_BIND_HOST:-127.0.0.1}:${PROXY_HTTP_PORT:-8080} -> 80` | 无 |
| `api` | Team API 服务（配置 `DATABASE_URL`/`REDIS_URL` 时自动启用 PostgreSQL + Redis + S3v4/OSS4 签名适配器） | 否（仅内部网络） | `api_data` |
| `worker` | 异步任务 Worker（Redis 队列租约/重试/死信/权限失效 + PostgreSQL 最终状态镜像 + 心跳健康检查） | 否 | `worker_data` |
| `postgres` | PostgreSQL 16（团队、成员、群成员、事件游标、幂等回执、文件与分片元数据、任务表、脱敏 Runtime 审计） | 否（仅 `internal` 隔离网） | `postgres_data` |
| `redis` | Redis 7（低延迟队列、租约超时回收、限流与实时状态） | 否（仅 `internal` 隔离网） | `redis_data` |
| `minio` | 可选 S3 兼容对象存储（`AWS4-HMAC-SHA256` 预签名，仅 `--profile minio` 启用） | 否（仅 `internal` 隔离网） | `minio_data` |
| `oss-preflight` | 外部阿里云 OSS 配置校验一次性任务（`OSS4-HMAC-SHA256`，仅 `--profile oss` 启用） | 否 | 无 |

## 准备环境变量

```sh
cd deploy/compose
cp .env.example .env
# 编辑 .env，替换所有 CHANGE_ME 占位密码和密钥；禁止把 .env 提交到仓库
```

## 校验 Compose 配置

无需启动容器即可校验两个存储 profile 的配置合法性：

```sh
cd deploy/compose
docker compose --env-file .env.example --profile minio config >/dev/null
docker compose --env-file .env.example -f docker-compose.yml -f compose.oss.yml --profile oss config >/dev/null
```

## 启动与停止

### 方案 A：使用内置 MinIO Profile（S3v4 预签名）

```sh
cd deploy/compose
docker compose --env-file .env --profile minio up -d --build
docker compose --env-file .env --profile minio ps
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8080/readyz
curl -fsS http://127.0.0.1:8080/v1/status
```

停止并保留持久化数据卷：

```sh
docker compose --env-file .env --profile minio down
```

### 方案 B：使用外部阿里云 OSS Profile（OSS V4 预签名，不启动 MinIO）

先在 `.env` 中配置 `OSS_ENDPOINT`（必须为 HTTPS）、`OSS_BUCKET`、`OSS_REGION`、`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET`（及可选 `OSS_SECURITY_TOKEN`），再启动：

```sh
cd deploy/compose
docker compose --env-file .env -f docker-compose.yml -f compose.oss.yml --profile oss up -d --build
docker compose --env-file .env -f docker-compose.yml -f compose.oss.yml --profile oss ps
```

停止并保留持久化数据卷：

```sh
docker compose --env-file .env -f docker-compose.yml -f compose.oss.yml --profile oss down
```

如需彻底清空本地测试数据卷（破坏性操作）：

```sh
docker compose --env-file .env --profile minio down -v
```

## 备份建议（单机阶段）

- PostgreSQL：`docker compose exec -T postgres pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB" > backup.sql`
- Redis：数据已通过 `--appendonly yes` 写入 `redis_data` 卷
- 对象存储：MinIO 数据位于 `minio_data` 卷；切换外部 OSS 时请开启 Bucket 私有访问、服务端加密、版本控制与生命周期规则

## 安全边界

- 仅 `reverse-proxy` 暴露宿主端口；默认绑定 `127.0.0.1:8080`，公网部署前必须在前置 TLS 代理或 HTTPS 证书下提供 TLS。
- 客户端永远不会收到长期对象存储密钥（`AccessKeySecret`）；上传与下载仅通过服务端签发的短期 S3v4 / OSS V4 预签名 URL 完成。
- PostgreSQL、Redis 与 MinIO 位于 `internal: true` 的隔离网络中，不直接对外暴露端口。

## 尚未完成的阶段边界（明确声明）

以下能力**尚未完成或尚未在真实环境中联调**，不能宣称云端模式已可正式上线：

1. **云端身份认证与会话体系**：当前 API 仅使用内部测试头 `X-Crewloom-Actor` 验证成员权限，尚未实现 OIDC / 服务端短期会话令牌与刷新令牌。
2. **本机到云端迁移**：尚未实现主机 SQLite + 附件目录到云端的 `dry-run` 导出、冲突报告、哈希核验与受控导入。
3. **公网 TLS 与证书自动化**：当前 Nginx 仅监听内部 80 端口，未包含公网域名 TLS 终止与证书自动续期。
4. **真实容器与真实云资源联调**：尚未使用真实 Docker daemon 启动容器栈验证 PostgreSQL/Redis/MinIO 连通性，也未在真实阿里云 OSS 测试桶上执行实际分片上传/下载。
5. **24 小时稳定性（Soak）与性能压测**：尚未在真实容器环境下完成 24 小时连续问答、队列积压、Worker 重启、断网恢复与恢复演练。
6. **正式桌面端 UI 接入**：桌面 UI 与本机主机模式保持不变，未接入云端入口。
