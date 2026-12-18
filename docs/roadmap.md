# agmind 开发路线图

> 基准：v0.2.0（2026-12-11）。对标 Claude Code Agent SDK 能力清单（官方文档，一手信源），
> 分三期补齐；每期给出目标、任务、验收标准与预估工作量。
> 工作量按"1 人，业余时间开发"折算，中置信度。
> 三期收官后追加质量基建（v0.5.4/05，30 题达成）、验证回路补完（v0.6.0）
> 与收官打磨（v0.6.1 兑底引导库 / v0.6.2 可用性补位 / v0.6.3 补全体验 / v0.6.4 实测反馈修复）。

## 排期总览

```markmap
# agmind 路线图
## 一期 v0.3.0 补齐架构延伸
Hooks
文件命令
会话管理
WebFetch
## 二期 v0.4.x 编排能力
Skills
Subagents
项目级权限
## 三期 v0.5.x 生态接入
MCP stdio
MCP HTTP
Plugins
## 质量基建 v0.5.4-05
轨迹归档与回放
评测集 30 题
## 验证回路补完 v0.6.0
类型检查钩子
自动派审查
## 收官打磨 v0.6.1-04
内置技能引导库
/mcp 命令
提示行工作区路径
命令菜单自动弹出
模糊匹配补全
聊天框 --resume 拦截
```

| 期 | 版本 | 主题 | 核心交付 | 预估 |
| --- | --- | --- | --- | --- |
| 一期 | v0.3.0 | 补齐架构自然延伸 | Hooks、文件命令、/sessions、WebFetch | 约 400 行 + 测试，3–4 周 |
| 二期 | v0.4.x | 编排能力 | Subagents、Skills、项目级权限规则 | 约 700 行，4–6 周 |
| 三期 | v0.5.x | 生态接入 | MCP stdio → StreamableHTTP、Plugins | 约 800 行，4–6 周 |
| 持续 | — | 质量基建 | 30 任务评测集、轨迹回放、辅助模型摘要 | 与二期并行 |

---

## 一期：v0.3.0 —— 补齐架构的自然延伸

不动核心架构，兑现 M1 清单的欠账（stop hook），让"验证回路"从提示词约定变成机制。
跨对话记忆（用户点名需求）已提前落地（见一期第 0 项）。

### 0. 跨对话记忆（已落地，随 v0.2.x 交付）

三级记忆完整闭环：上下文内压缩（`context.compact`）→
会话快照/`--resume`（`session.py`）→ 跨对话长期记忆（新增 `memory.py`）：

- `.agmind/memory/MEMORY.md`：长期要点，模型经 `memory_append` 追加（只追加不覆盖），人工可编辑
- `.agmind/memory/sessions/YYYY-MM-DD.md`：每日会话自动日志，会话结束时确定性摘录（不调模型，复用压缩的单行摘要）
- 新对话启动时自动注入系统提示（MEMORY.md 全量 + 近 2 天日志尾部）
- `.agmind/tmp/`：agent 临时产物目录（系统提示告知模型）
- 会话目录迁至 `.agmind/sessions/`，旧 `.agent/sessions` 兼容回退
- 新工具：`memory_append` / `memory_read`；新命令：`/memory`

### 1. Hooks（✅ 已落地，随 v0.3.0 交付）

生命周期钩子，用户自定义代码在关键节点执行：

- 钩子点 5 个：`PreToolUse` / `PostToolUse` / `Stop`（答复完成前）/ `UserPromptSubmit` / `SessionStart`
- 配置：`.agmind/settings.json` 的 `hooks` 字段，命令 + 匹配器（工具名 glob）
- 模板变量：`{tool}` `{path}` `{command}` `{session}` `{cwd}`
- 语义：退出码 2 = 拦截（PreToolUse 拦调用，Stop 拦结束，原因回灌）；
  0 = 静默放行；1 = 放行 + stderr 回灌；崩溃/超时（30s）按 1 处理，绝不断主循环
- 验收已达成：PostToolUse 挂 pytest 类命令，模型改完文件自动跑、模型下一轮能看到结果
  （端到端冒烟 PASS）；无配置零开销；每次触发都落 transcript（可审计）

### 2. 文件命令（✅ 已落地，随 v0.3.0 交付）

- `.agmind/commands/*.md` 加载为斜杠命令；frontmatter 的 description + 位置参数模板
- 验收已达成：放 `deploy.md`，`/deploy staging` 展开模板进上下文；内置同名命令优先；Tab 补全列出文件命令

### 3. 会话管理 `/sessions`（✅ 已落地，随 v0.3.0 交付）

- `/sessions` 列表：时间 + 首条用户消息摘要，新→旧
- `--resume` 支持序号（列表编号）或完整 ID
- `/fork <序号或ID>`：复制快照分叉，检查点重新计数，原会话不受影响
- 验收已达成：fork 出的会话独立记账、互不污染

### 4. WebFetch 工具（✅ 已落地，随 v0.3.0 交付）

- urllib 零依赖实现；HTML 基础剝壳（script/style 剔除、标签转空白、实体解码）
- 截断：原文 400KB 上限 + 渲染后 8k 字符（复用 truncate_text）；超时 30s
- 安全边界：仅 http/https；本地/链路本地地址（127.0.0.1/localhost/169.254.169.254 等）硬拒绝，防 SSRF 探内网
- 验收已达成：外网真实抓取（httpbin HTML）验证剝壳与截断；协议/本地地址拒绝有单测覆盖
- **P2 两项已落地（2026-12-14 dev 攒批，随 v0.6.11 交付）**：① mtime/cf-mitigated——
  Cloudflare 挑战诊断（响应头 + 挑战页特征）、Last-Modified/ETag 透出、if_modified_since
  条件请求 304 短路；② 换源续传 relink——重定向标注最终地址 + 目标主机二次校验（SSRF
  闭环）、offset Range 续传（206 标注字节段/下一段 offset，忽略 Range 明确告知）

---

## 二期：v0.4.x —— 编排能力

依赖一期（Hooks 是子代理的验证手段，命令加载是 Skills 的地基）。

### 1. Subagents（约 300 行，性价比最高的"高级能力"）✅ v0.4.0

- 复用现有 `AgentLoop`：嵌套一个循环，SilentConsole、独立 messages、受限 Policy
- 新工具 `task(description, agent_type) → 摘要`；子代理默认**只读、禁 shell、禁网络**，
  防提示注入借道子代理绕过主代理审批链
- 访问全局 deny_globs；轮数预算（默认 15）独立于主循环
- **验收**：「梳理这个项目的错误处理」派子代理，主上下文只收到摘要，token 用量显著低于单代理直读
- **落地情况（实测）**：实现约 180 行（`subagent.py` 84 + 接线/测试），121 用例全绿；
  t021 对照：主上下文 19.0k → 6.5k（-66%）、轮数 5→2，子代理自身 39k tokens 留在自己上下文。
  另一发现：模型默认会先用 grep 收窄再直读（总成本更低），子代理定位为长会话的上下文保护阀，
  需要隔离时显式要求即可。

### 2. Skills（约 250 行）✅ v0.4.3

- `.agmind/skills/<name>/SKILL.md` 发现；frontmatter（name + description，缺省用目录名）
- 渐进披露：只把"名字 + 描述"注入上下文，模型用 `skill_read` 工具按需拉正文
- `/skills` 斜杠命令；与文件命令分工：commands = 用户触发的模板，skills = 模型描述驱动的方法论
- **落地实测**：放 "发版检查单" 技能，泛化任务措辞下模型自动 skill_read 恰好 1 次、
  按检查单逐条执行（双版本号同步 + 合规 commit message），正文不占系统提示

### 3. 项目级权限规则（约 100 行）✅ v0.4.4

- `.agmind/settings.json` 的 `permissions.allow / deny` 清单，团队共享
- 条目格式 `"工具名 附加样式"`（如 `"run_shell *git push*"`、`"edit_file src/**"`），
  附加样式 fnmatch 匹配路径/命令；只写工具名匹配全部调用；deny 优先于 allow
- 安全边界：allow 可跳过逐次询问但不能越过内置硬拒绝与只读模式；加载失败静默为空
- **验收原文**：项目里放 `deny: run_shell *git push*`，clone 即生效，无需改配置
  ✅ 已过（roadmap 验收原题就是单测用例 test_roadmap_acceptance_deny_git_push）

### 4. 质量基建（与上并行，持续）

- 30 个真实任务评测集（本仓库自己就是第一批任务："加一个高亮语言"这类）
  ✅ 达成 30 题（v0.5.5 二期收官：记忆×2 / 技能×2 / MCP / 权限 / 审查子代理，
  七题首携生态面 fixture，全量 30/30；过程中 t029 揪出并修复项目 deny 墙 P0）
- transcript.jsonl 轨迹回放工具，失败任务可复现 ✅ v0.5.4：失败任务自动归档
  `evals/traces/<id>/`（题目 + 判定 + 沙箱终态 + 事件流 + 检查点），
  `evals.replay` 渲染时间线（--tools 扫工具序列、--repro 出复现命令）
- 默认 lint/test 钩子模板 ✅ v0.4.1：default_hooks 三档特征检测注入（Stop 全量测试拦截
  + ruff 即时 lint），零配置可用、用户配置优先
- 压缩摘要升级：可选接辅助模型（config 开关，默认保持确定性摘要）
- 多代理交叉审查（verifier subagent）✅ v0.4.2：task 的 agent_type=review，对立立场提示词
  （APPROVE / REQUEST_CHANGES + P0-P2 分级），自动附本会话改动清单；实测审查者能区分
  "原有行为 vs 回归"、"覆盖缺口 vs 代码缺陷"，下一步可选做"高风险改动自动派审查"（现为交付纪律提示）

---

## 三期：v0.5.x —— 生态接入

### 1. MCP stdio 客户端（约 300 行）✅ v0.5.0

- JSON-RPC 2.0 over subprocess（标准库 subprocess，不破零依赖；newline 分帧）
- 握手 `initialize` → `tools/list` → 动态注册为 `mcp__<server>__<tool>`；调用走 `tools/call`
- 生命周期随会话启停；每个调用走与内置工具相同的截断/审批/transcript 管线；
  服务器崩溃/超时不打断主循环（工具组整体下线并提示）；子代理不接 MCP
- 权限：MCP 工具默认逐次确认；项目权限规则可用 `mcp__demo__*` 整组放行/禁用
  （顺手让权限规则的工具名支持 fnmatch 通配）；read_only 模式拒绝；
  config.mcp_enabled 一键关闭
- **验收达成**：接 `@modelcontextprotocol/server-filesystem`（npx），16 工具自动出现在
  schema 列表，read_text_file 调用返回正确文本；自建零依赖 fixture 服务器覆盖
  echo/calc 全协议单测；真实 API 冒烟：模型自主选择 calc/echo 两个 MCP 工具完成任务

### 2. MCP StreamableHTTP（约 200 行）✅ v0.5.1

- 鉴权（headers 透传 Bearer / 自定义头）、会话（Mcp-Session-Id 自动回带）、超时与 stdio 同套
- settings.json 的 `mcp_servers` 同一格式：`type: "http"` + `url`（或裸 url 自动识别），stdio 不变
- 传输层抽象：MCPServerBase（握手/解析/工具表）共用，stdio 与 http 只实现 _request/_notify/stop
- 响应两种都解析：application/json 单条、text/event-stream 的 SSE（忽略通知，取 id 匹配的响应）；
  服务器 404 会话失效返回 [error] 不打断主循环
- fixture：stdlib http.server 起本地 SSE 服务器（含通知噪声与 session 过期路径）；
  能力矩阵脚本扩 HTTP 列：11 协议 + 5 HTTP = 16/16；测试 160 → 164

### 4. Plugins（约 300 行）✅ v0.5.3

- 打包格式：skills + commands 目录 + hooks + MCP server + permissions 内嵌 manifest 清单
- 仓库内 `.agmind/plugins/<名>/` 始终扫描；`--plugin <路径>`（可重复）挂任意目录，
  同名仓内优先
- 合并语义：同名技能/命令插件胜（团队覆盖个人）；hooks/mcp_servers/permissions 追加
  （deny 全生效，policy 层语义不变）；坏插件跳过不拖垮启动
- **验收达成**：自包含插件目录（技能 + MCP 服务器）拷进工作区即整体生效——
  真实 API 冒烟模型一次选对 skill_read 与插件 MCP 工具；测试 168 → 175

---

## 四期：v0.6.0 —— 验证回路补完 ✅ 已交付（2026-12-12）

与规划一致交付，追加一处实现期修正：mypy 诊断走 stdout 而钩子回灌只取
stderr，命令必须 1>&2 重定向（否则拦而不报）——t029 同源教训的输出流版：
机制正确 ≠ 管道正确。

### 1. 类型检查钩子 ✅

- detect_type_check_hooks 特征探测：mypy（mypy.ini / pyproject [tool.mypy] /
  setup.cfg [mypy] + 可用）优先，pyright（pyrightconfig.json + 命令）次选，
  都无零开销；用户配置钩子时 auto 档不注入
- 双挂载：PostToolUse 即时单文件（exit 1 提示，ruff 同待遇）+ Stop 全量
  门禁（|| exit 2）；30s 超时按提示放行不误拦

### 2. 高风险改动自动派审查 ✅

- loop 内置 Stop 门禁：改动 >= auto_review_files（默认 3，可配）且未派过
  task(review) → 拦一次回灌提醒，拦后放行防死循环；on 档阈值视为 1；
  默认 auto；派过 review 即免检（t032 轨迹实证：拦截→真派 review（APPROVE）
  →转述）

### 3. 配套交付 ✅

- 评测 32 题：t031 类型检查专项 + t032 自动审查专项，全量 32/32；
  t027 复测 8→10 轮（门禁预期影响非回归）
- 单测 193 → 205；雷达验证回路 8.5 → 9.0（两项失分清零）

---

## 设计决策（已定稿，实现前不再讨论）

1. **WebSearch 走可配置端点**（SearXNG / 天翼搜索），未配置则该工具不注册——与本地推理同一待遇，不引入 Python 依赖
   **【2026-12-15 修订】**：落地时改为「零 key 通用」——默认引擎 bing（cn.bing.com HTML 解析，无 key）开箱可用，
   searxng / custom 为可选可配置引擎（custom = url 模板 + 字段映射，适配任意私有端点含天翼类），
   注册条件改为「默认注册、enabled=false 显式关闭」（与 web_fetch 同待遇）；仍零第三方依赖
2. **子代理权限收窄**：默认只读 + 禁 shell + 禁网络
   **【2026-12-15 修订】**：新增 research 类型例外——本地读类 + web_search + web_fetch，
   仍只读/禁 shell/禁套娃；联网是知情选择（接受注入→URL 携带数据外带的窗口，
   子会话 subagents/ 全量可审计）；explore/review 禁网络不变；web_search 受
   websearch.enabled 门控，关闭时 research 自动退化为本地只读
3. **目录约定**：`.agmind/`（项目）+ `~/.agmind/`（用户）两层合并，项目级覆盖用户级；与 AGENTS.md 构成三层记忆
4. **MCP 先 stdio 后 HTTP**：本地子进程天然可审计

## 版本节奏约定

- 每个 issue 独立分支合并到 dev；小步提交，Conventional Commits
- 每期结束：版本号 + tag + 跑全量测试 + docs/ 三个文件同步更新 + **能力雷达复评（docs/radar.md）**
- 一项能力"完成"的定义：代码 + 测试 + docs 更新 + 真实任务里用过一次
- 优先级裁定依据：能力雷达短板排序（当前为 生态接入 2 分 > 验证回路/状态隔离 7 分 > 其余六维 8-8.5），
  新需求插入时以雷达分数为衡量，打磨性优化让位补短板

## 里程碑（含历史）

| 版本 | 日期 | 内容 |
| --- | --- | --- |
| v0.1.0 | 2026-12-11 | 初始内核：Loop / 8 工具 / 权限沙箱 / 压缩 / 检查点 |
| v0.2.0 | 2026-12-11 | 自绘 TUI 全套 + 键位语义 + 配置体系 |
| v0.2.1 | 2026-12-11 | 跨对话长期记忆（MEMORY.md/每日日志/自动注入/闲聊过滤）+ docs 三件套 |
| v0.3.0 | 2026-12-11 | 一期：Hooks / 文件命令 / /sessions 与 /fork / WebFetch / 工具树形合并 |
| v0.3.1 | 2026-12-11 | 思考链直显、会话日志增量落盘（强杀不丢）、日志去流水账、真实终端修复 |
| v0.3.2 | 2026-12-12 | 弱项强化：写后快检、对话轮次快照 /tree /rewind（默认连文件回滚）、钩子反馈可见化、新文件检查点修复 |
| v0.4.0 | 2026-12-12 | 二期首项：Subagents（只读子代理 + task 工具 + 上下文隔离实测）；评测集 21 题（t021） |
| v0.4.1 | 2026-12-12 | 默认钩子零配置验证回路（Stop 测试拦截 + ruff 即时 lint，auto/on/off） |
| v0.4.2 | 2026-12-12 | verifier 子代理交叉审查（task agent_type=review，改动清单自动注入，APPROVE/REQUEST_CHANGES） |
| v0.4.3 | 2026-12-12 | Skills 渐进披露（skills.py + skill_read 工具 + /skills 命令） |
| v0.4.4 | 2026-12-12 | 项目级权限规则（settings.json permissions.allow/deny）；二期收官——编排能力四项全部落地 |
| v0.4.5 | 2026-12-12 | /skill 命令（用户指定技能执行）+ 技能名 Tab 补全 |
| v0.5.0 | 2026-12-12 | MCP stdio 客户端（握手/tools/list 动态注册/tools/call；真实社区 server 验证兼容） |
| v0.5.1 | 2026-12-12 | MCP StreamableHTTP（SSE 解析、会话回带、鉴权头透传）；传输层抽象重构 |
| v0.5.2 | 2026-12-12 | MCP 资源与提示词（服务器 prompts 并入 skill_read 统一入口，resources 变零参只读工具） |
| v0.5.3 | 2026-12-12 | Plugins（manifest + 五积木，--plugin 可重复）；三期收官——生态接入 2.0 → 7.5 |
| v0.5.4 | 2026-12-12 | 质量基建一期：轨迹归档与回放（evals/traces + evals.replay）；评测扩容 21→23 题（t022 验证回路门禁专项、t023 子代理派工专项），全量 23/23 |
| v0.5.5 | 2026-12-12 | 质量基建二期收官：30 题达成（记忆/技能/MCP/权限/审查子代理七题首携生态面 fixture），全量 30/30；修复项目 deny 墙 P0（t029 发现）与 runner MCP 子进程清理（t028 发现） |
| v0.6.0 | 2026-12-12 | 四期验证回路补完：类型检查钩子（mypy/pyright 双挂载）+ auto-review 门禁（默认 auto，拦一次防死循环）；评测 32 题全量 32/32；雷达验证回路 8.5 → 9.0 |
| v0.6.1 | 2026-12-12 | 收官巩固：内置技能兑底库（skill-creator 技能创建引导 + mcp-setup 接入引导）；MCP 配置兼容 mcpServers 驼峰与 sse/streamable-http；真实 API 冒烟两场景；测试 208 |
| v0.6.2 | 2026-12-13 | 可用性补位：/mcp 斜杠命令（列服务器 + 指定服务器执行 + Tab 补全）；输入框提示行右侧工作区路径（中间省略）；测试 208 → 216 |
| v0.6.3 | 2026-12-13 | 补全体验：输入 / 自动弹命令菜单 + 子序列模糊匹配（前缀优先）；修复 mypy 真跑用例全量偶发失败（陈旧缓存命中，拨后 mtime）；测试 216 → 226 |
| v0.6.4 | 2026-12-13 | 实测反馈修复：聊天框 --resume 就地拦截（不再发给模型瞎忙）+ 切换前二次确认；CLI 启动参数直接恢复；测试 226 → 227 |
| v0.6.5 | 2026-12-13 | 真机反馈四轮：内置 find-skills（skills.sh 检索/评估/适配引入；Top10 序号候选表、铁律只查找不安装、项目级/用户级安装范围）；用户级技能目录 ~/.agmind/skills（内置 < 用户级 < 工作区 < 插件，/skills 标来源）；TUI 工具树并行结果 FIFO 修复 + Markdown 表格列对齐渲染（结论不读灰）+ 执行期转圈计时；真实 API 冒烟两场；测试 227 → 242 |
| v0.6.6 | 2026-12-13 | 打包 A 阶段 + 模型厂商配置：用户级配置查找链（--init + 任意目录可启动）；10 厂商预设（天翼AI/DeepSeek/百炼/智谱/Kimi/硅基流动/火山方舟/OpenAI/Ollama/自定义）+ providers 多厂商预留 + provider 选择；--init 厂商向导（选厂商 → 填 Key → /models 拉真实清单选模型）；--list-models 与 /model list；OpenClaw 风格临时参数（--provider/--custom-* 家族）；README 安装/信任段中英双版；真实端点冒烟：天翼AI /models 拉取 6 模型；测试 242 → 277 |
| v0.6.7 | 2026-12-13 | 真机反馈五轮：终端单选菜单 menu.py（↑↓/回车/Esc/键入序号 + 视口滚动 + 帧高恒定防残影）；向导定型（Key 明文回显、401/403 本步重输、默认模型尾标随光标、providers 落盘数组化、删进门确认）；已配置厂商三路径（直接用验证/重配覆盖/坏 Key 退出）；Key 环境变量兑底修复（-/留空验证真用 env、值不落盘、提示标「已检测到」）；/provider 无参交互切换（未配置现场配置后直接用，已配置选默认模型即切换）；--config 启动前验证配置有效性（缺 Key/401 拒绝启动，网络失败放行）；测试 277 → 336 |
| v0.6.8 | 2026-12-13 | 主备模型 fallbacks（429/5xx/402/404/网络不通按序降级，401/403/400 不降级，三形态配置，请求级非粘性）+ 辅助模型摘要（summary_model 压缩走便宜模型，失败退规则摘要，缓存命中统计进 /cost）+ 评测离线回归（--validate/--record/--replay + GitHub Actions 首个 workflow，无需 API Key）+ 记忆防膨胀（归一化去重/100 条滚动淘汰/日志 30 天清理//memory forget|dedupe）+ 中断续跑（Ctrl-C 回滚到轮前 + /retry）+ 发版半自动脚本 tools/release.py（打包 A 阶段收官）；测试 336 → 376 |
| v0.6.9 | 2026-12-13 | 发版工具链打磨（v0.6.8 复盘六项：--bump 顺带同步双语徽章、基线数字改 runner 实测、status 行数表整块生成、测试全绿指纹缓存 + --force-tests、--push merge --no-ff、Ran tests? 单数正则；另 bump 失败回传输出尾部）+ 评测回放扩充（--replay 报告分离 last_report.replay.json、fixture 只在任务通过时落盘、离线 fixtures 1→7 题 tools/context/verify 回放 7/7）；测试 376 → 384 |
| v0.6.10 | 2026-12-13 | CI 修复：Linux 上 DefaultStopHookLoopTests 假 LLM 脚本耗尽（pyc 秒级 mtime + size 失效检查的陷阱——假 LLM 毫秒级循环内同秒同长度改写，第二次 Stop discover 读陈旧 pyc 仍失败被再拦；CI 快机器稳定复现，Windows 慢启动跨秒一直全绿）；用例注入 PYTHONDONTWRITEBYTECODE=1 隔离 + FakeLLM 耗尽可诊断报错 + HTTPServer 补 server_close()；测试数不变 384 |
| v0.6.11 | 2026-12-15 | web_fetch 健壮性：cf-mitigated 挑战诊断（响应头 + 挑战页 body 特征，可读文案替代裸 HTTPError）+ mtime 条件请求（Last-Modified/ETag 透出、if_modified_since、304 短路）+ 换源续传 relink（重定向标注最终地址 + SafeRedirect 拒绝公开站→本地地址，SSRF 闭环；offset Range 续传，206 标注字节段/下一段 offset，忽略 Range 明确告知）；测试 384 → 392 |
| v0.6.12 | 2026-12-16 | WebSearch 生态闭环：三引擎 web_search（bing 默认 keyless HTML 解析 / searxng JSON / custom 模板+字段映射）+ gated 门控 + research 联网调研子代理（独立轮数 25、防注入提示词、不猜 URL 纪律）+ 编排容错与验证（抓取去重/回灌统计/耗尽兑底/无来源告警）+ 固定底部状态栏（DECSTBM 滚动区、有界擦除、退出原位清理）；生态接入雷达 7.5 → 9.0；测试 392 → 427 |
| v0.6.13 | 2026-12-16 | 厂商配置 A 批：/model status 链路体检（厂商/端点/主模型/Key 来源/备用链/分工模型/首包延迟/连通性/缓存年龄一屏，llm 客户端埋点）；模型清单缓存（~/.agmind/models-cache.json，24h 新鲜期 + --refresh 强拉 + 失败退回旧缓存、无缓存退预设建议，合并去重大小写不敏感）；审查模型分工（review_model，review 子代理独立客户端、不可用回落主模型——主/便宜/审查三模型分工齐备）；测试 427 → 446 |
| v0.6.14 | 2026-12-16 | 厂商配置 B 批：anthropic-messages 协议适配层（llm.py 双协议分层：/v1/messages + x-api-key、system 顶层化、max_tokens 8192、tool_calls ↔ tool_use/tool_result 双向转换、SSE 事件归一同形；compatibility 配置链贯通 fallbacks/summary/review——混合协议备用链；anthropic 预设入列末位、/provider 切换自动换协议；CLI 放开 --compatibility anthropic、status/config 显示协议）；测试 446 → 467（本地假 /v1/messages 端到端全覆盖，真 key 冒烟待补） |
| v0.6.15 | 2026-12-17 | 真机反馈修复：满屏启动状态栏救援（光标被顶到滚动区外时输入框压栏截断、回车复活但丢两行提示——enable 前用 GetConsoleScreenBufferInfo 查光标可见行，区外拉回区内末行滚一行；真机 A/B 探针 + 用户复测通过；附带坑入档：ctypes.wintypes 部分版本 COORD 私有化、探针须先 enable_vt）+ anthropic 预设前移第 3 位（ollama 9→10、custom 10→11）+ --init 用例改按预设 id 选（不绑序号）；测试 467 → 470 |
| v0.7.0 | 2026-12-17 | 发行基建：发行名定稿 codemist（三轮相似名被拦后全量 norm 预检落定；命令名仍 miniagent）+ pyproject 元数据补齐（PEP 639/classifiers/urls）+ 发版流水线 release.yml 五轮磨合成型（tag 触发 → 单测门禁 → TestPyPI 演练 → Trusted Publishing 上 PyPI → GitHub Release 挂产物）；PyPI B 阶段首发上架；测试数不变 470 |
| v0.8.0 | 2026-12-17 | 全量改名 agmind（agent+mind）：发行名/仓库（Sogrey/agmind）/模块/命令/数据目录（~/.agmind）五位一体；改名前全变体冲突检查（本体+连字符+下划线 simple 全 404，minicode 被占/nanocode 撞 nano-code 提前排除）；旧 ~/.mini-agent 与 ~/.miniagent 保留只读回退；Trusted Publishing 双站重配；测试 470 全绿（全量替换回归） |
| v0.8.1 | 2026-12-17 | 品牌定稿与安装渠道：官方文案（标题 Agmind / Slogan "Agent mind for your codebase." / 读音词源 / 前身说明）落地 README 双版开篇；pyproject 元数据换装（英文 description，readme 指向 README.en.md——PyPI 页展示英文长描述，keywords 加 agmind）；安装段切 PyPI 正式渠道（pip/uv + 清华镜像，Git 直装降开发渠道）；roadmap B 阶段收官；测试数不变 470（纯品牌/文档版） |
| v0.8.2 | 2026-12-17 | 稳定性修复 + 版本单一来源：状态栏几何哨兵三路兜底（每键哨兵重布/spinner 0.2s 心跳自愈/审批光标守卫——治终端窗口缩放后 DECSTBM 失步导致状态栏被挤出屏幕）+ pyproject dynamic 化（version 从 __version__ 取，发版两处制）；测试 470 → 475 |
| v0.9.0 | 2026-12-17 | 可写子代理 + worktree 并行 + diff 着色视图（改名收官后首个大特性）：task 新增 write 角色与 parallel 数组（每任务一份 git worktree 副本、线程池并发、副本串建防 git 争锁）；新工具 merge_worktree（逐文件检查点合并、git diff 冲突判定对 autocrlf 鲁棒、冲突不自动 rebase、合并需用户确认）；非 git 工作区降级串行只读；edit/write 后彩色 diff 视图（+绿/-红/@@青，meta 仅进展示层零膨胀）与 \`\`\`diff 围栏着色；测试 475 → 509；雷达状态与隔离 8.5 → 9.0、终端交互 8.5 → 9.0 |

## 开发计划：模型厂商配置后续（OpenClaw 对标，2026-12-13 入档）

> 背景：v0.6.6 已落地厂商预设、多厂商预留、Key 解析链、--init 向导、模型清单拉取与
> OpenClaw 风格临时参数（参考 OpenClaw 配置过程，未照抄）。以下是对照 OpenClaw 能力面
> 后梳理的后续演进项，按需排期，不承诺版本：

- [x] **主备模型 fallbacks**（2026-12-13 落地，待随 v0.6.8 发版；OpenClaw agents.defaults.model.primary + fallbacks）：
      每个请求从主模型起试，重试耗尽仍失败（429/5xx/402 超额/404/网络不通）自动按序切
      备用（各有独立重试预算），401/403/400 不降级；配置顶层 fallbacks 数组（字符串 =
      同厂商另一模型 / {provider, model} 跨厂商 / {base_url, api_key, model} 自定义端点），
      厂商块内声明块级优先；REPL 启动横幅 + 切换通知，/provider 切厂商后备用重新解析
- [x] **worktree 并行**（2026-12-13 设计定稿，2026-12-17 v0.9.0 落地）：write 可写子代理
      + task 的 parallel 数组参数（每任务一份 git worktree 隔离副本，非 git 工作区降级串行只读），
      子代理完成后主代理审查 diff 再用 merge_worktree 逐个合并（逐文件检查点可 /undo，冲突以
      「主代理审查合并」为策略而非自动 rebase——git diff 判定基线后改动，不自动应用）；
      权限边界：副本内沙箱 + run_shell 可跑测试但高危拒批 + 禁网络禁套娃，合并动作需用户审批。
- [x] **anthropic 协议兼容**（v0.6.14，待发版）：--compatibility 增加 anthropic-messages
      适配层——/v1/messages + x-api-key + anthropic-version，system 顶层化，
      工具 schema 与 tool_use/tool_result 双向转换，SSE 事件归一（text/thinking/
      input_json_delta → 内部同形事件），max_tokens 默认 8192；anthropic 预设入列
      （末位，不打乱既有菜单序号），/provider 切换自动换协议，fallbacks/summary/review
      条目可声明协议（混合协议备用链）；离线用本地假 /v1/messages 全覆盖，真 key 冒烟待补
- [x] **模型元数据**（2026-12-18 落地，v0.10.0 攒批）：每模型 contextWindow / maxTokens /
      reasoning 开关 / 多模态输入 / 可选价目。数据源定稿：**内置表只收高置信经典规格（不收价格，
      时效性太强）+ config.model_meta 配置声明主渠道**（字段级覆盖、精确键 + 前缀* 通配、
      配置轨内部通配打底精确覆盖）；端点探测不做（OpenAI 兼容端点普遍不返回规格）；
      溯源标注内置/配置/未收录。消费：上下文预算自动推导（仅未显式配置时，只收缩不扩张，
      keep_recent 联动 clamp，/model 与 /provider 切换后重推）、/cost 按价估算（价目只认配置声明）、
      /model status 元数据与来源一屏可见
- [x] **模型别名与多模型分工**（2026-12-13 起，2026-12-16 补全）：辅助模型摘要
      `summary_model` + 主备模型 + 审查模型 `review_model`（v0.6.13，review 子代理
      独立客户端，不可用回落主模型）——主/便宜/审查三模型分工齐备；上下文压缩摘要
      可配 summary_model（写法同 fallbacks 条目），摘要失败自动退回规则摘要；usage
      缓存命中字段兼容三种端点并在 /cost 展示；system prompt / 工具 schema 顺序 /
      消息前缀已确认稳定，自动前缀缓存可直接命中
- [x] **/model status 命令**（v0.6.13，待发版）：当前 primary/fallback、连通性、
      最近一次调用延迟一屏可见（对齐 OpenClaw 的验证习惯：改完配置必看 status）；
      附 Key 来源（只报变量名）、摘要/审查模型分工、清单缓存年龄与最近错误
- [x] **模型清单缓存与刷新**（v0.6.13，待发版）：/models 结果落盘
      （~/.agmind/models-cache.json，24h 新鲜期、条目上限 20），
      --list-models --refresh 强拉；网络失败退回旧缓存，无缓存退预设建议；
      预设建议与端点真实清单合并去重并标注预设补充项
- [x] **向导 TUI 化**（2026-12-13 真机反馈修复）：--init 厂商/模型菜单支持 ↑↓ 单选
      （`agmind/menu.py`：原地重绘、回车确认、Esc 取消、可直接键入序号/自定义 id，
      非终端自动退回编号输入）——对齐 OpenClaw onboard 体验；
      第二轮反馈修复：重绘漂移（上移序列混进换行）、超宽行截断防折行、
      「已配置 · 回车沿用旧值」标注、环境变量名直出、选已配置厂商提示更新覆盖语义；
      第三轮反馈（向导定型）：Key 明文回显（弃 getpass）、环境变量提示只报该厂商
      唯一变量名、401/403 鉴权失败强制本步重输 Key（ProviderError 带 code）、
      模型步骤改为「选择默认模型（该 Key 下可用）」+（设为默认）尾标随光标移动；
      第四轮反馈：providers 落盘改为数组（每条带 id，多厂商预留、provider 单选生效，
      旧对象形式兼容读取并在 --init 更新时自动迁移）；
      第五轮反馈：选已配置厂商先问「直接使用旧配置」——是 → 验证一次（不改文件，
      通过即切 provider 开始对话，失败给转重配出口）；否 → 与新厂商同一套重配流程；
      第五轮收尾：删除进门确认（配置已存在时的「[y]继续/[n]退出」与「直接使用旧
      配置」确认重复）——已有配置直接进厂商菜单，坏文件只警告按空配置继续；
      第六轮反馈：- 清除/留空 Key 后验证一步真的用环境变量（专属 env > 通用 env，
      环境变量值不落盘），环境变量已配置时提示标出「已检测到」；
      第七轮反馈：/provider 无参改交互式切换（↑↓ 菜单）——已配置选默认模型即切换
      （坏 Key 转现场重配，网络失败沿用默认模型），未配置现场配置后直接用，
      结果写用户级配置并本会话生效；向导主段与 --init 抽成共用函数；
      第八轮反馈：--config 显式指定时开对话前先验证配置（GET /models）——
      缺 Key/401/403 拒绝启动给修复指引，网络失败警告放行，本地端点免 Key；
      第九轮反馈：长列表视口滚动（max_view，只渲染窗口内项、光标移出即滚动、
      上下「… 还有 N 项」提示、选中项始终可见）+ 帧高恒定防残影（上下提示行
      恒定占位，滚动瞬间高度变化不会越界覆盖上方旧内容）
- [x] **--auth-choice 兼容**（2026-12-18 落地，v0.10.0 攒批）：接收并忽略 OpenClaw 的
      `--auth-choice custom-api-key`（argparse SUPPRESS，不进 help），脚本可直接复用
- [x] **配置导入**（2026-12-18 落地，v0.10.0 攒批，**按公开文档口径实现、待真实样例校验**）：
      `agmind --import-openclaw [路径]` 从 openclaw.json 一键转换——models.providers 的
      baseUrl/apiKey/api/models 字段映射（anthropic-messages → anthropic 协议）；模型
      规格（contextWindow/maxTokens/reasoning/多模态/cost）进 config.model_meta（与预算
      自适应联动）；providerAuthEnvVars 环境变量探测；默认模型取 agents.defaults.model.primary；
      JSON5 容忍解析（注释/尾逗号/单引号，零依赖扫描器）；合并写入用户级配置
      （同 id 覆盖、写前备份 .bak）；别名映射不支持已提示

## 待办：打包分发（发行名已定 agmind，2026-12-17 表单实测登记成功）

> 背景（2026-12-13 讨论）：打包骨架已可用（wheel 实测生成，入口 + 内置技能均打进包），
> 阻塞项原为**包名待定**（发布名与命令名，急不得）；以下为各路渠道所需的配置与资料清单。
> 2026-12-13 更新：A 阶段配置链、--init 厂商向导与安装段已完成，随 v0.6.6 发布。
> 2026-12-17 更新：**发行名定稿 `agmind`（命令名保持 `agmind`）**，
> 正式站 pending publisher 已登记（agmind / Sogrey / agmind / release.yml / pypi）；
> pyproject 元数据与 release.yml 已同步，B 阶段随时可启动。

### 命名史（三轮被拦战史，2026-12-17 全量反推 + 表单实测）

| 名字 | PyPI | 结果 |
| --- | --- | --- |
| `agmind` | 已占用（v0.0.28，Flask 服务框架，2023-09 后沉寂无转手可能） | 排除 |
| `agmind` / `agmind-cli` / `agentlite` | API 均 404「空闲」 | **全部被拒**（too similar） |
| `agmind` | API 404 + norm 零碰撞 | **定稿，表单实测登记成功** |

> **踩坑结晶（比文档严得多的实际规则）**：PyPI 相似名拦截 = 候选名去掉 `-_.`
> 分隔符（norm 归一化）后与任何现有项目 norm 等价即拒——`agmind` 撞
> `agmind`、`agmind-cli` 撞 `agmind-cli`（带杠形态存在但 API 查重会漏）、
> `agentlite` 撞 `agent-lite`（同理）。**/pypi/X/json 404 ≠ 可注册**；
> 可靠预检 = 下载全量 simple index（~50MB，96 万项目名）本地 norm 比对，
> 脚本见 .temp/pypi_name_check.py 思路；最终以 pending publisher 表单实测为准（项目名可预占）。
> 次要参考规则（warehouse 源码中另有提及）：与现有名仅末位数字不同、仅 
> 拼写纠错距离极近（cruntime vs cruntime）等也拒；候选避数字结尾更稳。

`agmind` 语义：code（编程）+ mist（轻雾），贴合「零依赖、轻量如雾的命令行
编程智能体」，读感近 Mistral；仓库/模块/命令仍全叫 agmind，PyPI 门牌独用 agmind
（pip install agmind → agmind 命令，README 需明写对应关系）。

### A. 最小可分发（不依赖任何账号，命名定稿即可做）

- [x] 配置查找链补齐（原**阻塞项**）：用户级 `~/.agmind/config.json`（与用户级技能同根，
      兼容文档早期写法 `~/.agmind/`）；优先级 环境变量 > 工作区 `config.json` > 用户级 >
      旧 `.agent/config.json` 回退；文件间按字段合并（项目只写 model 也能继承全局 key），
      `--config` 显式路径不叠加；`--init` 交互写用户级配置，缺 key 报错直接引导 env / --init
- [x] 发版半自动脚本（2026-12-13，用户选型方案 A：脚本管机械步，四件套文档仍由模型/人写；
      不检测 CI 部署结果）：`tools/release.py --check`（只读体检：分支/工作区/版本三处
      一致/与远端分叉/测试）→ `--bump X.Y.Z`（三处同步 + 全量测试 + 打印基线数字，失败回滚）
      → `--tag X.Y.Z`（前置检查：发版提交完成/测试绿/工作区干净）→ `--push X.Y.Z`
      （SOP 五步推送，每步失败即停，最后 git ls-remote 比对远端 SHA 验证推送成功）；
      pytest 换成 unittest discover（项目测试框架），wheel 构建与 sha256 留 B 阶段上架时补；
      v0.6.8 发版复盘六项优化（2026-12-13）：--bump 顺带同步 README 双语徽章、
      基线数字改 runner 实测（静态计数被重名覆盖会偏）、status 模块行数表整块生成
      （描述映射固化，根治手工搬运）、测试全绿指纹缓存（tag/push 复用，--force-tests
      强制重跑）、--push merge 显式 --no-ff
- [x] README 增「安装」段：`uv tool install git+https://github.com/Sogrey/agmind`
      （过渡渠道，零账号成本）+ 权限模型/密钥只在本地/无遥测的信任说明 +
      `--yes` 自动批准风险提示（中英文双版）
- [x] 墙内安装文档：清华 PyPI 镜像一行命令（已并入 README 安装段）

### B. 正式上架 PyPI（主路径）——✅ 已完成（v0.7.0 codemist 首发 / v0.8.0 agmind 转正，2026-12-17）

- [x] 注册 PyPI 账号 + 仓库 Trusted Publishing（OIDC，仓库不存 token）；
      同步注册 TestPyPI 做发布演练（双站均以 agmind / Sogrey / agmind / release.yml
      登记；2FA、Environments、TESTPYPI_READY 全配齐）
- [x] 元数据补齐（2026-12-17）：`name = "agmind"`、`readme = "README.en.md"`
      （PyPI 长描述英文版）、`license = "MIT"` + `license-files`（PEP 639，
      setuptools>=77）/ classifiers / `[project.urls]` / keywords（首位 agmind）
- [ ] 版本号单一来源：`dynamic = ["version"]` 从 `agmind/__init__.py` 取，
      终结 pyproject 与 `__init__.py` 双处 bump。**与 release.py 三处同步逻辑一起改**
      （单独改会让 --check 的一致性检查失效），随下个发版窗口实施
- [x] `.github/workflows/release.yml`：tag v* 触发 → 单测门禁 → build(wheel+sdist)
      → TestPyPI → PyPI → GitHub Release 挂产物 + sha256（五坑磨合成型，全部带 yml 注释）
- [x] TestPyPI 完整演练（uvx --index-url 真装 wheel 验证 --help/--version 入口，
      v0.7.0 与 v0.8.0 各完成一轮）
- [x] 抢名字：codemist（2026-12-17 凌晨）、agmind（2026-12-17 晚）当日登记当日发布
      （均在发布前完成全变体冲突检查；minicode/nanocode 提前排除）

### C. 扩大覆盖（PyPI 稳定后再做）

- [ ] 三平台单文件二进制（PyInstaller；Windows 未签名 exe 易误报，先只挂 GitHub Release）
- [ ] npm 包装（`npx agmind` 下载二进制；postinstall + 平台矩阵维护成本高，缓做）
- [ ] Scoop manifest / Winget（Windows 包管理体验）
- [ ] Docker：**不做**（TUI + 改本地仓库场景不适合容器化）

### 决策已定与待定

- 命名：**已定稿（2026-12-17 表单实测登记成功）——发行名 `agmind`，命令名保持
      `agmind`**。前史：agmind / agmind-cli / agentlite 三轮被 PyPI 相似名
      拦截（实际规则比文档严：norm 归一化等价即拒，详见命名史），最终 agmind 全量
      验证零碰撞 + 表单实测通过；正式站 pending publisher 已登记（environment pypi）。
      TestPyPI 侧待配同款（environment testpypi）
- 首发版本号：倾向 0.7.0（延续 minor 节奏；骨架定位下承诺 1.0 语义稳定为时过早），
      待定（随 B 阶段启动时一并定）

> AI生成
