# MiniAgent 开发交接文档（DEV-STATUS）

> **新对话/新智能体接手入口：先读本文，再按需深入。**
> 更新约定：每次发版或阶段性收尾后更新本文（对话开场那句"先读 DEV-STATUS.md"就指它）。
> 历史能力账与每版细节见 [docs/status.md](docs/status.md)；
> 规划与打包待办见 [docs/roadmap.md](docs/roadmap.md)。

## 一句话现状（2026-12-17 · v0.6.15 已发，随版同批推齐 main+tag+dev）

零依赖命令行编程智能体骨架，**功能开发收官、进入实测反馈驱动打磨期**：
四期规划全部交付，v0.6.1-15 连续十五版均为真机反馈与稳定性建设。
**v0.6.15 已发（2026-12-17）**：真机反馈修复——满屏启动状态栏救援（光标被顶到
滚动区外时输入框压栏截断、回车复活但丢两行提示；enable 前用
GetConsoleScreenBufferInfo 直查光标可见行，区外即拉回区内末行滚一行，
真机 A/B 探针 + 用户复测通过）+ anthropic 预设前移第 3 位 + --init 用例改按
预设 id 选（不绑菜单序号）；测试 467 → 470。
发版批内补修三处文档事故：roadmap 里程碑 v0.6.12/0.6.13 行被本批编辑误删错贴
（已按 HEAD 恢复）；README.en 徽章与 0.6.15 段补齐；status.md 文件级计数对齐 470。
**v0.6.14 已发（2026-12-16）**：anthropic-messages 协议适配层——llm.py 双协议
分层（payload/headers/响应/SSE 四层，事件归一同形）+ compatibility 配置链贯通
（fallbacks/summary/review 条目可声明协议，混合协议备用链）+ CLI 放开
--compatibility anthropic；本地假 /v1/messages 端到端全覆盖，真 key 冒烟待补。
worktree 并行设计已定稿（前置：可写子代理），厂商后续演进见
roadmap「开发计划：模型厂商配置后续」。

## 仓库与运行

- 本地：`F:\AIWork\CursorAgent的任务编排\mini-agent`
- 远程：github.com/Sogrey/MiniAgent（main 稳定 + dev 工作分支，tag 至 v0.6.15）
- 质量基线：470 离线用例全绿；CI（GitHub Actions）main/dev 双绿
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
| v0.6.15 | 真机反馈修复：满屏启动状态栏救援（GetConsoleScreenBufferInfo 查光标行、区外拉回滚一行）+ anthropic 预设前移第 3 位 + --init 用例不绑菜单序号 + 状态栏用例钉死 80×24；测试 467 → 470 | 真机反馈（状态栏第四坑） |
| v0.6.14 | anthropic-messages 协议适配层（llm.py 双协议分层 + compatibility 配置链贯通 + 混合协议备用链）；测试 446 → 467 | roadmap 厂商后续 B 批 |
| v0.6.13 | 厂商配置 A 批：/model status 链路体检 + 模型清单缓存（24h + --refresh）+ 审查模型分工（review_model，主/便宜/审查三模型齐备）；测试 427 → 446 | roadmap 厂商后续 A 批 |
| v0.6.12 | WebSearch 生态闭环：三引擎 web_search + research 联网调研子代理 + 编排容错与验证 + 固定底部状态栏；测试 392 → 427，生态接入雷达 7.5 → 9.0 | 真机调研两轮闭环 |
| v0.6.11 | web_fetch 健壮性：cf-mitigated 挑战诊断 + mtime 条件请求（last-modified 透出/304 短路）+ 重定向换源标注与 SSRF 闭环 + offset Range 续传；测试 384 → 392 | roadmap P2 落地 |

**打磨期工作流**：真机用 → 发现别扭 → 截图反馈 → 修复 + 测试 → 单独一笔提交（本地）→
攒若干笔或用户要求时发版、届时统一推送。v0.6.2-06 五版两天内完成，均为此模式。
发版工具已是半自动：`python -X utf8 tools/release.py --check / --bump X.Y.Z / --tag / --push`
（四件套文档仍由模型写）。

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

- **pyc 同秒陷阱（CI 炸、本地全绿）**：CPython 的 pyc 失效检查只用秒级 mtime + size。
  假 LLM 毫秒级循环里「写坏测试 → discover 写 pyc → 同秒改写且文件长度不变 → 再 discover
  读陈旧 pyc」会稳定失败；Windows 子进程启动慢跨秒蒙混过关，Linux CI 快机器稳定复现
  （v0.6.10 根因）。写「写文件 → 钩子跑测试」类用例时注入 PYTHONDONTWRITEBYTECODE=1；
  两处 FakeLLM 脚本耗尽已改为抛带步数与最后一条消息的 AssertionError
- **mypy 增量缓存陈旧命中**：两次写入字节数相同时，(mtime, size) 快速信任路径可能
  命中旧缓存（测试里已用拨后 mtime 免疫；真机场景触发条件极苛可忽略）
- **Windows 编码**：Python 直跑不加 -X utf8 时测试输出可能乱码甚至偶发干扰断言；
  脚本一律 `python -X utf8`；PowerShell 里 grep/tail 不可用，用 Select-String/Select-Object
- **_render 类方法插入位置**：在渲染函数中间插新方法会把尾部 return 挤成死代码
  （editor.py 踩过，TypeError 而非语法错误，测试当场抓住）
- **pyproject.toml 改版本**用 PowerShell -replace 全量替换，别手编（BOM 会咬人）
- **测试碰用户级配置**：`Config.load` 不传 `user_home` 会读真机 `~/.mini-agent/config.json`，
  断言会被本机配置污染；单测一律注入临时 home（既有用例已固化）
- **默认 Stop 钩子在本仓库恒超时放行**：tests/ 存在 → 默认钩子注入全量测试拦截，
  但 418 例要跑 ~36s，超过钩子 30s 超时上限 → 每次发版收尾都打印
  「钩子超时（30s，已按放行处理）」（真机 2026-12-15 观察）。别把它当验证保障，
  重要改动自己跑全量；想让它真拦就得把钩子超时调大或换增量测试命令
- **状态栏两坑（2026-12-16 真机）**：① editor 的输出钩子必须是附加行为——
  写成"有 hook 就只调 hook"会把输入框绘制整个吞掉（模型还能正常对话，
  极难察觉）；② DECSC/DECRC 是单槽位 + conhost/WT 在 DECSTBM 后光标归位
  (1,1)：嵌套 save/restore 会互相覆盖，滚动区相关代码一律内联序列、不嵌套。
  ③ 追加：editor 擦除必须**有界**（按上一帧高度逐行清）——用 \x1b[J 擦到底
  会波及状态栏，靠每键重绘补会在终端面板产生叠印残影（4b874a4 修复）；
  ④ **光标停在滚动区外时进入输入循环**（2026-12-17 真机）：屏幕已满时启动
  （上次退出残留 + banner 把光标顶到最底行），DECSC/DECRC 原位恢复会把输入框
  画到状态栏上，且区外 LF 不滚屏、框体被底缘压扁叠印在同一行；空回车后看
  着"复活"，但上方 /help 与 resume 提示两行已被后续擦除吞掉。修复：enable
  时用 GetConsoleScreenBufferInfo 查光标可见行，≥行数就不做原位恢复，改拉到
  区内最后一行行首 + LF 滚一行（真机 A/B 探针验证：旧序列压栏 / 新序列存活）。
  两个附带坑：**部分 Python 版本的 ctypes.wintypes 把 COORD/SMALL_RECT 收成
  私有名 _COORD**——自带结构体定义才稳，别依赖 wintypes；真机探针必须先
  theme.enable_vt()，否则传统 conhost 把转义序列当文本回显，探针结果全错；
  旁注：这次自己又踩了一遍 pyc 同秒陷阱（改完同秒跑测试读陈旧 pyc 假失败），
  -B 才定位——坑是真坑
- **用例依赖真实终端尺寸（2026-12-17 撞上，v0.6.15 收尾）**：状态栏断言按 24 行
  硬编码（1;23r、24;1H、23;1H），而 shutil.get_terminal_size 在真终端返回实际
  高度（40 行窗口两条用例全红）、带 LINES 环境变量的伪终端同理；管道/脚本侧跑
  退回 fallback 24 恰好掩盖——「本地全绿、用户真机全红」与 pyc 同秒陷阱同款的
  环境依赖盲区。修复：StatusBarTests.setUp 全组 mock shutil.get_terminal_size 钉死
  80×24；规矩：写终端尺寸敏感的用例，一律 setUp 钉死尺寸，不看真机窗口脸色。
  附带发现：test_tui.py 的 if __name__ == "__main__" 曾被插在 StatusBarTests 类
  定义之前——直跑该文件时其后两组用例（状态栏 / 编辑器钩子）整体漏跑且零提示
  （unittest discover 不受影响，CI 一直是绿的才没暴露）；已移回文件末尾。
  教训：往测试文件里插代码别顺手落在 if __name__ 块旁边，插完直跑一次全文件核对用例数

## 当前待办快照

- **v0.6.15 已发（2026-12-17，随版同批推齐 main+tag+dev）**：状态栏第四坑修复
  （满屏启动救援，真机 A/B 探针 + 用户复测通过，继续观察二次启动路径）+
  anthropic 预设前移第 3 位（其后预设序号整体后移一位）+ --init 用例改按预设
  id 选；测试 467 → 470 全绿。发版批内补修：状态栏用例钉死 80×24（真实终端尺寸
  不再影响断言）、roadmap 里程碑 v0.6.12/0.6.13 行恢复（本批编辑事故）、README.en
  徽章与 0.6.15 段、status.md 文件级计数；`stash@{0}`（docs-wip，v0.6.13 发版文档
  半成品）核对 HEAD 已全部覆盖后清除
- **v0.6.14 已发（2026-12-16，随版同批推齐 main+tag+dev）**：厂商配置 B 批 =
  anthropic-messages 协议适配层——
  llm.py 双协议分层（payload/headers/响应/SSE 四层，事件归一同形）+ compatibility
  配置链贯通（config/providers/fallbacks/summary/review）+ anthropic 预设（末位）
  + CLI 放开 --compatibility anthropic；测试 446 → 467 全绿（本地假 /v1/messages
  端到端非流式与 SSE 全覆盖）；有 ANTHROPIC_API_KEY 时补一轮真机冒烟；
  CI 已验证双绿（main 54148cd / dev 8f5fb44，GitHub Actions runs 查证，发版后当日）；
  tools/release.py 的 MODULE_DESC 同步了 llm/providers/subagent/cli/tui 描述
- **v0.6.13 已发（2026-12-16）**：厂商配置 A 批三件——/model status（链路/
  延迟/连通性/Key 来源一屏）、模型清单缓存（~/.mini-agent/models-cache.json，
  24h + --refresh 强拉 + 失败退回）、审查模型分工（review_model，review 子代理
  独立客户端、不可用回落主模型）；测试 427 → 446 全绿，真机冒烟
  --list-models / --refresh / 缓存命中 / status 已过；随版同批推齐 main+tag+dev
  （release.py ls-remote 验证通过），发版提交含版本三处同步与双语徽章；
  顺手修了一处配置遗留：项目 config.json 补 provider=teleai（与顶层天翼端点对齐），
  预设合并去重改大小写不敏感；CI 已验证双绿（main 5ab589e / dev ec45705，
  GitHub Actions runs 查证，发版后当日）
- **下一步候选**：① 模型元数据（需先定数据源：内置表 / 配置声明 / 端点探测）；
  ② OpenClaw 配置导入（需一份真实 openclaw.json 样例）；③ 真机继续观察三类子代理
  选择准确性与状态栏手感（窄窗口/WT 深浅色）+ anthropic 真机冒烟（有 key 时）；
  ④ B 阶段 PyPI（命名已定稿 codemist，可启动）；⑤ worktree 并行（前置：可写子代理，未排期）；
  ⑥ 按真机反馈继续攒批
- **打包分发**：A 阶段已交付；**发行名定稿 `codemist`（2026-12-17 表单实测登记成功，
  命令名仍 miniagent；正式站 pending publisher 已配：codemist / Sogrey / MiniAgent /
  release.yml / pypi）**；命名劫难史与 PyPI 实际拦截规则（norm 归一化等价即拒，
  API 404 ≠ 可注册）详见 roadmap 命名史一节；pyproject 元数据与 release.yml 已同步
  （name / readme / license MIT / classifiers / urls / keywords，发版流水线
  tag 触发 → build → TestPyPI → PyPI → GitHub Release）；随版待办：TestPyPI 侧
  pending publisher（environment testpypi）+ 仓库 Environments 两个环境 +
  TESTPYPI_READY 变量；版本单一来源 dynamic 化与 release.py 三处同步逻辑的
  适配一起做（现在单改会让 --check 版本检查失效）

## 接手新对话的推荐开场

```
读 DEV-STATUS.md 了解项目现状与规则，然后 <本次任务描述>
```

> AI生成


