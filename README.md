# Crewloom

Crewloom（同场协作）把客户原话、会议记录、团队决定和开发交付留在同一个项目群。每个人可以直接发言，也可以带自己的 Bot 参加。应用适用于 Apple Silicon Mac，系统要求 macOS 14 或更高版本。

[打开桌面应用](./output/Crewloom.app) · [Mac 压缩包](./output/Crewloom-Mac-arm64.zip) · [GitHub Releases](https://github.com/ahuili/crewloom/releases/latest) · [项目群实图](./output/Crewloom-项目群.png) · [工作台实图](./output/Crewloom-工作台.png) · [会中简报实图](./output/Crewloom-会中简报.png)

## 项目归属

Crewloom 是独立于 Mica 的产品和 Orca 项目，代码目录是
/Users/arthurli/Mine/si/projects/crewloom。它不会作为 Mica 子软件登记，桌面端、服务端、产品设计和界面改动都在本项目维护。旧的设计材料仍保留在
/Users/arthurli/Mine/si/产品设计/2026-12-29-Crewloom团队协作，仅作为历史设计与交付资料。

当前开发对话使用 Orca 工作区，Crewloom 运行时不依赖 Orca 进程、CLI 或 session。源码仓库现已公开，Release 由 GitHub Actions 在推送 `v*` 标签后构建。当前 output 包已按本轮 UI 和 Computer Use 改动重建，并通过内置服务健康检查，尚未做 Apple 公证或对外发版。

## 安装

Crewloom 支持 Apple Silicon Mac，系统要求 macOS 14 或更新版本。安装包使用 ad-hoc 签名，没有 Apple Developer ID 时首次打开可能需要在「系统设置 → 隐私与安全性」中允许。

### Homebrew

```sh
brew tap ahuili/tap
brew install --cask ahuili/tap/crewloom
```

升级使用 `brew upgrade --cask crewloom`。

### 一行安装脚本

```sh
curl -fsSL https://raw.githubusercontent.com/ahuili/crewloom/main/scripts/install.sh | bash
```

脚本从 GitHub Release 下载最新 arm64 ZIP，校验可用的 SHA-256 摘要，安装到「应用程序」并打开。测试或内网分发时可以设置 `CREWLOOM_ZIP`、`CREWLOOM_DEST` 和 `CREWLOOM_NO_OPEN=1`。

### 手动下载

从 [GitHub Releases](https://github.com/ahuili/crewloom/releases/latest) 下载 `Crewloom-Mac-arm64.zip`，解压后将 `Crewloom.app` 拖到「应用程序」。

## 第一次使用

1. 双击 `output/Crewloom.app`，选择「创建团队」。首个在本机建团队的账号管理这台团队主机。登录账号可以使用中文。创建时 Crewloom 会探测本机可用的 Codex、Claude Code、Antigravity、DeepSeek Harness、WorkBuddy 和 Orca 命令行，并让你选择默认开发 Agent。已安装但没有可调用命令的桌面 Agent 会显示为已安装，安装对应 CLI 后才能执行。
2. 在空群点「试一个案例」，会单独创建「客户数据接入」群，载入 5 条标明示例的 ReachBuddy 讨论。也可以在有消息的群点输入框旁的「＋ → 体验案例」。
3. 在群里发「MCP 已联通。方琪复核了三家门店，其中一家少减了 120 分退款。周宁今天排查。」右侧切换「客户影响」或「验收条件」，点实报中的引用回到原话。连续发言会合并更新。点击「自定义」可以长期追踪自己关心的问题。
4. 直接把资料拖进群或粘贴截图。群里的文件卡片可打开原件、改归类、加批注、对比和转发。右侧「成果库」按最新版本展示，支持按作者、标题、正文和类别搜索。按 ⌘K 还能搜发言人和转写原话并回听。
5. 左下角「邀请同事」可选接收群。跨设备使用时，主机管理员先选择同事可达的内网或组网地址并点「开启协作」，然后生成一次性邀请。同事在自己的 Mac 解压打开应用，选择「接受邀请」并粘贴邀请。每位同事使用一份邀请，48 小时有效。

左侧「工作台」会把多个项目群里等待你确认的 Bot 请求、近期风险和最新动态聚到一起，点击条目可以回到原来的群聊和需求。

左侧「搜索」可以按当前账号可见范围搜索整个团队的消息、成果、会议原话和发言人，点击结果会回到对应的项目群和需求。

关窗口后 Crewloom 仍可处理请求，从程序坞图标或 ⌘1 回到群聊。使用 ⌘Q 退出后，这台 Mac 的团队服务和个人 Bot 随之停止。主机在线时其他成员可以继续协作。每位成员的搭档由其已登录的设备运行，离线时待处理的请求由团队主机保存。

## 让同事的 Bot 参与

在群中输入 `@`，可以选成员本人或其搭档。选本人会通知本人。选搭档询问已有信息时，Bot 根据当前群内可见内容及授权连接答复。让它写方案、改代码或做其他工作时，主人在「等我确认」中接下、回复或退回。搭档的回答、转发和导入的历史材料不会继续触发其他 Bot。

- 左下角个人头像可设置显示姓名、团队角色、搭档名称与响应方式。默认自动回答问题，也可改为「全部先由我确认」或「暂停搭档」。每个群可以单独收紧权限。
- 「我的连接 → 模型设置」可选本机已发现的 Agent、兼容 Chat Completions 的服务或本地摘录与检索。兼容服务填写 API 根地址及模型名或接入点 ID，应用追加 `/chat/completions`。云模型会收到本次选中的讨论、引用和资料。离线模式可检索原话、处理授权汇总和保留会议摘录。
- 「我的连接」管理个人笔记、资料目录、开发目录和只读数据。连接按当前账号和群保存。允许 Bot 处理资料时要选择触发词、文件白名单、提问人和接收人。群里出现未授权成员或有人重新入群时要重新核实查看范围。复用其他群的工作目录时可单独分配本群权限。
- 「我的连接 → Computer Use」读取当前前台应用、窗口状态和桌面截图。截图可以直接用于核对坐标。点击、输入文本、滚动、拖拽、按键和快捷键会先生成一次性动作，只有主人确认后才执行一次。输入文本不会写入审计正文，审计只保留动作类型、长度和指纹。该能力由 Crewloom 自己提供，不调用 Orca。
- 查询钱包可关联 SQLite、PostgreSQL 或 Hologres 的每日汇总视图。默认是 `wallet_daily(day, spent, issued, charge_count)`，可改字段名，选择业务范围、自定义指标或建立可暂停和到期的日报。试问「昨天实扣多少，跟前天比呢？」。也支持接收 `start`、`end`、`metrics` 查询参数的报表 GET 接口，按天返回 JSON 行数组或 `{"rows":[{"day":"2026-12-29","spent":46800,"issued":150000,"count":232}]}`。数据库查询使用只读连接和预设聚合。

## 群会议和听写

群顶或输入框的波形按钮打开「群会议与录音」。项目群设置可选手动录制、会议开始时录制和保留天数。录制人确认参会人已同意后，在系统提示时允许麦克风。每个群同时共用一场会议、一台录制端。录音来自录制端的麦克风，其他成员共享转写、会中简报和最终纪要。录制端可以暂停，也可以由同事接管。

- 「我的连接 → 录音与转写」可选内置 SenseVoiceSmall 或百炼 `qwen3-asr-flash-realtime`。千问接收音频并按百炼用量计费，支持实时中间字幕。网络故障时本机继续分段识别。录制中关闭千问，后续片段切回本机。切回云端在下一次启动录制时生效。
- 这台开发 Mac 已给首个本机管理员关联现有百炼配置，应用按需读取配置文件。其他设备默认使用包内离线模型，可自行填写百炼工作空间域名和 Key。用户在应用里输入的密钥保存在 macOS 钥匙串。语音听写与纪要模型分别设置。
- 也可以把已有录音发进群，点「转成会议纪要」。转写暂停后可从原文件继续。会后群里保留一份报告，点时间回听，点铅笔更正发言或批量改发言人，再重新生成同一份报告。自动识别的发言人使用临时编号，换设备后需核对。采纳内容时点「选段记入共识」。
- 会议记录到期或主动删除后，群内录音片段、转写与报告一起清除。作为群文件上传的原件单独保留，撤回原件会一并撤回关联纪要和转发引用。遇到未同步片段，可在群顶恢复或下载。

## 从讨论到交付

一个群可以持续处理多项需求，同一需求也可以关联几个群、产品和仓库。开发独立脚本或 MCP 时可以只选工作目录。上轮的验收和决定可以带入下一轮。

1. 从消息、成果或右侧实报点「转入开发」，选本人电脑上的工作目录，可多选。可从 Git 克隆项目、选择现有目录或新建工作树。应用带入选定版本、项目讨论、共识和验收条件。
2. 选本机已探测到且可运行的 Codex、Antigravity、Claude Code、DeepSeek Harness、WorkBuddy 或 Orca。依赖本机相应命令及其登录状态。每个工作目录独立执行。群里可见已接下任务的进度，本机路径、原始会话及代码差异留在本人工作区。多仓部分失败后可核对现场并只重试未完成项。
3. 在右侧「开发」检查任务结果和本机变更，编辑发给团队的内容，发回群里验收。评审者可通过或写明退回原因。收到退回后点「按退回意见继续」，可续接原任务、原目录与支持恢复的 Agent 会话，下一版保留版本关联。已在外部完成的工作可以从「＋ → 回传变更」交付。
4. 任意群可把截图、文件或原话记为 Bug。可按产品归类，重复问题合并，错误合并可拆开。产品群可订阅。交付时勾选相关问题，可把复测说明送回各来源群，按群确认，必要时退回、重开。
5. 群消息「··· → 存入资料仓库」可把选中的材料按来源、方案、决定、验证归档为 Markdown。使用 Git 或 Gitee 远端时沿用本机 Git 凭据。提交、拉取和推送各有入口，文稿冲突可对照处理。群里的讨论、个人设置和附件原件由 Crewloom 保存。

飞书与企业微信在「我的连接 → 管理渠道」配置。接收使用官方 SDK 长连接，收到的文字作为引文进入指定群和需求。发送通过群机器人 Webhook，由本人确认目标和正文。

## 本机数据与构建

桌面端用 AppKit 和 WKWebView，界面连接 `127.0.0.1:47861`。开启协作后，团队服务才在选定地址的 `47862` 端口监听，邀请绑定 TLS 证书指纹。团队主机的 `~/Library/Application Support/Crewloom/team.sqlite` 保存共享记录。每台 Mac 的 `device.sqlite` 保存本机账号状态、个人连接、配置引用和执行记录。要导入旧版资料，用访问过原型的浏览器打开 `http://127.0.0.1:47861/`，登录后在「＋ → 导入原型记录」选择旧消息与附件。

打包版含 Python 运行时、听写与发言人模型。应用使用本地签名，尚未通过 Apple 公证。从源码构建需 Apple Silicon Mac、Xcode 命令行工具和 Python 3.12。首次构建会下载并校验模型文件。以下命令在项目根目录执行。

```sh
mkdir -p .work
export TMPDIR="$PWD/.work"
python3.12 -m venv .work/runtime
.work/runtime/bin/python -m pip install -r requirements.txt
.work/runtime/bin/python -m unittest discover -s tests -v
.work/runtime/bin/python mac/build.py --zip
open output/Crewloom.app
```

开发时可用 `.work/runtime/bin/python run.py --port 47901 --team-port 47902 --data .work/dev` 打开隔离实例。可选参数 `--bind-bailian` 接受本机配置文件路径，识别 `BAILIAN_API_KEY` 或 `DASHSCOPE_API_KEY` 及可选的 `BAILIAN_BASE_URL`。打包脚本仅收集程序、依赖、模型和许可。包内第三方许可位于 `Contents/Resources/Licenses`。

## 双模式架构规划

Crewloom 保留本机主机模式，并已完成云端单服务器 Docker Compose 的第一、二阶段适配器实现（PostgreSQL `TeamBackend` 持久化、Redis `JobQueue` 原子 Lua 租约队列、MinIO S3v4 与阿里云 OSS V4 服务端分片初始化、分片完成与短期预签名、本机 Runtime 基线、合成 benchmark 以及基于 QASPER v0.3 / SQuAD v2.0 / CMRC 2018 / BoolQ / DRCD 固定切片的多数据集公开基准与本机可比对照入口）。当前正式桌面入口仍是本机主机模式，真实容器栈联调、真实 OSS 联调、云端 OIDC 认证、主机迁移、公网 TLS、24 小时 soak 和桌面端接入仍在后续阶段。完整边界、迁移策略、OSS/S3 文件分层和团队 Runtime 设计见[云端与本机团队架构](./docs/云端与本机团队架构.md)。公开数据集来源校验、默认 Codex GPT 与本机可比对照结果及局限见[Agent Runtime 基准测试方案](./docs/Agent-Runtime-基准测试方案.md)。Neon 的开发范围和验收条件见[Neon 实施任务书](./docs/Neon-实施任务书.md)。

公开数据集基准（不把受限或大型数据集及原始结果提交进仓库，自动下载至 `.work/datasets/` 并校验 SHA-256，原始 JSONL 落盘至 `.work/public-benchmark/raw/`；所有公开数据结果均为各 50 题固定切片、共 250 题，仍不代表全量数据集榜单）：

```sh
# 离线 CI smoke（零网络、固定模拟 Codex CLI）
.work/runtime/bin/python -m crewloom.public_benchmark --mode smoke --format both --out-dir .work/public-benchmark

# 真实 Codex CLI（Crewloom Runtime 默认 GPT 模型）运行单个公开数据集 50 题固定切片（可用 --slice-size 10 缩小）
.work/runtime/bin/python -m crewloom.public_benchmark --mode live --dataset qasper --format both --out-dir .work/public-benchmark

# 多数据集（QASPER / SQuAD v2.0 / CMRC 2018 / BoolQ / DRCD，各 50 题）x 本机适配器可比对照矩阵（缺少登录或配置时返回 blocked，metrics=null）
.work/runtime/bin/python -m crewloom.public_benchmark --mode matrix --dataset all --workers 4 --format both --out-dir .work/public-benchmark

# DeepSeek Harness 使用本机配置的第一个 DeepSeek 模型，或显式指定模型
.work/runtime/bin/python -m crewloom.public_benchmark --mode matrix --dataset all --adapters crewloom-deepseek --deepseek-model llm-ty3sjy7poi4koa02-cn-beijing-maas-aliyuncs/deepseek-v4.1-flash-1214 --limit 10 --format both --out-dir .work/public-benchmark-deepseek
```

## 本轮验证范围

- 92 项自动化回归测试全部零告警通过（含 `-W error::ResourceWarning` 校验）。已在一台 Mac 上通过独立进程、浏览器账号和 TLS 验证多人协作、同名 @、权限变化、成果版本和跨群撤回，并覆盖 Computer Use 的只读探测、主人确认、一次性执行、账号隔离、按键校验与敏感文本落盘清理边界、本机 Agent 探测和 DeepSeek Harness CLI 边界，以及 PostgreSQL、Redis Lua 租约、S3/OSS 分片初始化与服务端完成、本地回退下载 HMAC 签名、HTTP 错误响应 socket 关闭、本机 Runtime 同步去重与 IDF-TF 长群检索优化、问题语言自适应 QA 提示词、5 数据集各 50 题固定切片公开基准（QASPER / SQuAD v2.0 / CMRC 2018 / BoolQ / DRCD）与评估器校准回归。DeepSeek Harness 通过临时模型覆盖、单路执行和瞬时空响应重试接入基准。覆盖 390 至 2560 像素的 14 档窗口宽度。
- 使用合成中文音频验证千问实时字幕、本机听写、会中简报、纠错、重转写、回听、断线恢复和报告更新。三段样本在连接建立后从开始送入音频到收到第一段中间文字约 0.43 至 0.47 秒。一次长录音在第 32 秒交由另一账号从原文件续接，最终时长 96.111 秒，群里有一份纪要。另经 Swift 音频转换和 WKWebView 消息桥验证合成输入。设备锁屏期间，麦克风实录、系统目录面板的最终人工确认和两台实体 Mac 之间的协作仍待验证。
- 使用临时 Git 仓库和本机 PostgreSQL 汇总数据，验证只读统计、业务过滤、资料仓库冲突和重试。实际运行 Codex 修改示例代码、测试、退回续接和再次验收。Antigravity 已实测运行及续接。部分失败、渠道回执和兼容 API 使用受控测试输入。
- 真实 Gitee、Hologres、飞书和企业微信仍待各自环境联调。Claude Code 账号当前停用，WorkBuddy 尚未登录。Orca 已核对本机命令接口，完整外部项目接力仍待验证。
