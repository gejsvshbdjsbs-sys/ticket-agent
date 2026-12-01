# 企业 IT 工单系统 + Agent · V1.0 基础版

Flask、SQLite、原生 JavaScript/CSS，版本见 `VERSION`。前后端由同一个 Flask 服务提供，无独立前端端口或 npm 构建步骤。

| 环境 | V1.0 实际验证版本 |
| --- | --- |
| 系统 | Windows 11 x64、PowerShell 5.1 |
| Python | 3.13.5，当前使用独立 Conda 环境 `ticket-v1` |
| SQLite | 当前 Conda 为 3.54.1；此前 venv 为 3.45.3（接口最低需要 3.35） |
| Node.js | 24.15.0，仅用于 JS 语法检查，网站运行不需要 Node |
| 浏览器 | Microsoft Edge 158.0.4370.33，无界面浏览器验收 |

V1.0 交付验证以 Windows / Python 3.13.5 为准。当前项目运行环境为 `ticket-v1`，本机路径 `D:\conda\envs\ticket-v1`。代码语法基线为 Python 3.10+，其他 Python/操作系统组合尚未逐一验证。`requirements-lock.txt` 锁定运行、测试和浏览器依赖，`environment.yml` 描述 Conda 环境；原有依赖文件继续保留。

## 安装、迁移和启动

打开 Anaconda PowerShell，先进入项目目录。已有服务先在原终端按 Ctrl+C。本机 `ticket-v1` 已创建并安装依赖，可跳过创建步骤，直接激活和启动。全新机器的分步创建命令如下，已实际执行验证：

```powershell
cd "D:\vibecoding\企业 IT 工单系统 + AI 工单 Agent"
conda --version
conda create -n ticket-v1 python=3.13.5 pip -y
conda run --no-capture-output -n ticket-v1 python -m pip install -r requirements-lock.txt
conda run --no-capture-output -n ticket-v1 python -m pip check
```

也可用 `conda env create -f environment.yml` 描述同一套 Python 和锁定 pip 依赖。已有同名环境不要重复创建。

日常进入环境并核对解释器：

```powershell
conda activate ticket-v1
python -c "import sys; print(sys.executable)"
```

本机应指向 `D:\conda\envs\ticket-v1\python.exe`。下文使用 `conda run -n ticket-v1` 明确指定环境，因此即使当前终端仍显示 base，也不会使用 base 的 Python。

本轮 Conda 迁移已实际核对：13 项项目依赖版本与锁定文件一致，均从 `ticket-v1` 的 site-packages 加载；`pip check` 无冲突。该环境回归结果为 **285 passed in 87.39s**。默认 `Start.ps1` 的服务进程路径已通过监听端口反查确认，且登录、创建、接单、完成、员工查询和个人处理记录均通过。

验证报告：[Conda 环境与启动报告](outputs/conda-migration/5e5fb50a13c041578f7caf5457363b5a/verification.json)。验证使用独立数据库和随机测试密码，验证服务结束后已关闭。真实模型请求本轮未执行，模型配置方式与既有流程一致。

首次准备配置文件，不覆盖已有 `.env`：

```powershell
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
notepad .env
```

在 `.env` 中将 `TICKET_DEMO_PASSWORD` 占位值改为自己的本地测试密码。真实 Agent 还需填写 `DEEPSEEK_API_KEY`；使用离线替身时可留空。密钥和密码均不应提交。配置项用途见 `.env.example` 注释及下表。

加载配置、创建/迁移数据库并初始化账号：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
. .\scripts\Load-Env.ps1
conda run --no-capture-output -n ticket-v1 python -m flask --app ticket_app:create_app migrate-db
conda run --no-capture-output -n ticket-v1 python -m flask --app ticket_app:create_app seed-demo-users
```

执行策略设置仅作用于当前 PowerShell 窗口，用于运行本项目脚本，不修改机器级策略。加载脚本不输出配置值，也不执行配置内容中的命令。环境变量已有值优先；编辑 `.env` 后可使用 `. .\scripts\Load-Env.ps1 -Override` 重新加载。

数据库默认 `instance/tickets.sqlite3`，由命令自动创建；启动也会执行同一迁移。新旧数据库均可重复迁移，不删除既有数据。初始化与服务启动必须使用相同的 `TICKET_DATABASE`。

| 人员 | 用户名 | 角色 | 密码 |
| --- | --- | --- | --- |
| 员工 A | alice | EMPLOYEE | ***（初始化时设置） |
| 员工 B | bob | EMPLOYEE | ***（初始化时设置） |
| 小李 | xiaoli | IT | ***（初始化时设置） |
| 小王 | xiaowang | IT | ***（初始化时设置） |

初始化不会重置已有密码或改变既有角色。已有账号使用原密码。数据库保存密码哈希，不保存明文密码；初始化输出密码为 `***`。

启动真实后端和前端（脚本默认使用 Conda `ticket-v1`，自动加载项目 `.env`）：

```powershell
.\scripts\Start.ps1
```

若当前终端限制脚本运行，可仅对这次启动使用：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start.ps1
```

启动脚本通过 `conda run` 选择环境，不依赖当前是否已激活。需要另一个 Conda 环境时可用 `-CondaEnvironment 名称`；原来的显式 `-Python 完整路径` 调用继续支持，供已有 venv 和验收脚本使用。数据库和模型配置仍位于原项目路径，无需复制或重新初始化已有账号。

等价的手动启动命令（须先运行 `Load-Env.ps1`）：

```powershell
conda run --no-capture-output -n ticket-v1 python -m flask --app ticket_app:create_app run --host 127.0.0.1 --port 5000
```

不使用真实模型的本地演示，可明确选择替身模式：

```powershell
.\scripts\Start.ps1 -MockModel
```

该模式会输出 `MODEL MODE: MOCK`，仅替换外部模型，登录、权限、工具、事务和数据库仍真实执行。替身只覆盖验收句式，例如“VPN连接失败，提示连接超时。”、“修改：重启客户端后仍无法连接”及工单查询，不代表真实语言理解能力。正常启动不会自动降级到替身；缺少真实模型配置时，Agent 返回 503，其他工单接口仍可使用。

- 员工入口：<http://127.0.0.1:5000/login>，登录后进入 `/tickets`。
- IT 入口：<http://127.0.0.1:5000/admin/login>，登录后进入 `/admin/tickets`。
- 旧页面入口 `/admin` 自动转到 `/admin/tickets`。
- 重启只需 Ctrl+C 后重新运行启动命令，无需重复初始化账号；必须沿用原数据库路径。
- 若端口占用，可执行 `.\scripts\Start.ps1 -Port 5001`，对应访问地址改用 5001。

## 配置

`.env.example` 可随源码交付，所有凭据均为占位或空值。`Load-Env.ps1` 显式加载 KEY=VALUE，支持外层单/双引号；值按字面读取，不做变量、命令或转义替换，不支持行尾注释。默认已有进程变量优先。`Start.ps1` 自动调用此脚本；手动 Flask 命令须先加载。

兼容原有 `agent_config.local.json`（provider、model、api_key），但它属于本机私有文件，不随 V1.0 源码交付。真实模型的环境变量优先于同一提供方的该文件。全新机器可以仅使用 `.env`，无需此 JSON。

| 环境变量 | 用途 |
| --- | --- |
| `AGENT_PROVIDER` | `deepseek` 或 `openai`，优先于本地文件；无文件时默认 `openai`。 |
| `DEEPSEEK_API_KEY` | DeepSeek 密钥；选择 DeepSeek 且文件无对应密钥时必填。 |
| `DEEPSEEK_MODEL` | DeepSeek 模型名，可覆盖文件；默认 `deepseek-flash`。 |
| `OPENAI_API_KEY`、`OPENAI_MODEL` | 选择 OpenAI 时配置其密钥和支持 Responses 工具调用的模型。 |
| `TICKET_DATABASE` | 数据库路径，默认 `instance/tickets.sqlite3`。 |
| `TICKET_TOKEN_TTL_SECONDS` | 登录有效期，默认 3600 秒，必须是正整数。 |
| `TICKET_DEMO_PASSWORD` | 账号初始化时为新账号设置密码；不重置已有密码。 |
| `EDGE_PATH` | 可选，浏览器验收使用的 Edge 可执行文件路径；默认查找常见安装位置。 |

切换提供方不会借用另一方的密钥。应用模块不隐式读取 `.env`，读取工作由上述启动脚本完成；修改配置后重新加载并重启服务。也可以不把密钥存入文件，而在加载配置后隐藏输入进程变量：

```powershell
$env:AGENT_PROVIDER = 'deepseek'
$env:DEEPSEEK_MODEL = 'deepseek-flash'
$env:DEEPSEEK_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'DeepSeek API key' -AsSecureString)).Password
```

## 登录和页面

`POST /api/auth/login` 接受 `username`、`password`，验证成功返回 token、有效期和用户 ID/角色。示例凭据统一脱敏：

```json
{"token":"***","tokenType":"Bearer","expiresIn":3600,"expiresAt":1790000000,"user":{"id":"…","username":"alice","employeeId":"E001","role":"EMPLOYEE"}}
```

后续请求携带 `Authorization: Bearer <token>`。`GET /api/auth/me` 返回后端当前用户信息。身份由服务端 sessions 和 users 决定，不能通过请求体、X-Role 或员工 ID 请求头选择身份。凭据缺失、无效或过期返回 401；角色不符返回 403。

前端在 sessionStorage 保存 token，刷新页面先读取 `/api/auth/me`。401 清除 token、用户缓存、工单、会话与草稿数据，并返回对应登录入口。退出同样清理当前标签页数据；未增加服务端令牌撤销接口，令牌按其有效期失效。

员工页提供自己的工单列表与 Agent 对话。IT 管理端提供“待接工单”“我的处理中”“我的处理记录”，三个列表独立处理加载、空记录、错误和重试。普通员工访问管理端显示无权限，直接调用 IT 接口同样返回 403。

## 工单接口和状态

正常流程：`OPEN → IN_PROGRESS → COMPLETED`。

| 状态 | 页面与 Agent 显示 |
| --- | --- |
| OPEN | 待接单 |
| IN_PROGRESS | 处理中 |
| COMPLETED | 已完成 |
| CLOSED | 已关闭（历史） |

- `POST /api/tickets`：员工创建，JSON 只接受去除首尾空白后非空的 `title`、`description`，必须携带 `Idempotency-Key`。员工 ID 与提交编号共同确定一次提交。首次 201，重复同内容 200，同编号不同内容 409。该接口的创建响应使用 `ticket_number`。
- `GET /api/tickets`：员工自己的全部工单，返回 `ticketNumber`、`title`、`description`、`status` 数组，包含已完成和历史关闭记录。
- `GET /api/it/tickets/pending`：IT 查看所有员工的 OPEN 工单，返回工单号、标题、描述。
- `GET /api/it/tickets/assigned`：当前 IT 人员接单、状态 IN_PROGRESS 的工单，返回四字段数组。
- `POST /api/tickets/{ticketNumber}/claim`：IT 接单，以单次带 OPEN 条件的更新写入接单人和 IN_PROGRESS；成功 200，不存在 404，状态冲突 409。

### 完成工单

`POST /api/tickets/{ticketNumber}/complete` 只接受：

```json
{"resolutionSummary":"重新配置客户端并验证 VPN 连接正常"}
```

处理说明必须为去除首尾空白后非空的字符串，非法 JSON、字段类型或额外字段返回 `400 {"error":"…"}`。身份检查先于输入校验。有效输入时，工单不存在 404；OPEN/CLOSED 返回 409；IN_PROGRESS/COMPLETED 均核对当前接单人，其他 IT 人员返回 403。

当前接单人首次完成时返回 200，在带工单号、接单人和原状态 IN_PROGRESS 条件的更新中保存 COMPLETED、处理说明与后端生成的 UTC 完成时间：

```json
{"ticketNumber":"TKT-…","title":"VPN 故障","description":"连接超时","status":"COMPLETED","resolutionSummary":"重新配置客户端并验证 VPN 连接正常","completedAt":"2026-12-01T01:00:00.000000Z"}
```

相同接单人以相同处理说明重复或并发完成，返回首次保存的相同结果和完成时间，不重新生成时间；去除首尾空白后比较说明。已完成后提交不同处理说明返回 409。并发使用事务串行检查与条件更新，避免覆盖首次结果。

管理端“完成工单”弹窗展示当前工单号、标题及“是否确认已完成该工单？”，处理说明必填。提交期间禁用说明输入和重复操作；成功后刷新三个列表，记录进入“我的处理记录”第一页；失败保留说明，提供错误提示并可取消弹窗后刷新状态。

### 个人处理记录和分页

`GET /api/it/tickets/history?page=1&pageSize=20` 仅查询接单人为当前登录 IT 人员、状态 COMPLETED 或 CLOSED 的记录，复用 `query_it_tickets` 与鉴权逻辑。

```json
{"items":[{"ticketNumber":"TKT-…","title":"VPN 故障","description":"连接超时","status":"COMPLETED","resolutionSummary":"已修复并验证","completedAt":"2026-12-01T01:00:00Z","closedAt":null}],"total":1,"page":1,"pageSize":20}
```

默认 page=1、pageSize=20，pageSize 最大 100。非法、非正整数、重复分页参数及超大偏移返回 400，超出最后一页返回空 items 并保留 total。无匹配记录时 items=[]、total=0。count 与 items 使用同一只读事务快照。

按实际完成/历史关闭时间倒序，以数据库唯一 ID 倒序稳定排序，缺失结束时间置后；历史字段不补造时间。页面显示处理说明、结束时间，缺失值显示“未记录”，可展开完整问题描述，支持上一页/下一页。刷新后重新读取后端数据；账号切换和 401 清除旧列表。

### 迁移与旧 close 兼容

迁移扩展 tickets 的状态约束，新增 nullable `resolution_summary`、`completed_at`、`closed_at`。保留旧工单 ID、创建人、接单人、内容、幂等编号、已有关闭时间，以及会话、消息和草稿关联。SQLite 重建表在事务中进行，提交前检查外键，随后恢复外键约束。重复迁移不会重置数据。

旧 `POST /api/tickets/{ticketNumber}/close` 保留原契约：成功返回三字段 CLOSED 响应，再次关闭返回 409，权限及接单人检查不变。新执行的兼容关闭会记录 closed_at，原有无时间的历史记录继续为 null；这些记录在页面显示“已关闭（历史）”。旧 close 与新 complete 竞争同一工单时只允许一个终态写入。

页面及新版浏览器流程已改为 complete。原有 `scripts/backend_acceptance.py` 和关闭接口测试继续覆盖 close 兼容调用。新客户端应使用 complete，并提供真实处理说明。

## Agent 理解、草稿和会话

`POST /api/agent/chat` 仅供员工使用。普通消息格式：

```json
{"message":"VPN连不尚，提示连接超市","conversationId":"后续消息使用同一编号；首次可省略"}
```

模型先理解语句和上下文，纠正意思明确的错别字、口语和语序，再调用工具。例句可整理为“VPN连接失败，提示连接超时”。明确指定保留的产品名、错误码和术语逐字保留；症状、错误提示和已尝试操作不可丢失，不虚构原因、影响范围、时间或系统名称。

“系统卡，进不去”等多义表达调用 `clarify_ticket(question)`，先询问具体系统、页面响应慢还是输入账号密码后无法登录，不直接生成可确认草稿。员工原话原样存入聊天记录，整理后的内容单独保存在草稿里。

普通对话提供 `query_my_tickets`、`prepare_ticket_draft`、`clarify_ticket`。查询复用员工列表服务，回答按工具数据库结果生成，包括“已完成”和“已关闭（历史）”；无法通过模型参数改变查询身份。没有工单时回复“您目前没有工单”。

草稿保存 draftId、version、title、description、status、ticketNumber 并绑定会话。修改增加版本并重新等待确认；若对已有待确认草稿提出含糊修改，旧版本立即失效，新版本标为 COLLECTING，不能继续确认旧内容。

| 草稿状态 | 含义 |
| --- | --- |
| COLLECTING | 待补充或待澄清，不允许确认 |
| AWAITING_CONFIRMATION | 信息完整，等待员工明确确认 |
| SUPERSEDED | 已被新版本替代 |
| SUBMITTED | 已关联真实工单 |
| CANCELLED | 已取消，不可确认 |

确认/取消请求：

```json
{"action":"confirm","conversationId":"…","draftId":"…","draftVersion":2}
```

取消时 action 改为 cancel。后端验证会话归属、草稿状态、版本及工具参数，只从保存的已确认版本读取标题和描述。`create_ticket` 工具只接受 draftId、draftVersion，身份和确认上下文由后端绑定。创建工单与保存草稿提交结果为同一事务，稳定幂等编号为 `agent:{draftId}:{version}`。首次创建 201，重复确认 200，同一版本只新增一条工单。旧版本/取消后确认 409，访问他人会话 403，模型或工具失败 503 且不新增工单。

`GET /api/agent/conversations` 列出当前员工会话；`GET /api/agent/conversations/{conversationId}` 只读返回完整可见消息、时间和最新草稿。登录、归属检查由后端执行。历史消息无法恢复的创建时间保持 null。前端刷新可恢复会话和草稿。

确认请求 25 秒超时后保留原草稿和版本，显示“提交结果待确认，可重试”；重试同一确认，不重新生成草稿。409 后重新读取会话。模型调用期间不持数据库写锁，应用结果前校验会话修订号。

## 测试命令与实际结果

在另一个 PowerShell 中进入项目目录执行。使用同一个 `.venv`，不需要日常服务已启动。测试会隔离本地配置和进程中的真实模型凭据，不访问收费模型。

```powershell
conda run --no-capture-output -n ticket-v1 python -m pytest -q
conda run --no-capture-output -n ticket-v1 python -m pytest -q tests/test_completion_history.py tests/test_completion_migration.py tests/test_agent_understanding.py
node --check static/app.js
node --check static/employee.js
node --check static/ticket-agent.js
conda run --no-capture-output -n ticket-v1 python -m compileall -q ticket_app.py ticket_agent.py agent_conversations.py scripts
```

JavaScript 语法和 Python 编译检查全部通过，无 npm 构建产物。接口测试使用真实 HTTP、SQLite 和可控模型替身；覆盖相同/不同说明的并发完成、首次时间保留、旧 close 竞争、权限、状态、分页、时间排序、历史缺失值、带已提交草稿的旧库迁移、原话保留、澄清和版本冲突。pytest 使用项目 `.test-tmp`，禁用缓存插件。

### V1.0 全新环境、升级和真实进程重启验收

```powershell
conda run --no-capture-output -n ticket-v1 python scripts/v1_acceptance.py --mock-model
```

必须显式提供 `--mock-model`；无需模型密钥。脚本使用与 README 相同的配置加载、迁移、账号初始化及启动脚本，自行创建独立数据库和随机测试密码。它会停止自己启动的后端进程树后重新启动，不把页面刷新当成服务重启。该操作需要当前 Windows 账户有控制自身子进程的权限；受限沙箱可能禁止进程结束。

V1.0 已在全新的 `.test-tmp/v1-release-env` 中从 `requirements-lock.txt` 安装 13 个项目依赖，`pip check` 无冲突。实际 7 个阶段全部通过，共启动 5 次服务，包括一次正常 Flask 启动模式：

1. 显式加载独立 `.env`、新建数据库、迁移、初始化四个账号，均可登录。
2. A 生成并修改草稿，版本递增，确认前工单为零。
3. 结束后端进程后重新启动，原 token、消息和最新版待确认草稿恢复。
4. A 确认、小李接单、完成，员工查询和 IT 处理记录均与数据库一致。
5. 再次重启，用原草稿重复确认返回同一已完成工单，最终只有一条；重复完成保留首次时间。
6. 迁移含两条历史 CLOSED 工单、旧消息表、旧草稿版本及外键关联的数据库，旧用户 ID、登录凭据、标题、描述和已有关闭时间保留；缺失时间仍为 null。
7. 在升级库中确认原有待提交草稿并完成为 COMPLETED，再重启恢复新旧处理记录；重复确认不增加记录。

脱敏报告：[V1.0 验收报告](outputs/v1-acceptance/62b60581c3e94599ac00346191a86cea/report.json)，同目录保留 `fresh.sqlite3`、`legacy.sqlite3` 和各次服务日志。配置文件含随机密码，仅在忽略的临时目录短暂存在，结束后清理；日常数据库不受影响。

完整复现的实际环境为 Windows 11 x64 / Python 3.13.5 / SQLite 3.45.3；依赖、Node 语法检查及编译检查均来自上述命令。全新环境全量回归 **285 passed in 73.80s**，无警告；在设置了模型提供方及凭据占位变量的终端复测也通过：**285 passed in 71.73s**。测试夹具已隔离进程模型配置，避免从已加载 `.env` 的终端运行时误用真实密钥。

### 模型替身浏览器验收

```powershell
conda run --no-capture-output -n ticket-v1 python scripts/browser_smoke.py
```

V1.0 锁定的新环境中实际 **28 组全部通过**：原有员工/Agent/IT 流程，以及纠错草稿与追问、旧版本 409、完成说明必填、防重复点击、完成后历史记录、描述展开、两页共 27 条个人记录无重复或遗漏、历史字段“未记录”、刷新恢复、历史列表独立重试、小王数据隔离及历史接口 401 清理。手机截图无横向溢出。只替换模型，登录、接口、数据库与工具真实执行。无需手动启动服务；脚本自行启动、关闭 Edge 和测试后端。

结果：[completion-history-result.json](outputs/browser-qa/completion-history-result.json)。截图在 `outputs/browser-qa/`，包括 `completion-history.png`、`history-pagination-legacy.png`、`mobile-history.png`。

### 真实模型联调配置与已有结果

```powershell
. .\scripts\Load-Env.ps1
conda run --no-capture-output -n ticket-v1 python scripts/final_browser_acceptance.py
```

此命令需要有效的 DEEPSEEK_API_KEY（及对应提供方/模型配置），会产生真实模型请求。脚本自行启动服务，用两个独立 Edge 配置目录登录 A 和小李，不替换模型。上一轮功能联调（2026-12-01）实际 **11 个步骤、9 次 DeepSeek / deepseek-flash 调用全部成功**。V1.0 本轮侧重新环境/迁移/重启，未重复付费模型调用；不能把替身结果当成新环境的真实模型结果。

已验证：“系统卡，进不去”先具体追问；明确错字整理正确，聊天保留原话；ACME-VPN、E-809 和已重启操作在修改后仍保留；旧版本确认 409，最新确认与重复确认只建一条；小李接单、填写处理说明并完成，数据库状态 COMPLETED，首次完成时间不变；记录进入本人历史，员工列表和 Agent 回答同工单“已完成”；会话恢复、账号切换、权限、取消和登录过期继续通过。

| 本轮主流程编号 | 实际值 |
| --- | --- |
| conversationId | `9a7465ea1f2049e3a65e3f85e14f7d61` |
| draftId | `37080e56cc5e48be8e4eac8ab8e006e3` |
| draftVersion | 1 修改为 2，确认版本 2 |
| ticketNumber | `TKT-106315396F224F508AC8D5A283472535` |
| 最终结果 | COMPLETED，接单人为小李，完整流程新增一条 |

还验证了后端已提交、浏览器响应投递中断后的真实 25 秒超时，原版本重试返回同一工单，不重复创建。该补充场景另新增一张独立工单并完成；取消场景新增零条。独立库初始 B 工单一条，最终总计三条。

脱敏报告、保留数据库与截图：[真实模型报告](outputs/final-browser/3ce65974e5a14279b44eab9763a91cd1/report.json)，同目录 `acceptance.sqlite3`。密码、token 和 API 密钥均脱敏为 `***`。验收不修改日常数据库，结束后关闭测试服务与浏览器。联调中旧状态断言和 DOM 断言已更新并复跑通过。

尚未验证：其他操作系统/Python 组合、Edge 以外的浏览器、生产部署与大规模压力负载，以及物理路由器断网；当前环境未提供这些部署和设备。全新安装需要包索引网络或已有缓存，未交付离线 wheel 包。上一轮已完成指定样例的真实模型纠错/歧义联调，V1.0 锁定环境本轮没有重复付费模型调用，尚不能声称该环境的真实模型已重新联调。超时场景通过可重复的浏览器投递中断验证。

## 交付内容

### 本地 Git 基线与 SQLite 备份

源码基线标签为 `v1.0.0`（带说明标签），后续开发使用 `develop/v1.1`。本地密钥、环境、缓存、数据库、`outputs/` 与 `backups/` 不纳入 Git，脱敏 `.env.example` 可提交。

备份与应用复用 `configured_database`：进程 `TICKET_DATABASE` 优先，默认项目 `instance/tickets.sqlite3`。若使用 `.env`，先按启动步骤加载；备份不会调用应用工厂或触发迁移。执行：

```powershell
conda run --no-capture-output -n ticket-v1 python scripts/backup_db.py
```

命令使用 SQLite backup 接口，在只读一致性快照中备份，包含已提交的 WAL 数据；不直接复制运行中的数据库文件。`backups/` 中生成 UTC+08 时间戳文件及验证 JSON，检查完整性、外键及源/备份各表数量，记录 SHA-256。源文件不存在或校验失败会返回非零，不会悄悄新建空源库或覆盖旧备份。备份含实际业务数据，仅在本地保管，不随源码交付。

基础版提供 `VERSION`、`.env.example`、`requirements-lock.txt`、`scripts/Load-Env.ps1`、`scripts/Start.ps1`、`scripts/v1_acceptance.py`、`tests/test_startup_config.py`。Conda 迁移另提供 `environment.yml`，默认启动环境改为 `ticket-v1`；V1 诊断同时识别独立 Conda 和 venv。

交付源码时包含上面的示例、锁定依赖、应用、static、templates、tests、scripts。不要附带 `.env`、`agent_config.local.json`、`.venv`、`.test-tmp` 或日常数据库。脱敏报告可单独交付，验证数据库仅作为本地证据保留。`.gitignore` 已保留 `.env.example` 的例外规则。

以下为既有业务模块清单：

| 文件 | 修改内容 |
| --- | --- |
| `ticket_app.py` | 迁移、complete/history、共享归属检查与 IT 查询、close 兼容结束时间、迁移命令 |
| `ticket_agent.py` | 理解/纠错/术语保留提示、clarify_ticket 工具、完成状态显示 |
| `agent_conversations.py` | 原话存储、具体追问、含糊修改使旧版本失效 |
| `static/app.js` | 完成弹窗、处理说明、个人历史、分页、独立请求状态 |
| `static/employee.js`、`static/style.css` | 已完成/历史关闭映射及历史列表、弹窗、手机样式 |
| `tests/test_completion_history.py` | 完成、并发、幂等、旧接口竞争及历史分页/权限 |
| `tests/test_completion_migration.py` | 旧库升级、草稿外键、历史时间与重复迁移 |
| `tests/test_agent_understanding.py` | 原话、整理、歧义追问、版本失效、异常不建单 |
| `tests/test_agent.py`、`tests/test_tickets.py` | 新工具契约及兼容关闭时间回归 |
| `scripts/browser_smoke.py`、`scripts/admin_browser_acceptance.py` | 更新完成流程与状态的浏览器回归 |
| `scripts/history_browser_acceptance.py` | 新增完成、历史分页与理解流程浏览器验收 |
| `scripts/final_browser_acceptance.py` | 真实模型纠错/歧义、版本及完成历史的独立会话联调 |
| `README.md` | 当前协议、兼容策略、迁移启动与实际验收结果 |


## V1.1 开发入口

工程流程、任务分支、AI 任务输入、评审及合并约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。
初步能力方向见 [V1.1 方向记录](docs/v1.1/charter.md)，当前工程任务见 [ENG-001](docs/tasks/ENG-001.md)。

本地与 GitHub Actions 使用同一检查入口：

```powershell
conda run --no-capture-output -n ticket-v1 python scripts/checks.py --suite core
conda run --no-capture-output -n ticket-v1 python scripts/checks.py --suite acceptance
```

检查结果保存在 `outputs/engineering/ENG-001/`。验收组使用模型替身，真实模型结果单独记录。
工作流已提供 Windows 核心检查和验收检查，首次远程执行结果需在配置 GitHub 仓库后确认。
