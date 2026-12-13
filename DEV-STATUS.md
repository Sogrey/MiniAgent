# MiniAgent 开发交接文档（DEV-STATUS）

> **新对话/新智能体接手入口：先读本文，再按需深入。**
> 更新约定：每次发版或阶段性收尾后更新本文（对话开场那句"先读 DEV-STATUS.md"就指它）。
> 历史能力账与每版细节见 [docs/status.md](docs/status.md)；
> 规划与打包待办见 [docs/roadmap.md](docs/roadmap.md)。

## 一句话现状（2026-12-13 · v0.6.4）

零依赖命令行编程智能体骨架，**功能开发收官、进入实测反馈驱动打磨期**：
四期规划全部交付（架构延伸 → 编排能力 → 生态接入 → 验证回路补完），v0.6.1-04
连续四版均为真机使用反馈的可用性修复。242 离线用例全绿，32 题真实 API 评测全绿，
main 停在 v0.6.4；dev 在此之上累计若干纯文档提交（交接文档、双语 README 刷新、
打包待办、docs 一致性清理），随下个功能版一起并回 main。

## 仓库与运行

- 本地：`F:\AIWork\CursorAgent的任务编排\mini-agent`
- 远程：github.com/Sogrey/MiniAgent（main 稳定 + dev 工作分支，tag 至 v0.6.4）
- 语言：Python 3.10+，**零第三方依赖**（运行不需要，开发建议有 ruff、可选 mypy）
- 跑测试：`python -X utf8 -m unittest discover -s tests`（Windows 下加 -X utf8 防编码抖动）
- 跑起来：`python -m miniagent -C <工作区>`（config.json 配端点，config.example.json 是样例）
- 评测（需真实 API）：`python -m evals.run`

## 提交与发版规则（接手必读）

### 分支与提交

- **dev 是日常分支，main 只收发版合并**；工作完成后 push dev，main 合并仅发生在发版时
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
7. 发版后真机冒烟（python -m miniagent 跑一圈核心路径）
8. **纯文档改动不发版**：只有 docs/README 变更时攒着，随下个功能版一起走

### 测试纪律

- 每个功能配测试，数量宁多勿少；全量必须绿才算完成
- ruff 检查改动文件；**存量 lint 警告不修**（如 test_tui.py 的 E741），只保证新增行干净
- 真机交互路径（input() y/n 确认等）无法离线单测的，走屏幕模拟器测试或真机冒烟，不强造

## 近四版发版史（打磨期的节奏参考）

| 版本 | 内容 | 来源 |
| --- | --- | --- |
| v0.6.1 | 内置技能兑底库（skill-creator / mcp-setup）+ MCP 配置兼容 | 收官巩固 |
| v0.6.2 | /mcp 命令 + 提示行右侧工作区路径 | 真机反馈 |
| v0.6.3 | 输入 / 自动弹命令菜单 + 子序列模糊匹配；mypy 偶发失败根因修复 | 真机反馈 |
| v0.6.4 | 聊天框 --resume 拦截 + 二次确认 | 真机反馈（模型空转 Bug） |

**打磨期工作流**：真机用 → 发现别扭 → 截图反馈 → 修复 + 测试 → 单独一笔提交 →
攒若干笔或用户要求时发版。v0.6.2-04 三版一天内完成，均为此模式。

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

## 已知坑（踩过的，别再踩）

- **mypy 增量缓存陈旧命中**：两次写入字节数相同时，(mtime, size) 快速信任路径可能
  命中旧缓存（测试里已用拨后 mtime 免疫；真机场景触发条件极苛可忽略）
- **Windows 编码**：Python 直跑不加 -X utf8 时测试输出可能乱码甚至偶发干扰断言；
  脚本一律 `python -X utf8`；PowerShell 里 grep/tail 不可用，用 Select-String/Select-Object
- **_render 类方法插入位置**：在渲染函数中间插新方法会把尾部 return 挤成死代码
  （editor.py 踩过，TypeError 而非语法错误，测试当场抓住）
- **pyproject.toml 改版本**用 PowerShell -replace 全量替换，别手编（BOM 会咬人）

## 当前待办快照

- **dev 未发版**：内置 find-skills（skills.sh 检索 / 评估 / 适配引入的方法论），
  两场真实 API 冒烟已过（检索候选、引入 anthropics/skills@pdf），测试 227 → 229；
  真机反馈已修一轮——Top10 候选表等用户选、盘点其他 Agent 已装技能、确认预算
  shell+落盘各一次（踩坑与 allow 免确认示例见 docs/status.md 打磨期节）；
  随下个功能版一起走（版本号与 docs 三件套届时同步）
- **dev 未发版（第二轮真机反馈，截图定位）**：TUI 工具树并行结果错位修复（FIFO
  回填，不再只剩一个勾）、Markdown 表格按列宽对齐渲染（单元格折行、表头加粗）、
  表格/结论不再读灰（DIM 只留给思考与工具过程）、find-skills 候选表序号列；
  测试 229 → 234
- **dev 未发版（第三轮真机反馈）**：用户级技能目录 `~/.mini-agent/skills/`
  （内置 < 用户级 < 工作区 < 插件，/skills 标来源）；find-skills 用户级盘点
  （一条 shell 一次查完）+ 安装范围先问清（项目级默认/用户级跨项目）+
  npx 失败预案扩链（npx.cmd → cmd /c → npm exec → 站内搜索）；测试 234 → 236
- **dev 未发版（第四轮真机反馈）**：执行期可见性——loop 可选 tool_exec 钩子 +
  Console TTY 转圈计时（`执行中… X.Xs`，非终端零输出），耗时工具不再长时间
  无输出；find-skills 检索命令过滤 █ 艺术字横幅（部分终端乱码）；测试 236 → 242
- **无排期功能开发**——收官后的节奏是真机使用驱动
- 打包分发准备（roadmap 末尾 A/B/C 清单）：包名 `mini-agent`（双平台空闲）待苏朝恒拍板，
  阻塞项是配置查找链要加 `~/.miniagent/config.json` 用户级层
- WebSearch 可配置端点：设计定稿（SearXNG / 天翼搜索），未排期
- README.en.md 与中文版 0.6.4 已同步；后续发版只补当版段

## 接手新对话的推荐开场

```
读 DEV-STATUS.md 了解项目现状与规则，然后 <本次任务描述>
```

> AI生成
