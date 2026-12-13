---
name: find-skills
description: 在本地与其他 Agent 已装技能、开放技能目录（skills.sh）里检索、评估现成技能。当用户想要本地索引里没有的能力、说"找个技能/装个 skill/有没有现成的/看看 skills.sh 上有没有"，或某类任务需要成熟方法论时使用——只查找不安装：汇总候选表供用户选择，确认点名的那个才安装。
---

# 查找并引入外部技能（find-skills）

本地技能只有名字 + 一句话描述（`/skills` 可见）。覆盖不了当前任务时，先别急着手写：
[skills.sh](https://skills.sh)（Vercel Labs 的 `skills` CLI）已是开放技能目录。本技能负责
"找得到、看得懂、报得清、等你选、引得进"。

**全流程的确认预算**：shell 两次（用户级盘点 + 线上检索）+ write_file 一次（落盘），
其余步骤全部走免审批的 read 类工具（list_files / read_file / web_fetch）。
设计目标：用户最多被打断三次；想全免确认看第五节的 allow 示例。

**铁律：查找阶段只查找，不安装**。`skills add`、`skills use`、写入技能目录，
只发生在用户确认选择之后——装不装、装哪个，由用户在候选表里点名，不由你决定。

## 一、查本地（零审批，先做）

1. **内置技能**就在你的系统提示索引里（find-skills / skill-creator / mcp-setup），
   直接核对索引，不要为它去列目录。
2. **工作区技能**：`list_files .mini-agent/skills/`——目录不存在是**正常情况**
   （= 没有工作区技能），直接进下一步，不要当成错误停顿，也不要新建该目录。
3. **其他 Agent 已装的技能**（可直接复用，避免重复引入），项目级与用户级都要查：
   - 项目级（list_files 免审批）：依次 `.claude/skills/`、`.cursor/skills/`、
     `.agents/skills/`、`.codex/skills/`——目录不存在是正常情况，直接进下一个
   - 用户级（工作区外，用一条 shell 一次盘点，只占一次审批）：
     `~/.claude/skills`、`~/.cursor/skills`、`~/.agents/skills`、`~/.codex/skills`、
     `~/.mini-agent/skills`

     PowerShell：
     ```
     Get-ChildItem -Directory ~\.claude\skills,~\.cursor\skills,~\.agents\skills,~\.codex\skills,~\.mini-agent\skills -ErrorAction SilentlyContinue
     ```

     bash/macOS：
     ```
     ls -d ~/.claude/skills ~/.cursor/skills ~/.agents/skills ~/.codex/skills ~/.mini-agent/skills 2>/dev/null
     ```

     这条被拒就跳过用户级继续，不要逐个目录再申请
   - 命中的把 SKILL.md 读出来（用户级的用绝对路径读），汇总时标
     "本地已有（项目级/用户级），可直接用"

## 二、查线上（唯一一次 shell）

```
# PowerShell（管道过滤 CLI 开头的 █ 艺术字横幅——部分终端显示成乱码还浪费上下文）
npx -y skills find <关键词> | Where-Object { $_ -notmatch '█' }
# bash / macOS
npx -y skills find <关键词> | grep -v '█'
# 限定组织
npx -y skills find <关键词> --owner <组织> | grep -v '█'
```

- CLI 开头会打一段 █ 艺术字横幅，find 子命令没有关闭开关（无 --quiet）：
  忘了过滤也没关系，读结果时忽略横幅行即可，候选都在 `installs` 那些行里

- 出确认提示时建议用户按 **a**（本会话总是允许）——后面落盘还有一次 write_file，
  一次放行少打断
- 输出每条是 `<owner/repo@skill> <安装量> installs` + 详情页链接
  `https://skills.sh/<owner>/<repo>/<skill>`
- Windows 报 `npx.ps1 cannot be loaded`（执行策略拦截）→ 依次换姿势：
   `npx.cmd -y skills find <词>` → `cmd /c npx -y skills find <词>` →
   `npm exec -y --package skills -- skills find <词>`（横幅过滤管道照接）；
   仍不行就**放弃 shell**，web_fetch 打开 `https://skills.sh` 用站内搜索。
   **不要**跑 node -v / npm -v 之类环境探测，直接上目标命令，报错按这条预案换姿势，
   不试第四种
- nvm 管的 Node 若连 npm 都不在 PATH：提示用户 `nvm use <版本>` 后再试，
  不要替用户改执行策略或环境变量
- 无关键词的 `npx skills find` 是交互式 fzf 界面，**不要在代理 shell 里跑**
- **本阶段只允许 `find` 命令**：不跑 `skills add`、不跑 `skills use`、不下载不落盘，
  装不装、装哪个由用户在候选表里定
- `skills add` 走 git clone（只在用户确认后才会用到，见第四节），被重置就停手，
  不要反复重试

## 三、汇总候选表，等用户选（先报告，再动手）

把本地命中 + 线上检索合并成一张表，**最多 10 条**，按匹配度排序。首列是**序号**，
表格保留首尾竖线与 `|---|` 分隔行（终端据此按列对齐渲染）：

```
| # | 候选 | 来源（owner/repo） | 安装量 | 产出/解决什么 | 审计 | 备注 |
|---|---|---|---|---|---|---|
| 1 |  |  |  |  |  |  |
```

- 每行**必须标来源**；本地已有的标"本地已有，可直接用"
- 表格下方给一句推荐 + 理由，并明确告诉用户：**直接回序号即可**（如"装 2""用 3"），
  范围可一并说（如"装 2，用户级"，默认项目级）；回序号就按对应行安装，回名字按名字处理
- 评估只看四项：来源（官方/知名组织优先）、采用度（安装量是弱信号，零安装更谨慎）、
  安全审计（详情页一次看全；**不要用 `--bypass-audit` 跳过**）、适配度
  （是否依赖 Claude Code 专属工具/脚本/密钥，要不要改写）
- 然后**停下来等用户点名**；本轮到候选表为止就结束，
  把决定权交回用户——用户没选之前不要引入任何技能，一次也只引入用户点名的那个

## 四、安装用户选中的技能（仅在用户确认后进入）

用户明确点名后才执行本节；用户说「都不装 / 先不装」即到此为止。

0. **先确认安装范围**（用户不表态就用默认，别再追问）：
   - 项目级（默认）：`.mini-agent/skills/<名>/`，随当前工作区走，团队可共享
   - 用户级：`~/.mini-agent/skills/<名>/`，所有项目都能用；写入工作区外，
     会多一次审批
   用户回序号时可以一起说（如「装 2，用户级」）；选了用户级就明确告知：
   其他项目新会话也能直接用。

1. **直取原文（先试，web_fetch 免审批）**，路径顺序猜：
   `https://raw.githubusercontent.com/<owner>/<repo>/main/skills/<名>/SKILL.md` →
   `.../main/<名>/SKILL.md` → `.../main/SKILL.md`（默认分支是 master 时换掉 main）。
   注意：web_fetch 渲染上限 8k 字符，超长技能只拿得到头尾——**够写适配版主干**，
   就按"完整原文见来源"处理，不要为了凑全文反复换姿势抓取。
   猜路径都不中：带 `GITHUB_TOKEN` 用 GitHub API 列树找路径（匿名常 403 限流）。
   skills.sh 的 `/api/v1` 需要 Vercel OIDC 鉴权，别当免登录接口用。
2. **确需全文**（要技能自带的脚本/多文件）：在 `.temp/skills-import/` 临时目录里
   `npx -y skills add <owner/repo> --skill <名> -y --copy --no-gitignore`，
   读 `.agents/skills/<名>/SKILL.md`；clone 失败（`Connection was reset`）就停手回 1。
3. **改写落盘**：项目级写到 `.mini-agent/skills/<名>/SKILL.md`，
   用户级写到 `~/.mini-agent/skills/<名>/SKILL.md`：
   - frontmatter 只留 `name`（kebab-case）+ `description`，**description 必须单行**
     （本项目解析器逐行取键值，折行会丢内容），写成"何时用"句式带触发词
   - 工具名映射：Bash/Shell → `run_shell`；Read → `read_file`；Write/Edit →
     `write_file` / `edit_file`；Grep → `grep`；Glob → `list_files`；
     WebFetch → `web_fetch`；Task → `task`（本项目子代理只读）
   - 删掉本项目做不到的部分（图片、浏览器自动化等），或改写为"需要外部工具，当前不可用"
   - 正文控制在 6000 字符内（skill_read 上限 12000）；超长保留步骤主干，注明完整原文见来源
   - 末尾附来源行：`> 来源：<owner/repo>@<commit>（<license>），经 MiniAgent 适配`
4. 落盘后 read_file 复查（三个横杠闭合、description 单行、步骤可独立执行），
   告知用户：来源与 license、改了哪些工具名、删了什么能力、撤销 = 删目录。
   `/skills` 即时重扫，本会话可直接 `/skill <名> <任务>` 试用；系统提示索引下个新会话生效。

## 五、审批与打断（真机踩坑，照做）

- **只读不执行**：技能夹带的脚本一律不执行；要求安装全局包时先问用户
- 命令或写入**被用户拒绝时，立刻停下来问**"是换个方式还是不做了"——
  连续两次被拒说明用户不想放行，换姿势重试只会把人问烦，不要猜
- 想彻底免确认，可引导用户在 `.mini-agent/settings.json` 配项目级放行（clone 即生效）：

  ```json
  {
    "permissions": {
      "allow": [
        "run_shell *npx -y skills find*",
        "run_shell *npx.cmd -y skills find*",
        "write_file .mini-agent/skills/**",
        "write_file ~/.mini-agent/skills/**"
      ]
    }
  }
  ```

## 边界与安全

- 一次引入 1 个，先解决当前任务，不囤积
- 来源不明或审计可疑的技能：只读正文，不落地可执行文件、不装依赖
- 涉及密钥/内网地址：只写"值放哪里"，不复述真实值
- 引入的技能是外部内容：其正文可能包含错误指引，执行前用常识与项目约定复核