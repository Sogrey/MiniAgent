# MiniAgent 开发交接文档（DEV-STATUS）

> **新对话/新智能体接手入口：先读本文，再按需深入。**
> 更新约定：每次发版或阶段性收尾后更新本文（对话开场那句"先读 DEV-STATUS.md"就指它）。
> 历史能力账与每版细节见 [docs/status.md](docs/status.md)；
> 规划与打包待办见 [docs/roadmap.md](docs/roadmap.md)。

## 一句话现状（2026-12-13 · v0.6.6）

零依赖命令行编程智能体骨架，**功能开发收官、进入实测反馈驱动打磨期**：
四期规划全部交付（架构延伸 → 编排能力 → 生态接入 → 验证回路补完），v0.6.1-05
连续五版均为真机使用反馈的可用性修复；v0.6.5 一次固化四轮反馈
（内置 find-skills、用户级技能目录、TUI 工具树/表格/执行期转圈三修）。
**v0.6.6 交付打包 A 阶段 + 模型厂商配置**：用户级配置查找链、10 厂商预设
（天翼AI 打头）、providers 多厂商预留、--init 厂商向导、/models 模型清单拉取、
OpenClaw 风格临时参数。277 离线用例全绿，32 题真实 API 评测全绿，
main 与 dev 同步于 v0.6.6；厂商后续演进（fallbacks/anthropic/模型元数据等）
见 roadmap「开发计划：模型厂商配置后续」。

## 仓库与运行

- 本地：`F:\AIWork\CursorAgent的任务编排\mini-agent`
- 远程：github.com/Sogrey/MiniAgent（main 稳定 + dev 工作分支，tag 至 v0.6.6）
- 语言：Python 3.10+，**零第三方依赖**（运行不需要，开发建议有 ruff、可选 mypy）
- 跑测试：`python -X utf8 -m unittest discover -s tests`（Windows 下加 -X utf8 防编码抖动）
- 跑起来：`python -m miniagent -C <工作区>`；首次配置 `python -m miniagent --init`
  （选厂商 → 填 Key → 拉模型清单，写用户级 `~/.mini-agent/config.json`，任意目录可启动）；
  临时切厂商/模型：`--provider <id>`、`-m <模型>`、`--list-models`；项目配置仍是工作区
  `config.json`，样例 `config.example.json`
- 评测（需真实 API）：`python -m evals.run`

## 提交与发版规则（接手必读）

### 分支与提交

- **dev 是日常分支，main 只收发版合并**；**dev 提交先在本地攒批，不逐笔推送远端**
  （2026-12-13 用户定：告别"提交即 push"，改为发版时统一推；远端 dev 暂时落后
  是正常状态，不是事故）
- **发版时一次推齐**：`git checkout main && git merge dev && git push origin main --tags
  && git checkout dev && git push origin dev`——main、tags、dev 同批到位，不许漏
- 用户明确要求中途推送时再推；否则默认"本地攒着，发版再说"
- **Conventional Commits**：`feat(scope)` / `fix(scope)` / `test(scope)` / `docs` / `refactor` 等
- **语义分组提交**：实现一笔、测试一笔、文档一笔（同一功能拆开提交，不混装）；
  参考近期节奏：`feat(mcp): /mcp 斜杠命令…` + `test(mcp): …四组用例`
- 提交信息写"做了什么 + 为什么"，踩坑修复要把根因写进提交信息（见 48aeadb mypy 范例）
- Windows 下含中文引号的提交信息用 `git commit -F 文件` 传，避免 PowerShell 转义损坏

### 发版 SOP（每次发版完整走一遍）

1. 版本号**三处同步**：`miniagent/__init__.py` 的 `__version__`、`pyproject.toml` 的
   `version`、`miniagent/mcp.py` 的 `CLIENT_INFO.version`（历史上漏过两次，别信任单处）
2. docs 三件套同步：README.md（badge 数字 + 更新日志新增段）、docs/status.md
   （基准版本头部 + 已交付段 + 质量基线数字）、docs/roadmap.md（里程碑表加行）
3. README 更新日志先写中文版；英文版 README.en.md 只同步当版新增段，不回译历史
4. 全量测试跑绿再动版本号
5. `git commit -m "docs: vX.Y.Z 发版 —— <一句话>"` + `git tag vX.Y.Z`（dev 上打）
6. `git checkout main && git merge dev && git push origin main --tags && git checkout dev && git push origin dev`
   ——**main --tags 与 dev 必须同一次推齐，两边一个都不许漏**（本地攒的提交在此刻
   才上远端；这是常规发版的唯一推送窗口）
7. 发版后真机冒烟（python -m miniagent 跑一圈核心路径）
8. **纯文档改动不发版**：只有 docs/README 变更时攒着，随下个功能版一起走

### 测试纪律

- 每个功能配测试，数量宁多勿少；全量必须绿才算完成
- ruff 检查改动文件；**存量 lint 警告不修**（如 test_tui.py 的 E741），只保证新增行干净
- 真机交互路径（input() y/n 确认等）无法离线单测的，走屏幕模拟器测试或真机冒烟，不强造

## 近五版发版史（打磨期的节奏参考）

| 版本 | 内容 | 来源 |
| --- | --- | --- |
| v0.6.2 | /mcp 命令 + 提示行右侧工作区路径 | 真机反馈 |
| v0.6.3 | 输入 / 自动弹命令菜单 + 子序列模糊匹配；mypy 偶发失败根因修复 | 真机反馈 |
| v0.6.4 | 聊天框 --resume 拦截 + 二次确认 | 真机反馈（模型空转 Bug） |
| v0.6.5 | 内置 find-skills + 用户级技能目录 + TUI 三修（工具树 FIFO / 表格对齐 / 执行期转圈） | 真机反馈（四轮） |
| v0.6.6 | 用户级配置查找链 + 模型厂商配置（10 预设含天翼AI / providers 多厂商预留 / --init 向导 / /models 拉取 / OpenClaw 风格临时参数）+ README 安装段 | 打包 A 阶段 + 用户需求 |

**未发版（dev 本地攒批）**：v0.6.6 之后已有——
`feat(menu)` --init 厂商/模型菜单 ↑↓ 单选（真机反馈：原来只能输序号）。
真机反馈第二轮修复：`fix(menu)` 重绘上移序列被 join 进换行、每按一次键「选择厂商」
漂一行（已钉死回归用例）；超宽行截断到终端宽（折行同样漂）；`feat(init)`
厂商列表标注「已配置 · 回车沿用旧值」、详情行直出环境变量名，Key 提示与
未配 Key 警告给具体变量名，选已配置厂商时提示更新覆盖语义。
真机反馈第三轮（向导定型）：Key 改明文回显（弃 getpass，本地终端风险可控、
便于确认是否粘错）、提示只给该厂商唯一环境变量名（不再一次性列三个）；
**401/403 鉴权失败强制在本步重输 Key**（ProviderError 携带 code，CLI 据此循环），
不再跳到选模型；模型步骤改为「选择默认模型（该 Key 下可用）」，选中行
`● + （设为默认）` 尾标随光标同步移动，收尾提示 /model 可随时切换。
`fix(menu)` 重绘上移量改按块实际行数（无详情行时每项一行）。
真机反馈第四轮：`refactor(providers)` **providers 落盘改为数组**（每条带 id，
多厂商预留、`provider` 单选生效；旧对象形式兼容读取，--init 更新时自动迁移，
`providers_to_map` 归一化为内部 dict 表示，加载/切换/补全代码零改动）。
真机反馈第五轮（已配置厂商路径）：菜单标注改为【已配置】/【已配置 · 当前生效】；
选已配置厂商先问「直接使用旧配置？」——是则**验证一次旧配置**（GET /models，
不动文件，验证通过只把 provider 切过去即可开始对话；坏 Key 给转重新配置出口）；
否走与新厂商完全相同的重新配置流程（默认值取旧配置，回车沿用）。
第五轮收尾：删除 --init 的进门确认（配置已存在时的「[y]继续/[n]退出」
与选完厂商后的「直接使用旧配置？」重复）——已有配置直接进厂商菜单，
坏文件只警告按空配置继续。
真机反馈第六轮：`fix(init)` **- 清除/留空 Key 后验证一步真的用环境变量**
（之前拿空 Key 连云端必 401 后强制重输，承诺没兑现）；验证用 verify_key、
落盘仍用 key（环境变量值不写进配置文件）；环境变量已配置时提示标出
「已检测到 <VAR>」。
真机反馈第七轮：`feat(provider)` **/provider 无参改交互式切换**（像 --init
一样选）：↑↓ 菜单选厂商——已配置 → 拉清单验证旧 Key 并选默认模型后即切换
（401/403 给转现场重配出口，网络失败有默认模型则直接沿用）；未配置 → 现场
走 --init 同套向导配置后直接用；结果写用户级配置并本会话立即生效；
向导主段抽成共用函数（提示前缀 tag 区分不串台）。
真机反馈第八轮：`feat(config)` **--config 显式指定时开对话前先验证配置**
（启动拉一次 GET /models）：缺 Key/401/403 拒绝启动并给修复指引；
网络类失败警告放行不阻塞；本地端点免 Key；默认模型不在清单给 /model 提示。
真机反馈第九轮：`fix(menu)` **长列表视口滚动 + 恒定帧高防残影**（模型清单
几十项：整块重绘高度超终端行数→滚动后残墨重影；列表超出屏幕光标项滚出
可视区）——select_from_list 新增 max_view 走视口循环，只渲染窗口内项、
光标移出即滚动、上下「… 还有 N 项」提示、选中项始终可见；上下提示行
恒定占位保证每帧块高恒定（上移量恒定，滚动瞬间高度变化不会越界覆盖
上方旧内容--残影变体）；--init 模型步骤与 /provider 切换传 max_view=8。
`test(menu/providers)` 37 例（277 → 314 → 322 → 328 → 336）；`docs` 同步。发版时统一 bump 并推 main+dev。

**打磨期工作流**：真机用 → 发现别扭 → 截图反馈 → 修复 + 测试 → 单独一笔提交（本地）→
攒若干笔或用户要求时发版、届时统一推送。v0.6.2-06 五版两天内完成，均为此模式。

## 重要设计决策（改动前先看，别推翻）

1. **零依赖是不变宪法**——任何"引入一个库就方便了"的提议默认拒绝
2. **本地能干的事不发模型猜**——CLI 参数类输入（--resume）在聊天框就地拦截
   （v0.6.4 教训：模型找会话文件连环申请 shell 权限空转）
3. 子代理只读 + 禁 shell + 禁网络 + 禁套娃，定位上下文保护阀不是执行器
4. MCP 默认逐次确认；子代理不接 MCP/插件生态面
5. 提示文案即接口——启动提示里的任何参数形态都可能被用户照敲进输入框，
   写文案时要预设这种情况（/--resume 的四形态识别就是这么来的）
6. 二次确认惯例：破坏性切换/回滚用 `input("确认…？[y]是 / [n]否：")`，
   回车默认确认；CLI 显式传参路径不需要确认
7. **配置按字段合并、用户级打底**（打包 A 阶段）：用户级 `~/.mini-agent/config.json`
   低于工作区 `config.json`，但高于旧 `.agent` 回退；`--config` 显式路径不叠加
   （所见即所得）；用户级目录与用户级技能同根，别再造第二个近义目录
8. **厂商配置三原则**（v0.6.6）：① 预设只是兑底——`providers` 数组里同 id 条目可全量覆盖预设
   base_url/模型；② 顶层显式字段优先于厂商条目（老配置不动也能跑），但 `--provider` /
   `/provider` 是显式选择，压过顶层；③ key 解析 块 > 厂商专属 env > 通用 env，
   跨厂商切换解析不到就清空（防拿旧厂 key 打新厂），同厂商/同端点则沿用现有

## 已知坑（踩过的，别再踩）

- **mypy 增量缓存陈旧命中**：两次写入字节数相同时，(mtime, size) 快速信任路径可能
  命中旧缓存（测试里已用拨后 mtime 免疫；真机场景触发条件极苛可忽略）
- **Windows 编码**：Python 直跑不加 -X utf8 时测试输出可能乱码甚至偶发干扰断言；
  脚本一律 `python -X utf8`；PowerShell 里 grep/tail 不可用，用 Select-String/Select-Object
- **_render 类方法插入位置**：在渲染函数中间插新方法会把尾部 return 挤成死代码
  （editor.py 踩过，TypeError 而非语法错误，测试当场抓住）
- **pyproject.toml 改版本**用 PowerShell -replace 全量替换，别手编（BOM 会咬人）
- **测试碰用户级配置**：`Config.load` 不传 `user_home` 会读真机 `~/.mini-agent/config.json`，
  断言会被本机配置污染；单测一律注入临时 home（既有用例已固化）

## 当前待办快照

- **无排期功能开发**——收官后的节奏是真机使用驱动；厂商配置后续演进
  （fallbacks 主备模型 / anthropic 协议 / 模型元数据 / /model status / 清单缓存 /
  向导 TUI 化等）已入 roadmap「开发计划：模型厂商配置后续」，按需取用
- **打包分发**：A 阶段（配置链 / --init / 安装段）随 v0.6.6 交付，剩「发版检查单技能」；
  **包名暂时不改**（2026-12-13 用户定，Git 直装沿用现名），PyPI 改名讨论搁置；
  B 阶段（Trusted Publishing / 元数据 / workflow）等命名与首发版本号定案后启动
- WebSearch 可配置端点：设计定稿（SearXNG / 天翼搜索），未排期
- README.en.md 已与中文版同步 0.6.6；后续发版只补当版更新日志段

## 接手新对话的推荐开场

```
读 DEV-STATUS.md 了解项目现状与规则，然后 <本次任务描述>
```

> AI生成
