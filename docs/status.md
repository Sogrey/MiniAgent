# agmind 开发状态

> 基准版本：**v0.10.0（开发完成待发版）**（2026-12-18，模型元数据 + OpenClaw 一键迁移）
> 代码规模：实现 ~10,600 行 + 测试 ~7,200 行 + 评测/工具 ~1,000 行 / 32 题任务，零第三方依赖，543 个离线用例全绿
> 本文记录"现在在哪"，当前执行流程见 [architecture.md](architecture.md)，
> 下一步去哪见 [roadmap.md](roadmap.md)，能力短板基准见 [radar.md](radar.md)。

## 总体定位

零依赖的命令行编程智能体骨架：把「Agent 编程」的内核（Loop、工具 ACI、上下文工程、
权限沙箱、会话检查点、生命周期钩子、长期记忆）摊开在约 7,000 行标准库代码里，
用来理解、教学与二次开发。不是产品；模型可随意换任意 OpenAI 兼容端点（天翼 MaaS / DeepSeek / Qwen / Ollama / vLLM）。

## 能力雷达（八维，2026-12-18 复评 · v0.10.0）

> 10 分制，对标 Claude Code 同维度能力（9-9.5 分档）。每个大版本（0.x.0）发布后复评一次；
> 历次变化与复评记录见 [radar.md](radar.md)，当前基准数据如下：
> v0.4.x 编排能力补齐（子代理 / 默认钩子 + verifier / Skills）→ v0.5.x 生态接入 2.0 → 7.5
> （MCP stdio + HTTP + 资源/提示词、Plugins）→ v0.5.4 质量基建 +0.5 → v0.6.0 验证回路 8.5 → 9.0
> （类型检查钩子 + auto-review 门禁）→ v0.6.12 生态接入 9.0 → v0.9.0 状态与隔离与终端交互双 9.0
> （可写子代理 + worktree 并行 + diff 着色）→ **v0.10.0 上下文路由 8.5 → 9.0（模型元数据 + 预算自适应）**。

```
维度          得分   对标   已达标                              失分点
────────────────────────────────────────────────────────────────────────────
上下文路由     9.0    9.5   已读追踪/截断/单元压缩/记忆注入/子代理分治/辅助模型摘要/模型元数据预算自适应(v0.10.0)  prompt caching 未实现、无对照实验
工具暴露       9.0    9.5   15 内置+MCP 动态注册（tools/prompts/resources）/三层权限+项目级规则  未暴露图片类结果给模型
验证回路       9.0    9.0   5 钩子/默认测试钩子/verifier 交叉审查/类型检查钩子/auto-review 门禁  审查门禁仅拦一次（防死循环的代价）
状态与隔离     9.0    9.5   检查点/undo/轮次快照/rewind/fork/switch/子代理隔离/中断续跑+/retry/write 子代理 worktree 沙箱+并行+merge(v0.9.0)  无容器/VM 级隔离（沙箱依赖 git worktree + 路径策略）
记忆系统       8.0    8.0   三级记忆闭环/增量落盘/读写过滤/归并去重/滚动遗忘(v0.6.8)  无语义级归并（需模型）、无访问频率统计
终端交互       9.0    9.0   自绘 TUI 全套/思考直显/工具树形合并/write+edit 彩色 diff 视图(v0.9.0)  无图片类内容展示
质量基建       9.0    9.0   543 单测 + 32 题评测集 + 轨迹回放 + 离线回放子集进 CI(v0.6.9)  生态面依赖真实任务长期观测、无对照实验跑批
生态接入       9.0    9.5   web_fetch/web_search(三引擎)/Skills/MCP/Plugins/research 子代理  检索结果深验证靠提示词纪律（无自动事实核查）
────────────────────────────────────────────────────────────────────────────
```

**结论（优化优先级的依据）**：

1. **验证回路 9.0 追平对标**：测试门禁、交叉审查、类型检查钩子、auto-review 门禁全部机制化，
   t031/t032 评测实证门禁链路。
2. **生态接入 9.0**（v0.6.12 由 7.5 上调）：MCP（stdio+HTTP × tools/prompts/resources）、Skills、Plugins
    全部落地并实测，WebSearch 已随 v0.6.12 交付（八维全部 ≥8，详见 docs/radar.md）。
3. 子代理落地后，上下文路由 / 工具暴露 / 状态隔离进入 8.5-9.0 档；「默认不派工」不是缺陷——
    实测里模型自选 grep 收窄的总成本更低，子代理定位为长会话的「上下文保护阀」；
    v0.9.0 write/parallel 角色突破只读边界后，并行开发任务成为首类有副作用的子代理。
4. 其余维度 8-8.5 已均衡；维护性打磨优先级低于补短板。

### 评分方法（复评时沿用）

- 每维 10 分制，以 Claude Code 同维度公开能力为 9-9.5 分锚点
- 评分只认**已落地并验证**的能力（代码 + 测试 + docs + 真实任务用过）；
  roadmap 上的不算分
- 复评时机：每个 0.x.0 版本发布后；重大能力（Subagents / MCP）落地单独补评

## 能力盘点（按"任务编排四件事"框架）

| 层级 | 强度 | 现状 |
| --- | --- | --- |
| 上下文路由 | **强** | read_file 已读追踪（edit 强制先读）、grep/list 防整仓读入、工具输出头尾截断（60%/40%，12k 上限）、按不可切分单元压缩（保任务头＋最近窗口）、AGENTS.md 项目约定注入、**跨对话记忆注入（MEMORY.md + 近 2 天会话日志）** |
| 工具暴露 | **强** | 13 内置工具 + JSON Schema（memory×2 / web_fetch / task / skill_read）；**MCP stdio 动态注册**（`mcp__<server>__<tool>`，settings.json mcp_servers，真实社区 server 验证）；三层权限 deny > ask > allow + **项目级规则**（settings.json permissions，"工具名 样式"支持通配，deny 优先、allow 不越硬拒绝与只读），硬拒绝（rm -rf / 密钥文件）、高风险逐次确认、会话级"总是允许"、deny_globs、路径沙箱、重复调用熔断；MCP 工具默认逐次确认 |
| 验证回路 | **强** | **Hooks**：5 生命周期钩子（PreToolUse 2 拦截 / PostToolUse 1 回灌 / Stop 2 拦截停止）；**写后快检**（py/json/toml）；**默认钩子**（tests/ 存在时注入 Stop 全量测试拦截、ruff 配置时即时 lint）；**verifier 子代理**（review：对立立场交叉审查，自动附改动清单，APPROVE/REQUEST_CHANGES + P0-P2） |
| 状态与隔离 | **中+** | 写前检查点 + `/undo`、`--resume` 恢复、**`/sessions` 列表 + `/fork` 分叉**、**轮次快照 `/tree` `/rewind`（默认对话+文件回退，chat 仅对话）**、`/changes`、`--plan` 只读模式、max_turns 与重复熔断兜底、**只读子代理（独立 messages/独立 Session/白名单工具/禁套娃）**；无 worktree 并行、无中断续跑 |

## 记忆系统（三级）

| 级别 | 范围 | 实现 |
| --- | --- | --- |
| 短期 | 当前上下文窗口内 | `context.compact`：token 超预算自动压缩，保任务头 + 最近窗口 |
| 中期 | 单次会话跨轮次 | `session.py`：messages 快照 + `--resume` + 检查点 `/undo` + **轮次快照 `/tree` `/rewind`（默认对话+文件回退，chat 仅对话）** |
| **长期** | **跨对话、跨进程** | `memory.py`：`.agmind/memory/MEMORY.md`（模型追加长期要点：决策、踩坑、用户习惯、收益）+ 每日会话日志 + 新对话启动自动注入 |

**过滤策略（宁缺吣滥，防记忆膨胀）**：

- `memory_append` 有两道门：闲聊/寒暄直接拒收；重复内容跳过；工具描述明确告知"临时状态、闲聊、代码里一眼能看出的事实、敏感信息不要记"
- 会话日志只记关键信息（任务 / 动作 / 结果 / tokens）：不搬工具结果预览，
  同工具相邻调用合并计数（`read_file × 2(a.py、b.py)`），失败调用标记 ✗，
  纯闲聊会话/轮次整体舍弃
- 写入时机：每轮结束立即迫盘（`SessionLog.log_turn`）——强杀、断电最多丢当前轮；
  退出时 `close()` 补结果与 tokens 行
- 注入上限：MEMORY.md 8k、近期日志 4k 字符，超出取尾保新

目录约定（项目根，git 忽略）：`.agmind/memory/`（长期记忆与日志）、`sessions/`（会话数据）、`tmp/`（agent 临时产物）；旧 `.agent/sessions` 兼容回退。

## 模块与行数（v0.9.0 实测）

```
agmind/
  cli.py         1429 行  命令行与 REPL、斜杠命令分发、--init 厂商向导、/provider 交互切换、/model status、/cost 计价、OpenClaw 导入入口
  tools.py       1025 行  15 个工具 + JSON Schema + 按配置门控（gated）
  loop.py        777 行  Agent Loop、系统提示词、审批、钩子接入、Stop 门禁、中断续跑   ← 编排心脏
  editor.py      713 行  输入框（边框、原始键事件、补全、历史、软折行）
  mcp.py         646 行  MCP 客户端（stdio + StreamableHTTP、动态注册、生命周期）
  tui.py         569 行  终端输出层（banner、工具树形合并、思考直显、执行期转圈、footer、状态栏、diff 着色视图）
  llm.py         559 行  双协议模型客户端（OpenAI Chat Completions / Anthropic Messages，SSE / tool_calls / 主备 fallbacks）
  subagent.py    543 行  子代理（explore/review/research/write 四角色、白名单工具、轮数预算、审查模型分工、worktree 并行编排）
  config.py      504 行  配置加载（用户级/工作区按字段合并 + 厂商解析 + 模型元数据预算推导）
  openclaw.py    368 行  OpenClaw 迁移（openclaw.json JSON5 解析 → providers/model_meta/默认模型一键导入用户级配置）
  providers.py   442 行  厂商预设、多厂商配置合并、模型清单缓存与 /models 清单拉取
  memory.py      384 行  跨对话长期记忆（MEMORY.md + 每日日志 + 归并遗忘）
  session.py     355 行  JSONL 事件日志、快照、检查点、列表/fork
  hooks.py       318 行  生命周期钩子（5 事件、退出码语义、零开销）
  policy.py      307 行  权限决策、路径沙箱、项目级规则、危险命令分级
  menu.py        289 行  终端单选菜单（↑↓/回车/Esc/键入序号/视口滚动；非终端退回编号输入）
  worktree.py    271 行  git worktree 隔离：可写子代理沙箱、副本改动收集、冲突判定与合并、清理
  plugins.py     270 行  插件（manifest + 五积木聚合：commands/skills/hooks/mcp/权限）
  theme.py       261 行  颜色、CJK 宽字符、折行、路径中间省略
  markdown.py    250 行  流式 Markdown 渲染
  context.py     241 行  token 估算、截断、压缩（含辅助模型摘要底稿）、协议清理
  websearch.py   231 行  网页搜索引擎层（bing HTML 解析 / searxng JSON / custom 模板+字段映射，零 key 默认可用）
  modelmeta.py   212 行  模型元数据（经典规格内置表 + config.model_meta 字段级覆盖、族前缀、溯源）
  commands.py    193 行  斜杠命令表与补全（子序列模糊匹配）
  commands.py    193 行  斜杠命令表与补全（子序列模糊匹配）
  skills.py      153 行  技能渐进披露（内置兑底库 + 用户级 + 工作区索引 + skill_read）
  highlight.py   139 行  代码块语法高亮（py/js/ts/json/bash/diff，diff 为行级语义着色）
  filecommands.py 93 行  .agmind/commands 文件命令加载
  __init__.py      7 行  包入口（版本号单一来源之一）
  __main__.py      7 行  python -m agmind 入口
  builtin_skills/         随包内置技能（find-skills / skill-creator / mcp-setup，工作区/插件同名可覆盖）
```

测试（runner 实测）：`test_core.py` 139 / `test_tui.py` 72 / `test_providers.py` 58 /
`test_menu.py` 43 / `test_hooks.py` 37 / `test_evals.py` 24 / `test_phase1.py` 24 /
`test_websearch.py` 23 / `test_parallel.py` 22（worktree 专项）/ `test_anthropic.py` 20 /
`test_fallbacks.py` 20 / `test_modelmeta.py` 18（新，模型元数据专项）/
`test_openclaw.py` 16（新，OpenClaw 导入专项）/ `test_release.py` 17 /
`test_editor_screen.py` 10，共 543 用例。

## 已交付（按版本）

**v0.10.0（2026-12-18 · 开发完成待发版 · 模型元数据 + OpenClaw 一键迁移）**

- **modelmeta.py（新模块）**：双层数据源——内置表只收高置信经典规格（窗口/最大输出/
  推理/多模态，不含价格：时效性太强）；config.model_meta 主渠道（精确键 + `前缀*` 通配，
  字段级覆盖内置表，配置轨内部通配打底精确覆盖）；解析带 source 溯源
  （builtin / builtin-prefix / config / config-prefix / unknown）
- **上下文预算自动推导**（config.apply_model_meta）：用户未显式配置 context_budget_tokens
  且模型窗口已知 → budget = min(96k, 窗口*85%)，floor 16k，只收缩不扩张；未显式
  keep_recent 时联动 clamp 到 budget*40%；未知模型保持 96000；/model 与 /provider 切换
  后重推（显式配置时不动）；/config 展示标注（自动推导）
- **/cost 计价**（_usage_cost_line）：价目只认配置声明（cost_in/cost_out 美元/1M tokens），
  有价算 ≈$x.xxxx（缓存折扣未计入），无价给配置指引；内置表刻意不收价防误导
- **/model status 扩展**：元数据行（窗口/最大输出/推理/多模态/价目 + 来源标注·内置验证
  日期）+ 预算行（数值 + 自动推导/显式/默认）；config.example.json 补 model_meta 样例
  并移除显式 budget/keep_recent（照抄样例曾会使自动推导失效）
- **OpenClaw 一键迁移**（openclaw.py 新模块，**按公开文档口径实现、待真实样例校验**）：
  `agmind --import-openclaw [路径]`（默认 ~/.openclaw/openclaw.json）——JSON5 容忍解析
  （注释/尾逗号/单引号，零依赖扫描器，字符串内容不误伤）；models.providers →
  providers 数组（api: openai-completions/anthropic-messages → compatibility），模型规格
  进 model_meta（与预算自适应联动）、cost>0 按 OpenRouter 口径导入并提示核对单位；
  providerAuthEnvVars 环境变量探测；primary 设默认模型；合并写入用户级配置
  （同 id 导入覆盖、其他字段保留、写前备份 .bak、坏原配置不阻塞）；`--auth-choice`
  接收并忽略（兼容 OpenClaw 脚本复用）
- 测试 509 → 543（解析优先级/通配合并/预算三态与联动/展示面计价 18 例；
  JSON5/字段映射/env 探测/合并保留/备份/坏配置兑底 16 例）

**v0.9.0（2026-12-17 · 可写子代理 + worktree 并行 + diff 着色视图）**

- **write 可写子代理**：`task(agent_type="write")` 在 git worktree 隔离副本里跑开发
  任务——白名单开写类 + run_shell（改文件、跑测试自验），沙箱锁在副本、主工作区零风险；
  禁网络、禁套娃；高危命令子代理内直接拒批（无人值守不挂起；Approver 注入 _null_input）
- **task parallel 并行派工**：`task(parallel=[{description}, …])`（上限 subagent_parallel_max_jobs=4）
  每任务一份副本、线程池并发（PARALLEL_WORKERS=3；副本串行创建避免 git 争锁，
  建副本失败整批回滚）；非 git 工作区自动降级串行只读（头部明标，不静默换行为）
- **merge_worktree 工具**：主代理审查 diff 后 apply（逐文件主会话检查点，/undo 可回滚
  合并；需用户确认）或 discard；冲突判定用 `git diff --quiet HEAD -- <rel>`（对 autocrlf
  鲁棒——Windows 真机首跑抓到字节比对假冲突随即修复）；冲突不自动 rebase，列出由主代理
  手工处理，冲突时副本保留可重试；合并后副本+分支自动清理
- **diff 着色视图**：edit_file / write_file 执行后终端即时展示彩色统一 diff（difflib
  标准库计算）：`+`绿 / `-`红 / `@@`青 / 文件头加粗，挂在工具树节点下（水槽前缀），
  缓冲已冲刷时孤立打印不丢；diff 走 meta → loop 可选钩子 tool_diff（与 tool_exec 同款
  getattr 模式），进模型上下文的工具正文不变（零膨胀）；行数（40）与宽度双护栏；
  \`\`\`diff 围栏经 highlight 新家族同步着色
- 工具集 14 → 15（merge_worktree）；循环系统提示词补 parallel/merge 使用纪律；
  config 新增 subagent_write_max_turns（20）/ subagent_parallel_max_jobs（4）
- 测试 475 → 509（test_parallel.py 22 例：is_parallel_ready 四态/副本生命周期/改动收集分类/
  合并应用与 undo/冲突三态/delete 语义/单任务与并行端到端/沙箱边界/降级/超限校验；
  diff 着色 12 例：行级样式与别名/markdown 围栏/工具树挂载与顺序/批量配对/截断护栏/
  meta 不进上下文/无钩子兼容）

**v0.8.2（2026-12-17 · 稳定性修复 + 版本单一来源：状态栏几何哨兵）**

- **输入框/状态栏偶现消失修复**（真机反馈）：终端窗口几何变化（WT Ctrl+滚轮
  字体缩放/拖拽/最大化还原改行数）后 DECSTBM 滚动区失步，内容写到真实底行、
  状态栏被挤出屏幕，长 turn 期间无人修复。自愈型三路兜底：① StatusBar.redraw
  （editor 每键路径）附几何哨兵，尺寸变化即完整重布；② tool_exec 转圈线程
  每 0.2s check_geometry——长 turn 中 200ms 内自愈；③ Approver.ask 的 input()
  前 Console.guard_region() 光标守卫（v0.6.15 检查下沉为 rescue_cursor 公共方法）
- **版本单一来源 dynamic 化**（B 阶段收官）：pyproject 静态 version 删除，改
  [tool.setuptools.dynamic] 从 agmind/__version__ 取；tools/release.py 三处制
  → 两处制（fixture 与断言同步适配），终结历史三处漏改事故
- 测试 470 → 475（几何哨兵/光标守卫专项 5 例：变化触发完整重布 1;23r→1;29r、
  稳定不重布、check_geometry 布尔语义、守卫区外拉回/区内零输出）

**v0.8.1（2026-12-17 · 品牌定稿与安装渠道：PyPI 页面换装）**

- **官方文案落地**：标题 Agmind、Slogan「Agent mind for your codebase.」、
  读音 /ˈæɡmaɪnd/ + 词源 ag(agent)+mind、前身 MiniAgent 说明块——README 双版开篇；
  英文长描述采用官方文案（renamed successor of MiniAgent…）
- **pyproject 元数据换装**：description 英文定稿；readme 指向 README.en.md
  （PyPI 长描述页英文版，GitHub 落地页仍中文版）；keywords 首位 agmind；
  本版发布后 PyPI 页焕新
- **安装段切正式渠道**：pip / uv tool install agmind + 清华镜像；
  Git 直装降开发渠道备注；roadmap B 阶段清单收官（仅剩 dynamic 单一版本源）
- 测试数不变 470（纯品牌/文档/元数据版，无代码变更）

**v0.8.0（2026-12-17 · 全量改名 agmind：发行名/仓库/模块/命令/数据目录五位一体）**

- **品牌统一 `agmind`**（agent + mind，智能体的心智）：v0.7.0 的 codemist /
  miniagent / .mini-agent 三体不一致引发困惑，全量统一后 pip 包名、GitHub 仓库
  （Sogrey/agmind，旧地址 301 保留）、模块目录、CLI 命令、数据目录全部同名
- **改名安全验证**：候选名全变体冲突检查（本体+连字符+下划线 simple URL
  全 404）——minicode 已被他人占用（2025 加密工具）、nanocode 撞 nano-code、
  agmind 全变体零碰撞；第二候选批（nanocoding/smolcode/codewisp 等 17 名
  备查）留档以防后续改名需求
- **兼容策略**：旧 `~/.mini-agent/`、`~/.miniagent/` 在 config 查找链保留只读
  回退，用户未迁数据不断档；工作区 `.agmind/`（skills/commands/plugins/
  settings）与 `~/.agmind/`（config/skills/models-cache）为正统位置
- **全量替换范围**：源码 44 处 + 测试 180 处 + 文档 66 处 + builtin_skills
  全文案 + release.yml（产物 glob/uvx/DEV-NOTES）+ pyproject（name/scripts/
  urls/packages）+ tests.yml；Trusted Publishing 双站以 agmind 重配
- **踩坑（机械替换教训）**：① 0.7.0 历史段落被替换成自指错乱（mini-agent
  → agmind 后「agmind 撞 agmind」），历史记录须手工恢复史实；②
  USER_CONFIG 旧回退常量被一并替换失去兼容意义，须显式恢复为旧目录字面量；
  ③ 路径宽度敏感用例（shorten 中间省略）随字符串变长短翻车，须适配
- **PyPI 上的 codemist 项目**：保留作历史发行（v0.7.0），不再更新；agmind
  是正统后续
- 测试数不变 470（全量替换后回归全绿）

**v0.7.0（2026-12-17 · 发行基建：PyPI 上架——发行名 codemist 定稿 + 发版流水线）**

- **发行名定稿 `codemist`**（PyPI 门牌，命令名当时仍为 `miniagent`）：三轮相似名被拦
  （mini-agent / miniagent-cli / agentlite，实际规则 = norm 归一化等价即拒，
  详见 roadmap 命名史）后，全量 simple index（96 万项目名）本地 norm 比对预检
  + 表单实测零碰撞落定；正式站与 TestPyPI 双站 Trusted Publishing 已登记
  （codemist / Sogrey / MiniAgent 仓库当时名称 / release.yml）；
  五轮流水线磨合成型（SHA256SUMS 移出发布目录、/simple/ 端点、uvx --from、
  pypi 显式 needs、skip-existing）；v0.8.0 起发行名改为 agmind（见上）
- **pyproject 元数据补齐**：readme / license = "MIT"（PEP 639 + license-files）/
  classifiers ×10 / [project.urls] ×4 / keywords；构建 requires setuptools >= 77
- **发版流水线 release.yml**：tag v* 触发 → 470 单测门禁 → wheel + sdist
  （含 tag 与产物版本一致性断言）→ TestPyPI 演练（uvx 真装；TESTPYPI_READY
  控开关）→ PyPI 正式（OIDC，零 token）→ GitHub Release 挂产物 + SHA256SUMS；
  仓库 Environments（pypi / testpypi）与 TESTPYPI_READY 变量已配，流水线就绪
- 测试数不变 470（本版纯基建，无新增用例）；本版为 PyPI 首发上架版

**v0.6.15（2026-12-17 · 真机反馈修复：满屏启动状态栏救援 + anthropic 预设前移）**

- **满屏启动状态栏救援**（真机修复）：屏幕已满时启动，光标被顶到滚动区外的
  状态行，原位恢复把输入框画到状态栏上、区外换行不滚屏、框体叠印同一行；
  空回车后 erase 按帧内相对高度回跳，恰把上方 /help 与 resume 提示两行擦掉。
  修复：StatusBar.enable 用 GetConsoleScreenBufferInfo 直查光标可见行
  （结构体自带定义，部分 Python 版本 ctypes.wintypes 把 COORD 收成私有名），
  落在区外（≥ 终端行数）就不做 DECRC 原位恢复，改拉到区内最后一行行首 +
  LF 滚一行；查不到维持原路径。不用 DSR（回包走 stdin 会与按键竞争）。
  真机 A/B 探针（conhost + VT）验证：旧序列压栏 / 新序列存活；用户真机复测通过
- **anthropic 预设前移第 3 位**：teleai / deepseek 之后（Claude 属常用选型，
  沉末尾不好找），其后序号整体后移一位（ollama 9 → 10、custom 10 → 11）；
  同步 README 中英预设表与 config.example.json
- **测试防回归**：--init 用例改按预设 id 选厂商，不绑定菜单序号
- 测试 467 → 470（状态栏专项 3 例：救援 / 正常原位恢复 / 查询退路）

**v0.6.14（2026-12-16 · 厂商配置 B 批：anthropic-messages 协议适配层）**

- **llm.py 双协议分层**：请求构造（/chat/completions vs /v1/messages）、传输头
  （Bearer vs x-api-key + anthropic-version）、响应解析、SSE 归一（Anthropic 的
  message_start / content_block_* / message_delta 事件流归一成与 OpenAI 同形的
  text / reasoning / tool_call_delta / done 事件，loop 与编辑器无感知）；
  tool_calls ↔ tool_use/tool_result 双向转换（arguments JSON ↔ input 对象），
  tool 结果以 [error] 开头自动标 is_error；连续同角色消息合并（Anthropic 交替要求）；
  system 顶层化；max_tokens 默认 8192（模型元数据落地后按模型覆盖）
- **compatibility 配置链贯通**：Config 新增 compatibility（openai/anthropic，
  顶层显式优先，厂商块/预设声明打底）；anthropic 预设（列表末位）自带声明；
  /provider 切换自动换协议；fallbacks / summary_model / review_model 条目解析带协议
  （条目声明 > 厂商声明 > 当前协议）——**备用链支持混合协议**；fetch_models 按协议
  换鉴权头（Anthropic GET /v1/models 同样可拉清单）
- **CLI**：--compatibility 放开 anthropic；/model status 与 /config 显示协议
- 测试 446 → 467（anthropic 专项 20 例：转换纯函数 / 本地假 /v1/messages 端到端
  非流式与 SSE / 配置链；预设序号回归 1 例）；anthropic 预设刻意放列表末位，
  保住 1=teleai 2=deepseek 的既有用户习惯

**v0.6.13（2026-12-16 · 厂商配置后续 A 批：/model status + 模型清单缓存 + 审查模型分工）**

- **/model status**：一屏看链路——厂商/端点/主模型/Key 来源（只报变量名不露值）/
  备用链/摘要模型/审查模型/最近一次首包延迟（llm 客户端埋点，含最近错误）/连通性
  探测（GET /models 计时，顺带刷新缓存）/清单缓存年龄
- **模型清单缓存**：`~/.agmind/models-cache.json`（跨项目共享，24h 新鲜期，
  条目上限 20）；`--list-models` 与 `/model list` 默认命中缓存不再联网，
  `--list-models --refresh` / `/model list --refresh` 强拉；网络失败退回旧缓存并
  标注失败原因，无缓存时退回厂商预设建议并标注「未经端点验证」；预设建议与端点
  真实清单合并去重（大小写不敏感，预设补充项显式标注）
- **审查模型分工**：`review_model`（写法同 `summary_model` / fallbacks 条目）——
  review 子代理改走独立客户端，未配置则跟随主模型；审查模型调用失败自动回落主模型
  （fallback 通知进状态栏提示），审查这一步不因选型失败而缺席
- 测试 427 → 446（新增缓存落盘/复用/TTL/失败退回/坏文件免疫/条目上限、状态视图、
  审查模型解析与子代理接线、大小写去重）

**v0.6.12（2026-12-16 · WebSearch 生态闭环 + research 子代理 + 固定底部状态栏）**

- **web_search（零 key 通用）**：三引擎——bing（默认，cn.bing.com HTML 解析，真实页面
  结构校验）、searxng（JSON API + 可选 X-API-Key，403 给「formats 未含 json」可读诊断）、
  custom（url 模板 {q} + JSON 字段映射，适配任意私有检索端点）；config.websearch 配置，
  enabled=false 不下发工具，用户级/工作区按子键合并
- **research 子代理（第三类角色）**：本地读类 + web_search + web_fetch；独立轮数预算
  （subagent_research_max_turns 默认 25）；提示词防注入边界 + 调研纪律（不猜 URL、
  剩 4 轮必收尾标「未确认」）；task 的 prompt 参数别名兼容；真机两轮验证闭环
- **编排容错与验证**：同 URL 抓取去重（404 再抓拦、成功复抓返回提示）；回灌头部带
  搜索/抓取统计；轮数耗尽兜底带最近动作轨迹；结论无来源自动附「验证不通过」告警
- **固定底部状态栏**：DECSTBM 滚动区预留最后一行；对话/思考计时/统计都在其上方；
  有界擦除（按键零波及）；退出原位清理（擦框 → 再见 → 抹栏 → 复位，光标停「再见」
  下一行）；三轮真机修复闭环（吞框 / 光标归位 / 残影 / 退出语义）
- 测试 392 → 427；生态接入雷达 7.5 → 9.0（八维全部 ≥8）

**v0.6.11（2026-12-15 · web_fetch 健壮性）**

- **mtime / cf-mitigated**：HTTPError 识别 Cloudflare 人机挑战（cf-mitigated 头 + 挑战页
  body 特征）给可读诊断；Last-Modified/ETag 透出，if_modified_since 条件请求 304 短路
- **换源 / 续传**：重定向自动跟随并标注最终地址，目标主机二次校验（公开站点 302 到
  本地地址一律拒绝，SSRF 闭环）；offset 参数 Range 续传，206 标注字节段与下一段 offset，
  服务器忽略 Range 明确告知
- 测试 384 → 392

**v0.6.10（2026-12-13 · CI 修复）**

- **修 Linux CI 上 DefaultStopHookLoopTests 假 LLM 脚本耗尽**：pyc 失效检查只用秒级
  mtime + size——用例内毫秒级循环里 edit_file 同秒改写且长度不变时，第二次 Stop 钩子
  discover 读陈旧 pyc 仍失败被再拦，FakeLLM 越界 IndexError；CI 快机器稳定复现，
  Windows 慢启动跨秒一直全绿（本地盲区）。用例注入 PYTHONDONTWRITEBYTECODE=1 隔离
- 两处 FakeLLM 耗尽改为带步数与最后消息的 AssertionError（可诊断）
- test_phase1 HTTPServer 补 server_close()（消 ResourceWarning 噪音）
- 测试数不变：384

**v0.6.9（2026-12-13 · 发版工具链打磨 + 评测回放扩充）**

- **发版脚本六项优化**（v0.6.8 复盘）：--bump 顺带同步 README 双语徽章；基线数字改
  runner 实测（静态计数被重名覆盖差 3）；status 行数表整块生成（描述映射固化）；
  测试全绿指纹缓存（tag/push 复用，指纹/版本变了才重跑，--force-tests 强制）；
  --push merge 显式 --no-ff；Ran tests? 单数正则；bump 失败回传输出尾部
- **评测回放扩充**：--replay 报告分离 last_report.replay.json；fixture 只在任务通过时
  落盘；离线 fixtures 1 → 7 题（tools/context/verify，回放 7/7 约 2 秒）
- 测试 376 → 384

**v0.6.8（2026-12-13 · 主备模型 + 评测离线回归 + 记忆防膨胀 + 中断续跑）**

- **主备模型 fallbacks**：429/5xx/402/404/网络不通自动按序降级（401/403/400 不降级），
  配置顶层/厂商块 fallbacks（字符串/跨厂商/自定义端点三形态），请求级非粘性；
  `/provider` 切厂商后备用重新解析
- **辅助模型摘要**：summary_model 压缩走便宜模型（失败退规则摘要），缓存命中统计进 /cost
- **评测离线回归**：--validate 自检 + --record 录制 LLM 轨迹 + --replay 离线回放
  （工具真实执行），GitHub Actions 离线回归（单测 + 自检 + 回放）
- **记忆防膨胀**：归一化去重 + 100 条滚动淘汰 + 日志 30 天清理 + /memory forget|dedupe
- **中断续跑**：Ctrl-C 回滚到轮前 + /retry 重跑
- **发版半自动脚本 tools/release.py**：check/bump/tag/push 四段，推送后 ls-remote 验证远端 SHA
- 测试 336 → 376

**v0.6.7（2026-12-13 · 真机反馈五轮）**

- **终端单选菜单**（新 `menu.py`）：↑↓ 移动、回车确认、Esc 取消、键入序号/自定义 id；
  非终端退回编号输入；修重绘漂移与超宽截断
- **向导定型**：Key 明文回显；环境变量提示只报该厂商唯一变量名；401/403 强制本步重输；
  模型步骤「选择默认模型（该 Key 下可用）」+（设为默认）尾标；删进门确认
- **providers 数组化**：落盘每条带 id，多厂商预留；旧对象形式兼容读取、--init 自动迁移
- **已配置厂商路径**：菜单标【已配置】/【当前生效】；先问「直接使用旧配置？」验证一次
  即切 provider（坏 Key 转重配出口），否则同套重配流程
- **Key 环境变量兑底修复**：-/留空后验证真的用环境变量（值不落盘）；提示标「已检测到」
- **/provider 无参交互切换**：已配置选默认模型即切换（坏 Key 转重配、网络失败沿用默认），
  未配置现场配置后直接用；写用户级配置并本会话生效
- **--config 启动验证**：缺 Key/401/403 拒绝启动给修复指引；网络失败警告放行；本地免 Key
- **长列表视口滚动**：模型菜单 max_view=8，光标始终可见、上下「… 还有 N 项」提示；
  帧高恒定防残影（列表超高滚动残墨重影的根因修复）
- 测试 277 → 336（menu 43 例新增，providers 25 → 41）

**v0.6.6（2026-12-13 · 打包 A 阶段 + 模型厂商配置）**

- **用户级配置查找链**：`~/.agmind/config.json` 打底（与用户级技能同根，兼容
  `~/.agmind/` 旧写法），工作区 `config.json` 按字段覆盖，旧 `.agent/config.json`
  仅在两者都缺失时回退；`--config` 显式路径不叠加；`/config` 显示实际读取的文件；
  缺 Key 报错引导 env / `--init` / 项目配置
- **模型厂商配置**（对齐 OpenClaw 配置过程）：`agmind/providers.py` 10 个预设
  （天翼AI/星辰 MaaS、DeepSeek、阿里云百炼、智谱、Kimi、硅基流动、火山方舟、OpenAI、
  Ollama、自定义）；配置 `providers` 多厂商预留 + `provider` 选择；key 解析
  块 > 厂商专属环境变量 > 通用环境变量；顶层显式字段优先于厂商块（老配置无感）
- **`--init` 厂商向导**：编号选厂商 → base_url 回车取默认 → Key 不回显（回车保留、
  `-` 清除）→ `GET /models` 拉真实模型清单选模型（失败退回预设建议）；
  反复运行配置多家厂商、旧块保留；更新已有文件二次确认
- **模型清单获取更新**：`--list-models` 与 `/model list`（OpenAI `data` / Ollama `models`
  双格式，401 带鉴权提示，去重排序）；`/provider <id>` 会话内切换厂商
  （同端点沿用现有 key，跨厂商清空防拿错 key）
- **OpenClaw 风格临时参数**：`--provider/--custom-provider-id`、`--base-url/--custom-base-url`、
  `--model/--custom-model-id`、`--api-key/--custom-api-key`、`--compatibility`
  （仅 openai，anthropic 路线图预留）
- README 安装/信任段（uv/pip Git 直装、无遥测说明、`--yes` 风险、清华镜像）中英双版；
  厂商后续演进（fallbacks/模型元数据//model status 等）入 roadmap 开发计划
- 测试 242 → 277（providers 25 例：预设/解析合并/拉取鉴权/CLI 参数/--init 向导五场景）；
  真实端点冒烟：天翼AI `/models` 拉取 6 个模型成功

**v0.1.0（2026-12-11）**
- Agent Loop：流式输出 → tool_calls → 执行 → 回灌 → 循环
- 8 工具：read/write/edit/list/grep/shell/todo_write/todo_read
- 三层权限与路径沙箱；上下文估算与压缩；JSONL 会话与检查点 `/undo`

**v0.2.0（2026-12-11）**
- 自绘 TUI 全套：边框输入框、流式 Markdown、CJK 折行悬挂缩进、
  代码语法高亮、折叠式思考状态（`/think` 切换）、工具调用节点式渲染
- 键位语义：回车发送、Ctrl/Shift+回车换行（Windows 走 `ReadConsoleInputW`
  原始键事件区分修饰键）、Tab 补全菜单、↑↓ 历史
- 斜杠命令 11 条；配置迁移根目录 `config.json`（git 忽略），17 项配置与样例同步

**v0.3.0（2026-12-11）**

- Hooks：5 生命周期钩子（PreToolUse/PostToolUse/Stop/UserPromptSubmit/SessionStart），
  退出码 2 拦截、1 提示回灌、0 静默；崩溃/超时不打断主循环，无配置零开销；
  钩子子进程强制 UTF-8 输出（Windows 下中文不再乱码）
- 文件命令：`.agmind/commands/*.md` → 斜杠命令，frontmatter + 位置参数模板
- 会话管理：`/sessions` 列表、`--resume <序号或ID>`、`/fork` 分叉快照
- web_fetch 工具（防 SSRF）；TUI 工具调用树形合并；测试 61 → 94

**v0.6.5（2026-12-13 · 真机反馈四轮）——内置 find-skills 与可用性修复**

- `agmind/builtin_skills/find-skills/`：第三个随包兑底技能。本地索引覆盖不了任务时，
  按方法论在 skills.sh 检索（`npx skills find <关键词>`，带关键词为非交互输出）、
  评估（来源 / 安装量 / 安全审计 / 适配度），再落到 `.agmind/skills/`：优先用
  raw.githubusercontent 直取原文，git clone 不通时不反复重试；改写 frontmatter
  （description 必须单行）与工具名映射后写入，附来源行；只读正文、不执行夹带脚本、
  不跳过审计
- 真实 API 冒烟两场：① 检索 pdf 技能 → 只跑 `npx skills find` 并汇报候选与安装量，
  首次撞上 PowerShell 执行策略（npx.ps1 被拦）自动改 `npx.cmd`（该坑已写进技能）；
  ② 引入 anthropics/skills@pdf → skill_read → web_fetch 原文 → 改写落盘 → 复查，
  产出 frontmatter 单行、工具名映射与来源行齐全
- 测试 227 → 229（内置库三件套名单与正文非空；find-skills 描述单行、正文含检索/落盘/
  来源三要素；补全清单含 find-skills）
- **真机反馈修订（第一轮，375s/13 轮会话暴露）**：检索流改为「查本地（内置索引 +
  工作区 + 其他 Agent 已装：.claude/.cursor/.agents/.codex 的 skills 目录）→ 一次
  `npx -y skills find` → 汇总最多 10 条候选表、每行标来源、停下等用户选 → 只安装
  用户确认点名的那个」；**铁律钉进正文：查找阶段只查找、不安装**，add/use 与
  写入技能目录在用户确认前禁跑；确认预算钉为 shell 一次 + 落盘一次，其余全走
  免审批读类工具；
  真机踩坑入档三条：npx 首次运行弹装包确认（统一 `npx -y`）、web_fetch 8k 截断
  （够写适配版主干，不为凑全文反复换姿势）、命令连拒即停不猜（当时模型连试四种
  下载姿势把用户问烦）；并给出项目级 permissions.allow 免确认示例。
  测试断言同步更新（用例数不变，仍 229）
- **真机反馈修订（第二轮，截图定位三处）**：
  ① 工具树并行结果回填错位（tui.py）——连续同工具批量调用时结果只回填末条待定项，
  前几条只剩一个勾、参数全丢；改为 FIFO 对号入座（并行是「全部 tool_call 先到、
  结果后到」的顺序）；
  ② Markdown 表格渲染升级（markdown.py）——原先不画列对齐且整行读灰：现在整块缓冲、
  见到分隔行确认真表格后按列宽对齐（超终端宽从最宽列收窄、单元格列内折行）、
  表头加粗、单元格内行内样式解析、表格线等宽；凑不成真表格退回单行竖线样式；
  **表格等结论内容不再读灰，DIM 只留给思考与工具过程**；
  ③ find-skills 候选表加序号列，用户可直接回「装 2」按序号选择。
  测试 229 → 234（工具树 FIFO 回填、表格对齐/列内折行/不读灰/无分隔行兜底、
  序号契约）
- **真机反馈修订（第三轮，三条）**：
  ① 用户级技能目录（skills.py）：新增 `~/.agmind/skills/` 加载层，
  合成顺序 内置 < 用户级 < 工作区 < 插件；Skill.origin 标来源，
  /skills 列表给内置/用户级/插件打标；此前只有项目级目录，装到用户级
  的技能其他项目根本加载不到；
  ② find-skills 盘点补齐用户级——其他 Agent 的用户级技能目录
  （~/.claude/skills 等）用一条 shell 一次盘点（被拒即跳过），不再默认跳过；
  ③ 安装范围先问清：项目级（默认）/用户级（跨项目可用），回序号可一并说
  （「装 2，用户级」）；npx 解析失败预案扩到 npx.cmd → cmd /c npx →
  npm exec → web_fetch 站内搜索（nvm 环境提示用户 nvm use，不代改环境）。
  测试 234 → 236（用户级加载与来源标、三级覆盖链、find-skills 用户级/安装范围契约）
- **真机反馈修订（第四轮，两条）**：
  ① 执行期可见性（loop.py + tui.py）：耗时工具（npx 首装 + 检索动辄 20-60s）
  执行期间长时间无输出像卡死——loop 新增可选 console.tool_exec 钩子
  （审批过后、真正执行前触发；单工具传工具名，批量传「N 个工具」），
  Console 在 TTY 下原地转圈计时（`执行中… X.Xs`，0.2s 一帧），
  任何下一条输出先停转清行；非终端/管道/测试零输出，SilentConsole 无
  该钩子 getattr 兜底不受影响；
  ② find-skills 检索命令过滤 CLI 的 █ 艺术字横幅（find 子命令无 --quiet 开关，
  部分终端显示成乱码还吃几十行上下文）：PowerShell `| Where-Object { $_ -notmatch '█' }`、
  bash `| grep -v '█'`，忘过滤时提示模型忽略横幅行。
  测试 236 → 242（tool_exec 钩子三态：单工具/批量/无钩子；转圈 TTY 运行与清行、
  非 TTY 静默、任意输出先停转）

**v0.6.4（2026-12-13）**

- 修复实测 Bug（用户反馈）：启动提示「可用 --resume <id> 继续」被照原样
  敲进聊天框后消息发给模型，模型去找会话文件、连环申请 shell 权限空转
  ——不该让模型干本地活。修复：parse_cli_style_input 识别 --resume
  四形态（裸 / 带 ID / 带「继续」尾巴 / =形态），主循环就地消化为会话
  切换（同 /switch 同进程机制），不发给模型
- 切换前二次确认：聊天框输入属「猜测意图」（误触手滑风险），展示目标
  会话摘要与代价后 y/n 确认，取消留在当前会话；CLI 启动参数
  agmind --resume <id> 为用户显式传参，直接恢复不问；启动提示与
  /sessions 尾注、README 同步说明两种入口差异
- MCP clientInfo.version 补同步（0.6.3 → 0.6.4）；测试 226 → 227
  （--resume 输入拦截七形态用例；y/n 确认链路为交互 input，与 /rewind
  同为真机路径）

**v0.6.3（2026-12-13）**

- 命令菜单自动弹出（终端可用性二期）：输入 `/` 即弹命令列表（命令名 + 描述，
  免 Tab）；继续输入即过滤、退格同步刷新；进入参数区（空格）自动收起；↑↓
  选择、Enter 采纳、Esc 关闭；Tab 手动补全保留（唯一命中仍直接替换）；
  自动触发只作用于命令区（光标在首个空格前的 / 前缀内），不打扰参数输入
- 子序列模糊匹配：suggest() 前缀命中永远排最前（得分 0），其余按子序列
  紧密度排序（连续段数越少、首字符命中越优）——/cst 命中 /cost、/xit 命中
  /exit，不限首字母；/skill、/mcp 参数区与文件命令补全同步升级
- 修复 mypy 真跑用例全量偶发失败（实验定位）：两次写入字节数相同
  （x: str → x: int）时，mypy 增量缓存 (mtime, size) 快速信任路径在时间戳
  相同情况下命中陈旧缓存返回旧错误（os.utime 设回旧 mtime 可 100% 复现）；
  修复为写好修正文件后拨后 mtime 1s，彻底免疫；原「cache_dir 隔离」方向
  作废（每用例本就独立临时目录，陈旧命中发生在用例内部两次调用之间）
- MCP clientInfo.version 补同步（0.6.2 → 0.6.3）；测试 216 → 226
  （模糊匹配排序 4 例 + 自动弹菜单/过滤交互 6 例），单跑/全量连续验证 0 失败

**v0.6.2（2026-12-13）**

- /mcp 斜杠命令（生态接入可用性补位）：无参列出全部已配置服务器——连接上的
  带●与能力计数（N 工具 / N 提示词 / N 资源），启动失败的带○与原因；
  `/mcp <服务器> [任务]` 指定服务器作为本次任务主力（build_mcp_prompt 展开
  限定名清单，超 12 个截断显示总数，资源一并计入）；`/mcp de<Tab>` 补全
  服务器名（settings.json 层；插件注入的服务器不在补全但列表/执行可用）；
  未连接时给出失败原因；未配置引导 /skill mcp-setup。MCPManager 补齐
  start_all 状态快照（started_config / start_failures）与 status()
- 输入框提示行两段式（终端交互可用性）：左侧操作提示 + 右侧工作区路径，
  右端与输入框宽度对齐；theme.shorten() 按显示宽度中间省略（保头保尾、
  CJK 安全）；路径封顶半行且给操作提示至少留 14 列，窄终端样板文字让位于
  路径信息，极窄 24 列优雅退化；不传路径保持旧行为（read hint_right= 透传）
- MCP clientInfo.version 补同步（0.6.1 → 0.6.2）；测试 208 → 216
  （/mcp 命令注册/提示词/status/补全四组 + shorten/提示行三组）

**v0.6.1（2026-12-12）**

- 内置技能（收官巩固项）：随包分发的 `agmind/builtin_skills/` 方法论兑底库，
  合并顺序 内置 < 工作区 < 插件（同名可覆盖——内置是兑底不是枷锁）；
  所有技能入口（loop 系统提示 / /skills / /skill / 补全）单点接入（load_skills）。
  首批两个：**skill-creator**（用户要沉淀流程时引导创建技能：信息收集 →
  frontmatter 规范（description 写"何时用"而非"是什么"）→ 正文骨架 →
  自检与生效告知）；**mcp-setup**（用户要接 MCP 时引导配置：自然语言
  （url/协议/key）或贴 JSON（含 Claude Code 的 mcpServers 驼峰）→
  归一为 mcp_servers 条目 → 保留现场写入 settings.json → 验证与重启告知）
- MCP 配置兼容：load_mcp_config 兼容 `mcpServers`（驼峰）键（两者并存
  只认下划线写法）；条目 `type: "sse" / "streamable-http"`（Claude Code
  系写法）归流式 http——修复原先静默丢弃的兼容缺口
- 真实 API 冒烟两场景：自然语言接 MCP（模型 skill_read mcp-setup →
  读现场 → 精确插入 → 复查；url/Bearer/hooks 保留全对）；流程沉淀成
  技能（skill_read skill-creator → SKILL.md frontmatter 与流程内容合规）
- 测试 205 → 208（内置加载/同名覆盖/坏内置不崩/驼峰与 sse 归一/补全清单）

**v0.6.0（2026-12-12）**

- 类型检查钩子（验证回路补完项一）：detect_type_check_hooks 特征探测注入——
  mypy（mypy.ini / pyproject [tool.mypy] / setup.cfg [mypy] + 可用）优先，
  pyright（pyrightconfig.json + 命令）次选，都无零开销；双挂载：PostToolUse
  改 .py 后即时查被改文件（exit 1 提示回灌，与 ruff 同待遇）+ Stop 全量门禁
  （|| exit 2 类型错误必须修才能停）；关键修正：mypy 诊断走 stdout 而
  钩子回灌只取 stderr，命令必须 1>&2 重定向（不重定向拦了也不报）
- 自动审查门禁（验证回路补完项二）：loop 内置 Stop 门禁（非 shell 钩子，
  派子代理是循环内部动作）：本会话改动 >= auto_review_files（默认 3，
  可配）且未派过 task(review) → 拦一次回灌提醒复核，拦后放行防死循环；
  auto/on/off 三档（on 档阈值视为 1），默认 auto；派过 review 即免检
- 评测扩到 32 题：t031 类型检查专项（mypy 门禁修复链，禁 type:ignore 与改
  签名避开，出题自检抓住 untyped 函数被 mypy 跳过的坑）、t032 自动审查专项
  （3 文件批量改动，门禁拦截→模型真派 review→转述）——轨迹实证门禁链路
- 全量回归 32/32；t027 发版题 8→10 轮/29k→39.5k（门禁预期影响，非回归）；
  测试 193 → 205（探测矩阵/双挂载形态/门禁 auto/on/off/拦一次放行 12 例）

**v0.5.5（2026-12-12）**

- 质量基建二期：评测 23 → 30 题（30 题目标达成）。七道新题首次携带生态面
  fixture（.agmind/ 目录直接进沙箱，与真实项目同路径同格式）：t024/025
  长期记忆（写入落盘 / 记忆纠正误导文档）、t026/027 技能（自主调用不可猜映射 /
  发版检查单强约束）、t028 MCP 全能力（_stdio 服务器 + prompts + resources），
  t029 项目权限 deny 墙、t030 审查子代理 e2e；全量回归 30/30
- **修复 P0：项目 deny 墙从未生效**（t029 首跑暴露）：policy.check 命中项目 deny
  的 Decision 未设 hard_deny / requires_approval，被 Approver（auto/--yes）当
  “无需确认”直接放行；v0.4.4 验收单测只测了策略层，集成层全空。修复：项目
  deny 升 hard_deny 终局拒绝，补 loop 集成层单测（FakeLLM 全链路：deny → [denied]
  回灌 → 文件未动）。教训记入 evals/README 附注：策略层正确 ≠ 系统正确
- 修复评测 runner：MCP 题结束不关 server 子进程，Windows 下子进程仍持有沙箱
  cwd 句柄，TemporaryDirectory 清理直接崩（t028 暴露）；finally loop.close() +
  ignore_cleanup_errors 双保险
- 测试 192 → 193（集成层 deny 墙钉住用例）

**v0.5.4（2026-12-12）**

- 质量基建一期：评测失败任务自动归档（`evals/traces/<id>/`：题目、判定、沙箱终态
  （排除 .agmind 会话杂物）、transcript.jsonl、checkpoints.jsonl；`--keep-traces` 强制全部，
  同 id 只留最新）；`evals/replay.py` 人类可读回放（事件流与写操作记录按时间戳合并成
  时间线，`--tools` 扫工具序列，`--repro` 出失败复现命令）——首个真实用例当天兑现：
  t001 首跑 FAIL 靠回放定位为终轮空 content（采样波动），重跑即过
- 评测扩容 21 → 23 题：t022 验证回路门禁专项（难度 4，测试函数名钉死防偷改；
  两轮 9 轮实测均为首修不全→自跑测试 FAIL→补修→复验绿→Stop 门禁放行——
  主回路是模型自验证，Stop 兑底未被迫出手，拦截链机制由 v0.4.1 单测与
  v0.5.3 插件 e2e 覆盖）；t023 子代理派工专项
  （难度 5，三目录分区探索 + 汇总，三子代理并行，主上下文 14-23k tokens）
- 全量回归 23/23（100%）；MCP clientInfo.version 补同步（0.5.1 → 0.5.4）；
  测试 176 → 192（回放渲染/容错 + 归档契约 16 例）

**v0.5.3（2026-12-12）**

- Plugins（三期收官项）：`.agmind/plugins/<名>/` 或 `--plugin <路径>`（可重复）；
  manifest.json + 五积木——skills/ 与 commands/ 目录（同名插件胜，团队约定覆盖个人）、
  hooks / mcp_servers / permissions 内嵌 manifest（追加语义，deny 全生效）
- 接线：HookRunner 接受 plugin_hooks；loop.skills 换 merged_skills（插件技能进索引）；
  MCPManager 可接合并配置（同名胜）；Policy 接受插件权限规则；/help 与命令分发读
  合并命令表；--plugin 路径先验存在性
- 坏插件跳过不拖垮启动；仓库内插件优先于同名 --plugin；无任何钩子时默认钩子照常注入
- 测试 168 → 176（含插件 Stop 钩子端到端：真实子进程 exit 2 拦截、stderr 回灌、二次放行）；
  真实 API 冒烟：拷入自包含插件（技能 + MCP 服务器），模型 skill_read +
  mcp__calc__calc 一次到位；t004/t016 PASS
- 已知限制（下版候选）：插件带的 http 形态 MCP 服务器未起真端口直测（归一已测，拼接推断正确）；
  子代理不继承插件生态面仅为代码路径（hooks_enabled=False → plugins=[]），未专项断言；
  --plugin 参数未跑过真实 CLI 进程（REPL 层改动靠代码审查）

**v0.5.2（2026-12-12）**

- MCP 提示词（prompts）并入技能体系：服务器声明 prompts 能力则拉 prompts/list，索引进
  系统提示与本地技能同一张表（名字 <服务器>/<提示词>），模型用同一个 skill_read 拉取；
  skill_read 未命中本地时自动分流 prompts/get，报错时列出服务器提示词名单
- MCP 资源（resources）：声明能力则拉 resources/list；每个资源注入一个零参只读工具
  `mcp__<server>__res_<uri>`，走 MCP 权限面（默认逐次确认）；系统提示列资源索引行；
  resources/read 取 contents[].text；uri 不在清单报 [error]
- 两个 fixture 扩展 capabilities/prompts/resources；修复编辑事故：loop.py MCP 段重复、
  skills.py 尾部多余括号（均被单测当场拓回归）；测试 164 → 168；真实 API 冒烟：模型
  skill_read 拉服务器提示词 + res 工具读 README 一次到位；t003/t016 PASS

**v0.5.1（2026-12-12）**

- MCP StreamableHTTP 传输（mcp.py 重构为三层）：MCPServerBase 共用握手/响应解析/工具表，
  stdio 与 http 各自实现传输原语；配置归一 {type: http, url, headers}（裸 url 自动识别，
  stdio 条目不变）；每条消息一个 POST，Accept 双格式，响应 JSON 或 SSE 都解析——
  SSE 里先到的通知被忽略，按 id 取匹配响应；initialize 响应头 Mcp-Session-Id 自动回带；
  鉴权头（Bearer 等）透传；服务器 404/连接失败 → [error]，不打断主循环
- fixture：tests/fixtures/mcp_http_server.py（http.server + SSE + 会话过期路径）；
  单测 160 → 164（握手会话/SSE 噪声/配置归一/死服务器四例）；能力矩阵脚本扩 HTTP 列 16/16

**v0.5.0（2026-12-12）**

- MCP stdio 客户端（mcp.py 约 290 行）：JSON-RPC 2.0 over subprocess（newline 分帧，
  标准库实现零依赖）；initialize 握手 → initialized 通知 → tools/list 动态注册为
  `mcp__<server>__<tool>`；tools/call 结果走与内置工具相同的截断/审批/transcript 管线；
  服务器配置在 settings.json 的 mcp_servers（command/args/env）
- 防辿性：服务器崩溃/超时不打断主循环（工具组下线并提示）；子代理不接 MCP；
  MCP 工具默认逐次确认（外部代码）、read_only 拒绝；项目权限规则支持 `mcp__demo__*`
  通配整组放行/禁用（权限规则工具名升级 fnmatch，精确名兼容）；config.mcp_enabled 一键关闭；
  loop.close() 随会话终止子进程
- 配零依赖 fixture 服务器（echo/calc）覆盖配置/握手/分发/错误/崩溃/权限/端到端七场景；
  真实 API 冒烟：模型自主选择 calc/echo 完成任务。验收达成：接
  @modelcontextprotocol/server-filesystem（npx），16 工具自动出现在 schema 列表。
  测试 154 → 160

**v0.4.5（2026-12-12）**

- /skill 命令：用户指定技能执行任务——`/skill deploy 发布测试环境` 展开为
  「先 skill_read 再严格按步骤执行」提示词（build_skill_prompt 纯函数）；
  `/skill dep<Tab>` 补全技能名（SlashCompleter 参数区专用分支）；
  未知名提示用 /skills 查看；/skills 与 /skill 共存不冲突。
  冒烟：规范写明禁 prod 时模型加载技能后按原文停止部署。测试 151 → 154

**v0.4.4（2026-12-12）**

- 项目级权限规则（团队约定 clone 即生效）：`.agmind/settings.json` 的
  `permissions.allow / deny`，条目 `"工具名 附加样式"`（附加样式 fnmatch 匹配路径/命令，
  只写工具名匹配全部调用）；deny 优先于 allow；allow 可跳过逐次询问但不越过内置
  硬拒绝与只读模式；解析失败静默为空不拖垮启动。roadmap 验收原题
  （deny: run_shell *git push* 即拒）入了单测。测试 144 → 151。二期（编排能力）四项收官

**v0.4.3（2026-12-12）**

- Skills 渐进披露（skills.py 约 120 行）：`.agmind/skills/<name>/SKILL.md`，frontmatter
  name + description（缺省用目录名）；系统提示只注入一行技能索引，新工具 skill_read
  按需拉正文（>12k 截断，与 AGENTS.md 同口径）；属读类（无审批）；`/skills` 命令查看。
  与文件命令分工：commands = 用户触发的模板命令，skills = 模型描述驱动的方法论
- 真实 API 验收：放 "发版检查单" 技能，泛化任务措辞下模型自动 skill_read 恰好 1 次，
  按检查单逐条执行（版本号双处同步 + 合规 commit message + 逐条汇报）
- 测试 135 → 144（加载/缺省名/同名去重/索引不含正文/截断 + 工具四例）；t005/t016 抽测 PASS

**v0.4.2（2026-12-12）**

- verifier 子代理（多代理交叉审查）：task 的 agent_type 新增 review——审查者自动获得主代理
  本会话改动文件清单（检查点记录去重后附在审查要求后），独立只读复核；提示词为对立立场
  （"假设改动有问题，努力找出来；找不到才允许 APPROVE"），输出 APPROVE 或
  REQUEST_CHANGES + P0/P1/P2 分级（带 文件:行 与理由）；白名单禁 shell/网络，禁套娃
- 主代理系统提示加审查纪律：多文件/并发与安全敏感/修复型任务交付前用 review 复核，
  REQUEST_CHANGES 先修 P0/P1
- 真实 API 冒烟：修 avg 整除 bug 后派 review，审查者正确区分"原有行为 vs 回归"、
  "测试覆盖缺口 vs 代码缺陷"，核实 int→float 无下游调用方，APPROVE + P2 建议；
  t007/t018 复测 PASS
- 测试 132 → 135（review 三例：变更清单注入/未知类型拒绝/同只读白名单）

**v0.4.1（2026-12-12）**

- 默认钩子（零配置验证回路）：default_hooks 三档（auto/on/off，默认 auto）；auto 下检测到
  tests/test_*.py 且用户未配置钩子时注入 Stop 测试钩子，模型宣布完成前跑全量测试
  （pytest 可导入则 pytest，否则标准库 unittest；subprocess 用 sys.executable），失败转 exit 2
  拦截停止并回灌失败摘要迫使继续修；ruff 配置 + 命令可用时注入 PostToolUse 即时 lint。
  端到端闭环用例：测试失败→拦截→模型修复→再停；测试 121 → 132，t007/t012 复测 PASS 成本持平

**v0.4.0（2026-12-12）**

- Subagents：只读子代理 —— 新工具 `task(description, agent_type)`，白名单工具（read_file /
  list_files / grep / memory_read），禁 shell 与网络、禁套娃；独立 messages 与独立 Session
  （落在主会话 `subagents/` 下可审计），轮数预算 15、摘要字符预算 4000；不触发用户钩子、
  不污染主终端；白名单双保险（schema 不下发 + 执行前二次校验）
- 上下文隔离实测（t021 对照）：主上下文 19.0k → 6.5k（-66%）、轮数 5 → 2，
  子代理自身 5 轮 / 39k tokens 全留在自己的上下文里
- 评测集扩到 21 题：新增 t021（18 个 ~96 行文件的语义归纳，无统一关键词），判定新增
  `text_not_contains`（只查模型说的话、逐行跳过范围陈述，防"全列一遍"蒙过）；
  `--offline` 口径改为只跑显式标 `deterministic` 的任务，避免拿空沙箱假 FAIL
- 提示词：加规模判断规则（需读 >5 个文件且要归纳时先派子代理）；测试 108 → 121

**v0.3.2（2026-12-12）**

- 写后快检：write/edit .py 后 compile 语法检查，失败立即回灌 [verify] 行 + 终端黄色提示
- 对话轮次快照：/tree 节点列表（时间/摘要/该轮写操作数，最新标 ◀ 撤销一步到此）、
  /rewind 序号可省（缺省撤销最近一轮，连按逐步往回）默认连文件回滚（有确认）、
  chat 只回对话；快照保留 30 份
- 钩子反馈终端可见化（hook_hint）；/changes 写操作面板；启动提示未收尾会话
- 修复：新建文件不记检查点（/undo 漏删、/rewind 漏滚）；测试 100 → 108

**v0.3.1（2026-12-11）**

- 思考链直显：推理正文浅灰流式直接显示（默认），结束收摘要行；/think off 静默
- 会话日志每轮增量落盘，强杀不丢；去流水账（任务/动作/结果，去掉结果预览，同工具去重计数，失败标 ✗）
- 修复压缩摘要批量调用预览错位（按 tool_call_id 配对）；修复 REPL 启动语法错误
  与管道下输出滞留（统一 flush）；测试 94 → 100

**v0.2.1（2026-12-11）**

- 跨对话长期记忆（`memory.py`）：`memory_append` / `memory_read` 工具、`/memory` 命令、
  新对话自动注入 MEMORY.md 与近期会话日志、会话结束自动写每日日志
- 记忆过滤：闲聊/寒暄拒收、重复跳过、纯闲聊会话不写日志（宁缺毋滥）
- `.agmind/` 目录约定：memory / sessions / tmp 三类分目录；
  会话目录自 `.agent/sessions` 迁入并兼容回退

## 明确没有的（刻意不做，见 roadmap）

worktree 并行、LSP/tree-sitter 代码索引、OS 级沙箱、prompt caching、结构化计划存储、
检索结果自动事实核查（深验证靠 research 提示词纪律与来源标注）；子代理仍是只读型
（不写文件、不带 shell、不含补丁生成，review 只给结论与分级问题；research 可联网但
同样只读）。

## 质量基线

- 470 个离线用例（`python -X utf8 -m unittest discover -s tests`），无需 API Key（t031 评测题额外需要 mypy；涉及用户级配置的用例注入临时 home，不读真机 `~/.agmind/`）
- 评测集 32 题（`python -m evals.run`，真实 API；context 10 / verify 6 / tools 4 / hooks 3 /
  subagent 2 / memory 2 / skills 2 / state 1 / mcp 1 / permissions 1，其中 7 题携带离线回放 fixture）
- 离线回放回归（`evals/run.py --replay`，fixtures 7 题，报告分离 last_report.replay.json，进 CI）
- 轨迹归档回放（`evals/traces/` + `python -m evals.replay`，git 忽略不入库）
- 端到端冒烟：本地假 SSE 服务驱动真实 CLI，验证流式解析 → 工具调用 → 落盘
- 排版审计脚本：模型风格输出逐行断言宽度 ≤ 80 列、无残留 Markdown 标记
- 密钥安全：`config.json` 被 `.gitignore` 排除，入库前有 `check-ignore` + `ls-files` 双验

## 仓库

- 远程：github.com/Sogrey/agmind（main 与 dev 同步于 `v0.6.15`，tag 至 `v0.6.15`）
- 分支约定：dev 为工作分支，main 保持稳定；提交遵循 Conventional Commits

> AI生成

