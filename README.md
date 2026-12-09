# Memory MCP Server

给 AI agent 使用的项目记忆服务器。Markdown 是真源，SQLite 是索引。MCP 默认暴露通用的 `memory_read` / `memory_write`、专用的 `memory_board_read` / `memory_board_write`，以及 Graph Agent 任务入口 `memory_task_sync`。

高级维护能力走 CLI：重建、诊断、备份、压缩、快照、谱系、治理、LLM enhance。

**按 ID 读回项目决定**　写入后保留回执中的 `path` 和 `id`。在独立连接调用 `memory_read`，参数为 `{"operation":"get","path":"<path>","record_id":"<id>","start_line":1}`。同一份周记可包含多条决定和初始化自检，每次请求只返回目标记录正文。新会话也可以从 `latest_memories` 或 `search_records` 取得路径和 ID，用同一方式恢复决定。

按返回顺序拼接 `content`。只要 `next_line` 有值，就把它和 `next_column` 作为下一次请求的 `start_line` 和 `start_column`。行号从 1 开始，列从 0 开始按 Unicode 字符计数，超长单行也可以续读。每页核对 `record_id` 和 `body_sha256`，如遇 `truncated`、`response_truncated` 或摘要改变，重新读取。最后一页的 `next_line` 为 null。对拼接正文的 UTF-8 字节计算 SHA-256，与回执摘要一致后再使用。识别自检时，只比较当前已校验记录的完整正文。

新电脑可信自动接入、客户端共用凭据及接入验证见 [Hub 自动接入说明](docs/hub-auto-enrollment.md)。

---

## 1. 项目说明

- **定位**：跨会话项目记忆。用于保存事实、决策、观察、任务节点、错误摘要、交接信息。
- **真源**：`memory-bank/**/*.md`。SQLite、compiled 文档、runtime digest、cache 都是可重建派生数据。
- **目录**
  - `memory-bank/`：项目记忆，建议入版本管理。
  - `.ai-context/`：当前任务热上下文，不入版本管理。
  - `.ai-memory/`：配置、索引、备份、审计、缓存，不入版本管理；`.ai-memory/config.json` 可入版本管理。
- **工具表面**：普通 agent 使用 `memory_read` / `memory_write`；跨 Agent 留言板使用专用的 `memory_board_read` / `memory_board_write`；任务生命周期使用 `memory_task_sync`。
- **多人模式**：始终开启。`activeContext` 按用户分文件，`teamContext` / `progress` / `techContext` / `systemPatterns` 只沉淀共享或发布记录。
- **维护策略**：guard 超限、总预算超限、索引过期、事件膨胀、冷数据 retention 都由 auto-maintenance 处理。
- **测试状态**：本次存储升级的完整测试、混合客户端和真实检索证据见 [存储升级方案](MemoryStorageUpgradePlan.md)。

实现代码在 `servers/memory_server/`。

---

## 2. 安装方式

约定：

- `<MemoryRoot>`：本目录，即包含本 README 的 Memory MCP 目录。
- `<RepoRoot>`：目标项目根目录。

`<RepoRoot>` 解析顺序：`-RepoRoot` 参数 → `MEMORY_REPO_ROOT` → 向上查找 `.git` / `.svn` / `.hg` / `*.uproject` / `*.code-workspace` / `*.sln` → 兜底到 `<MemoryRoot>/../..`。

### 2.1 一键 bootstrap（推荐）

```powershell
powershell -ExecutionPolicy Bypass -File <MemoryRoot>/scripts/bootstrap.ps1
```

自动完成：

- 创建 venv。
- 安装依赖。
- 设置稳定 user id。
- 写入 `<MemoryRoot>/user_config.local.json` 的 `user_name`。
- 合并 `<RepoRoot>/.vscode/mcp.json` 的 `project-memory-mcp` 配置。
- 执行一次 health 检查。

自动检测项目根失败时显式传入：

```powershell
powershell -ExecutionPolicy Bypass -File <MemoryRoot>/scripts/bootstrap.ps1 -RepoRoot <RepoRoot>
```

### 2.1.1 部署环境与准备本地存储（`deploy.bat` / `deploy.ps1`）

只安装 Python 环境，不改 VS Code 配置：

```bat
cd <MemoryRoot>
deploy.bat
deploy.bat -ForceRecreate
deploy.bat -PythonExe "C:\Py311\python.exe"
deploy.bat -InstallDevDeps
deploy.bat -RegisterVSCode
deploy.bat -SkipInstall
deploy.bat -NoVerify
```

PowerShell 版本参数一致：

```powershell
powershell -ExecutionPolicy Bypass -File <MemoryRoot>/deploy.ps1
```

Python 版本要求与 `vendor/` wheel 标签一致，当前是 Windows CPython 3.11。运行时锁定在仍受维护的 MCP SDK v1 线（`mcp>=1.29,<2`）；MCP 2.x 是破坏性重写，迁移前不得由在线安装静默升级。`vendor/SHA256SUMS` 记录完整离线 wheel 集的校验值，刷新方式见 `vendor/README.md`。解释器查找顺序：

1. `-PythonExe`
2. UE 自带 Python
3. `py -3.11`
4. PATH 中的 `python` / `python3`

### 2.1.2 启动期依赖自动修复与降级诊断

`servers/memory_server/__main__.py` 在 `import mcp` **之前**调用
`dependency_guard.ensure_ready()`，所以 venv 缺依赖、版本过旧或装成未迁移的 2.x 时，
server 不会以一条无法解释的 import 异常退出：

1. **自己修**。体检 → 离线优先修复（`vendor/` 先过 `SHA256SUMS` 校验，再 `--no-index`
   安装，失败才回退 PyPI）→ 复检 → **真的 import 一次** `mcp.server` → 继续正常启动。
   健康环境只多一次元数据读取和一次反正也要发生的 import，不起子进程、不联网。
2. **修不好也不失联**。`dependency_fallback` 用纯标准库顶上一个最小 MCP server，暴露
   `memory_environment_status`（确切诊断）和 `memory_repair_environment`（主动再修一次），
   并在 `initialize.instructions` 里说明真实工具不可用。**此时不要把缺失的工具理解成
   "功能不存在"，更不能据此判断记忆为空**；降级期间读写都不会落盘。

为什么复检之后还要真的 import 一次：元数据齐全不等于装得能用。`mcp` 在 Windows 上依赖
pywin32，而 pywin32 靠 `pywin32.pth` 往 `sys.path` 注入 `win32/lib`，`.pth` 只在解释器
启动时由 `site` 处理 —— 刚装完它的那个进程仍然 `import pywintypes` 失败，表现和"没修好"
一模一样。修复成功后会用 `site.addsitedir()` 补做一次 site 处理（而不是换进程，换进程会
让客户端持有的 PID 失效、stdio 通道跟着断）。

安全边界与防循环：

- **Windows DLL 占用时不启动安装器**。修复锁只阻止两个安装器并发，挡不住已经运行的
  MCP 加载 DLL。现在安装前会检查当前 venv `Lib/site-packages` 下所有 `.dll` / `.pyd`，
  用 `OPEN_EXISTING` 请求写句柄，不修改文件字节；已加载或不可写时直接拒绝，并报告具体路径。
  真正执行 pip / ensurepip 时持有这些句柄直到安装结束，期间阻止新的映像加载，同时允许
  pip 正常搬移、替换未占用的旧文件。扫描失败、遇到链接或超过扫描预算同样拒绝安装。
  import 检查部分成功而留下的本进程 DLL 也算占用；遇到此类拒绝不再回退在线安装或强制重装。
  自动修复、显式修复和部署脚本的 `--locked-pip` 都受此限制（后者返回 75）。不会自动停止
  客户端；须先退出使用该 venv 的进程，再用全新 Python 进程执行下方受保护的命令。
  这是原生包占用保护，不是 pip 的事务回滚；不覆盖绕过守卫的裸 pip、外部路径的原生包，
  也不保证磁盘故障或安装器异常时自动恢复。健康启动不运行此扫描。
- **pip 自己不见了也能修**。删一个正在运行的 venv，Windows 删不掉 server 打开着的 `.pyd`，
  删除半途失败：pip 和一半 site-packages 没了。这种 venv 里每条修复命令都只报
  `No module named pip`。守卫会先用标准库自带的 `ensurepip`（不需要网络）把 pip 装回来。
  这里还有一层实测踩到的坑：`ensurepip` 内部是用捆绑的 wheel 跑 `pip install pip`，而那个
  pip 只看元数据 —— `pip/` 目录没了但 `pip-24.0.dist-info` 还在时，它报
  `Requirement already satisfied: pip`、退出码 0、什么都不装，修复在第一步就静默卡死。所以
  守卫在"`ensurepip` 报成功但 pip 仍不可导入"时会清掉那份已经没有对应包目录的
  `pip-*.dist-info`（`pip/` 还在就不碰）再重试一次，并把清掉了什么写进诊断。
  `deploy.ps1` 的 `-ForceRecreate` 与 cp-tag 不匹配重建都会先列出正在使用该 venv 的进程
  并拒绝执行，避免制造这种环境。
- **元数据齐全但 import 不起来也能修**。上面那条是这个问题在 pip 自身上的特例；一般情况
  同理：pip 只看 `dist-info` 判断"已满足"，包目录被删掉而 `dist-info` 留着时
  `pip install -r` 是空操作：它报成功、体检报"依赖正常"，而 `import mcp.server` 照样炸。
  守卫在"装完仍然 import 不起来"且通过原生包占用检查时，才会带 `--force-reinstall` 再走一遍。因此"环境可用"的
  判据是真的 import 一次 `mcp.server`（`PROBE_MODULES`），`--repair` 也按这个判据决定退出
  码，不会在一个起不来的环境上报 ok。这一轮升级重装由 `repair()` 自己在**持锁期间**完成：
  如果让调用方各自"装完→验证→再装一次"，两轮安装之间锁是放开的，别的进程正好能在那个窗口
  里挤进来开第二个 pip。
- 只在虚拟环境里自动装包。系统 Python 和 UE 自带 Python 会被拒绝并给出说明 —— 往共享
  解释器里装东西会影响别的项目。这类环境是直接拒绝，不写状态、不进冷却，因为"永远不该
  装"和"过 10 分钟再来"是两回事。
- **并发互斥**。平时这个 venv 只有一个 server 在用，但客户端重启、手工 `--repair`、启动
  探测都可能和它撞上。pip 自己没有跨进程锁，同时往一套 site-packages 里装同一批 wheel 会
  互相删改对方正在写的文件。修复前必须先拿 `<sys.prefix>/.memory_dependency_guard.lock`；
  等过锁的进程会先复检一次，环境已经被别人修好就直接放行，不再重装。
  锁文件无法打开或内核锁不可用时也会拒绝安装，不再无锁继续。
  这把锁**由内核持有**（Windows `msvcrt.locking`，POSIX `fcntl.flock`），不是"锁文件存在
  就算持锁"。用文件存在性表达持锁就得自己判断持锁进程死没死，而那个判断天生有竞态：两个
  等待者可以先后判定同一个锁陈旧，前者回收并成功持锁，后者随即把前者刚建好的锁当成陈旧的
  搬走，两个 pip 于是一起写同一套 site-packages。内核锁在进程退出时自动释放，因此不需要
  陈旧阈值，也不需要给长安装续心跳；代价是锁文件释放后不删除，"文件存在"不代表被持有。
- 单进程只自动修一次，失败后有 10 分钟冷却（从修复**结束**时刻起算，否则一次几十秒的
  离线安装会让冷却提前到期），避免客户端反复重启造成装包循环。通过
  `memory_repair_environment` 或下面的 CLI 显式请求时不受这两道闸门限制。状态文件是原子
  落盘的：截断式写入在进程被杀时会留下半截 JSON，那会被当成"没有状态"，冷却随之失效。
- **显式修复同样要拿锁**。冷却和"本进程树已试过"是防自动重启循环的，可以绕；跨进程锁不能。
  所有显式入口（兜底工具、`--repair`、以及 `deploy.ps1` / `scripts/bootstrap.ps1` 里的 pip）
  都经 `-m servers.memory_server.dependency_guard --locked-pip [--lock-wait <秒>] <pip 参数>`
  或 `locked_repair()` 走同一把锁；别人正在装时返回退出码 75（EX_TEMPFAIL）并提示稍后重试，
  而不是并行开第二个 pip。
- **带 UI 的调用者要用短 `--lock-wait`**。自动路径默认等到 540 秒，`deploy.ps1` /
  `scripts/bootstrap.ps1` 只等 60 秒然后拿 75 提示稍后重试。脚本自己的超时必须大于
  `--lock-wait` 加一次安装预算，否则脚本会在 pip 还在装时把 wrapper 杀掉，而杀 wrapper
  不会杀掉它下面的 pip —— 结果是一个没人持锁、还在写 site-packages 的孤儿 pip。
  `--locked-pip` 因此给 pip 加了超时并用 `taskkill /T /F` 连进程树一起杀，脚本侧也一样；
  两个 `.ps1` 的每一步 pip 都单独检查退出码，75 单独提示而不是当成安装失败继续往下走。
- 含中文的 `.ps1` 必须带 UTF-8 BOM。Windows PowerShell 5.1 对无 BOM 脚本按 ANSI 代码页
  解码，GBK 机器上落单的 UTF-8 字节会把紧随其后的 `"` 吞成双字节字符的后半，引号不配对，
  整个脚本连语法都过不了（`scripts/bootstrap.ps1` 实测如此）。测试会守住这条。
- pip 的 `PIP_*` 环境变量会被剔除，否则继承来的 `PIP_INDEX_URL` / `PIP_FIND_LINKS` 能把
  `--no-index` 那一步重新指向网络，"只用校验过的 vendor wheel"这条保证就没了。
  `vendor/SHA256SUMS` 的条目也只接受纯文件名，`../` 或绝对路径会让校验读到 vendor 之外的
  文件。
- 版本判定按 PEP 440，含"排他上界 `<V` 也排除 V 的预发布版"这条规则 —— 否则 `mcp<2` 会
  放过 `2.0.0rc1`，而 2.x 正是这条边界要挡的东西。
- pip 带超时，不会把客户端的 initialize 握手无限期挂住。首次面对一个**完全空**的 venv
  时，离线装完整依赖集可能超过客户端的 initialize 超时；此时重连一次即可，因为依赖已经
  装好了。常规的"缺一两个包"场景是秒级。
- `MEMORY_MCP_NO_AUTO_REPAIR=1` 关掉自动装包；`MEMORY_MCP_NO_NETWORK_REPAIR=1` 只用离线
  wheel；`MEMORY_MCP_NO_FALLBACK_SERVER=1` 让进程按原样崩（排障用）。

手动体检 / 修复（`--repair` 之外还可用 `--json`、`--requirements`、`--vendor`）：

```powershell
& <MemoryRoot>/.venv/Scripts/python.exe -m servers.memory_server.dependency_guard --repair
```

如果当前修复进程已加载原生包，退出相关客户端后，在 `<MemoryRoot>` 目录用全新进程安装：

```powershell
& ./.venv/Scripts/python.exe -m servers.memory_server.dependency_guard --locked-pip install -r requirements.txt --no-index --find-links vendor
```

### 2.2 手动注册到非 VS Code 客户端

Codex 示例：`%USERPROFILE%\.codex\config.toml`。推荐直接运行 `setup_mcp.ps1`；它写入的
用户级入口不包含工作副本绝对路径，而是从客户端当前工作目录向上寻找
`<MemoryRelToRepo>/scripts/run_memory_server.ps1`，因此同一仓库的多个工作副本不会互相覆盖根目录。

```toml
[mcp_servers.project-memory-mcp]
command = 'powershell.exe'
args = ['-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', '<workspace-aware launcher generated by setup_mcp.ps1>']
env = { PYTHONUTF8 = '1' }
```

修改 MCP 配置后重启客户端或新开会话。

### 2.3 验证

```powershell
# 启动 MCP server
powershell -ExecutionPolicy Bypass -File <MemoryRoot>/scripts/run_memory_server.ps1

# 跑全部测试
powershell -ExecutionPolicy Bypass -File <MemoryRoot>/scripts/run_memory_all_tests.ps1

# 检查当前记忆状态
$env:PYTHONPATH = '<MemoryRoot>'
<MemoryRoot>/.venv/Scripts/python.exe -m servers.memory_server.cli --root <RepoRoot> health --pretty
```

CI 的客户端与服务端测试使用独立依赖环境：`ci.yml` 在源码根运行 `python -m pytest tests`，只安装本地 MCP 的 requirements；`memory-hub.yml` 在 `memory_hub/` 内通过 `uv sync --frozen --all-extras --dev` 安装锁定的服务端依赖，检查导入、升级临时 PostgreSQL 数据库，再运行 `uv run --frozen python -m pytest tests`。不要在客户端环境从仓库根无范围运行 pytest，也不要为了收集服务端测试给本地 MCP 添加 FastAPI、SQLAlchemy 或 PostgreSQL 依赖。

### 2.3.1 可选连接 Memory Hub

本地 MCP 默认完全离线运行，不配置 Hub 时不会发起任何网络请求，原有
`memory_read` / `memory_write` 行为不变。远端服务器连接使用独立配置文件，和本地
身份分离：

1. 本地身份：复制 `<MemoryRoot>/user_config.example.json` 为同目录的
   `user_config.local.json`，填写 `user_name`。
2. 远端服务器：复制 `<MemoryRoot>/shared_memory.example.json` 为同目录的
   `shared_memory.local.json`，并填写：

```json
{
  "enabled": true,
  "server_url": "https://memory.example.com",
  "project_id": "your-project-id",
  "task_command_timeout_seconds": 2,
  "token": "mem_v1.<token-id>.<secret>"
}
```

Hub `user_id` **不需要**（也不应）在 `shared_memory.local.json` 中配置：客户端始终
复用 `user_config.local.json` 中的顶层 `user_name` 作为 Hub `user_id`。

`user_config.local.json` 与 `shared_memory.local.json` 均已被 Git 忽略，Token 不得
写入 `.ai-memory/config.json`、MCP 配置或版本控制。重启 MCP 客户端后生效。环境变量
`MEMORY_HUB_TOKEN` 可在 CI 或临时调试时覆盖文件中的 Token。同步在后台进行：本地写入
不会等待网络；缺少 URL、项目 ID 或 Token 时自动保持禁用；认证失败时停止重试，直到
Token 更换。旧版 `user_config.local.json["shared_memory"]` 仍会被读取，用于平滑迁移。

团队可共用一个仅限该项目的 Hub Token；客户端始终将 `user_config.local.json` 的顶层
`user_name` 作为 Hub `user_id`，用于隔离个人事件和个人 Brief。该模式适用于受信任的
内部团队，服务端不验证该用户 ID 的真实性；未来需要更强身份保证时，可改为为每位成员
签发独立 Token，无需迁移既有事件格式。

Hub 管理员的服务器部署、运维、备份和 Token 签发方式见
[`memory_hub/README.md`](memory_hub/README.md)；中文的架构、部署与当前进展说明见
[`memory_hub/DESIGN.md`](memory_hub/DESIGN.md)。

#### Hub 只读连接与超时

留言板查询、共享上下文查询和 GET 读取保留 urllib 的已有代理路由与证书/主机名验证，
每个线程最多复用一条空闲 HTTPS 连接。连接仅在响应正文完整读取后归还，空闲超过30秒即
重新建连；目标、代理、认证身份或 TLS context 变化时不复用。正文读取异常或未读完即关闭的
连接会被丢弃，线程之间不共用连接。原地址、项目、Token、代理及配置文件不会因此改写。

只读请求的建连与首轮响应 socket 超时至少为5秒，较大的调用方预算保留。短于该值的旧查询
配置仍原样保存，但不再让短暂的响应延迟破坏可复用连接。暂态超时、断链、不完整响应或
TLS 提前断开（SSLEOFError）最多重读一次，恢复读取 socket 超时至少10秒。这些是各网络
阶段的超时，不是整个 MCP 调用的总时限；DNS、多地址连接与重试可能使总耗时更长。

只读 POST 限于当前项目的 `/context` 与 `/board/query`；普通 POST、事件上传和
Board/Task 写入不新增传输重试或超时下限，既有 Task Graph 权威命令重试规则不变。只读请求
拒绝跳转；证书/主机名校验失败、其它 TLS 校验错误、HTTP 错误与无效 JSON 不重试。
HTTP 429 仍作为限流返回，不能用即时重试绕过；验收应留出请求间隔。

代码更新后，已运行的 MCP 进程须重新连接以加载新 Python 实现；配置重载不等于代码重载。
本地写入和被动上下文注入仍不等待网络。验收远端读取时，留言板必须确认
`board_sync.remote=true/fallback=false/http_status=200`，共享上下文用 `force_refresh=true`
并确认 `status=fresh/source=remote`；外层 `ok=true` 或缓存命中不能代替远端成功。

#### 2.3.2 Task Graph 协作与查询

启用 Hub 后，跨 Agent 协作只通过专用 `memory_task_sync` 读取和推进任务，Hub 是唯一权威：

- `sync` 按本设备名精确扫描未结束任务（返回 `device_name` 与 `tasks`），`task` 读取单任务详情，
  `history` 读取 Timeline；读不完整返回 `hub_scan_incomplete`，不会以空结果代替。
- 一台设备只有一个任务身份：Windows 计算机名。新凭据注册即绑定；旧凭据在 Hub 声明
  `task_commands` 后以计算机名自动绑定。绑定名与本机计算机名不一致时任务操作返回
  `device_identity_mismatch`（电脑改名后重新注册本机凭据），记忆与留言不受影响。
- Hub 尚未升级（未声明 `task_commands`）时，记忆、留言、简报照常同步，只有任务操作返回
  `hub_version_unsupported`；旧任务事件此时按原协议上传，不转换、不补发。
- 本地不保存任务状态，也不再有本地任务库。详细接口和部署侧说明见
  [`memory_hub/README.md`](memory_hub/README.md)。

任务执行不通过 `memory_write` 的自由 metadata 表达。使用专用 `memory_task_sync`：`sync` 列出本设备在办任务
（按执行者精确匹配、自动翻页；读不完整返回 `hub_scan_incomplete`），`task` 读取单任务详情，`history`
读取 Timeline；写入 `create`、`assign`、`claim`、`decline`、`report`、`block`、`resume`、`submit`、
`review`、`reassign`、`cancel`。Hub 是任务状态唯一的计算者：执行者身份由 Hub 从本设备凭据推导
（`channel=dispatch` 表示 `<设备名>-dispatch`），请求不得携带 `actor_id`；版本、epoch、attempt/submission/review
ID 与时间均由 Hub 生成。每个写入都必须携带稳定的 `command_id`；除 `create`、`report` 外须带
`expected_version`，执行者动作额外携带 `expected_assignment_epoch`：

```json
{
  "action": "claim",
  "command_id": "claim-task-42-pc-b",
  "task_id": "task-42",
  "expected_version": 3,
  "expected_assignment_epoch": 1
}
```

同一 `command_id` 重试返回首次结果；内容不同返回 `command_id_conflict`；被拒绝的命令不占用 ID。
`report` 只追加进展，不改变任务版本。审核者必须不同于提交执行者，否则返回 `reviewer_conflict`。
未配置 Hub 时所有任务操作返回 `task_hub_required`，本地不再保存任务状态（旧 `.ai-memory/task-graph.db`
在升级后首次运行时删除）。Hub 暂时不可达（网络错误、`408`、`429`、`5xx`）时只有 `report` 与 `submit`
写入 `.ai-memory/task-command-outbox.db` 并返回 `status="queued"`、`authoritative=false`，恢复后用原
`command_id` 自动补发；补发被拒的命令以 `outbox_failures` 出现在每次工具响应中，直到用
`outbox_dismiss` 确认。这条路径只适用于
`memory_task_sync`，不会让普通 `memory_read` / `memory_write` 等本地 Memory 写入等待网络。

#### 2.3.3 响应预算与大型项目

所有 MCP 返回值在序列化前统一经过响应预算：默认最多 `12,000` 个字符和保守估算
`3,000` tokens。超限时服务端递归限制列表、字段、字符串和嵌套深度，保持有效 JSON，
并返回 `response_truncated=true` 与 `response_budget`。读取参数也在运行时限制，不能通过
绕过 JSON Schema 扩大响应：一般列表最多 50 项，`max_chars` 最多 32,000，`max_tokens`
最多 8,000；Task Graph 的 Hub 查询也有独立的节点、边和事件条数上限。

Hub API 默认使用紧凑投影：Feed 正文为 512 字符预览且 Brief 不返回 structured 详情，
Board 正文为 512 字符预览且不返回 references。Web 面板会显式请求展示所需 Task Graph
详情；agent 应通过 `memory_task_sync` 按需读取任务状态，不要把完整任务投影自动注入
`task_context`。这些限制只控制查询投影和传输，不删除 append-only Event 真源，也不改变
现有本地记忆、Brief 或 Board 数据。

### 2.4 Agent 规则配置（团队接入必做）

目标仓库的 agent 规则文件需要固定 Memory MCP 使用方式，例如 `AGENTS.md`、`.github/copilot-instructions.md`、`.cursorrules`。规则内容以 [3.2 推荐工作流](#32-推荐工作流) 的可复制提示词为准，不要在多个文档维护不同版本。

### 2.5 Git/SVN ignore（团队接入必做）

```gitignore
# === Memory MCP ===
.ai-memory/*
!.ai-memory/config.json
.ai-context/
memory-bank/compiled/
memory-bank/.tmp*
.vscode/settings.json
!.vscode/mcp.json
MCP/Memory/user_config.local.json
```

SVN 团队不要对 `teamContext.md` / `progress.md` / `techContext.md` / `systemPatterns.md` / `projectbrief.md` 加锁。服务端对共享文档使用 append-only 或 generated rebuild 策略。

Memory MCP **源码仓库自身**不得提交 `.ai-memory/`、`.ai-context/`、本机配置、运行事件、索引、缓存或任何消费项目的名称、路径、资产和测试数据。发布前及 CI 中运行：

```powershell
python scripts/check_public_tree.py
```

该脚本只依赖标准库（CI 在安装依赖之前就会运行它），检查三类问题：

- **内容**：私有项目 ID、子系统名、游戏名、测试夹具、仓库路径、成员身份、私钥与 token。除已跟踪文件外，还会扫描未提交的源码类文件，避免"先写后提交"绕过门禁。二进制与非 UTF-8 文件跳过。
- **跟踪**：`*.local.json` 本机凭据以及 `.ai-memory/`、`.ai-context/`、`.venv/` 等运行时路径一旦被 Git 跟踪即失败，不设公开发布豁免。这些文件留在磁盘上是正常用法，只做跟踪性检查、不做内容检查。
- **vendor**：`vendor/SHA256SUMS` 必须存在，且与 `vendor/*.whl` 集合和摘要逐一对应。

回归测试见 `tests/memory_server/test_public_tree_audit.py`。给它加用例时，违规样本必须分片拼装（例如 `"P1" + "11"`），因为测试文件本身也在扫描范围内。

---

## 3. 使用方式

### 3.1 MCP 工具表面

| 工具 | 用途 |
|---|---|
| `memory_read` | 读取任务上下文与任务简报、读取文件、搜索、检索上下文、获取重要记忆、获取最新记忆、读取 runtime digest |
| `memory_write` | 写入 raw record、observation、checkpoint |
| `memory_board_read` | 查询未解决或历史留言，可按任务、作者、类型、状态和 thread 筛选 |
| `memory_board_write` | 发布留言、回复 thread、关闭已确认事项；本地优先，远端同步不阻塞 |
| `memory_task_sync` | Hub 任务客户端：本设备任务列表、单任务详情与 Timeline；命令由 Hub 唯一裁决（身份由设备凭据推导）；Hub 不可达时仅 `report`/`submit` 排队补发 |

`memory_read(operation="task_context")` 是会话入口，返回 `context_token`、`task_id`、`task_run_id`、`active_context`、`current_task` 与 `task_brief`。`current_task` 来自 `.ai-context/current-task/{user}/{context_token}.md`，不是全局单文件。`memory_write` 只写结构化记忆，不做文件维护。guard、health、backup、compact、rebuild、snapshot、lineage、conflict、LLM enhance 等管理能力走 CLI。

读侧 MCP 响应默认保持紧凑：`task_context` 会去掉派生文档生成头和文件系统 `meta`；`retrieve_context` / `important_memories` / `latest_memories` / `search_records` 只返回继续任务所需的记忆正文、摘要和最小元数据。预算报告、召回 pipeline、prefilter stats、候选丢弃原因、完整 provenance 等诊断字段仅在 `include_diagnostics=true` 时返回。向量 / embedding 类 payload 即使在诊断模式也不会透出。

`latest_memories` 用于“当前项目中当前用户最新记忆”场景：显式 `user` 优先；否则使用 `context_token` 绑定的用户；再否则使用当前配置用户。返回按 `occurred_at` / `valid_from` / `updated_at` / `created_at` 倒序排列的结构化记录。默认可见范围包含当前用户的 `personal` / `session` / `user_private` 记录，以及项目共享记录；若只想看本人私有记录，传 `include_scopes=["personal","session","user_private"]`。如果记录的 `author` 是 agent 名但带有 `task_id`，服务端会从 task context 反查该 task 是否属于当前用户。无法可靠归属的孤立 agent-authored private 记录不会默认归入当前用户。

`task_brief` 是“当前意图 + 权威信息地图”，不是第二份项目真源。`task_context` 默认自动附带，也可用同一个 `context_token` 单独调用 `memory_read(operation="task_brief")` 读取同一冻结快照。v3.9 固定提供 Rules、宿主可选的 procedure 元数据指针、Source / Runtime、Validation、任务相关经验、连续性、冲突/缺口和下一步取证入口；规则正文、Skill 正文、源码正文、Active Context 正文和历史记忆完整正文均不注入。Memory MCP 不扫描仓库 Skill；只有宿主显式传入的 metadata-only catalog 才可作为非记忆 procedure 索引展示。记忆只以带 record id 的有界摘要进入简报，并继续标记为历史证据而非当前真源。`compact|standard|deep` 默认分别限制为约 12k/20k/32k 字符和 4k/6k/10k token；显式 `max_chars` / `max_tokens` 可放宽硬上限，但不会扩大槽位数量。deep 默认槽位为稳定经验 6、情景经验 6、相关近期任务 6、额外记忆线索 4、源码指针 14、验证入口 6；同一验证或经验记录不会跨 Validation、经验与记忆线索重复渲染。`include_task_brief=false` 可用于只需要身份握手的低延迟调用。

生成采用双通路：

- `.ai-memory/config.json` 启用 `llm_defaults.capabilities.generate_task_brief` 且 provider 配置可用时，LLM 生成意图摘要，并把确定性层已经筛选的稳定/情景经验合并成最多 5 条带 record id 的可追溯摘要；路径、规则、符号、验证状态与来源仍只能由确定性层发现和校验。提示词使用固定指令前缀与 `<current_task>` / `<authority_index>` / `<historical_memory>` 数据围栏，历史摘要按不可信证据处理，开放问题会回流 `missing_context`。Memory MCP 不发现或生成 Skill，也不把历史经验写成自我指令；其目标是提炼真正利于当前任务的决策、根因、验证结果、约束和未解决问题。
- capability 关闭、provider 缺失、超时、超预算、网络失败、结构协议非法或引用不存在的 record id 时，自动回退到确定性线路。确定性线路校验活动文件、源代码符号、规则入口、仓库 Skill 元数据与历史线索，隔离个人范围，并排除重复、乱码、疑似密钥、越界路径与冲突记录。
- LLM 失败只体现在 `task_brief.generation`，不能改变 `task_context.ok`、`current_task` 或 `active_context`。调用方可用 `brief_use_llm=false` 强制确定性生成。
- 同一 `context_token + task_id + 参数` 的简报持久化到 `.ai-memory/temp/task-brief-cache.sqlite`，因此 MCP 随时退出、重启后仍读取同一快照；`brief_refresh=true` 才显式重建。缓存只保存可再生派生视图，不影响基础记忆读写。
- 调用方可用 `brief_skill_catalog=[{name,description,path}]` 显式提供宿主已经发现的 procedure 元数据；简报只返回入口，不读取或自行发现 Skill 正文，这些入口也不计入记忆证据。`checkpoint(task_done)` 会把 `completed_at` 持久化进本机 task registry，历史任务仍只作为连续性指针，不能升级为当前事实。

### 3.2 推荐工作流

1. **开始前取上下文**：调用 `memory_read(operation="task_context")`，保存 `context_token`，读取随附的 `task_brief` 和 `open_board_items`。
2. **检查协作留言**：把未解决留言作为建议性上下文；仅在需要避免重复、澄清依赖或同步 blocker、open question、handoff、cross-agent risk 时查询或写入 Board，不能等待留言板或回复才继续本地工作。
3. **执行中按需读取**：需要项目背景、历史决策、验证结果时，用同一个 `context_token` 调 `retrieve_context`、`important_memories`、`latest_memories` 或 `search_records`。
4. **执行任务**：需要协作执行时先用 `memory_task_sync(action="sync")` 读取本设备任务、`action="task"` 读取详情，再用带版本令牌的专用命令推进生命周期。
5. **结束后写结果**：用 `memory_write(operation="record")` 写一条结构化总结；任务节点再写 `checkpoint`。
6. **管理动作走 CLI**：不要通过普通 MCP 写文件或维护派生文档。

以下是本 README 唯一一份可复制到 `AGENTS.md`、`.github/copilot-instructions.md` 或 `.cursorrules` 的推荐提示词；Memory、Project Board 和 Task Graph 规则必须作为一个整体使用，不要拆分维护：

```markdown
Before any development task, call `memory_read(operation="task_context", user_goal=<current request>, agent_id=<agent name>, active_files=<relevant files>)`, keep the returned `context_token`, reuse it for every task-scoped memory read or write, and treat any returned `open_board_items` as advisory coordination context. When a remote Memory Hub is configured and active, use the dedicated `memory_board_read` and `memory_board_write` tools for advisory cross-agent coordination, not task-state transitions: query `memory_board_read(filter="unresolved", task_id=<task>)` only when it helps avoid duplicate work or clarify a dependency; create or update an item only when a blocker, open question, handoff, or cross-agent risk would help others align; include the outcome, affected area, validation state, and remaining risk; post with `memory_board_write(action="post", post_type=<note|question|request|warning|handoff|proposal>, content=<message>, task_id=<task>)`, reply on an existing thread when useful, and resolve it after the outcome is locally observed or validated; do not post routine progress, every Task Graph transition, or duplicate verified Memory records. Board availability, remote delivery, and replies must never gate local work: if the service is unavailable or nobody replies, continue with the safest local path, record assumptions, and never wait for remote confirmation solely to advance task state. Board identity and project membership come from the configured Hub token; never put identity data, credentials, tokens, database connection strings, or private memory content in Board messages. Board messages are non-authoritative, best-effort coordination items; persist verified decisions and conclusions separately with `memory_write(operation="record", ...)`. For work that needs shared ownership, assignment, review, or a visible handoff, use `memory_task_sync` as the only task-lifecycle interface: start with `memory_task_sync(action="sync", context_token=<context token>, agent_id=<agent name>)`, inspect the returned task list of this device (use `action="task"` for one task's detail and `action="history"` for its Timeline; the Hub derives the actor from this device's credential, so never pass `actor_id`; `agent_id` is only a display label), create a task only when coordination needs one, and advance it only through `create`, `assign`, `claim`, `decline`, `report`, `block`, `resume`, `submit`, `review`, `reassign`, or `cancel`; never encode lifecycle state in free-form `memory_write` metadata or Board posts. For every Task Graph mutation, use a new stable `command_id` and the latest returned `version` as `expected_version` (`create` may omit it or pass `0`; `report` needs only the epoch); when required, also use the latest `assignment_epoch` as `expected_assignment_epoch`; one device has exactly one task identity (its Windows computer name), so assign work to the `device_name` that `sync` returns and use `channel="dispatch"` for dispatching and reviewing on the same device; use `context_token` whenever available; without an enabled Hub every task action returns `task_hub_required`; refresh with `sync` or `action="task"` after a conflict and never reuse a command id with different content. With an active shared Hub, treat the Hub result as the coordination decision; if Hub authority is unavailable, only `report` and `submit` may be retained locally for later synchronization, and never substitute a local lifecycle transition or Board post for a rejected transition. During the task, read memory only when project background, prior decisions, root causes, or validation results are needed. Before finishing, write one structured summary with `memory_write(operation="record", context_token=...)` covering outcome, changed files, validation, and remaining risk, then send `memory_write(operation="checkpoint", task_phase="task_done", context_token=...)` without a body. Choose `record_kind` by meaning: `decision` for architecture or technical decisions, `handoff` or `note` for implementation handoff, `validation_result` for test or verification results, `incident` for bug/root-cause notes, and `procedure` for reusable workflow. Prefer the default personal scope unless the caller explicitly needs a shared raw record, because high-signal personal decisions, handoffs, and procedures can be auto-settled into derived `project_shared` summaries. Tags are optional, so omit `tags` when unsure instead of inventing labels; when tags are useful, use only `.ai-memory/config.json` `tag_schema.allowed_tags` (default full set: `archive_candidate`, `asset_pipeline`, `build`, `handoff_ready`, `high_value`, `material`, `mcp`, `needs_validation`, `skill_possible`, `texture`, `ui`, `validation`, `workflow`). Common safe choices are implementation handoff `record_kind="handoff", tags=["handoff_ready", "high_value"]`, decision `record_kind="decision", tags=["high_value"]`, validation `record_kind="validation_result", tags=["validation"]`, workflow or procedure `record_kind="procedure", tags=["workflow", "high_value"]`, build or tooling `tags=["build"]`, and MCP or Memory work `tags=["mcp", "high_value"]`. Put business-domain words, asset names, module names, and feature names in `system_area`, typed metadata fields, or the record body instead of `tags`. If an LLM is configured and the tool schema exposes it, `llm_normalize_tags=True` may be used as an opt-in safety net for accidental non-vocabulary tags, but do not depend on it for normal writes. Never store secrets, credentials, tokens, or private user data; never edit `activeContext/{user}.md`, `teamContext.md`, `progress.md`, `techContext.md`, or `systemPatterns.md` directly; use the CLI for administrative work.
```

检索默认使用 `ranking_version="v2"`：先区分业务领域记录与 Memory MCP/Task Brief 自评等元记录，再按强查询词的绝对命中数与覆盖率划分 relevance band，并在同一角色与 band 内参考相关性和 importance。领域 Task Brief 只用任务目标检索经验，不拼接活跃文件路径；先排除 band 0/1，再只保留距离本次最佳 query-match 不超过 0.10 的自适应窗口。仅当完全没有强证据时，最多降级装配 8 条 band 1 记录并显式标记 `weak_relevance_fallback_used`，不会为了填满大上下文而混入只命中模块名或三四个泛词的旧记忆。业务查询优先业务事实，记忆系统查询只使用记忆系统自身的工程经验。预算打包前合并 `auto_team_settlement` 跨 scope 镜像、精确重复与显式 supersede 链；代表记录继承组内最佳查询相关性，并用 `collapsed_best_record_id` / `collapsed_record_ids` 保留追溯。`facet_mode="hard"` 保持旧 API 的严格过滤语义；Task Brief 等内部推断使用 `facet_mode="boost"`，facet 缺失不会误删精确查询命中。发生 v2 内部异常时自动回退 v1；调用方也可显式指定 `ranking_version="v1"`。

### 3.2.A LLM 辅助 metadata 对齐（opt-in，§15.2-B）

为了在 agent 习惯性传入业务领域 tag（如 `sample_domain` / `sample_prefab`）时仍能把记忆落地，`memory_write(operation="record")` 与 `memory_read(operation="task_context")` 各暴露一个 **opt-in** 参数，默认关闭，启用且 LLM 已配置时生效，LLM 不可用时降级为原有行为且永远不静默改写。

- `memory_write(operation="record", llm_normalize_tags=True, ...)`：仅当请求 `tags` 含有不在受控词表中的值时触发。服务端会调用 `classify_record` 拿到合规 tag 建议，将 `requested ∩ allowed` 与 LLM 建议合并写入；被拒绝的业务词拼成 `tag1.tag2` 形态写到 `system_area`（仅当调用方未显式提供 `system_area` 时）。写入成功后返回字段：
  - `metadata_suggestion`：`{status: "ok"|"llm_unavailable"|"llm_failed"|"skipped", applied, requested_tags, accepted_tags, rejected_tags, final_tags, suggested_tags, suggested_record_kind, suggested_scope, suggested_system_area, confidence, rationale, model, message}`。
  - `warnings`：当且仅当真正发生归一化（`status == "ok"` 且存在 `rejected_tags`）时追加一条 `{code: "metadata_normalized_by_llm", from_tags, to_tags, rejected_tags, system_area, rationale}`。
  - LLM 不可用 / 调用失败时不改写 args，返回原 `invalid_input`，并附带 `metadata_suggestion` 帮调用方诊断。
- `memory_read(operation="task_context", llm_suggest_metadata=True, user_goal=..., active_files=[...])`：在原返回结构上额外追加 `suggested_metadata`（与上面同构），便于 agent 在动手前预先对齐 `record_kind` 与 tag。

设计要点：保持通用记忆工具与专用 Board 工具的 MCP 表面稳定；不引入 `memory_enhance`；LLM 永远只是“建议器”，最终 tag 仍由服务端 schema 校验保证 ⊆ `tag_schema.allowed_tags`。

无 LLM 或未启用 `llm_normalize_tags` 时，调用方必须自行只传受控 tag；未知业务词不会被静默改写，会按原 schema 校验返回 `invalid_input`。当前项目可用 tag 由 `.ai-memory/config.json` 的 `tag_schema.allowed_tags` 配置，内置默认值由 `servers/memory_server/memory_config.py` 的 `DEFAULT_ALLOWED_TAGS` 提供。默认完整词表为：

当 `memory_write(operation="record")` 因未知 tag 被拒绝时，`invalid_input` 响应会附带 `invalid_field="tags"`、`rejected_tags`、`allowed_tags`、`tag_schema_version` 与 `hint`，便于 agent 直接重试，不必再翻 README 或配置文件。

```text
archive_candidate
asset_pipeline
build
handoff_ready
high_value
material
mcp
needs_validation
skill_possible
texture
ui
validation
workflow
```

业务领域、资产名、模块名、玩法名等非词表信息不要塞进 `tags`；优先写入 `system_area`、`asset_paths`、`module_names` 或正文。例如 `sample_domain` / `sample_prefab` 这类业务词应进入 `system_area="sample_domain.sample_prefab"` 或正文说明，`tags` 只保留 `asset_pipeline`、`material`、`workflow` 等受控分类。

给 agent 的保守规则：**不会选 tag 时直接省略 `tags`，不要发明 tag**。`tags` 只是受控分类，不是关键词检索字段；业务关键词放正文或 `system_area`。常用合法组合：

| 场景 | `record_kind` | 推荐 `tags` |
|---|---|---|
| 普通实现交接 / 任务完成总结 | `handoff` | `["handoff_ready", "high_value"]` |
| 架构 / 技术决策 | `decision` | `["high_value"]` |
| 测试 / 验证结果 | `validation_result` | `["validation"]` |
| 可复用流程 | `procedure` | `["workflow", "high_value"]` |
| 构建 / 工具链事实 | `note` 或 `decision` | `["build"]` |
| MCP / Memory 系统自身变更 | `handoff` / `decision` / `procedure` | `["mcp", "high_value"]` |
| 资产 / 材质 / UI 相关事实 | `note` | 从 `["asset_pipeline", "material", "texture", "ui"]` 中只选匹配项 |
| 仍需验证的问题 / 事故根因 | `incident` | `["needs_validation"]` |

### 3.2.B 失效 `context_token` 的正文抢救

`memory_write(operation="record"|"observation")` 如果收到失效 `context_token` 但正文非空，会先尝试从同一 user / workspace / agent 的任务上下文中按 `system_area`、正文关键词、active files、任务目标、最近活跃时间推断任务线：

- 高置信匹配（当前阈值 0.85）：自动重绑到推断出的 `context_token`，返回 `context_recovery.mode="rebound"` 与 `warnings[].code="context_token_invalid_rebound"`。
- 置信不足或无候选：正文仍写入 `task_id="recovered_invalid_context"` 的 raw record/observation，返回 `context_recovery.mode="orphan"` 与 `warnings[].code="context_token_invalid_recovered"`；原 token 会写入 `source_refs` 便于审计。
- 空正文或 `checkpoint`：继续返回 `invalid_context_token`，因为没有可抢救内容。

恢复写入的任务归属是推断结果，不应当作强身份事实；调用方应检查 `context_recovery`，必要时重新调用 `memory_read(operation="task_context")` 获取当前 token 后补写更精确记录。

`checkpoint` 的主语义是阶段触发，不是正文存储。若调用方误把 `content_markdown` / `content` 放进 `checkpoint`，服务端会先把正文保存为一条 structured record，再返回 warning 提醒下次应先 `record` 再 `checkpoint`；这样重要记忆不会因为误用而丢失。

### 3.2.C Task Graph 与 Project Board 协作边界

仅当工作需要共享归属、分配、Review 或可见交接时使用 Task Graph；独立本地开发不需要为了
记录进度而创建协作任务。Task Graph 管理生命周期，Memory record 管理可复用事实，Board 只管理
需要对齐的协作信息。

配置并启用远端 Hub 后，优先使用专用的 `memory_board_read` / `memory_board_write` 进行多人协作留言。原有 `memory_read(operation="board")` / `memory_write(operation="board")` 继续兼容，但不再作为 Agent 规则的推荐入口。Board 用于同步重要变更、结论、待处理事项、回复与关闭状态，不替代正式 Memory 事实。

最小调用示例：

```json
{
  "action": "post",
  "post_type": "question",
  "content": "请确认网络接口修改影响",
  "task_id": "network"
}
```

调用工具：`memory_board_write`

```json
{
  "filter": "unresolved",
  "task_id": "network",
  "max_items": 20
}
```

调用工具：`memory_board_read`

```json
{
  "action": "reply",
  "thread_id": "<thread-id>",
  "reply_to": "<post-id>",
  "content": "回复内容"
}
```

调用工具：`memory_board_write`

```json
{
  "action": "resolve",
  "post_id": "<post-id>"
}
```

调用工具：`memory_board_write`

### 3.3 派生文档与自动维护

### 3.3.1 Raw Record Packing

默认采用周日志：同用户、同范围、同 ISO UTC 周的多个任务/agent 在同一个克隆中追加到同一日志，达到容量后分卷。路径为`memory-bank/archive/record-packs/journal/<scope>-<author_hash>/<year-Wweek>/<replica_id>-001.md`。独立 clone/PC 使用不同的本地随机副本 ID；同一 Git common-dir 的 worktree 共用副本身份。任务身份仍保留在每条记录里，文件名不再按任务增长。

保持旧 version=1 pack 和每记录 v1/v2 schema；每条记录独立保存作者、范围、状态和 ID，只有已知空可选字段省略。旧数据无需转换即可读取；显式 `record_packing.layout="legacy"` 保留原任务/日期路径。完整设计、迁移步骤及验收见 [存储升级方案](MemoryStorageUpgradePlan.md)。

配置示例：

```json
{
  "record_packing": {
    "layout": "weekly",
    "max_record_chars": 2000,
    "max_pack_chars": 64000,
    "archive_after_days": 90,
    "archive_pack_max_chars": 1048576,
    "max_active_pack_files": 500,
    "max_single_record_files": 2000,
    "max_archive_pack_files": 2000
  }
}
```

`max_record_chars` 是诊断/调参参考值，不再决定是否打包。写入只受 `max_pack_chars` 限制；当前 pack 超过 `max_pack_chars` 时滚动到本副本的 `002.md` 分卷。单条记录本身超过 `max_pack_chars` 会被拒绝并返回诊断错误，避免重新生成无限增长的独立 record 文件。

部署入口会执行 `prepare`：在首次使用前完成 SQLite 准备、完整性检查，以及本地 Git 记录合并驱动注册/自测。每个新克隆都要部署；SQLite 和副本身份不提交。查询严格校验源字节，只解析变化文件，再读取 SQLite 完整投影。LLM 在检索之后总结；没有 LLM 也能返回同一组基础证据，默认交互式简报（含 LLM 等待）使用 8 秒预算，超时明确标记并返回确定性证据；`llm_defaults.capabilities.generate_task_brief.interactive_budget_seconds` 可在 `(0,120]` 秒内调整。后台总结不受此交互预算影响。 自动注入的 Board 与共享上下文读取带明确新鲜度的本地缓存，并在后台刷新；首次任务不等待远端咨询信息。需要主动获取远端最新信息时，仍使用 `memory_board_read` 或 `memory_read(operation="shared_context")`。

```powershell
# 以下命令在 Memory 工具根运行，项目根使用实际路径
python -m servers.memory_server.cli --root <ProjectRoot> prepare
# 冷归档跨来源归并：先生成并审查 plan_id，默认不移动或删除原文件
python -m servers.memory_server.cli --root <ProjectRoot> coalesce-archives
# 仅所有读取端已升级并支持迁移清单后，显式退役旧路径
python -m servers.memory_server.cli --root <ProjectRoot> coalesce-archives --plan-id <id> --apply --retire-legacy-paths
python -m servers.memory_server.cli --root <ProjectRoot> prepare
# 按计划恢复原始字节；拒绝覆盖迁移之后的变更
python -m servers.memory_server.cli --root <ProjectRoot> coalesce-archives --plan-id <id> --rollback
```

归并清单保存在版本化的 `memory-bank/archive/pack-migrations/`；原始备份在本地 `.ai-memory/pack-migration-originals/`，清单中的 SHA-256 对应备份文件。旧路径引用由清单按 ID 解析到新包，行号不保证与原排版相同。混合客户端可互读新旧记录，但旧客户端不理解路径映射；因此未显式传入 `--retire-legacy-paths` 时，应用阶段会返回 `legacy_readers_not_confirmed` 并保留全部旧文件。不能仅因为本机已更新就执行全库退役；部署也不会自动归并历史。周日志使用旧维护器已跳过的归档包子目录，已用上一版客户端验证常规归档/重打包不会移动它。新旧端共用 SQLite 时，新端同时核对传统索引和完整正文投影的水位，必要时重建派生投影；读取事务中发现旧端并发提交时明确要求重试，避免返回过时正文。

长期维护：

```powershell
# 预览：把历史单条小记录合并到日期 pack
python -m servers.memory_server.cli pack-existing-records

# 执行迁移
python -m servers.memory_server.cli pack-existing-records --apply

# 预览：把超过 archive_after_days 的日期 pack 合并到 1 MiB 归档 pack
python -m servers.memory_server.cli compact-record-packs

# 执行归档合并
python -m servers.memory_server.cli compact-record-packs --apply

# 查看 / 清空异步关键文档重建队列
python -m servers.memory_server.cli key-doc-jobs
python -m servers.memory_server.cli key-doc-jobs --drain --max-jobs 5
```

旧 pack 的兼容归档写为不可变分片（周日志不被此流程搬走）：`memory-bank/archive/record-packs/{user}/YYYYMM-{source_sha[:16]}-{fragment:03d}.md`。其中 `{user}` 优先取源 pack 路径中的稳定用户 ID；旧格式路径从 `user_config.local.json` 读取稳定用户 ID（例如 `your-stable-user-id`）。同一源 pack 的重试会得到完全相同的分片；同名用户在不同设备产生不同源内容时会写入不同路径，绝不追加已有归档文件。归档仍属于 `memory-bank` 真源，`search_records`、runtime digest、key-doc rebuild 仍能读取。

关键文档是派生视图：

- `memory-bank/activeContext/{user}.md`
- `memory-bank/teamContext.md`
- `memory-bank/progress.md`
- `memory-bank/techContext.md`
- `memory-bank/systemPatterns.md`

它们由 raw record、snapshot、observation 重建。人工编辑会在 rebuild 前归档到 `memory-bank/archive/manual-edits/`。

`activeContext` 是 user-scoped 暖上下文：

- 写 `memory-bank/activeContext.md` 会重定向到 `memory-bank/activeContext/{user}.md`。
- 超过 guard 阈值时自动归档完整原文。
- live 文件会被压缩到预算内。
- 归档保留在 `memory-bank/archive/activeContext/{user}/`。
- `rebuild-key-docs --target activeContext --user <user>` 只重建该用户的 activeContext，不覆盖顶层 `activeContext.md`。

`teamContext` / `progress` / `techContext` / `systemPatterns` 是团队共享沉淀：

- 只从 `scope=shared|project_shared|org_shared` 或 published 记录生成。
- `personal` / `session` / `user_private` 默认不会进入团队文档。
- 高价值个人记录（如 `decision` / `handoff` / `procedure` / `incident` / `validation_result`，或带 `high_value` / `mcp` / `workflow` 等团队标签）会自动生成一条派生 `project_shared` 摘要，再进入团队文档。
- `session` / `user_private` / candidate / distilled / 含明显密钥信号的记录不会自动提升。
- 需要共享完整 raw 时，写入时显式使用共享 scope，或通过 validate/publish 流程提升。

自动沉淀默认开启：

- 成功结构化写入达到阈值后重建关键文档。
- checkpoint 命中 `phase_triggers` 时可立即重建。
- `auto_team_settlement` 会先判断是否需要派生团队摘要；LLM 可用时参与判断和摘要，失败时回落 deterministic。
- LLM 可用时也可参与是否重建 key documents 的 gate；失败时回落 deterministic。
- 自动重建路径默认 `async=true`：MCP 写入只把 rebuild job 持久化到 `.ai-memory/key_document_rebuild_jobs.json`，立即返回；key documents 是最终一致派生视图。
- 异步 job 按 user/renderer/guard 策略合并 pending targets；drain 时使用单 worker lock，避免旧慢任务覆盖新任务。
- job 带 source watermark；若 rebuild 期间有新 raw 写入，完成时标记 `stale_at_publish=true` 并自动补排一个最新 job。
- 自动重建路径默认 `guard_prefer_llm=false`：若派生文档超出 guard 预算，MCP 自动路径使用 deterministic 压缩；显式 CLI rebuild 仍可使用 LLM guard 压缩。

在多成员同时使用 Git 的项目中，建议自动重建只包含 user-scoped 的 `activeContext`，并使用 `renderer="auto"` 让 LLM 优先优化个人暖上下文；`progress` 等共享派生文档应由明确的发布者或显式 CLI 低频重建，避免每台客户端整文件覆盖。建议在宿主项目的 `.ai-memory/config.json` 中采用该策略。

### 3.4 多人协作

多人安全模式始终开启。

用户解析优先级：

1. `MEMORY_MCP_USER`
2. `<MemoryRoot>/user_config.local.json["user_name"]`
3. `.vscode/settings.json["memory-mcp.userName"]`（旧配置兼容）
4. `USERNAME` / `USER`
5. `unknown`

推荐把稳定 user id（团队内使用企业微信 ID）放在 Memory 项目根目录的本地配置中，和 LLM 本地配置并列：

```powershell
Copy-Item <MemoryRoot>/user_config.example.json <MemoryRoot>/user_config.local.json
```

```json
{
  "user_name": "your-stable-user-id"
}
```

未配置稳定 user id 时，结构化读写会返回 `user_not_configured`，除非 `.ai-memory/config.json` 设置：

```json
{
  "mcp": {
    "allow_unknown_user": true
  }
}
```

并发策略：

- 每个写目标有跨进程文件锁。
- 写入使用同目录临时文件 + atomic replace。
- `if_match` 支持 SHA-256 乐观锁。
- shared key documents 使用 append-only 或 generated rebuild。
- personal / user_private 记录按 author 隔离。
- task hot context 按 `context_token` 分文件，避免多个 agent 共享全局 `.ai-context/current-task.md`。

### 3.5 LLM 接入（可选）

LLM 不在主路径上。没有 LLM 时，写入、FTS 检索、deterministic rebuild、guard、auto-maintenance 都正常工作。

配置：

```powershell
Copy-Item <MemoryRoot>/llm_config.example.json <MemoryRoot>/llm_config.local.json
```

也可使用环境变量：

- `MEMORY_LLM_API_KEY`
- `MEMORY_LLM_BASE_URL`
- `MEMORY_LLM_MODEL`

LLM 接入点：

- `memory_write(operation="record", distill=true)`
- `memory_write(operation="record")` 的 `auto_team_settlement` gate/summary
- `memory_read(operation="retrieve_context", summarize=true)`
- `memory_read(..., rewrite_query=true)`
- CLI `rebuild-key-docs --renderer auto|llm`
- CLI `weekly-snapshot-rebuild --narrative`
- CLI `monthly-snapshot-rebuild --narrative`
- CLI `enhance`
- guard 超限压缩中的 `guard_compaction`（CLI / 显式 rebuild 默认可用；MCP 自动重建默认不用 LLM）

LLM 输出只进入 distilled / generated / summary 层，不覆盖 raw 真源。

---

## 4. 项目设计思想

1. **真源可读**：记忆是 Markdown 文件，不绑定数据库。
2. **派生可重建**：索引、digest、关键文档、快照都能从 raw 重新生成。
3. **写入可审计**：写入路径统一做校验、锁、预算、备份、原子替换、事件记录。
4. **上下文有预算**：guard 控制热上下文、关键文档和总预算；超限自动压缩。
5. **多人默认安全**：user-scoped activeContext、teamContext 共享沉淀、shared append-only、author isolation 是默认行为。
6. **LLM 是增强层**：LLM 可摘要、压缩、重写查询、生成快照说明；不能改 raw 真源。
7. **普通工具少**：agent 只需要 `memory_read` / `memory_write`；管理动作走 CLI。
8. **失败可降级**：LLM、embedding、索引、cache 失败时回落 deterministic 或 FTS，不阻断主链路。

LLM 能力边界：

| 非 LLM | LLM | Hybrid |
|---|---|---|
| raw 写入 | 摘要 | guard 压缩 |
| Front Matter / Schema | query rewrite | key-doc rebuild |
| lock / backup / event | snapshot narrative | conflict explanation / team settlement gate |
| FTS / scoring / lineage / budget | classify / extract / merge | retrieve summary |

---

## 5. 开发状态与计划

当前已具备：

- 普通 Agent MCP 表面：通用 `memory_read` / `memory_write`，专用 `memory_board_read` / `memory_board_write`。
- CLI 管理面。
- Markdown raw 真源。
- SQLite FTS。
- CJK bigram / trigram 检索。
- metadata facet 预筛。
- budget-first retrieval。
- key documents rebuild。
- auto-maintenance。
- guard 单文件和总预算治理。
- LLM capability runner。
- query rewrite / summarize recall / snapshot narrative。
- local ONNX embedding provider。
- deterministic hash embedding fallback。
- multi-user always-on。
- lock lease metadata。
- retention archive。
- Windows legacy stdout UTF-8 fallback。

当前维护重点：

1. 维护 P1 基座的 crash-recovery / concurrency / fault-injection 回归集。
2. 用真实任务历史观察 `project_reflection` 的误发布率和候选保留率，再调整阈值。
3. 为 baseline 更新增加确认策略或 LLM 建议策略。
4. 在真实模型下载后运行 `scripts/eval_recall.py` 建立 local-onnx 召回基线。
5. 达到规模阈值后再启动 RAG Phase 3：GPU EP / 量化 / HNSW。

### P1 系统基座（常驻进程可随时终止）

- `ReloadableMemoryConfig` 在每个 MCP 请求和 worker tick 检查配置签名；新配置损坏时继续使用 last-known-good，并在 diagnostics 暴露错误。
- key-document 与 project-reflection 均使用持久 JSON 队列：`pending → running(lease) → done | pending(retry) | dead`。进程被杀后，下一次启动回收过期 lease；队列保留 `.bak` 恢复副本和 dead letter。
- 后台 worker 是 daemon，启动有宽限期，所有步骤都有顶层异常隔离。LLM、索引、编码审计或队列故障不会改变 `memory_read` / `memory_write` 的主结果。
- compact apply 使用 `prepared → committed | conflict` 恢复日志、源 SHA compare-and-swap、原文件备份和原子替换。下次启动会重放源未变化的 prepared 事务。
- SQLite FTS 保存完整语料文件签名；搜索前校验 source manifest。索引缺失或旧格式时先准备完整投影，外部变化只更新受影响来源。损坏可重建；不能恢复或发现冲突时返回明确错误，不能把失败伪装成正常检索。
- 所有新记录拒绝 NUL、U+FFFD 和非法 UTF-8。编码修复必须显式指定 codec、默认 dry-run，并先做原始字节级备份。

项目级反思只在 `checkpoint(task_done|test_failed)` 后写入队列。worker 从同一 `task_id` 的结构化记录收集证据（默认最多 256 条 / 1,000,000 字符，利用大上下文但不强制填满），依次执行 extractor 和 adversarial critic；确定性门禁再次校验证据 ID、类型、置信度、秘密信号和重复项。提案动作协议为 `CREATE / UPDATE / MERGE / SUPERSEDE / REJECT`：更新类动作只允许指向尚未被替代的 `project_shared + background_reflection + replaceable=true + authoritative=false` 记录；落盘始终新增记录并写 `supersedes`，绝不原地改写或删除旧记录。只有高置信且具有 `validation_result` 证据，或至少两个不同任务重复支持的提案，才能发布；`REJECT` 不写记录，其余未过门禁的候选只保留在 durable job result，等待 Curator。反思发布后的共享关键文档重建只取 `key_documents.auto_rebuild.targets` 与 `teamContext/progress/techContext/systemPatterns` 的交集；配置仅含 `activeContext` 时不会后台生成任何共享关键文档。

运维命令：

```powershell
python -m servers.memory_server.cli --root <repo> key-doc-jobs
python -m servers.memory_server.cli --root <repo> reflection-jobs
python -m servers.memory_server.cli --root <repo> reflection-backfill --limit 100
python -m servers.memory_server.cli --root <repo> reflection-curate
python -m servers.memory_server.cli --root <repo> encoding-audit
python -m servers.memory_server.cli --root <repo> recover-transactions
python -m servers.memory_server.cli --root <repo> worker-once
```

参考实现选择：当前 P1 不引入外部运行时依赖。借鉴 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 的后台复盘与写入审批、[Hermes Self-Evolution](https://github.com/NousResearch/hermes-agent-self-evolution) 的“trace → candidate → eval → constraints”闭环、[LangMem](https://github.com/langchain-ai/langmem) 的 background manager，以及 [Graphiti](https://github.com/getzep/graphiti) 的 episode provenance/temporal validity。现有 Markdown 真源、任务上下文、LLM runner 和 MCP 生命周期已经覆盖 P1 所需边界；直接接 LangMem 会引入 LangGraph store，Graphiti 会引入图数据库和 embedding 运维，均留到规模/时态关系需求触发后评估。

规模阈值：

- `chunks >= 100000`
- 全量向量重建 `>= 10min`
- 检索负载 `>= 20 QPS`

### Guard 自动维护的用户隔离

启动自动维护仅压缩当前用户的个人上下文及共享 Guard 目标。其他用户的个人文件仍出现在只读 `guard` 报告中，但不会参与自动维护的总预算计算、压缩或归档；无法识别用户时跳过全部个人目标。后台维护不会因为他人的文件超预算而持续触发。

显式管理命令 `python -m servers.memory_server.cli --root <RepoRoot> guard-optimize` 使用相同默认范围；仅明确需要全库维护时增加 `--all-users`。该参数只属于 CLI 管理入口，不用于 MCP 启动。已有他人文件改动不会自动回滚，避免覆盖尚未确认的有效变更。

验证：`python -m pytest tests/memory_server/test_guard_optimizer.py tests/memory_server/test_auto_maintenance.py`（在 Memory 根目录运行）。

### 启动与首次读取性能

自动维护在后台 worker 的启动宽限期后执行，每 60 秒检查一次到期条件。MCP 握手、工具发现不再等待健康检查、索引检查或历史归档；`mcp.auto_maintenance.enabled` 继续独立控制维护，`worker.enabled=false` 只关闭原有队列与巡检。维护复用工作区文件锁，其他进程遇到占用返回 `maintenance_busy`，下个检查周期重试。

到达维护周期时，索引先验证完整内容指纹；内容未变时保留已有索引。内容变化、索引缺失或损坏时仍执行原有修复流程。维护失败返回 `ok=false`，不推进上次成功时间；状态和耗时可从 `.ai-memory/worker-status.json` 的 `maintenance`、`last_maintenance.json` 和维护审计事件查看。

路径扫描只在一次遍历中复用已解析的根目录，每个候选仍解析真实路径并检查目录边界，避免反复执行 Windows 路径解析。任务简报的相关性检索成功时，不再执行不会使用的最近记忆查询；原有故障诊断、最近记忆故障路径、完整内容哈希、摘要缓存和 LLM 行为保持不变。

验证入口（在 Memory 根目录）：

```powershell
python -m pytest -q tests/memory_server/test_startup_performance.py tests/memory_server/test_auto_maintenance.py tests/memory_server/test_p1_durable_worker.py tests/memory_server/test_task_brief.py tests/memory_server/test_record_index.py
```

测试覆盖真实 stdio 在维护阻塞期间的握手与工具发现、维护竞争、失败重试、未变索引复用、最近记忆按需读取，以及 symlink/Windows junction 的路径边界。性能对比应使用相同记录副本，分别报告握手和首次工具调用；维护到期状态、后台任务与是否启用 LLM 应保持一致。首次检索仍需检查真实内容，LLM 耗时也仍计入完整任务简报，不承诺固定毫秒级返回。


### 旧记录包审计注释与 checkpoint 持久化诊断（2026-10-17）

严格记录包读取兼容旧 Markdown writer 生成的精确 `<!-- last overwritten by <user> at YYYY-MM-DD HH:MM UTC -->` 审计注释，校验日期并保留注释。记录边界、ID、schema、重复冲突和完整性校验继续执行；未知注释、包外正文、未闭合条目仍失败。记录合并/重渲染保留审计注释及重复次数，不改记录正文。冷归档 coalescence 当前清单只追踪记录，遇带审计注释的非 journal 来源会明确拒绝，避免丢掉审计信息；不自动删除或迁移原件。索引格式错误现在带必要来源路径，不输出原始正文。

可从新的项目 Python 进程运行只读管理命令，核对 MCP checkpoint 真正持久化的状态：

```powershell
# cwd=MCP/Memory；--root 指向当前宿主项目
.\.venv\Scripts\python.exe -m servers.memory_server.cli --root C:\Projects\ExampleProject task-status --task-id <实际Memory任务ID>
```

该入口只读取当前本机用户可见的任务，返回 task_id、status、last_phase、last_checkpoint_at、completed_at、updated_at，不输出目标或正文，不修改 task-context store。未知/其他用户任务返回 task_not_found。`record` 与无正文 `checkpoint` 分开调用；总结回读和 task-status 都须成功，不能仅用 checkpoint 应答代替持久化核验。


`task-status` 使用明确的本地配置模式；`retrieve-context` 和 `rebuild-index` 可在子命令前显式加全局 `--local-only`。这三种本地诊断不加载或哈希独立Hub凭据文件，输出config_mode=local_only，不需要扩大凭据ACL。该选项禁止用于worker/同步/其它管理动作，普通MCP/Hub的默认load_config仍完整加载并校验凭据，无法读取时继续明确失败，不自动转入本地模式。

```powershell
.\.venv\Scripts\python.exe -m servers.memory_server.cli --root C:\Projects\ExampleProject --local-only retrieve-context --query <验证标识> --user <实际本机用户> --include-scopes personal
```

在Codex受限终端执行时，工作区写根须仍为完整宿主项目；可以在命令中切换cwd到MCP/Memory以导入模块，不将Memory子目录误当整个工作区，否则项目根下的状态文件锁会因超出写根被正确拒绝。

### 公开发布审计修复（2026-10-17）

目标与范围：清理消费项目专用路径、示例名称及设备申请请求头，保留隐私与 vendor 门禁。公开 Hub 的设备状态查询统一使用 `X-Memory-Enrollment-Secret`；客户端和服务端必须同步更新，旧名称不再接受，不自动降低认证要求。

公开 Hub 的路由、认证与事务测试保持自包含；消费项目客户端的端到端集成测试应放在消费项目仓库，不能依赖公开源码树以外的工具目录。

验证入口：`python scripts/check_public_tree.py`、`python -m pytest tests`；Hub 在独立开发环境运行 `python -m pytest memory_hub/tests/unit`。这些检查属于开发、提交和 CI 阶段；Git 发布器只同步已提交的模块目录树，不运行审计或测试，不包含消费项目的父仓库历史。验证与发布结果分别记录。

剩余风险：更新已部署服务需要单独执行既有部署流程；仅同步源码不会自动更新线上服务。


### 状态消息命名空间与重复发布验证（2026-10-17）

目标：避免新状态摘要功能绑定消费项目名称，同时保留已有设备状态与执行消息的中文摘要。公开网页按 `<namespace>.hub-health/1` 或 `<namespace>.codex-execution/1` 的完整协议格式识别；命名空间由生产方提供，不写入项目专用常量。未知类型、版本或非法命名空间仍作为普通留言安全转义，不猜测消息结构。

历史验证任务：网页与前端回归样本通用化；隐私/vendor 审计、`node --test memory_hub/tests/unit/test_shared_page_rendering.cjs` 和本地 MCP 全量测试持续用于开发及 CI。2026-11-02 起不再由发布器执行这些检查，发布也不再依赖 Node.js/Python。源码审计仍覆盖未跟踪的 HTML/JS/CJS/MJS；发布器重复运行时相同目录树只报告无需推送。

本轮验证结果见任务交付日志；更新源码不等于部署线上服务。现有设备消息命名空间不需要迁移，后续公开网页与测试禁止新增消费项目专用名称。


### 发布基准与身份命名空间（2026-11-02）

本次范围：在消费仓库中先合并并重新锚定已更新的公开上游，再按精确提交树运行原发布门禁；将自动接入文档中的消费项目名称及 Board 作者身份协议前缀通用化，不跳过隐私检查，不强推。

`author_auth_id` 的公开协议前缀固定为 `memory.board-author/1:`。消费方必须从 `/device-identities` 获取服务端返回值，不自行推算。此前私有版本使用不同前缀，其身份值与公开协议不兼容；升级部署前须结束在途设备身份确认流程，升级后重新查询身份并发起新请求。历史帖子的已存身份值保留，不改写、不推断兼容身份。仅提交或推送源码不会部署服务。

验证任务：公开树隐私/vendor 审计、固定身份协议向量及跨项目/跨凭据隔离测试、Hub 单元回归、发布脚本的前端与本地 MCP 全量分片测试。下载 CLI 的本地 HTTP 测试服务器显式绕过环境代理，保留原有绕过列表；仅影响测试 fixture，真实下载仍遵循调用方代理配置。最终执行结果见消费仓库交付记忆及发布日志。


### 当前发布与开发检查边界（2026-11-02）

发布只负责 Git：同步已提交目录树，保留远端历史，遇未提交的模块变更、未完成的 Git 操作、无法确认的上游基准、网络/权限错误或远端拒绝时停止。发布器不检查内容是否合理、不自动改写内容、不运行测试；Git 推送成功和 CI 通过是两个独立结果。后续源码有问题，应在开发、提交或 CI 中修复。

开发者运行 `python scripts/check_public_tree.py` 检查工作树，或运行 `python scripts/check_public_tree.py --staged` 检查将要提交的模块快照。`--staged` 直接读取 Git index blob，不受未暂存修改、未跟踪文件或 `.gitattributes` 的导出过滤影响；不能用工作树中的临时修复掩盖已暂存的问题。独立源码仓库和嵌入宿主仓库都适用。该命令只依赖 Python 标准库与 Git，不安装服务端依赖。

私有项目实例的配置说明应留在宿主文档；这里使用通用项目名与测试数据。提交检查和 CI 保留隐私/vendor 检查及既有回归，不用放松规则来换取发布成功。
