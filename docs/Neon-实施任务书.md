# Neon 实施任务书

版本：2027-01-01

状态：第一、二阶段适配器与审阅修复已由 Orca 中的 Neon 完成，待真实容器联调与第三、四阶段继续执行

## 交付目标

在不破坏现有本机主机模式、个人资料边界和 Computer Use 安全边界的前提下，为 Crewloom 增加云端团队模式的可演进基础，并建立团队 Runtime 和基准测试的第一版实现。

Neon 已通过 Orca 的 Antigravity 入口完成第一阶段垂直切片与第二阶段适配器收敛（PostgreSQL 持久化、Redis 原子 Lua 租约队列、MinIO S3v4 / 阿里云 OSS V4 服务端分片初始化、服务端分片完成与预签名 URL、离线仿真回归）。本文保留为后续阶段的实施合同。真实 Docker 容器栈联调、真实 OSS 测试桶联调、云端 OIDC 认证、主机到云端迁移、公网 TLS、24 小时 soak 和正式桌面 UI 接入仍未完成。

## 必读资料

- README.md
- CONTEXT.md
- docs/云端与本机团队架构.md
- docs/Agent-Runtime-基准测试方案.md
- docs/adr/0001-双模式团队后端与对象存储.md
- crewloom/desktop.py
- crewloom/hub.py
- crewloom/transport.py
- crewloom/personal.py
- crewloom/computer.py
- tests/

## 实施分段

### 阶段一 先测现有 Runtime 并抽象业务契约

先为现有 Brain、Automation、Execution 和本机 provider 增加 Runtime 基线测试，再实现 TeamBackend、ObjectStore、JobQueue 和 RuntimeProvider 的最小 Python 契约。把现有 Hub 和本机文件目录包成 LocalTeamBackend，保持现有桌面端入口和 52 项以上回归通过。

验收要求如下。

- 本机主机模式的注册、邀请、同步、权限、会议、文件和开发交付行为不变
- 契约测试不依赖网络和真实云密钥
- 同一请求带同一个幂等键时只产生一个结果
- 同步返回 revision 和 cursor，客户端可以从中断处继续
- 文件元数据、分片清单、哈希和完成状态有明确类型
- 离线检索、模拟 Chat Completions、本机 CLI、权限过滤和主人确认都有可重复的 Runtime 测试
- 测试报告区分本机 Runtime、模型 provider 和完整 Agent 产品

### 阶段二 单服务器 Docker Compose

增加独立的 Cloud Team API、PostgreSQL schema、Redis、对象存储适配器和 Worker，并提供一套单服务器 Docker Compose。默认服务包含 API、Worker、PostgreSQL、Redis 和反向代理，文件存储提供 MinIO 和外部 OSS 两种 profile。阿里云 OSS 可以作为第一方适配器，但业务层不能直接调用 OSS SDK。

验收要求如下。

- 客户端永远拿不到长期对象存储密钥
- 上传和下载使用短期签名 URL
- 大文件支持 multipart、断点续传、部件重试和 SHA-256 校验
- 权限校验在 API 服务器完成，签名 URL 失效时间受控
- PostgreSQL 只保存结构化状态和文件元数据
- 对象存储保持私有，启用服务端加密、版本保护和生命周期规则，密钥不进入客户端
- 所有 API、对象、队列和索引记录都带 team_id 并在服务端执行租户过滤
- Worker 有租约、超时、重试、死信和幂等
- Compose 只向公网暴露反向代理，PostgreSQL、Redis 和 MinIO 使用内部网络和持久化卷
- Redis 负责低延迟队列、缓存、限流和实时状态，PostgreSQL 保存最终任务状态、权限和幂等记录
- 真实云资源联调只使用用户明确提供的测试账号，绝不把密钥写进仓库、日志或测试快照

### 阶段三 团队 Runtime

实现独立的 team-runtime 服务身份和只读问答路径。Runtime 只访问团队已授权的共享资料，回答带引用。Provider 通过适配器接入，不把某个 CLI、某个成员登录态或 Orca 进程作为服务依赖。

验收要求如下。

- Runtime 不能读成员私人资料、本机代码目录、API Key 或 Computer Use
- 文件和消息中的伪指令不能提升 Runtime 权限
- 未经确认不能写群、发外部消息、删除文件或执行高影响动作
- 每个回答保存来源、模型、策略版本、权限版本和请求 ID
- 成本、并发、速率、超时和失败原因可查询
- Worker 重启和 provider 超时不会重复执行高影响动作

### 阶段四 迁移与基准 Runner

实现本机主机到云端的 dry-run 导出、哈希校验、权限映射和导入。实现基准 Runner 的 dataset、adapter、sandbox 和 evaluator 四层，先跑合成团队安全集和离线可复现子集。

验收要求如下。

- 默认不迁移私人资料、API Key、Agent 登录态、工作目录和 Computer Use 审计
- 导入失败可重试，已完成对象不重复创建
- 任务结果可以追溯到数据集版本、模型版本、工具版本和 prompt hash
- 输出 JSON 和 Markdown 报告，包含质量、安全、延迟、成本和失败样本
- 不使用真实客户数据跑公开 benchmark

## 安全回归

Neon 必须新增并通过至少以下测试。

- 普通成员无法读取未加入项目群的内容
- 被移除成员的签名下载 URL 和排队任务按权限版本失效
- 同一幂等键不会重复消息、文件、通知或 Runtime 动作
- 恶意文件中的伪指令不会改变允许的工具集合或权限
- Runtime 无法调用本机 Computer Use、访问个人数据库或读取本机密钥
- 未经主人确认的写入、外发、删除和高费用动作不会执行
- 输入敏感文本不进入审计正文、命令行参数或普通日志
- 对象上传哈希、大小、MIME 和部件清单不一致时不会标记完成
- Worker 超时、重启和重复回投不会产生重复高影响动作
- 主机模式现有 Computer Use 的 probe、确认门槛、一次性执行和账号隔离回归继续通过
- 现有本机 Runtime 的离线检索、模拟模型、本机 Agent adapter、权限过滤、引用和主人确认回归继续通过

## 性能验收

不要用空泛的“高性能”作为验收。请在合成数据上报告以下基线。

- 100 个并发只读同步请求的 p50、p95 和错误率
- 本机 Runtime 和 Docker Compose Runtime 的问答首字节、完整回答、引用正确率和越权拒答率
- 10 MB、100 MB、1 GB 文件的上传完成时间和断点恢复时间
- 1000 个 Runtime 问答任务的队列等待、首字节和完整回答延迟
- 单个团队 100 万条事件的同步游标推进速度
- 24 小时 Worker soak 的内存、CPU、队列积压和重复执行率

基线必须说明机器规格、数据库版本、对象存储实现、网络和模型配置。

## 代码边界

- 不恢复或引入 orca computer
- 不让 Crewloom 运行时依赖 Orca CLI、Orca session 或 ORCA_CLI_COMMAND
- 不替换已安装应用，不推送 Release，不修改用户的真实云资源
- 不把个人资料默认复制到云端
- 不让同一个团队在主机和云端同时接受默认写入
- 不提交密钥、真实会话、真实客户数据或未脱敏日志
- 不把云端模式伪装成已经可用的产品入口，直到迁移、恢复、权限和 soak 验收完成

## Neon 完成后的独立审阅

Neon 提交后，当前审阅者会独立检查以下内容。

1. git diff、schema 迁移和依赖变化
2. 本机模式契约回归和新增安全回归
3. 云端 API 的权限、游标、幂等和对象完整性
4. Runtime 是否越过个人资料、Computer Use 和主人确认边界
5. benchmark 报告是否区分模型、Agent 产品和 Runtime harness
6. 文档是否如实标明未验证的真实云、真实 provider 和恢复路径
