# 本地 Agent 工作台

在浏览器中用自然语言给 Agent 分配任务，查看计划、Bash 命令和执行结果。支持 ReAct 和 Planning 两种模式。后端使用 Python / FastAPI，前端使用 React / TypeScript，模型通过 DeepSeek API 调用。

> **运行前请注意**　服务在本机运行，模型请求会向配置的服务商发送任务、相关上下文和工具输出。Bash 命令使用当前用户权限，可能访问工作目录以外的文件。请在隔离环境中处理不可信任务，勿在对话或工作文件中放入密钥和隐私数据。

## 快速开始（Windows）

需要标准 Python 3.11+ 和 Git Bash。安装依赖或构建前端时还需要 Node.js 20.19+ 或 22.12+。首次运行：

```powershell
.\start.cmd --install --build
```

也可以直接双击 `start.cmd`。启动入口直接调用 `launch.py`，不依赖 PowerShell 脚本，也不修改系统执行策略。首次运行会创建 `.venv` 并安装后端依赖；缺少前端构建产物时自动安装所需前端依赖并构建。不存在 `.env` 时才从 `.env.example` 创建，已有文件保持原样。

在项目根目录的 `.env` 中填写自己的密钥。模型调用会消耗你账户的 API 额度。

```dotenv
DEEPSEEK_API_KEY=在本地替换为自己的密钥
```

请将 [.env.example](.env.example) 中的密钥留空。不要把密钥写到前端代码或 `VITE_*` 变量里。默认的会话目录 `data/` 和工作目录 `workspace/` 已由 Git 忽略。若自定义这些路径，请在提交前排除新目录，并检查截图和日志中是否含有敏感信息。

按 Ctrl+C 停止服务，保存配置后再运行 `.\start.cmd`，访问 `http://127.0.0.1:8000`。已有依赖和构建产物时，双击 `start.cmd` 或运行 `.\start.cmd` 即可，不会重复安装或构建。端口以启动日志为准。

没有密钥也可以启动页面、创建会话和查看历史；发送任务会明确提示尚未配置。不会自动切换到测试模型。API 文档位于 `/docs`。

常用命令（在项目目录执行）：

| 命令                            | 用途                                         |
| ------------------------------- | -------------------------------------------- |
| `.\start.cmd`                   | 检查已有环境并启动，首次运行自动准备必要文件 |
| `.\start.cmd --install`         | 安装或修复前后端依赖，然后启动               |
| `.\start.cmd --build`           | 重建前端，然后启动；缺少前端依赖时自动安装   |
| `.\start.cmd --install --build` | 安装依赖、重建前端并启动                     |
| `.\start.cmd --help`            | 查看启动选项，不启动服务                     |

兼容原有 `-Install`、`-Build` 参数。`start.ps1` 仅保留为兼容入口；遇到“脚本未进行数字签名”的错误，请直接使用 `start.cmd`。也可运行 `.\.venv\Scripts\python.exe launch.py`，选项相同。

现有虚拟环境缺少依赖时，启动器会列出无法加载的模块，并提示运行 `start.cmd --install`；安装或构建失败时不启动服务。双击启动遇到错误时窗口保留，便于查看具体原因。

### 手动启动

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
Set-Location frontend
npm.cmd ci
npm.cmd run build
Set-Location ..
.\.venv\Scripts\python.exe main.py
```

推荐使用标准 Python 创建虚拟环境。在未激活的 Anaconda 环境下创建 venv，可能导致原生模块的 DLL 加载失败。

## 两种工作模式

- **ReAct**：模型决定下一步 → 每个工具调用独立审核 → 执行工具 → 读取结果并继续，直到输出回答。
- **Planning**：planner 生成计划 → assistant 逐步使用 ReAct 执行并检查步骤结果 → 步骤未完成时 planner 调整剩余计划、提交已有成果验收或停止 → assistant 汇总结果。无需额外确认计划。

默认两种模式都会先提取 `TaskSpec`（题型、交付方式、约束、验收条件），按需加载算法、深度学习或功能调试流程；最后经过统一任务验收。仅代码交付不会附加 Markdown 围栏或验证报告，验收状态在执行详情单独显示。

默认 `verified/full` 模式使用统一裁决：全部验收项通过时为 `completed`；至少一项通过但仍有缺项或失败时为 `partial`；没有通过项时，普通结束为 `failed`，重复失败、无进展或重新规划超时收尾保留 `limit_reached`。`verification.status` 保持 `passed`（完整验收通过）、`failed`（存在明确失败）或 `unverified`（缺少验证）。停止原因另行保留，取消、中断和基础设施错误保留其原状态。仅静态请求及 `legacy/prompts` 模式沿用原有完成语义。旧会话可读取，不重新裁决。

解释题也按验收项进行内容检查，程序交付需要实际工具核验和语义覆盖审查。明确验收失败时可继续修复；连续修复没有产物或证据进展时停止。同一检查连续失败两次后停止自动调参，保留失败和人工复核缺项。缺少证据或环境受阻时不重新进入探索循环。仅有文件或整体 `passed` 声明不能代替逐项验收。

ReAct 和 Planning 不设置整次运行时长或模型调用次数上限。两种模式下，相同工具与参数累计失败 3 次会触发收尾；中间执行其他读取不会清零，只有该调用成功才清零。单次模型请求、规划请求和工具命令仍有独立超时，用户可以手动取消。

重复失败后，未完成调用记录为结果未知且不重放。收尾不调用执行工具，最多两次模型请求，每次最多 60 秒且不重试。收尾重新读取源码版本和产物哈希，再统一裁决；根据覆盖情况输出 `completed`、`partial` 或 `limit_reached`，停止原因保留。即使模型无法回应，也会交付可确认的文件和验证缺项；用户主动取消保持 `cancelled`。

每次初始规划或重新规划（含内部重试）的时限由 `PLANNER_REQUEST_TIMEOUT_SECONDS` 设置。随项目提供的模板使用 75 秒，未配置时为 750 秒。初始规划超时后记录事件并转入 ReAct；重新规划超时后进入收尾。规划前只读探测解释器、浏览器及工具限制；可执行文件存在不代表功能已实测，用户明确要求但环境缺失的能力仍作为验收缺项。

程序核验同时检查退出状态、实际输出或测试报告、当前运行凭据和源文件版本。先修改文件，再单独运行验证；后续修改会使旧凭据失效。代码返回任务还检查最终代码与被验证文件的一致性。验证通过表示已满足所列检查，不代表形式化证明或保证通过未见过的测试。

文件创建调用可以通过 `artifacts` 声明尚不存在的交付路径，执行后只登记真实存在的文件及摘要。`purpose=verify` 必须同时声明 `check` 和非空 `artifacts`，文件须在调用前存在且验证期间保持不变。普通产物登记不算验证通过。源版本追踪包括 HTML、HTM、SVG、CSS；参数格式与长度先在本地校验，再请求工具审核。

当用户明确指定单个代码交付文件且该文件已有有效验证凭据时，最终代码直接从当前已验证产物读取，避免模型重新转写时误交测试脚本或改动代码。

完整模式的初始计划通常为 3 ～ 6 个里程碑，简单任务允许更少；不设置规划步骤或重新规划次数的数值上限。上下文裁剪保持工具调用/结果配对，用户原文与明确授权不会被模型摘要替代。

Planning 的 `work.acceptance_ids` 只关联本步能完整核验的任务级验收项，没有合适项时留空。执行型 `work` 即使不关联任务级 ID，也必须有本步有效核验凭据，文件登记不算验证。最终 `kind=acceptance` 步骤覆盖全部任务级验收项；规划器遗漏该步骤或 ID 时编排器自动补齐；自动补入的步骤由末尾统一任务验收裁决，已有验收步骤按计划执行。验收步骤可提供 `checks` 命令清单，执行时只运行缺失或失效的检查；未知命令可在实现后补齐。相同运行中，源码版本和产物哈希均一致、验收项匹配的凭据可以跨步骤复用；保留原始 `step_id`，结果明确写“复用及版本复核”，不伪称重跑测试。步骤通过不自动代表最终任务验收通过。

规划器仍可用 `finish` 提交已有成果进行任务级验收，`revise` 调整剩余计划，`stop` 停止执行。无效的重新规划响应或决策记录 `replan_failed` 类别并按 `stop` 失败收尾，不重放工具；超时沿 `planner_timeout` 路径处理，真实 HTTP/配置错误仍报错。重复失败而产物和有效证据无进展时也会停止；更换调用 ID、步骤 ID 或改写失败理由不算进展，回到已失败的相同状态也会停止。纯解释任务同时跟踪已完成内容和候选答复的变化。最终验收逐项检查命令及断言是否覆盖要求；源码变化、证据缺失或覆盖被否定时，之前自动复用的验收步骤会标为失败。历史事件保留。需要执行却只输出文字的未覆盖步骤最多纠偏一次。

结构化请求中的用户原文只发送一次，对话按消息 ID 引用；当前运行的结构化上下文还按字符预算保留历史最终答复，以支持追问。对话与核验证据共用机器上下文预算，重复未验证记录合并为带次数的摘要，完整记录仍保存在会话文件中。审核参数仅在当前调用字段中发送一次。结构化请求不携带思考内容；普通工具对话仍保留所需传输元数据。用户原文和最新完整工具组始终保留，因此字符预算不是总请求的硬上限。

任务契约的 `execution_forbidden` 区分“明确要求仅静态处理”和“无需强制运行”。仅静态程序交付保持 `unverified`，不因缺少运行证据反复要求执行；仅禁止基线、长训练等局部限制仍记录在 `constraints`。验收服务请求失败时保留候选交付及未验证原因，不启动任务修复；实际代码问题可在有进展时继续修复。

前端显示会话历史、Markdown 消息、可展开的工具参数与结果、审核结论、计划版本与步骤进度。可以停止正在运行的任务。刷新或断线后通过事件序号补取执行记录；关闭页面不会取消后台任务。

历史对话右侧的删除按钮会要求确认，随后永久删除该对话及 `SESSION_ROOT` 下对应的 `<session_id>.jsonl` 文件，并清理内存中的会话与运行索引。磁盘删除失败时保留页面中的对话并显示错误；正在运行的对话须先停止。删除当前对话后回到空白工作台。工作区生成的文件不随历史记录删除。

执行详情还显示耗时、正在收尾的阶段、停止原因和已登记文件；文件登记与任务验收分别展示。新增运行字段 `phase`、`stop_reason`、`output_artifacts` 均有历史兼容默认值，事件流通过 `run_finalizing`、`artifacts_updated` 同步状态。

运行状态为 `queued`、`running`、`completed`、`partial`、`failed`、`cancelled`、`interrupted` 或 `limit_reached`。同一会话只能运行一个任务，不同会话可以分别执行。终止后如需继续，应发送新的用户消息。

## 配置

配置从项目 `.env` 或进程环境读取，环境变量优先。下表列出使用 `.env.example` 创建配置后的初始值。修改后重启后端。

| 变量                              | 默认值                            | 用途                                                                             |
| --------------------------------- | --------------------------------- | -------------------------------------------------------------------------------- |
| `DEEPSEEK_API_KEY`                | 空                                | 仅后端读取的密钥                                                                 |
| `DEEPSEEK_BASE_URL`               | `https://api.deepseek.com`        | Chat Completions API 根地址                                                      |
| `ASSISTANT_MODEL`                 | `deepseek-v4-pro`                 | 任务理解、执行、步骤检查、最终验收和回答                                         |
| `ASSISTANT_EFFORT`                | `high`                            | 助手模型思考强度                                                                 |
| `ASSISTANT_MAX_TOKENS`            | `32768`                           | 助手和步骤检查器的单次输出 token 预算                                            |
| `ASSISTANT_MAX_TOKENS_LIMIT`      | `65536`                           | 助手输出截断后，重试允许使用的最大输出预算                                       |
| `PLANNER_MODEL`                   | 继承 `ASSISTANT_MODEL`            | 初始计划与失败后的重新规划                                                       |
| `PLANNER_EFFORT`                  | 继承 `ASSISTANT_EFFORT`           | 规划模型思考强度                                                                 |
| `PLANNER_MAX_TOKENS`              | 继承 `ASSISTANT_MAX_TOKENS`       | 规划模型的单次输出 token 预算                                                    |
| `PLANNER_MAX_TOKENS_LIMIT`        | 继承 `ASSISTANT_MAX_TOKENS_LIMIT` | 规划输出截断后的重试预算上限                                                     |
| `REVIEWER_MODEL`                  | `deepseek-flash`                  | 独立工具审核模型                                                                 |
| `REVIEWER_EFFORT`                 | `off`                             | 审核模型思考强度                                                                 |
| `REVIEWER_MAX_TOKENS`             | `8192`                            | 审核模型的单次输出 token 预算                                                    |
| `REVIEWER_MAX_TOKENS_LIMIT`       | `16384`                           | 审核输出截断后的重试预算上限                                                     |
| `MODEL_TIMEOUT`                   | `300`                             | 模型请求的网络等待超时，秒                                                       |
| `MAX_MODEL_RETRIES`               | `1`                               | 每次模型调用最多额外尝试次数，0 关闭，最大 5                                     |
| `PLANNER_REQUEST_TIMEOUT_SECONDS` | `75`                              | 单次初始规划/重新规划及其内部重试共用的时限，单位为秒                            |
| `TOOL_TIMEOUT`                    | `60`                              | 单条 Bash 命令超时，秒                                                           |
| `TRAINING_TIMEOUT`                | `600`                             | 明确训练任务的 Bash 超时档位，秒，仍须逐条审核                                   |
| `TOOL_OUTPUT_LIMIT`               | `32000`                           | stdout、stderr 各自保留的最大字节数                                              |
| `ORCHESTRATION`                   | `full`                            | 默认完整编排；`prompts`、`verified` 用于消融实验，`legacy` 用于原协议兼容测试    |
| `CONTEXT_CHARS`                   | `64000`                           | 完整模式下机器消息的字符预算；用户原文及最新完整工具组保留，因此不是总请求硬上限 |
| `SESSION_ROOT`                    | `data/sessions`                   | JSONL 会话目录                                                                   |
| `AGENT_WORKSPACE`                 | `workspace`                       | 工具初始工作目录                                                                 |
| `BASH_PATH`                       | 自动发现                          | Windows 优先查找 Git 安装目录中的 Bash                                           |
| `BASH_COMMAND_MAX_CHARS`          | `64000`                           | 单次 Bash 命令的最大字符数，须为正整数；修改后重启后端                           |
| `HOST` / `PORT`                   | `127.0.0.1` / `8000`              | 本机监听地址及端口                                                               |

强度配置为 `off / low / medium / high / xhigh / max`。Off 关闭 thinking；Low 映射 low；Medium、High、Xhigh 映射 high；Max 映射 max。参考 [DeepSeek 思考模式文档](https://api-docs.deepseek.com/guides/thinking_mode)。

planner 的四项配置独立生效，未设置或留空时逐字段继承 assistant 的对应值；继承后的输出预算也必须不超过上限。三个角色共用 `DEEPSEEK_BASE_URL` 和 `DEEPSEEK_API_KEY`。例如只设置 `PLANNER_MODEL=deepseek-v4-pro` 和 `PLANNER_EFFORT=high` 即可单独选择规划模型及强度。修改 `.env` 后重启后端，在“连接与配置”中查看有效规划模型；`/health` 同时返回规划输出预算。ReAct 模式不调用 planner。

模型的 `reasoning_content` 作为内部传输元数据保存在本地会话中，不会通过浏览器 API 暴露。`full` 编排下，Planning 和 ReAct 的执行器都只回传当前运行的工具过程及其推理传输元数据；历史运行只保留预算允许的最终答复，不回传旧工具命令、结果、中间答复或推理正文。历史最终答复在上下文副本中移除推理和工具调用，完整本地会话保持原样。工具调用与结果按 `(run_id, tool_call_id)` 配对，其他编排模式的执行器保持原有历史行为。

用户历史原文仍然保留，未加入持久化摘要。`CONTEXT_CHARS` 仍是机器消息选择预算，不包含全部 system、schema 或用户原文，最新完整消息组也可能超出该值，因此不是输入总量的硬上限。前端收到的只是任务消息、计划与执行记录。后端从 Bash 子进程的环境变量中过滤 `DEEPSEEK_API_KEY`。请勿让工具读取 `.env`，对话和工具输出中的敏感内容可能进入会话文件和日志。

单次输出预算不能超过对应的 `MAX_TOKENS_LIMIT`，具体值还需在所用模型支持的范围内。旧环境变量 `MAX_ITERATIONS`、`REACT_TIMEOUT_SECONDS`、`PLANNING_TIMEOUT_SECONDS`、`MAX_PLAN_STEPS`、`MAX_REPLANS`、`VERIFICATION_REPAIRS` 和 `VERIFICATION_RESERVE` 已失效，不再控制运行。调整有效配置后重启后端。

每次实际模型请求都会生成 `model_started`，并以 `model_finished`、`model_failed` 或 `model_cancelled` 结束。诊断写入该会话的 `data/sessions/<session_id>.jsonl` 事件记录，同时输出到服务日志；使用自定义 `SESSION_ROOT` 时跟随配置目录。可通过本地 `request_id` 关联开始与结束事件，通过 `run_id`、`step_id` 定位计划步骤。记录包含模型、用途、尝试次数、请求预算、耗时、HTTP 状态、供应商请求/响应 ID、`finish_reason` 和实际返回的 token 用量；供应商未返回的用量保持缺失，不作估算。诊断事件不包含请求正文、工具参数、响应正文、思考正文或密钥。

请求发送前，支持只读 `measure_request(context, settings)` 接口的客户端会生成 `input_metrics`，并将同一组统计写入开始与结束事件（包括失败和取消）。DeepSeek 适配器复用实际请求构建逻辑，记录 `message_count`（含 system）、`tool_call_count`，以及 `system_chars`、`user_chars`、`assistant_chars`、`tool_result_chars`、`tool_arguments_chars`、`reasoning_chars`、`tool_schema_chars`。字符数按 Unicode 字符计数；结构化输出的 JSON schema 计入 system，工具 schema 计量其紧凑 JSON 表示。`request_bytes` 是完整请求 JSON 使用 HTTPX 编码后的 UTF-8 字节数，包含字段名、转义及请求配置，不含 HTTP 头；这些数值不是 token 数。只记录计数，不记录正文。客户端未实现该接口或无法提供统计时为 `input_metrics: {"available": false}`，不影响原有生成流程。旧日志无需迁移，但无法补出旧请求当时没有记录的统计。

网络超时保留 `error_code="timeout"`，并通过 `timeout_kind` 区分 `connect`、`read`、`write`、`pool` 或 `unknown`。规划请求统一处理网络超时和单次规划时限：初始规划超时在同一运行内转入 ReAct；重新规划超时进入 `planner_timeout` 收尾，保留已有成果，不重启工具探索。`planner_timeout` 事件的 `phase` 为 `initial` 或 `replan`，`timeout_source` 为 `transport` 或 `deadline`；其中 `timeout_seconds` 表示配置的单次规划时限，不代表网络超时实际等待了这么久。非超时模型错误和用户取消不触发该降级，不增加超时重试。

输出被截断（`finish_reason=length`）时，丢弃本次响应，将单次输出预算加倍至对应上限后重试；已达上限则停止。服务明确返回资源不足（`insufficient_system_resource`）时，短暂等待后按原预算重试。每次额外尝试都会记录 `model_retry` 和实际模型调用次数。重试仅重新请求当前模型响应，保留已完成工具的结果。缺失/未知结束状态、无效 JSON、网络和其他 HTTP 错误不会自动重试。日志中的 `error_code` 可进一步区分错误类型；历史失败记录无法补出当时未保存的结束原因。

## 工具与本地运行边界

`bash` 接收 `{"command":"命令"}`，返回包含 `stdout`、`stderr`、`exit_code`、`timed_out` 和 `truncated` 的 JSON 文本。不同调用不共享 `cd` 或环境变量。默认从项目独立的 `workspace` 目录开始。

审核通过的命令以 UTF-8、LF 换行完整保存为该次调用日志目录中的 `command.sh`，Bash 通过脚本路径执行，避免长命令在参数传递中截断；`command` 默认上限为 64000 字符，可通过 `BASH_COMMAND_MAX_CHARS` 调整，修改后重启后端。工具 schema、工具说明和参数检查使用同一有效上限，`/health` 返回 `bash_command_max_chars`；超限时提示实际字符数、允许字符数及分段写入或调整配置的方式。标准输入默认连接有效的空输入，命令内的 heredoc 和管道可正常使用。每次调用将子进程的 `TEMP`、`TMP`、`TMPDIR` 指向该日志目录下独立的 `tmp`，Python `tempfile` 等接口生成的临时文件不会污染源版本。交付物和验证脚本应保存在正常工作区并参与核验；临时目录不保证跨调用复用，也不会自动批量删除用户工作区文件。

可选参数 `purpose` 为 `execute`（默认）、`verify` 或 `train`。训练前先做小规模检查；`train` 使用 `TRAINING_TIMEOUT`，不会跳过审核。验证时可传 `check` 和 `artifacts`：

```json
{
  "command": "python -m pytest -q test_solution.py",
  "purpose": "verify",
  "check_id": "solution-tests",
  "acceptance_ids": ["A1"],
  "check": { "kind": "pytest" },
  "artifacts": ["solution.py", "test_solution.py"]
}
```

`check.kind` 还支持 `unittest`，或 `stdout` 配合 `expected` 比较完整输出（统一 CRLF/LF，允许末尾一个换行差异，不忽略其他空白或额外输出）。stdout 断言脚本全部通过后只打印约定标记，详细信息写 stderr；动态结果优先使用 JSON 报告。文件显式使用 UTF-8。`artifacts` 必须是已有的工作区文件，应包括交付、测试及相关数据文件。

执行型 work 若无关联任务验收项，在尝试工具后结束时仍没有有效本步凭据，会收到一次补充核验反馈（`step_evidence_missing`）；仍无凭据则正常进入步骤失败判定。纯环境探查可以用 `purpose=execute` 加 `check` 和空 `acceptance_ids` 产生本步凭据；涉及数据文件时声明 `artifacts`。这类凭据不能自动覆盖任务级验收项，退出码为零也不代表验证通过。

重规划返回的步骤若引用未知验收 ID，或检查的验收 ID 不属于所在步骤，会记录 `replan_rejected`，携带具体原因、尝试次数和返回的决策，并给规划器一次修正机会。第二次仍无效记录 `replan_failed` 并停止。修正只请求规划模型，不自动重放工具。无效 JSON、无效 action 字段组合、HTTP 错误及超时沿用停止路径；所有请求仍受运行调用预算和时间限制。

`kind=json` 的 stdout 只输出 `{"checks":{"A1":true,"A2":false}}`；键必须与 `acceptance_ids` 完全一致，值只能是布尔值，完整报告最多 32000 字节。正常结束的混合报告分别记录通过与失败项；非零退出、超时、无效报告或验证期间源码/产物变化都不能贡献通过项。SHA256 由工具实际读取文件计算。`check_id` 沿用稳定标识；修改命令或更换标签不会清零相同验收项、产物及检查方式的连续失败次数。未关联验收项的旧凭据可以查看，但不自动覆盖新任务。

完整输出逐步写入 `workspace/.agent-logs/<id>/stdout.log` 与 `stderr.log`，响应的 `log_paths` 指向日志；输出过长时保留首尾。源代码与配置版本采用 SHA256，忽略虚拟环境、构建目录和缓存；大型或不可完整扫描的工作区会标记未验证。二进制数据和检查点应显式列入 `artifacts`。日志保存在本地，可在运行结束后按需整理。

每条命令均先经过独立模型审核。审核拒绝或响应无效时不执行；执行错误会返回模型。本工具使用本机用户权限，工作目录与模型审核不等同于操作系统沙箱，因此首版只监听本机，不用于公网或多人共享。Windows 使用 Job Object 管理命令及其子进程，超时、取消或命令结束后清理所属进程树；不支持通过工具启动长期后台服务。

会话采用每会话一个 JSONL 文件，保存消息、计划、运行与事件。写入通过会话锁和原子替换完成。服务重启后未完成的运行会标记为 `interrupted`，为未配对的工具调用补上结果未知记录，不自动重放命令。损坏的会话文件保留原样，页面提示读取异常。

请使用单个后端进程运行；当前文件存储和任务调度不支持多个 Uvicorn worker。模型请求仅按上述范围有限重试，所有尝试均记录为实际调用次数。工具命令不自动重放。

## 项目结构

```text
domain/       消息、会话、计划、运行状态、角色和工具接口
app/          AgentService、共享执行器、配置、应用端口和提示词
adapters/     DeepSeek、JSONL、Bash、进程树和 Web API
frontend/     React 界面、事件状态同步和样式
main.py       生产依赖组装与本地启动入口
launch.py     Python 启动器：准备环境、安装依赖、构建前端和启动服务
start.cmd     Windows 双击启动入口（直接调用 Python）
```

领域对象使用 Pydantic 校验，`Context[T]` 指定模型返回类型。`ModelClient.generate`、`Tool.execute`、`AgentService.chat` 为异步接口；存储接口保持同步。Web API 通过 `start_chat` 启动后台运行。

### API

| 方法与路径                         | 行为                                       |
| ---------------------------------- | ------------------------------------------ |
| `GET /health`                      | 配置状态、模型名称和存储提示，不返回密钥   |
| `POST /sessions`                   | 创建会话，返回 201                         |
| `GET /sessions`                    | 会话列表                                   |
| `GET /sessions/{id}`               | 消息、计划、运行和事件快照                 |
| `DELETE /sessions/{id}`            | 永久删除历史文件和会话记录；运行中返回 409 |
| `POST /sessions/{id}/message`      | 接收 `{text, mode}`，返回 202 与 `run_id`  |
| `GET /runs/{id}`                   | 运行详情                                   |
| `GET /runs/{id}/events?after=序号` | SSE 事件，支持 `Last-Event-ID`             |
| `POST /runs/{id}/cancel`           | 停止运行；对已结束运行重复调用不产生副作用 |

SSE 数据格式为 `{seq, type, data, created_at}`，使用 `id` 标记序号。事件类型包括 `message`、`run_started`、`model_started`、`model_finished`、`model_failed`、`model_cancelled`、`model_retry`、`tool_review`、`tool_started`、`tool_result`、`plan_updated`、`step_updated` 和 `run_finished`。最终回答按完整消息显示。

事件还包括 `task_updated`、`evidence_updated`、`verification_updated`、`capabilities_updated`、`planner_timeout`、`output_rejected` 和 `check_blocked`。运行快照提供 `acceptance_criteria`、`capabilities`，证据和验收结论包含逐项 `checks`。`run_finished` 附带最终验收结果，终止前追加的事件会完整发送。前端展示部分完成、逐项结果、原始证据步骤及文件哈希；新字段都有旧数据兼容默认值。API 客户端需将 `partial` 视为终态。

## 本地开发与验证

完成首次安装后，在项目根目录运行以下命令启动后端。

```powershell
.\.venv\Scripts\python.exe main.py
```

另开一个终端，在项目根目录运行以下命令启动前端开发服务器。

```powershell
Set-Location frontend
npm.cmd run dev
```

访问 `http://127.0.0.1:5173`。Vite 默认将 API 请求转发到端口 8000。如果修改了后端端口，请同步修改 [Vite 代理配置](frontend/vite.config.ts)。如需更新双击启动时使用的页面，在 `frontend` 目录执行 `npm.cmd run build`。

在默认端口下，后端运行后可用以下命令检查服务。此请求不会调用模型。

```powershell
Invoke-RestMethod -Uri http://127.0.0.1:8000/health
```

应返回 `status = ok`。`api_key_configured` 只表示是否已填写密钥。确认账户额度和模型权限后，可以用 ReAct 发送“查看当前工作目录”，再用 Planning 创建并运行一个简单程序，核对工具输出和计划进度。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。使用、修改或分发本项目时，请保留版权和许可声明。
