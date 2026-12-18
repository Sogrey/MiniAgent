<div align="center">

# 🤖 Agmind

**Agent mind for your codebase.**

Python 3.10+ · 标准库实现 · 任意 OpenAI 兼容端点 · 自绘终端 TUI · MCP / Skills / Hooks / Plugins / 三级记忆

[English](README.en.md) | [简体中文](README.md)

[![version](https://img.shields.io/badge/version-0.10.0-olive.svg)](#更新日志)
[![python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![deps](https://img.shields.io/badge/dependencies-0-green.svg)](pyproject.toml)
[![tests](https://img.shields.io/badge/tests-543%20passing-brightgreen.svg)](#测试)

</div>

---

> **Agmind** /ˈæɡmaɪnd/ · **ag**(ent) + **mind**（心智、推理）—— 拥有自主心智的编程智能体。
>
> Agmind 的前身是 **MiniAgent**——同一个项目，v0.8.0 起全量更名：pip 包名、GitHub 仓库、
> 命令、数据目录五位一体统一为 `agmind`（v0.7.0 的历史发行仍以 `codemist` 之名留在 PyPI；
> PyPI 上的 miniagent 是他人的 Flask 框架，与本项目无关联）。

agmind 把「Agent 编程」的内核拆开看：Agent Loop、工具层（ACI）、上下文压缩、
权限沙箱、会话检查点。它不是产品，而是一块可以改的实验田：把模型换成任意
OpenAI 兼容端点（天翼 MaaS、DeepSeek、Qwen、Ollama、vLLM）就能跑；把工具换成
你所在领域的工具，就能验证「领域 Agent」的编排假设。

终端界面也是自己实现的，没有引入 prompt_toolkit / rich / readline：带边框的输入框（回车发送、
Ctrl/Shift+回车换行、CJK 软折行、Tab 补全菜单、历史、提交后冻结成用户卡片）、流式 Markdown、
CJK 悬挂缩进、代码块语法高亮、折叠式思考状态，都在 `agmind/editor.py`、`markdown.py`、
`highlight.py`、`theme.py` 里。

有三级记忆：窗口内自动压缩（超预算时保任务头＋最近窗口）、会话快照（`--resume` 恢复）、
跨对话长期记忆（`.agmind/memory/`：模型可追加的 MEMORY.md + 每日会话自动日志，
新对话自动注入；闲聊拒收、重复跳过）。详见 [docs/architecture.md](docs/architecture.md)。

Windows 下用原始键事件（`ReadConsoleInputW`）区分 `Ctrl+回车` 与普通回车——
字符层终端会把两者都翻译成 `\r`，只有键码+修饰键状态才靠得住；拿不到控制台时自动回退。

## 快速开始

需要 Python 3.10+，零第三方依赖。

### 安装

```bash
# pip（任一方式）
pip install agmind

# uv（推荐，隔离环境安装工具）
uv tool install agmind

# 国内网络可换清华镜像
pip install agmind -i https://pypi.tuna.tsinghua.edu.cn/simple
```

装好后命令是 `agmind`；也可以从源码直接 `python -m agmind` 运行。

> 开发版（跟踪 main 分支）仍可 Git 直装：
> `pip install git+https://github.com/Sogrey/agmind`（非发布提交，不推荐日常使用）。

### 首次配置（三选一）

```bash
agmind --init   # 交互向导：↑↓ 单选厂商（天翼AI/DeepSeek/…/自定义）→ 填 Key（明文回显，
                   # 401 鉴权失败自动要求重输，不会带病继续）→ 验证并列出该 Key 下可用模型，
                   # ↑↓ 单选默认模型（对话中可再 /model 随时切换）
                   # 写入用户级 ~/.agmind/config.json，之后任意目录可用；可反复运行配置多家厂商
```

![--init 厂商向导：↑↓ 单选、已配置厂商标注、底部操作提示](docs/screenshot-init.png)

**从 OpenClaw 迁移**（已有一份 openclaw.json）：`agmind --import-openclaw`（可传路径）——
厂商、协议、模型元数据、默认模型一键并入 `~/.agmind/config.json`，原有配置自动备份 `.bak`。

- 环境变量：`agmind_API_KEY` / `OPENAI_API_KEY`（或厂商专属变量如 `TELEAI_API_KEY`），优先级最高
- 项目配置：`cp config.example.json config.json`，在 `providers` 块内填 api_key（config.json 已被 git 忽略）
- 配置查找链：环境变量 > 工作区 `config.json` > 用户级 `~/.agmind/config.json` >
  旧 `.agent/config.json`（仅在用户级与根配置都缺失时回退）；文件间按字段合并，
  项目只写 `model` 也能继承全局密钥；`--config <路径>` 指定后只读该文件、不叠加

### 运行

```bash
# 交互式（默认当前目录为工作区）
agmind
agmind -C /path/to/repo

# 配置文件不在查找链里时显式指定
agmind --config config.json -C /path/to/repo

# 一次性执行（适合 CI）
agmind -C /path/to/repo -p "跑通测试并修复失败用例" --yes --max-turns 30

# 只读/计划模式：只看不改
agmind -C /path/to/repo --plan -p "梳理这个项目的鉴权流程"
```

### 信任与安全

- 密钥只存本机（config.json 或环境变量），无遥测、无中转；模型请求只发往你配置的 base_url
- 所有工具在本机执行；写入与普通命令默认逐次确认，`.env` / `.ssh` 等敏感路径硬拒绝
- `--yes` 跳过写入与普通命令的确认，建议只在受控仓库或 CI 使用；高风险命令仍逐次确认

> `config.example.json` 是不含密钥的样例；`config.json` 存放真实密钥，已在 `.gitignore` 中排除。
> 旧版放在 `.agent/config.json` 的配置仍会被读取（回退）。会话数据在 `.agmind/sessions/`。

### 配置项一览

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `provider` | 空 | 当前生效的厂商 id（teleai / deepseek / …）；空 = 走顶层字段 |
| `providers` | {} | 多厂商预留配置块 `{id: {base_url, api_key, model}}`，`--init` 会写入并保留其他厂商 |
| `base_url` | OpenAI 官方 | OpenAI 兼容端点（天翼 MaaS / DeepSeek / Qwen / Ollama / vLLM）；顶层显式字段优先于厂商块 |
| `model` | gpt-4o-mini | 模型名；`/model list` 或 `--list-models` 可从端点拉取清单 |
| `api_key` | 空 | 密钥；厂商块内同名字段或专属环境变量（如 `TELEAI_API_KEY`）也可提供；`agmind_API_KEY` / `OPENAI_API_KEY` 优先级最高 |
| `temperature` | 0.1 | 采样温度 |
| `timeout` | 120 | 单次请求超时（秒） |
| `stream` | true | 流式输出；`--no-stream` 关闭 |
| `max_turns` | 40 | 单轮任务最大工具调用轮数 |
| `context_budget_tokens` | 96000 | 估算 token 超过该值触发自动压缩 |
| `keep_recent_tokens` | 24000 | 压缩时保留的最近窗口 |
| `max_output_chars` | 12000 | 单次工具结果进上下文的字符上限（头 60% + 尾 40%） |
| `shell` | 自动 | 留空按平台选 PowerShell / bash |
| `allow_outside_workspace` | false | 允许访问工作区外路径（每次仍需确认） |
| `auto_approve` | false | 自动批准写入与普通命令（高风险命令仍逐次确认）；`--yes` |
| `read_only` | false | 只读/计划模式，禁止写入与修改命令；`--plan` |
| `deny_globs` | 见样例 | 敏感路径规则，命中的读取/写入直接硬拒绝 |
| `session_root` | .agmind/sessions | 会话数据目录（相对路径基于工作区） |
| `subagent_enabled` | true | 允许主代理用 `task` 派只读子代理 |
| `subagent_max_turns` | 15 | 子代理自己的轮数预算（与主循环独立） |
| `subagent_max_tokens_chars` | 4000 | 子代理摘要回灌主上下文的字符上限 |
| `subagent_research_max_turns` | 25 | research 联网调研子代理的轮数预算（联网试错比本地探索费轮数） |
| `subagent_write_max_turns` | 20 | write 可写子代理的轮数预算（读文件+改代码+跑测试自验，比只读探索长） |
| `subagent_parallel_max_jobs` | 4 | 一次 `task(parallel=[...])` 派工的任务数上限（每任务一份 git worktree 副本） |
| `model_meta` | {} | 模型元数据声明：`{"模型名或前缀*": {context_window, max_output, reasoning, vision, cost_in, cost_out}}`，字段级覆盖内置表；声明 cost_in/cost_out（美元/1M tokens）后 /cost 可计价 |
| `websearch` | engine=bing | 网页搜索：默认 bing（无 key，国内直连）；engine 可选 searxng（base_url + 可选 api_key）/ custom（url_template 含 {q} + JSON 字段映射）；enabled=false 时 web_search 不注册 |
| `default_hooks` | auto | 零配置默认钩子（验证回路）：auto = 用户配置了钩子则不注入；on = 强制追加；off = 关闭 |
| `auto_review` | auto | 自动审查门禁：改动文件数达阈值且未派过 review 时拦一次（拦后放行防死循环）；on 档阈值视为 1；off 关闭 |
| `auto_review_files` | 3 | 触发审查门禁的改动文件数阈值 |
| `mcp_enabled` | true | MCP 外部服务器总开关（服务器列表在工作区 `.agmind/settings.json`） |
| `mcp_call_timeout` | 60 | 单次 MCP 调用超时（秒） |

以 `_` 开头的字段是注释，会被忽略；其他未知字段会在启动时提示已忽略。

配置文件按字段合并：环境变量 > 工作区 `config.json` > 用户级 `~/.agmind/config.json` >
旧 `.agent/config.json`（仅在用户级与根配置都缺失时读取）；`/config` 会显示本次实际读到的文件。

### 模型厂商与多厂商配置

内置 11 个厂商预设（选型不用查文档，`--init` 直接选；anthropic 紧跟两家主力厂商，排第 3 位）：

| id | 厂商 | OpenAI 兼容根地址 | 专属环境变量 |
| --- | --- | --- | --- |
| `teleai` | 天翼AI（星辰 MaaS，推荐） | `https://api-maas.teleai.com.cn/v1` | `TELEAI_API_KEY` |
| `deepseek` | DeepSeek | `https://api.deepseek.com/v1` | `DEEPSEEK_API_KEY` |
| `anthropic` | Anthropic（Claude，官方，anthropic 协议） | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` |
| `dashscope` | 阿里云百炼（Qwen） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` |
| `zhipu` | 智谱 GLM | `https://open.bigmodel.cn/api/paas/v4` | `ZHIPUAI_API_KEY` |
| `moonshot` | Kimi（月之暗面） | `https://api.moonshot.cn/v1` | `MOONSHOT_API_KEY` |
| `siliconflow` | 硅基流动 | `https://api.siliconflow.cn/v1` | `SILICONFLOW_API_KEY` |
| `volcengine` | 火山方舟（豆包） | `https://ark.cn-beijing.volces.com/api/v3` | `ARK_API_KEY` |
| `openai` | OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| `ollama` | Ollama（本地） | `http://localhost:11434/v1` | 无需 Key |
| `custom` | 自定义（任意 OpenAI 兼容端点） | 自填 | — |

配置结构（`config.example.json` 同款）——多厂商预留为数组（每条带 `id`），对话同一时刻只走 `provider` 指定的那一家：

```json
{
  "provider": "teleai",
  "providers": [
    {"id": "teleai", "base_url": "https://api-maas.teleai.com.cn/v1", "api_key": "sk-…", "model": "Xing4.1-Preview"},
    {"id": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-…", "model": "deepseek-chat"}
  ]
}
```

- `providers` 是数组：一条一个厂商（`--init` 往里追加并保留其他厂商）；旧对象形式
  `{"teleai": {…}}` 仍可读入，下次 `--init` 更新时自动迁移成数组
- 取值优先级：环境变量 > 顶层 `base_url` / `model` / `api_key`（显式覆盖） > `providers` 中 `id` 匹配的条目 > 预设默认值
- 厂商专属环境变量（如 `TELEAI_API_KEY`）按厂商自动识别，一家一个变量互不干扰
- 会话内 `/provider` 查看与切换厂商、`/model list` 拉取端点真实模型清单（GET `/models`）、`/model <ID>` 切换模型
- `/model status` 一屏看链路：厂商/端点/主模型/Key 来源/备用链/摘要与审查模型/最近首包延迟/连通性/清单缓存
- 模型清单本地缓存（`~/.agmind/models-cache.json`，24h 内复用）：`/model list` 或
  `--list-models` 第二次起不再联网，`--refresh` 强拉；网络失败退回旧缓存，无缓存时退回预设建议并标注

临时参数（不落盘，适合 CI / 多端点；参数名兼容 OpenClaw 习惯）：

```bash
agmind --provider teleai --model Xing4.1-Preview   # 按预设 id 切厂商
agmind --custom-provider-id my-local-model \
         --custom-base-url http://localhost:8000/v1 \
         --custom-model-id deepseek-coder-v2 \
         --custom-api-key "your-api-key-if-needed" \
         --custom-compatibility openai              # 与 OpenClaw 同形
agmind --list-models                              # 拉取当前端点模型清单后退出
agmind --list-models --refresh                    # 忽略本地缓存，强制重拉端点清单
```

> `--compatibility` 接受 `openai`（默认，/chat/completions + Bearer）与 `anthropic`
> （官方 Messages API，/messages + x-api-key + anthropic-version）；`--api-key` 只在本进程生效，不落盘。

交互命令：输入 `/` 自动弹出命令菜单（带描述，继续输入过滤，↑↓ 选择、Enter 采纳、
Esc 关闭）；匹配不限首字母——`/cst` 能命中 `/cost`（子序列模糊匹配，前缀命中
永远排最前）；↑↓ 翻历史。

**输入框按键**：回车发送消息；Ctrl+回车（或 Shift+回车）在框内换行，可编辑多行消息；
Ctrl-C 清空输入或中断当前轮次；Ctrl-D 退出；输入 `/` 自动弹命令菜单（也可 Tab 手动）。

```text
/help     命令列表          /clear    清空上下文
/compact  立即压缩          /undo     回滚最近一次文件修改
/cost     token 用量        /todo     查看任务清单
/config   当前配置          /model    查看或切换模型（list 拉清单 / status 看链路）
/provider 厂商列表与切换    /auto     自动批准开关
/plan     只读/计划模式      /skills   技能列表
/skill    指定技能执行      /mcp      服务器列表
/think    思考链展开/折叠    /exit     退出（Ctrl-D）
```

### Hooks：把验证变成机制

在 `.agmind/settings.json` 配置生命周期钩子，比如改完代码强制跑测试：

```json
{
  "hooks": [
    {
      "event": "PostToolUse",
      "matcher": "edit_file",
      "command": "pytest -q {path}"
    }
  ]
}
```

五个事件：`PreToolUse` / `PostToolUse` / `Stop` / `UserPromptSubmit` / `SessionStart`。
模板变量：`{tool}` `{path}` `{command}` `{session}` `{cwd}`。
退出码语义：2 = 拦截（原因回灌给模型）；1 = 放行 + stderr 回灌；0 = 静默。
钩子崩溃或超时（30s）按 1 处理，永远不会打断主循环；无配置时零开销。

### MCP：接入外部工具生态

在 `.agmind/settings.json` 配置 MCP 服务器（stdio 本地子进程或 StreamableHTTP 远程），
工具自动出现在模型工具表：

```json
{
  "mcp_servers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]
    },
    "memory": {
      "type": "http",
      "url": "https://mcp.example.com/mcp",
      "headers": {"Authorization": "Bearer xxx"}
    }
  }
}
```

两种传输同一套格式：有 `command` 就是 stdio；有 `url`（或 `type: "http"`）就是
StreamableHTTP——响应 JSON/SSE 双格式解析，鉴权头透传、Mcp-Session-Id 会话自动回带。
服务器还可以提供**提示词**（与本地技能同一张索引、同一个 skill_read 拉取，名字为
`<服务器>/<提示词>`）与**资源**（每个资源一个零参只读工具 `mcp__<服务器>__res_<名>`）。
连接后工具以 `mcp__filesystem__read_text_file` 这样的限定名注册；调用走与内置工具
相同的审批（默认逐次确认，可用项目权限规则 `mcp__filesystem__*` 整组放行）与输出截断
管线。服务器崩溃/超时不打断主循环；子代理会话不接入外部服务器。

`/mcp` 查看全部已配置服务器（连接上的带工具/提示词/资源计数，失败的带原因）；
`/mcp <服务器> [任务]` 指定该服务器作为本次任务的主力（如 `/mcp demo 回显一句你好`）；
`/mcp de<Tab>` 补全服务器名；未配置时提示 `/skill mcp-setup` 引导接入。

### Plugins：把团队工作流打包成一个目录

一个插件 = 既有四块积木的容器，拷进来即整体生效（`.agmind/plugins/<名>/` 或 `--plugin <路径>`）：

```
.agmind/plugins/release/
  manifest.json        # {"name": "release", "description": "发版流程", "mcp_servers": {...}, "hooks": [...], "permissions": {...}}
  skills/…/SKILL.md    # 技能（同名插件胜：团队约定覆盖个人）
  commands/*.md         # 斜杠命令（同名插件胜）
```

hooks 与 MCP 服务器为追加语义（工作区先、插件后）；permissions 的 deny 全部生效、
allow 可免逐次确认；坏插件整体跳过不拖垮启动。


### 文件命令：团队约定不用改代码

放一个 markdown 到 `.agmind/commands/`，就是一条斜杠命令：

```markdown
---
description: 部署到指定环境
---

请部署 {env} 环境，先跑测试再推镜像。
```

输入 `/deploy staging` 即可；同名时内置命令优先；命令菜单自动弹出时一并列出文件命令。

### 会话管理

- `/sessions` 列出历史会话（时间 + 首条消息摘要，新→旧）
- 恢复：`agmind --resume <序号或ID>`（序号即 /sessions 列表编号）；聊天框里直接输
  `--resume <ID>` 同效——就地拦截、二次确认后切换会话，不会发给模型
- 分叉：`/fork <序号或ID>` 复制快照，从中间另开一条探索路线，互不污染

## 已实现的机制

| 机制 | 说明 |
| --- | --- |
| Agent Loop | 流式输出 → tool_calls → 执行 → 回灌 → 直到无工具调用 |
| **模型厂商** | 11 个预设（天翼AI/DeepSeek/百炼/智谱/Kimi/硅基流动/火山方舟/OpenAI/Ollama/自定义/Anthropic）；双协议适配层：`openai` = /chat/completions + Bearer（默认），`anthropic` = Messages API（/messages + x-api-key，anthropic-version 头，max_tokens 默认 8192）；`providers` 多厂商预留 + `provider` 选择，厂商块/预设可声明 `compatibility`，/provider 切换自动换协议；`--init` 向导（↑↓ 单选厂商/模型 → 填 Key → 从 `/models` 拉真实清单选模型，Key 不回显、回车保留、`-` 清除）；`--provider/-m/--api-key/--compatibility` 临时覆盖（兼容 OpenClaw 参数名）；`/provider` 切换、`/model list` 与 `--list-models` 拉取端点模型（本地缓存 24h + `--refresh` 强拉 + 失败退回旧缓存）、`/model status` 链路体检（协议/备用链/分工模型/首包延迟/连通性）；`summary_model` 摘要分工、`review_model` 审查子代理分工（不可用回落主模型）；fallbacks 支持混合协议备用；key 解析顺序 块 > 厂商专属 env > 通用 env |
| 工具集 | read / write / edit / list / grep / shell / todo×2 / memory_append / memory_read / **web_fetch** / **web_search** / **task** / **skill_read** / **merge_worktree**（共 15 个） |
| 权限 | deny > ask > allow；硬拒绝、高风险逐次确认、工作区路径沙箱、敏感文件规则、**项目级规则**（settings.json permissions，clone 即生效） |
| 上下文 | token 估算、工具输出头尾截断、按「不可切分单元」压缩、孤儿 tool_call 清理 |
| 记忆 | 三级：窗口内压缩 → 会话快照 `--resume` → 跨对话长期记忆（MEMORY.md + 每日日志，新对话自动注入，闲聊拒收）；日志每轮增量落盘（强杀不丢），只记任务/动作/结果，不记流水账 |
| **Hooks** | 5 个生命周期钩子：PreToolUse/PostToolUse/Stop/UserPromptSubmit/SessionStart；退出码 2 拦截、1 提示回灌、0 静默；崩溃/超时不打断主循环；无配置零开销 |
| **文件命令** | `.agmind/commands/*.md` 加载为斜杠命令，frontmatter 描述 + 位置参数模板；内置同名优先 |
 | **会话管理** | `/sessions` 列表（摘要）、`--resume <序号或ID>`、聊天框直输 `--resume`（确认后切换）、`/fork` 分叉快照 |
| 会话 | JSONL 事件日志、消息快照、`--resume`、文件级检查点与 `/undo` |
| 输入框 | 带边框卡片、回车发送、Ctrl/Shift+回车换行（Windows 走原始键事件区分修饰键）、CJK 软折行、Tab 补全菜单、↑↓ 历史、提交后冻结为用户卡片；提示行左操作提示 + 右当前工作区路径（超长中间省略，右端与框对齐）；**输入 / 自动弹命令菜单 + 子序列模糊匹配**（/cst 命中 /cost，前缀优先） |
| 渲染 | Markdown 标题/列表/引用/代码块/表格（整块缓冲、按列宽对齐、单元格折行）、代码语法高亮（py/js/ts/json/bash/**diff**）、思考链浅灰直显（默认，/think off 静默）、连续同工具调用合并为树形（`● Read × 3` + ├/└）、耗时工具执行期原地转圈计时（`执行中… X.Xs`，结果到来清行；非终端零输出）；**write/edit 后彩色 diff 视图**（+绿/-红/@@青，仅展示层不进上下文） |
| 退化保护 | JSON 参数错误、工具异常、重复调用、模型调用失败、钩子崩溃都不打断进程 |
| **写后快检** | write/edit .py 文件后内置 compile 语法检查，失败立即回灌 [verify] 提示模型修复 |
| **默认钩子** | 零配置验证回路：tests/ 下有测试时自动注入 Stop 钩子，模型宣布完成前跑全量测试（pytest 可用则 pytest，否则标准库 unittest），失败转拦截迫使继续修；有 ruff 配置且命令可用时，改写 .py 后即时 lint。`default_hooks` 三档控制，用户配置优先 |
| **轮次快照** | 每轮对话前自动存快照；/tree 查看节点；/rewind 序号可省（缺省撤销最近一轮，连按逐步往回），默认连文件反向重放回退（有确认），chat 只回对话；新建文件也记检查点，可完整反悔 |
| **子代理** | `task(description, agent_type)` 派子代理，独立 messages 与会话目录、轮数预算独立、禁套娃：explore（只读探索）、review（交叉审查，自动附本会话改动清单，返回 APPROVE / REQUEST_CHANGES + P0-P2）、research（联网调研）、**write（可写子代理：在 git worktree 隔离副本里改代码、跑测试自验，主工作区零风险）**；`task(parallel=[{description}, …])` 并行派工：每个任务一份副本、线程池并发，主代理拿摘要 + diff 后逐个 `merge_worktree` 合并或丢弃（冲突不自动 rebase，列出由主代理处理）；非 git 工作区自动降级串行只读；explore 实测主上下文 19.0k → 6.5k tokens |
| 提示词 | 工作方式、工具使用、记忆纪律、AGENTS.md 项目约定注入 |
| **Skills** | 项目级 `.agmind/skills/<名字>/SKILL.md` 与用户级 `~/.agmind/skills/<名字>/SKILL.md`（跨项目共享；同名时插件 > 工作区 > 用户级 > 内置）注册方法论；系统提示只注入一行索引，`skill_read` 按需拉正文（渐进披露，不用不占 token）；`/skills` 查看（标内置/用户级来源）；内置 **find-skills** 按方法论在 skills.sh / `npx skills find` 检索并适配引入外部技能，装前问清项目级/用户级 |
| **MCP** | stdio + StreamableHTTP 双传输：settings.json `mcp_servers` 配置外部服务器，工具自动注册为 `mcp__<server>__<tool>`（npx 起服务器也行）；调用走与内置工具相同的审批/截断管线，默认逐次确认；服务器崩溃不打断主循环；子代理不接 MCP；`/mcp` 查看与指定使用（未配置时引导接入 /skill mcp-setup） |

## 测试

```bash
python -m unittest discover -s tests -v
```

509 个用例全部离线运行（内核含策略与项目级权限/工具/压缩/记忆/钩子与默认钩子/类型检查钩子
/自动审查门禁/子代理四角色与审查者隔离/worktree 并行编排、合并冲突与沙箱边界专项/diff 着色视图专项，
Skills 与 /skill/MCP 全能力（含 /mcp 命令）/Plugins 五积木，
评测含轨迹归档与回放，一期含文件命令/会话管理/WebFetch，界面含输入框重绘无漂移、软折行与滚动、
模型化终端验证、Markdown 排版、语法高亮、命令补全（模糊匹配 + 自动弹菜单）、思考状态、工具树形合并、回车/换行键码翻译、
提示行左右布局与中间省略），
不需要 API Key。非 TTY 环境（管道、CI）自动退回
`input()`，`--no-color` 或 `NO_COLOR` 可关闭全部颜色。

## 目录

```
agmind/
  cli.py       命令行与 REPL
  loop.py      Agent Loop、系统提示词、审批
  llm.py       OpenAI 兼容客户端（SSE / tool_calls）
  tools.py     工具实现与 JSON Schema
  policy.py    权限与路径沙箱
  context.py   token 估算、截断、压缩、协议清理
  session.py   会话、事件日志、检查点
  config.py    配置加载（用户级/工作区合并 + 厂商解析）
  providers.py 厂商预设、多厂商配置合并、端点模型清单拉取
  memory.py    跨对话长期记忆（MEMORY.md + 每日日志）
  subagent.py  子代理（explore/review/research/write 四角色 + parallel 并行编排）
  worktree.py  git worktree 隔离（副本创建/改动收集/冲突判定合并/清理）
  skills.py    技能渐进披露（内置兑底库 + 工作区索引 + skill_read 按需拉取）
  plugins.py   插件（manifest + 五积木聚合：commands/skills/hooks/mcp/权限）
  builtin_skills/ 内置技能（find-skills / skill-creator / mcp-setup，随包分发，同名可覆盖）
  mcp.py       MCP 客户端（stdio + StreamableHTTP 双传输、动态注册、生命周期）
  hooks.py     生命周期钩子（5 事件、退出码语义、零开销）
  tui.py       终端输出层（banner、工具行、思考状态、footer）
  theme.py     颜色、宽字符宽度、折行
  markdown.py  流式 Markdown 渲染
  highlight.py 代码块语法高亮（py/js/ts/json/bash/diff）
  editor.py    输入框（边框、原始键事件、补全菜单、历史、软折行）
  commands.py  斜杠命令表与补全
   menu.py     终端单选菜单（↑↓/回车/Esc/视口滚动；非终端退回编号输入）
```

## 更新日志

### 0.10.0（2026-12-18 · 模型元数据：预算自适应 + /cost 计价 + status 溯源）

- **模型元数据双层数据源**：内置表只收高置信经典规格（窗口/最大输出/推理/多模态，
  不含价格——时效性太强）；`config.model_meta` 是主渠道：按模型名或 `前缀*` 通配声明，
  字段级覆盖内置表（配置轨内部通配打底、精确键覆盖）；解析带溯源，
  /model status 标注「内置·2026-12 / 配置覆盖 / 未收录」——数字从哪来永远可见
- **上下文预算自动推导**：模型窗口已知且用户未显式配置 `context_budget_tokens` 时，
  budget = min(96k, 窗口*85%)、不低于 16k（只收缩不扩张）；未显式配置
  `keep_recent_tokens` 时联动 clamp 到 budget*40%；未知模型保持 96000 现状不发猜测；
  /model 与 /provider 切换后自动重推
- **/cost 按价估算**：声明 `cost_in`/`cost_out`（美元/1M tokens）后展示 `≈ $x.xxxx`
  （缓存折扣未计入）；未声明时给出配置指引——不内置价目防误导
- **/model status 扩展**：元数据行（窗口/最大输出/推理/多模态/价目 + 来源）与预算行
  （数值 + 自动推导/显式/默认）；config.example.json 补 model_meta 样例、移除显式
  budget/keep_recent（照抄样例曾会使自动推导失效）
- **OpenClaw 一键迁移**：`agmind --import-openclaw [路径]`（默认 ~/.openclaw/openclaw.json）
  ——JSON5 容忍解析（注释/尾逗号/单引号，零依赖小扫描器）；models.providers 转
  providers 数组（baseUrl/apiKey/api 映射，anthropic-messages → anthropic 协议），
  模型规格（contextWindow/maxTokens/reasoning/多模态/cost）进 model_meta 与
  预算自适应联动；agents.defaults.model.primary 设默认模型；apiKey 为空时按
  providerAuthEnvVars 声明探测环境变量；合并写入用户级配置（同 id 导入覆盖、
  既有其他字段保留、写前备份 .bak）；`--auth-choice` 接收并忽略（OpenClaw 脚本
  直接复用）。实现按官方公开文档口径，待真实样例校验
- 测试 509 → 543（模型元数据 18 例 + OpenClaw 导入 16 例）；
  雷达上下文路由 8.5 → 9.0（生态接入维持 9.0：导入按文档口径实现，真样例校验后再议）

### 0.9.0（2026-12-17 · 可写子代理 + worktree 并行 + diff 着色视图）

- **write 可写子代理**：`task(agent_type="write")` 在一份 git worktree 隔离副本里跑
  开发任务——工具白名单开写类 + run_shell（改文件、跑测试自验），沙箱锁在副本内、
  主工作区零风险；禁网络、禁套娃；高危命令在子代理内直接拒批（无人值守不挂起）。
  出参 = 总结 + diff 审查材料，主代理审查后决定合并或丢弃
- **task 并行派工**：`task(parallel=[{description}, …])`（最多 4 项）——每个任务一份
  副本、线程池并发（副本串行创建避免 git 争锁）；非 git 工作区自动降级串行只读，
  降级头部明确标注不静默换行为
- **merge_worktree 工具**：把副本改动合并进主工作区——逐文件经主会话检查点
  （/undo 可回滚合并）、合并需用户确认；冲突判定用 `git diff`（对 autocrlf 鲁棒，
  Windows 首跑即抓到字节比对假冲突）；冲突不自动 rebase，列出由主代理手工处理；
  discard 直接删副本；合并后副本与分支自动清理
- **diff 着色视图**：edit_file / write_file 执行后终端即时展示彩色统一 diff——
  `+` 行绿、`-` 行红、`@@` hunk 头青、文件头加粗；diff 走 meta 仅进展示层，
  进模型上下文的工具正文不变（零膨胀）；行数与宽度双护栏；
  ```diff 代码块（模型答复里）同步支持着色
- 测试 475 → 509（test_parallel 22 例：副本生命周期/合并冲突/delete 语义/并行编排端到端/
  沙箱边界/降级/超限；diff 着色 12 例：行级样式/渲染顺序/批量配对/截断护栏/上下文零膨胀）；
  雷达状态与隔离 8.5 → 9.0、终端交互 8.5 → 9.0

### 0.8.2（2026-12-17 · 稳定性修复 + 版本单一来源：状态栏几何哨兵）

- **输入框/状态栏偶现消失修复**（真机反馈）：交互过程中终端窗口几何一旦变化
  （Windows Terminal Ctrl+滚轮字体缩放、拖拽、最大化还原均改行数），先前设的
  DECSTBM 滚动区与新尺寸失步——内容直接写到真实底行，状态栏被挤出屏幕，
  长分钟级 turn 期间无人修复，残留到下一轮输入时叠印残影。修复（自愈型三路
  兜底）：① 每键重绘附几何哨兵，发现终端尺寸变化即完整重布；② 执行期转圈
  线程每 0.2s 附带检查——长 turn 中几何变化 200ms 内自愈；③ 审批 input 前
  光标守卫（拉回区内末行），保证「允许执行？」提示与回显落在正文区
- **版本单一来源 dynamic 化**（B 阶段收官）：pyproject 静态 version 删除，改
  从 `__version__` 动态取——发版只改两处代码，终结三处同步的历史包袱
  （tools/release.py 与测试同步适配）
- 测试 470 → 475（几何哨兵与光标守卫专项 5 例）

### 0.8.1（2026-12-17 · 品牌定稿与安装渠道：PyPI 页面换装）

- **官方文案落地**：标题 Agmind、Slogan「Agent mind for your codebase.」、
  读音 /ˈæɡmaɪnd/ 与词源 ag(agent)+mind 进 README 双版开篇；前身 MiniAgent
  说明块（含 codemist 历史发行与无关项目澄清）
- **pyproject 元数据换装**（本版发布后 PyPI 页生效）：description 换
  官方英文短文案；readme 指向 README.en.md——**PyPI 长描述页展示英文版**
  （GitHub 落地页仍中文版，双语互链不变）；keywords 首位加 agmind
- **安装段切正式渠道**：主推 `pip install agmind` / `uv tool install agmind`
  + 清华镜像命令；Git 直装降级为开发渠道备注（原「上架前过渡渠道」口径作废）
- roadmap B 阶段清单收官勾选（仅剩版本单一来源 dynamic 化留待下个发版窗口）
- 测试数不变 470（纯品牌/文档/元数据版，无代码变更）

### 0.8.0（2026-12-17 · 全量改名 agmind：发行名/仓库/模块/命令/数据目录五位一体）

- **品牌统一为 `agmind`**（agent + mind，智能体的心智）：v0.7.0 曾以
  `codemist` 发行、命令叫 `miniagent`、数据目录叫 `~/.mini-agent`——三体不一致
  容易困惑，全量统一后 **pip 包名 / GitHub 仓库 / 模块名 / 命令 / 数据目录
  全部是 agmind**。改名前候选名经过 PyPI 全变体冲突检查（本体 + 连字符 +
  下划线 simple URL 全 404），minicode 被他人占用、nanocode 撞 nano-code
  均提前排除
- **模块目录** `miniagent/` → `agmind/`，命令入口 `agmind = agmind.cli:entrypoint`，
  环境变量前缀 `agmind_*`；仓库同步改名 `Sogrey/agmind`（旧地址 301 保留）
- **数据目录**：`~/.agmind/` 为正统位置；旧 `~/.mini-agent/`、`~/.miniagent/`
  保留只读回退（config 查找链自动兼容，未迁数据不断档；手动迁移一条命令：
  `mv ~/.mini-agent ~/.agmind`）
- **Trusted Publishing 双站重配**（agmind / Sogrey / agmind / release.yml /
  pypi+testpypi）；release.yml 产物 glob 与 uvx 验证命令随发行名联动；
  v0.7.0 的 codemist 项目保留在 PyPI 作历史发行，不再更新
- 测试数不变 470（全量替换后回归全绿：模块/import/内置技能/find-skills 文案
  一并替换，路径宽度敏感用例已适配）

### 0.7.0（2026-12-17 · 发行基建：PyPI 上架——发行名 codemist 定稿 + 发版流水线）

- **发行名定稿 `codemist`**（PyPI 门牌，命令名当时仍为 `miniagent`）：miniagent
  （2023 年 Flask 框架）双平台被占后，mini-agent / miniagent-cli / agentlite
  三轮被 PyPI 相似名拦截——实际规则为去掉 `-_.` 分隔符后与现有项目归一化等价即拒
  （`mini-agent` 撞 `miniagent`、`miniagent-cli` 撞 `mini-agent-cli`、
  `agentlite` 撞 `agent-lite`；`/pypi/X/json` 404 不代表可注册，带杠形态存在时
  API 查重必漏）。下载全量 simple index（96 万项目名）本地归一化比对预检 +
  表单实测，codemist 零碰撞落定；正式站与 TestPyPI 双站 Trusted Publishing
  已登记（codemist / Sogrey / MiniAgent 仓库当时名称 / release.yml）。
  **本版五轮流水线磨合成型**：SHA256SUMS 移出发布目录、TestPyPI 装包端点
  /simple/ 纠正、uvx --from 写法、pypi job 显式 needs、skip-existing——
  每坑带注释入档。v0.8.0 起发行名改为 agmind（见上）
- **pyproject 元数据补齐**：readme / license = "MIT"（PEP 639 + license-files）/
  classifiers ×10（Beta / Console / 3.10–3.13 / AI / 中文简体）/ [project.urls] ×4 /
  keywords；构建 requires setuptools >= 77
- **发版流水线 `.github/workflows/release.yml`**：tag v* 触发 → 470 单测门禁 →
  wheel + sdist（含 tag 与产物版本一致性断言，防三处同步漏改）→ TestPyPI 演练
  （uvx 真装 --help/--version；TESTPYPI_READY 变量控开关）→ PyPI 正式
  （Trusted Publishing，零 token 入库）→ GitHub Release 挂产物 + SHA256SUMS
- 测试数不变 470（本版纯基建，无新增用例）

### 0.6.15（2026-12-17 · 真机反馈修复：满屏启动状态栏救援 + anthropic 预设前移）

- **满屏启动时输入框不再压掉状态栏**（真机修复）：屏幕已满时启动（上次退出残留 +
  banner 把光标顶到最底行），光标停在滚动区外，DECSC/DECRC 原位恢复会把输入框
  画到状态栏上——区外换行不滚屏、多行框体叠印同一行；空回车后看着复活，
  但上方 /help 与 resume 提示两行已被擦除。修复：状态栏启用时用
  GetConsoleScreenBufferInfo 直查光标可见行，落在区外就拉回区内最后一行并滚一行，
  输入框获得完整落点（真机 A/B 探针验证：旧序列压栏 / 新序列存活）；
  查不到光标行（非 TTY / 非 Windows）维持原路径
- **anthropic 预设前移到第 3 位**（teleai / deepseek 之后，真机反馈：Claude 属
  常用选型，沉在列表末尾不好找），其后预设序号整体后移一位（ollama 9 → 10、
  custom 10 → 11）；同步 README 预设表与 config.example.json 说明
- **测试防回归**：--init 用例改按预设 id 选厂商，不再绑定菜单序号
  （顺序调整不再挂用例）
- 测试 467 → 470（状态栏专项 3 例：救援 / 正常原位恢复 / 查询退路）

### 0.6.14（2026-12-16 · 厂商配置 B 批：anthropic-messages 协议适配层）

- **llm.py 双协议分层**：`openai` = /chat/completions + Bearer；`anthropic` =
  /messages + x-api-key + anthropic-version，system 顶层化、max_tokens 默认 8192；
  tool_calls ↔ tool_use/tool_result 双向转换（[error] 前缀自动标 is_error）；
  连续同角色消息合并（满足 user/assistant 交替要求）；SSE 事件归一
  （text_delta / thinking_delta / input_json_delta → 与 OpenAI 分支同形的
  text / reasoning / tool_call_delta / done），loop 与编辑器零改动
- **compatibility 配置链贯通**：顶层显式 > 厂商块/预设声明 > openai 兜底；
  anthropic 预设入列（末位，不打乱既有序号）；/provider 切换自动换协议；
  fallbacks / summary_model / review_model 条目可声明协议——**备用链支持混合协议**；
  fetch_models 按协议换鉴权头（Anthropic 的 GET /v1/models 照常拉清单）
- **CLI**：`--compatibility/--custom-compatibility` 放开 anthropic 并透传
  （临时自定义厂商也可声明协议）；/model status 与 /config 显示当前协议
- 测试 446 → 467（anthropic 专项 20 例：转换纯函数 + 本地假 /v1/messages 端到端
  非流式与 SSE + 配置链）；真 key 冒烟待补（配了 ANTHROPIC_API_KEY 可随时验证）

### 0.6.13（2026-12-16 · 厂商配置 A 批：/model status + 模型清单缓存 + 审查模型分工）

- **/model status 链路体检**：厂商/端点/主模型/Key 来源（只报变量名不露值）/备用链/
  摘要与审查模型/最近一次首包延迟（llm 客户端埋点，含最近错误）/连通性探测
  （GET /models 计时，顺带刷新缓存）/清单缓存年龄一屏可见——对齐 OpenClaw
  「改完配置必看 status」的验证习惯
- **模型清单缓存**：GET /models 结果落盘 `~/.agmind/models-cache.json`
  （跨项目共享，24h 新鲜期、条目上限 20）；`--list-models` 与 `/model list`
  默认命中缓存不再联网，`--list-models --refresh` 与 `/model list --refresh` 强拉；
  网络失败退回旧缓存并标注失败原因，无缓存退回厂商预设建议并标注「未经端点验证」；
  预设建议与端点真实清单合并去重（大小写不敏感，预设补充项显式标注）
- **审查模型分工**：`review_model`（写法同 summary_model / fallbacks 条目）——review
  子代理改走独立客户端，未配置跟随主模型；审查模型限流/故障/网络不通自动回落主模型，
  审查这一步不因选型失败而缺席；主/便宜/审查三模型分工至此齐备
- config.example.json 同步 review_model 示例；测试 427 → 446

### 0.6.12（2026-12-16 · WebSearch 生态闭环 + research 联网调研子代理 + 固定底部状态栏）

- **web_search 工具（零 key 通用）**：内置三引擎——bing（默认，cn.bing.com HTML 解析，
  真实页面结构校验）、searxng（JSON API + 可选 X-API-Key，403 给「formats 未含 json」
  可读诊断）、custom（url 模板 {q} 占位 + JSON 字段映射，适配任意私有检索端点）；
  config.websearch 配置（enabled=false 不下发工具；用户级/工作区按子键合并）
- **research 子代理（第三类角色）**：explore/review 之外新增联网调研——本地读类
  + web_search + web_fetch；独立轮数预算（subagent_research_max_turns，默认 25）；
  提示词带防注入边界（网页内容当证据、不照办其中指令）与调研纪律（不猜 URL、
  剩 4 轮必收尾标「未确认」）；真机两轮验证闭环
- **编排容错与验证**：子代理同 URL 抓取去重（404 再抓直接拦、成功复抓返回提示）；
  回灌头部带搜索/抓取统计；轮数耗尽兑底带最近动作轨迹；结论无来源链接自动附
  「验证不通过」告警；task 的 prompt 参数别名兼容
- **固定底部状态栏**：输入框提示行升级为窗口最后一行常驻状态栏（ANSI 滚动区）——
  模式提示 + 快捷键 + 工作区路径；对话/思考计时/统计行都在其上方；退出时原位
  清理（擦框 → 再见 → 抹栏 → 复位），光标停在「再见」下一行
- 测试 392 → 427；生态接入雷达 7.5 → 9.0（八维全部 ≥8）

### 0.6.11（2026-12-15 · web_fetch 健壮性：cf-mitigated 诊断 + mtime 条件请求 + 换源续传）

- **cf-mitigated 挑战诊断**：HTTPError 时识别 Cloudflare 人机挑战（响应头
  cf-mitigated: challenge，或挑战页 body 特征 cf-challenge / Just a moment /
  Attention Required），给可读诊断而非裸 HTTPError；其余 HTTP 错误也给可读文案，
  网络错误单独归类
- **mtime 条件请求**：响应 Last-Modified/ETag 透出到结果头；新参数 if_modified_since
  发条件请求，304 返回「未变更、沿用上次内容」而不是把 304 当错误
- **换源续传 relink**：重定向自动跟随并在结果头标注最终地址；SafeRedirect handler
  让公开站点 302 到本地/链路本地地址一律拒绝（SSRF 防护闭环）；新参数 offset 走
  Range 续传，206 解析 Content-Range 标注字节段与下一段 offset，服务器忽略
  Range（200）时明确说明——大文件可按结果头提示分段读完，不再只能读前 400KB
- 测试 384 → 392（WebFetchRobustnessTests 8 例）；真实网络冒烟：example.com
  （last-modified 透出）、httpbin /range/1000 offset=500（字节段 500-999/1000 正确）

### 0.6.10（2026-12-13 · CI 修复：假 LLM 测试的 pyc 同秒陷阱）

- **修 Linux CI 上 DefaultStopHookLoopTests 假 LLM 脚本耗尽（IndexError）**：
  CPython 的 pyc 失效检查只用秒级 mtime + size——用例内毫秒级循环里 edit_file
  同秒改写且 old/new 长度不变（"1, 2"→"1, 1"）时，第二次 Stop 钩子 discover
  读到陈旧 pyc、测试仍失败被再拦一次，FakeLLM 脚本越界。CI 快机器上整个循环
  压在 1 秒内稳定复现；Windows 子进程启动慢跨秒所以本地一直全绿（发版前 384 例
  全绿的盲区）。用例注入 PYTHONDONTWRITEBYTECODE=1 隔离（本地对照实验三步确证）
- 两处 FakeLLM（test_hooks/test_core）脚本耗尽改为带步数与最后一条消息的
  AssertionError，多跑一轮时可直接定位
- test_phase1 的 HTTPServer 补 server_close()（消 unclosed socket ResourceWarning）
- 测试数不变：384

### 0.6.9（2026-12-13 · 发版工具链打磨 + 评测回放扩充）

- **发版脚本六项优化**（v0.6.8 发版复盘落地）：`--bump` 顺带同步 README 双语徽章
  （version/tests 四处手工改易漏）；基线数字改 runner 实测（`def test_` 静态计数会被
  重名覆盖，与 runner 实测差 3）；status 模块行数表整块生成（描述映射固化，根治手工
  搬运链式编辑事故）；测试全绿指纹缓存（tag/push 复用上次全绿结果，代码指纹或版本
  变了才重跑，`--force-tests` 强制）；`--push` merge 显式 `--no-ff`（main 每版本一个
  merge 节点）；`Ran tests?` 正则兼容单数
- **评测回放扩充**：`--replay` 报告分离到 `last_report.replay.json`（不再覆盖 32 题
  真实 API 报告）；fixture 只在任务判定通过时落盘（失败录制的回放也永远 FAIL）；
  离线 fixtures 1 → 7 题（t002/t003/t004/t005/t011/t013，覆盖 tools/context/verify
  三类，回放约 2 秒跑完 7/7）
- **bump 失败回传输出尾部**：测试不绿时直接打印输出尾部，当场看到炸掉的用例
- 测试 376 → 384（发版脚本 helper 7 例 + bump 全流程 badge 验证 1 例）

### 0.6.8（2026-12-13 · 主备模型 + 评测离线回归 + 记忆防膨胀 + 中断续跑）

- **主备模型 fallbacks**（OpenClaw 对标）：主模型重试耗尽仍失败（429/5xx/402 超额/
  404/网络不通）自动按序降级到备用（各有独立重试预算），401/403/400 不降级；
  配置顶层 `fallbacks` 数组（字符串 = 同厂商另一模型 / `{provider, model}` 跨厂商 /
  `{base_url, api_key, model}` 自定义端点），厂商块内声明块级优先；请求级降级非粘性，
  恢复后自动回主模型；`/provider` 切厂商后备用重新解析
- **辅助模型摘要**：`summary_model`（写法同 fallbacks 条目）——上下文压缩摘要改走
  便宜模型，失败自动退回规则摘要；usage 缓存命中字段兼容三种端点并在 /cost 展示；
  前缀稳定性确认（system prompt / 工具 schema 顺序 / 消息不重排，自动前缀缓存可命中）
- **评测离线子集进 CI**：`evals.run --validate`（32 题规格/判定可装配自检）+
  `--record`（真实 API 跑并录制 LLM 轨迹到 `evals/fixtures/`）+ `--replay`（离线回放，
  工具真实执行、判定照常——评测编排层回归，不花钱不波动）；GitHub Actions 首个
  workflow（单测全量 + 自检 + 回放，无需 API Key）
- **记忆防膨胀**：归一化去重（换日期/空白/大小写仍认得出）+ `MEMORY_MAX_ITEMS=100`
  条数上限滚动淘汰最老 + 每日日志 30 天过期清理（启动静默执行）；
  `/memory forget <词>` 显式删除、`/memory dedupe` 手动归并
- **中断续跑**：Ctrl-C 整轮回滚到轮前（已写文件用 /undo //rewind 回退），会话落
  interrupt 事件，`/retry` 一键重跑被中断的轮次
- **发版半自动脚本** `tools/release.py`（打包 A 阶段收官）：`--check` 体检 /
  `--bump` 版本三处同步+测试+基线数字（失败回滚）/ `--tag` / `--push`（SOP 五步推送，
  推送后 ls-remote 比对远端 SHA 验证成功）；四件套文档仍由模型/人写
- .gitignore 显式忽略工具缓存（.ruff_cache/.mypy_cache/.pytest_cache）
- 测试 336 → 376（fallbacks/评测/记忆/中断 + 发版脚本 9 例）

### 0.6.7（2026-12-13 · 真机反馈五轮 · 向导定型与厂商切换交互）

- **终端单选菜单**（新增 `menu.py`）：--init 厂商/模型选择支持 ↑↓ 移动、回车确认、
  Esc 取消、直接键入序号/自定义 id；非终端自动退回编号输入；修重绘漂移
  （上移序列被换行压回）与超宽行截断
- **向导定型**：Key 改明文回显（便于确认是否粘错）；提示只报该厂商唯一环境变量名；
  **401/403 鉴权失败强制本步重输 Key**，不再带着坏 Key 跳到选模型；模型步骤改为
  「选择默认模型（该 Key 下可用）」，`（设为默认）`尾标随光标移动；删进门确认
  （已有配置直接进厂商菜单）
- **providers 落盘改为数组**（每条带 id，多厂商预留）；旧对象形式兼容读取，
  --init 更新时自动迁移
- **已配置厂商路径**：菜单标【已配置】/【已配置 · 当前生效】；选已配置厂商先问
  「直接使用旧配置？」——是则验证一次（GET /models，通过即切 provider 开始对话，
  坏 Key 给转重配出口），否则与新厂商同一套重配流程
- **Key 环境变量兑底修复**：输入 `-` 清除/留空后，验证一步真的用环境变量
  （厂商专属 env > 通用 env，值不落盘）；环境变量已配置时提示标出「已检测到」
- **`/provider` 无参交互式切换**：↑↓ 菜单选厂商——已配置拉清单选默认模型即切换
  （坏 Key 转现场重配，网络失败沿用默认模型），未配置现场配置后直接用；
  结果写用户级配置并本会话生效
- **`--config` 启动前验证配置有效性**：拉一次 GET /models——缺 Key/401/403 拒绝
  启动并给修复指引，网络类失败警告放行，本地端点免 Key，默认模型不在清单给
  /model 提示
- **长列表视口滚动**：模型菜单只渲染窗口内 8 项，光标移出窗口自动滚动
  （上下「… 还有 N 项」提示，选中项始终可见）；帧高恒定防残影（列表超高时
  旧帧残墨重影的根因修复）
- 测试 277 → 336（menu 43 例 + providers +16 + core/hooks 等同步）

### 0.6.6（2026-12-13 · 打包 A 阶段 + 模型厂商配置）

- **用户级配置查找链**：`~/.agmind/config.json`（与用户级技能同根）打底，工作区
  `config.json` 按字段覆盖，旧 `.agent/config.json` 仅在两者都缺失时回退；文件间按字段
  合并，项目只写 `model` 也能继承全局密钥；`--config` 显式路径不叠加；`/config` 显示
  本次实际读到的文件；缺 Key 报错直接引导 env / `--init` / 项目配置
- **模型厂商配置**（对齐 OpenClaw 配置过程）：内置 10 个厂商预设（**天翼AI/星辰 MaaS**
  、DeepSeek、阿里云百炼、智谱、Kimi、硅基流动、火山方舟、OpenAI、Ollama、自定义）；
  配置文件 `providers` 多厂商预留 + `provider` 选择；key 解析顺序 块 > 厂商专属环境变量
  （如 `TELEAI_API_KEY`） > 通用环境变量
- **`--init` 厂商向导**：编号选厂商 → base_url（回车取默认）→ Key（不回显，回车保留、
  `-` 清除）→ 从端点 `GET /models` 拉取真实模型清单选模型（拉取失败退回预设建议）；
  可反复运行配置多家厂商，旧厂商块保留
- **模型列表获取更新**：`agmind --list-models` 与会话内 `/model list` 实时拉取端点
  模型清单（OpenAI `data` / Ollama `models` 双格式，401 带鉴权提示）；`/provider <id>`
  会话内切换厂商（同端点沿用现有 key，跨厂商清空防拿错 key）
- **OpenClaw 风格启动临时参数**（不落盘）：`--provider/--custom-provider-id`、
  `--base-url/--custom-base-url`、`--model/--custom-model-id`、`--api-key/--custom-api-key`、
  `--compatibility/--custom-compatibility`（openai / anthropic 双协议）
- README 安装段（uv/pip Git 直装过渡渠道、信任与安全、`--yes` 风险、清华镜像）；
  发版检查单等后续项见 roadmap 打包分发计划
- 测试 242 → 277（providers 25 例 + 配置链 10 例）；真实端点冒烟：天翼AI `/models`
  拉取 6 个模型成功

### 0.6.5（2026-12-13 · 真机反馈四轮）

- 内置第三个兑底技能 **find-skills**：本地索引不够用时，按方法论查本地
  （内置 / 工作区 / 其他 Agent 项目级与用户级）→ skills.sh 检索（npx -y skills
  find，命令带 █ 横幅过滤与 Windows 执行策略四连预案）→ 汇总最多 10 条带序号
  候选表（来源/安装量/审计/适配）停下等用户选 → 只安装用户点名的那个；
  铁律「查找阶段只查找不安装」；安装前问范围：项目级（默认）/ 用户级（跨项目）；
  真实 API 冒烟两场（检索候选、引入 anthropics/skills@pdf）
- **用户级技能目录** `~/.agmind/skills/`：合成顺序 内置 < 用户级 < 工作区 <
  插件；/skills 列表标来源（内置/用户级/插件）
- TUI 修复：并行工具树结果错位（结果只回填末条、前几条只剩一个勾）→ FIFO
  对号入座；Markdown 表格升级为整块缓冲按列宽对齐渲染（单元格折行、表头加粗、
  行内样式解析），表格等结论不再读灰（DIM 只留给思考与工具过程）
- **执行期可见性**：耗时工具执行中原地转圈计时（`执行中… X.Xs`，0.2s 一帧），
  任何下一条输出先停转清行；非终端零输出
- 文档一致性清理：雷达段去重、architecture.md 基准 v0.2.0 → v0.6.4 实测刷新、
  README 双语配置表补全（auto_review / MCP 超时）、会话路径更正；
  .gitignore 补 .temp/；测试 227 → 242

### 0.6.4（2026-12-13）

- 修复实测 Bug：启动提示「可用 --resume <id> 继续」被照原样敲进聊天框后，
  消息发给模型，模型去找会话文件、连环申请 shell 权限空转（不该让模型干
  本地活）。修复：聊天框输入 --resume 就地拦截（裸 / 带 ID / 带「继续」
  尾巴 / =形态均识）切换会话，不发给模型
- 切换前二次确认：展示目标会话摘要与代价（当前会话收尾），y/n 确认
  （对齐 /rewind 惯例）；CLI 启动 agmind --resume <id> 为显式传参，
  仍直接恢复不问——两种入口行为分明
- 启动提示与 README 会话管理段同步说明入口差异；测试 226 → 227

### 0.6.3（2026-12-13）

- 输入 `/` 自动弹命令菜单（免 Tab）：带命令名 + 描述，继续输入即过滤、退格同步
  刷新，进入参数区（空格）自动收起；↑↓ 选择、Enter 采纳、Esc 关闭、Tab 手动
  补全保留；自动模式只作用于命令区，不打扰参数输入
- 子序列模糊匹配：不限首字母，`/cst` 命中 `/cost`、`/xit` 命中 `/exit`；
  前缀命中永远排最前，其余按匹配紧密度（连续段数、首字符命中）排序；
  /skill、/mcp 参数区与文件命令补全同步升级
- 修复 mypy 真跑用例全量偶发失败：根因是两次写入字节数相同（x: str → x: int
  均 75 字节），mypy 增量缓存按 (mtime, size) 快速信任路径判「未变更」，时间戳
  相同即命中陈旧缓存（utime 复现 100%）；测试写好修正文件后拨后 mtime 彻底免疫
- MCP clientInfo.version 同步 0.6.3；测试 216 → 226

### 0.6.2（2026-12-13）

- `/mcp` 斜杠命令：无参列出全部已配置服务器（连接上的带工具/提示词/资源计数，
  启动失败的带原因与○标记）；`/mcp <服务器> [任务]` 指定该服务器作为本次任务
  主力（build_mcp_prompt 展开工具清单，超 12 个截断显示总数；资源一并计入）；
  `/mcp de<Tab>` 补全服务器名（settings.json 层，description 展示 command/url）；
  未连接服务器给出失败原因而非只报错；未配置时引导 /skill mcp-setup。
  MCPManager 新增 status()（start_all 快照 started_config / start_failures）
- 输入框提示行右侧显示当前工作区路径：theme.shorten() 按显示宽度中间省略
  （保头保尾、CJK 安全）；路径封顶半行且给操作提示至少留 14 列，右端与输入框
  对齐；窄终端样板文字让位于路径信息，极窄 24 列优雅退化；不传路径保持旧行为
- MCP clientInfo.version 补同步（0.6.1 → 0.6.2）；测试 208 → 216

### 0.6.1（2026-12-12）

- 内置技能（收官巩固）：随包分发的 `agmind/builtin_skills/` 兑底方法库，
  合并顺序 内置 < 工作区 < 插件（同名可覆盖）；首批两个引导技能——
  **skill-creator**（用户想把流程/规范沉淀成技能时，模型按方法论引导：
  信息收集 → frontmatter 规范（description 写"何时用"）→ 正文骨架 →
  自检与生效告知）；**mcp-setup**（用户要接入 MCP 时，模型归一自然语言
  （url/协议/key）或用户贴的 JSON（含 Claude Code 的 mcpServers 驼峰
  格式），保留现场写入 settings.json 并告知验证与重启）
- MCP 配置兼容：`mcpServers`（驼峰）键可读（与下划线并存以下划线优先）；
  条目 `type: "sse" / "streamable-http"` 归流式 http（原先会被静默丢弃）
- 真实 API 冒烟两场景全绿：模型自主 skill_read 对应技能并按步骤产出
  正确配置/技能文件（url/Bearer/hooks 保留、frontmatter 合规）
- 测试 205 → 208

### 0.6.0（2026-12-12）

- 类型检查钩子（验证回路补完项一）：零配置特征探测注入——mypy 优先
  （mypy.ini / pyproject [tool.mypy] / setup.cfg [mypy] + 可用），pyright 次选
  （pyrightconfig.json + 命令），都无零开销；双挂载：PostToolUse 改 .py 后
  即时查被改文件（exit 1 提示回灌，与 ruff 同待遇）+ Stop 全量门禁
  （类型错误必须修才能停）；命令 1>&2 重定向——mypy 诊断走 stdout 而
  回灌只取 stderr，不重定向拦而不报
- 自动审查门禁（验证回路补完项二）：loop 内置 Stop 门禁——本会话改动
  文件数 >= auto_review_files（默认 3）且未派过 task(review) 时拦一次提醒
  复核，拦后放行防死循环；auto/on/off 三档默认 auto；派过 review 即免检
- 评测 32 题：t031 类型检查专项（mypy 门禁修复链全链路触发）、t032 自动
  审查专项（门禁拦截→真派 review→转述），全量 32/32；测试 193 → 205

### 0.5.5（2026-12-12）

- 评测扩容 23 → 30 题（质量基建二期收官，30 题目标达成）：七道新题首次携带
  生态面 fixture——t024/025 长期记忆（写入落盘、记忆纠正误导文档）、t026/027 技能
  （自主调用不可猜映射表、发版检查单强约束）、t028 MCP 全能力（stdio 服务器 +
  prompts + resources 进沙箱）、t029 项目权限 deny 墙、t030 审查子代理。
  fixture 可携带 .agmind/ 目录，与真实项目同路径同格式
- **修复 P0：项目 deny 墙在真实 loop 从未生效**（t029 首跑暴露）：policy.check
  命中项目 deny 的 Decision 未设 hard_deny / requires_approval，被 Approver
  （auto/--yes）当"无需确认"直接放行；v0.4.4 单测只测了 policy 层所以全绿。
  修复后项目 deny 为终局拒绝（升 hard_deny），并补 loop 集成层单测钉住
- 修复评测 runner：MCP 评测题结束不关 server 子进程，Windows 下临时沙箱清理
  被 Popen 仍持有的 cwd 句柄卡死直接崩；finally loop.close() +
  ignore_cleanup_errors 双保险（t028 暴露）
- 全量回归 30/30（100%）；测试 192 → 193

### 0.5.4（2026-12-12）

- 轨迹归档与回放（质量基建一期）：评测失败任务自动归档到 `evals/traces/<id>/`
  （task.json + verdict.json + sandbox 终态 + transcript.jsonl + checkpoints.jsonl，
  排除 .agmind 会话杂物；`--keep-traces` 强制全部，同 id 只留最新）；
  `python -m evals.replay` 渲染人类可读时间线（用户/模型/调用/钩子/检查点/压缩按时间戳合并），
  `--tools` 扫工具序列、`--repro` 出失败复现命令
- 评测扩容 21 → 23 题：t022 验证回路门禁专项（8 用例钉住表面修复，测试即需求，
  测试函数名钉死防偷改）；t023 子代理派工专项（三目录分区探索 + 汇总，危险配置语义判定，
  首批 task 传参错误被工具报错回灌后模型自纠）
- 全量回归 23/23（100%）：t022 两轮 9 轮实测均为“首修不全→自跑测试打脸→补修→复验绿→
  Stop 门禁放行”——主回路是模型自验证，Stop 六底未被迫出手（拦截链机制由
  v0.4.1 单测与 v0.5.3 插件 e2e 覆盖）；t023 主上下文仅 14-23k tokens（对照 t020 直读压力题）
- MCP clientInfo.version 补同步（0.5.1 → 0.5.4）；测试 176 → 192

### 0.5.3（2026-12-12）

- Plugins（三期收官）：`.agmind/plugins/<名>/` 或 `--plugin <路径>`（可重复）。
  manifest.json + 五积木：skills/ 与 commands/ 目目录（同名插件胜，团队约定覆盖个人），
  hooks / mcp_servers / permissions 内嵌 manifest（追加语义，deny 全生效）
- 坏插件跳过不拖垮启动（终端提示）；仓库内插件优先于同名 --plugin；子代理不继承插件生态面
- 真实 API 冒烟：自包含插件（技能 + MCP 服务器）拷进工作区即整体生效，模型一次选对
  skill_read 与插件 MCP 工具；测试 168 → 175

### 0.5.2（2026-12-12）

- MCP 提示词并入技能体系：服务器 prompts 与本地 SKILL.md 同一张索引、同一个
  skill_read 入口（名字 `<服务器>/<提示词>`）；提示词拉取走 prompts/get
- MCP 资源：每个资源注入零参只读工具 `mcp__<服务器>__res_<名>`，走 MCP 权限面；
  系统提示列资源索引；不在清单的 uri 报 [error]
- 能力按服务器 capabilities 探测（声明了才拉，单一能力失败不影响工具）；
  两个 fixture 补 prompts/resources；测试 164 → 168；真实 API 冒烟：模型一次选对
  skill_read 拉服务器提示词 + res 工具读 README

### 0.5.1（2026-12-12）

- MCP StreamableHTTP：mcp.py 重构三层（基类协议层共用，stdio/http 只实现传输原语）。
  配置同一格式：`{"type": "http", "url": ..., "headers": {...}}`（裸 url 自动识别）；
  每条消息一个 POST，响应 JSON/SSE 双格式解析；Mcp-Session-Id 会话自动回带；
  鉴权头遥传；服务器 404/连接失败转 [error] 不打断主循环
- 新增 stdlib http.server SSE fixture（含通知噪声与会话过期路径），单测 160 → 164；
  能力矩阵扩展 HTTP 列：协议 11 + HTTP 5 = 16/16

### 0.5.0（2026-12-12）

- MCP stdio 客户端（三期首项，生态入口）：`mcp.py` 约 290 行零依赖实现——JSON-RPC 2.0 over
  subprocess（newline 分帧）。settings.json 的 `mcp_servers` 配置服务器，握手后工具自动注册为
  `mcp__<server>__<tool>` 出现在模型工具表；调用结果走与内置工具相同的审批/截断/transcript 管线
- 防辿性：服务器崩溃/超时不打断主循环；MCP 工具默认逐次确认（外部代码），项目权限规则
  可 `mcp__demo__*` 整组放行/禁用；read_only 模式拒绝；`mcp_enabled` 一键关闭；
  子代理不接外部服务器；进程随会话终止
- 验收：接 `@modelcontextprotocol/server-filesystem`（npx），16 工具自动出现在 schema 列表、
  `read_text_file` 返回正确文本；配套零依赖 fixture 服务器覆盖七场景单测（154 → 160）；
  真实 API 冒烟中模型自主选择 calc/echo 完成任务

### 0.4.5（2026-12-12）

- `/skill <名字> [任务]`：用户指定技能执行任务（与 `/skills` 查看共存）。展开为
  “先 skill_read 再严格按步骤执行”的提示词；`/skill dep<Tab>` 补全技能名；
  未知名提示用 /skills 查看。
- 真实 API 冒烟：`/skill deploy prod` 在规范写明“禁止 prod”时，模型加载技能后
  识别目标环境并按规范原文停止部署
- 测试 151 → 154 个（命令注册/prompt 构建/补全三例）

### 0.4.4（2026-12-12）

- 项目级权限规则（二期收官项）：`.agmind/settings.json` 新增 `permissions.allow / deny`，
  条目格式 `"工具名 附加样式"`，如 `"run_shell *git push*"`（团队禁推）、`"edit_file src/**"`
  （src 下免询问）；附加样式 fnmatch 匹配路径/命令原文，只写工具名匹配全部调用。
  deny 优先于 allow；allow 只跳过逐次询问，不能越过内置硬拒绝（rm -rf）与只读模式；
  解析失败静默为空。零配置行为不变，老项目无感升级
- 测试 144 → 151 个（含 roadmap 验收原题：deny git push 即拒）

### 0.4.3（2026-12-12）

- Skills 渐进披露（团队/领域知识不用改代码）：`.agmind/skills/<名字>/SKILL.md`，
  frontmatter 写 name + description 即注册一个技能。系统提示只注入一行索引（名字+一句话描述），
  新工具 `skill_read` 按需拉正文（超大截断），不用不占一个 token；属读类无审批；`/skills` 查看。
  与文件命令分工：commands = 用户触发的模板命令（/deploy填参），skills = 模型描述驱动的方法论
- 真实 API 验收：放 "发版检查单" 技能 + 泛化任务措辞，模型自动 skill_read 恰好 1 次并
  按检查单逐条执行（双版本号同步 + 合规 commit message + 逐条汇报）
- 测试 135 → 144 个

### 0.4.2（2026-12-12）

- verifier 子代理（多代理交叉审查）：task 的 agent_type 新增 review。审查者自动获得主代理
  本会话改动文件清单（检查点记录去重后附在审查要求后），独立只读复核；提示词为对立立场
  （"假设改动有问题，努力找出来"），输出 APPROVE 或 REQUEST_CHANGES + P0/P1/P2 分级问题列表
  （带 文件:行 与理由）；白名单同 explore（禁 shell/网络/套娃）。系统提示加审查纪律：
  多文件、并发与安全敏感、修复型任务交付前用 review 复核，REQUEST_CHANGES 先修 P0/P1
- 真实 API 冒烟：修 avg 整除 bug 后派 review，审查者正确区分"原有行为 vs 回归"、
  "测试覆盖缺口 vs 代码缺陷"，核实 int→float 变化无下游调用方后 APPROVE + P2 建议
- 测试 132 → 135 个

### 0.4.1（2026-12-12）

- 默认钩子（零配置验证回路）：`config.default_hooks` 三档（auto/on/off，默认 auto）。auto 下检测到
  `tests/test_*.py` 且用户未配置钩子时，自动注入 Stop 测试钩子——模型宣布完成前跑全量测试
  （pytest 可用则 `pytest -q`，否则标准库 `unittest discover`），测试失败转 exit 2 拦截停止、
  回灌失败摘要迫使模型继续修（"改完才能走"）；有 ruff 配置且命令可用时，改写 .py 后即时 lint。
  测试命令用 `sys.executable` 子进程，避免 PATH 上的 python 与本进程环境不一致；
  用户 settings.json 里任何钩子配置都优先于默认注入
- 验证回路的端到端闭环：单测新增 Stop 拦截→回灌→模型修复→再停止的真实 subprocess 用例
- 测试 121 → 132（默认钩子 10 例 + Stop 闭环 1 例）；t007/t012 复测 PASS、成本持平

### 0.4.0（2026-12-12）

- 子代理（编排能力首项）：新工具 `task(description, agent_type)` 派只读 explore 子代理。
  白名单只有 read_file / list_files / grep / memory_read——禁 shell、禁网络、不能再派子代理，
  独立 messages 与独立 Session（落在主会话 `subagents/` 下可审计），轮数预算 15、
  摘要预算 4000 字符，不触发用户钩子、不污染主终端；白名单双保险（schema 不下发 + 执行前二次校验）
- 上下文隔离实测（t021 对照实验）：同一道 18 文件归纳题，显式派子代理后主上下文
  19.0k → 6.5k tokens（-66%）、轮数 5 → 2；子代理自身 5 轮 39k tokens 全部留在自己上下文里
- 评测集扩到 21 题：新增 t021（18 个约 96 行文件、五种错误处理风格的语义归纳，无统一关键词）；
  判定新增 `text_not_contains`（只查模型自己说的话，逐行跳过 `m01.py ~ m18.py` 这类范围陈述）；
  `--offline` 口径收紧为只跑显式标 `deterministic` 的任务，避免拿空沙箱假 FAIL
- 提示词加规模判断规则：需要读超过 5 个文件且要在文件间归纳时，先派子代理；
  实测模型默认会先用 grep 收窄再直读（总成本更低），子代理定位为长会话的上下文保护阀
- 测试 108 → 121 个

### 0.3.2（2026-12-12）

- 写后快检（验证回路）：write/edit .py 后内置 compile 语法检查，失败立即回灌
  `[verify]` 行（终端同步黄色提示），模型下一轮立即修复
- 对话轮次快照（状态隔离）：每轮开始前自动存快照（messages + 写操作水位，保留 30 份）；
  `/tree` 列出节点（时间/用户消息摘要/该轮写操作数，最新节点标 ◀ 撤销一步到此）；
  `/rewind` 序号可省（缺省撤销最近一轮），默认连文件反向重放回滚（有确认），
  `chat` 只回对话不动文件
- 钩子反馈可见化：钩子产出反馈时终端同步黄色提示，不再只在上下文里静默传递
- `/changes` 列出本会话全部写操作；启动时提示 24h 内未收尾的其它会话（--resume 可接上）
- 修复：write_file 新建文件不记检查点，导致 /undo 无法删除新建文件、回退会漏删
- 测试 100 → 108 个

### 0.3.1（2026-12-11）

- 思考链直显：推理正文浅灰流式直接显示（默认），结束收一行摘要 `✻ 思考 x.xs · N 字`；
  `/think off` 静默；超长思考（2000 字）截断提示，不刷屏
- 会话日志增量落盘：每一轮结束立即写盘（任务/动作行），强杀进程、断电最多丢当前轮；
  退出时补结果与 tokens 行
- 日志去流水账：不再搬工具结果预览（文件内容片段），同工具相邻调用合并计数
  （`read_file × 2(a.py、b.py)`），失败调用标记 ✗；只保留任务 / 动作 / 结果 / tokens
- 修复：上下文压缩摘要里批量工具调用共享同一条结果预览（改为按 tool_call_id 配对）
- 测试 94 → 98 个

### 0.3.0（2026-12-11）

- 生命周期钩子（Hooks）：PreToolUse / PostToolUse / Stop / UserPromptSubmit /
  SessionStart 五事件，退出码 2 拦截、1 提示回灌、0 静默；崩溃/超时不打断主循环，
  无配置零开销；钩子子进程强制 UTF-8 输出，Windows 下中文不再乱码
- 文件命令：`.agmind/commands/*.md` 加载为斜杠命令（frontmatter 描述 + 位置参数模板），
  团队约定不用改代码
- 会话管理：`/sessions` 列表、`agmind --resume <序号或ID>`、`/fork <序号或ID>` 分叉快照
- WebFetch 工具：`web_fetch`（标准库 urllib，HTML 剥壳，本地/内网地址硬拒绝防 SSRF），
  工具总数 10→11
- TUI：连续同工具调用合并为树形显示（`● Read × 3` + ├/└ 分支），单次保持原两行样式
- 测试 61 → 94 个

### 0.2.1（2026-12-11）

- 跨对话长期记忆：`memory_append` / `memory_read` 工具、`/memory` 命令，
  新对话自动注入 MEMORY.md 与近期会话日志；会话结束自动写每日日志
- 记忆过滤（宁缺毋滥）：闲聊/寒暄拒收、重复跳过、纯闲聊会话不落日志
- `.agmind/` 目录约定：memory / sessions / tmp 三类分目录，git 忽略；
  旧 `.agent/sessions` 兼容回退
- docs/ 文档四件套：开发状态、执行流程架构、三期能力路线图、能力雷达（优化优先级基准）
- 测试 55 → 61 个

### 0.2.0（2026-12-11）

- 自绘终端界面全套：带边框输入框、流式 Markdown、CJK 折行与悬挂缩进、
  代码块语法高亮（py/js/ts/json/bash）、折叠式思考状态、工具调用节点式渲染
- 输入框：回车发送，Ctrl/Shift+回车换行（Windows 用 `ReadConsoleInputW` 原始键事件
  区分修饰键），Tab 补全菜单，↑↓ 历史，提交后冻结为用户消息卡片
- 斜杠命令补齐：`/model` `/plan` `/auto` `/think [on|off]`
- 配置迁移到根目录 `config.json`（git 忽略），完整 17 项配置与样例同步，
  兼容旧路径 `.agent/config.json`；未知字段启动提示
- 测试 19 → 55 个，全部离线可跑

### 0.1.0（2026-12-11）

- 初始内核：Agent Loop、8 工具、三层权限沙箱、上下文压缩、会话检查点与 `/undo`

## 与生产版的差距

这份骨架刻意不做：多智能体编排（子代理为只读探索型）、LSP/tree-sitter 代码索引、
OS 级沙箱、prompt caching、辅助模型摘要。MCP 与 Plugins 已在 v0.5.x 落地
（见更新日志）。

详细文档见 [docs/](docs/)：

- [DEV-STATUS.md](DEV-STATUS.md) — 开发交接文档：当前状态、提交/发版规则、设计决策与踩坑（**新对话/协作者从这里开始**）
- [docs/status.md](docs/status.md) — 开发状态：能力盘点、模块清单、质量基线
- [docs/architecture.md](docs/architecture.md) — 当前执行流程与架构：六个平面 + 生态面、单轮流程、设计决策
- [docs/roadmap.md](docs/roadmap.md) — 里程碑与排期：三期补齐计划（对标 Claude Code 能力清单）
- [docs/radar.md](docs/radar.md) — 能力雷达：八维评分基准（2026-12-12），优化优先级依据

> AI生成
