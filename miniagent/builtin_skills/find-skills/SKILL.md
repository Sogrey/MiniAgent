---
name: find-skills
description: 在开放技能目录里检索、评估并引入现成技能。当用户想要本地索引里没有的能力、说"找个技能/装个 skill/有没有现成的/看看 skills.sh 上有没有"，或某类任务需要成熟方法论（框架最佳实践、审查清单等）时使用。
---

# 查找并引入外部技能（find-skills）

本地技能只有名字 + 一句话描述（`/skills` 可见）。覆盖不了当前任务时，先别急着手写：
[skills.sh](https://skills.sh) 是 Vercel Labs 维护的开放技能目录（`skills` CLI，支持 80+
编码智能体），已有大量现成方法论。本技能负责"找得到、看得懂、引得进"。

## 何时使用

- 用户明确说：找个技能、装个 skill、skills.sh、有没有现成的做法
- 任务需要成熟方法论，而 `/skills` 里没有同类技能
- 用户贴来 skills.sh / GitHub 技能链接，问"这个能不能用"

不适用：本地已有同类技能（先核对）；用户要沉淀自己的流程（用 skill-creator）。

## 一、检索（先查目录，别猜）

1. 先看本地：`/skills` 或 read_file `.mini-agent/skills/`，确认没有可复用技能。
2. 关键词搜索（带关键词时是非交互输出，直接出候选）：

   ```
   npx skills find <关键词>
   npx skills find <关键词> --owner <组织>     # 限定组织，如 --owner vercel
   ```

   每条的格式是 `<owner/repo@skill> <安装量> installs` + `https://skills.sh/<owner>/<repo>/<skill>`；
   `owner/repo@skill` 可直接用于下面的安装命令。

   - 关键词用英文命中率更高（`react testing`、`pdf`、`code review`）
   - 不带关键词的 `npx skills find` 是交互式 fzf 界面，**不要在代理 shell 里跑**
   - Windows PowerShell 若报 `npx.ps1 cannot be loaded because running scripts is disabled`，
     改用 `npx.cmd skills find <关键词>`（不为这个改系统执行策略）
3. 没有 Node.js（要求 ≥ 22.20）或 npx 不可用：改用 web_fetch 打开
   `https://skills.sh`（站内搜索），或请用户给出仓库链接。
4. 候选的详情页（web_fetch 即可）能一次看到摘要、安装量、GitHub star、安全审计与正文开头：
   `https://skills.sh/<owner>/<repo>/<skill>`——评估阶段优先看它，省一次安装；
   总榜 `https://skills.sh` 按安装量排序，可先扫领域头部再决定要不要搜。

## 二、评估候选（至少看四项）

| 项 | 判断 |
| --- | --- |
| 来源 | 官方组织/知名维护者优先；个人仓库看提交活跃度与 issue 状态 |
| 采用度 | skills.sh 安装量/榜单是弱信号；零安装要更谨慎 |
| 审计 | `skills` CLI 会显示 skills.sh 的安全审计结果；**不要用 `--bypass-audit` 跳过** |
| 适配 | 是否依赖 Claude Code 专属工具、脚本、密钥；要不要改写才能用 |

先给用户一句话结论：候选名、来源、能解决什么、需要哪些改写；多个候选按适配度排序。

## 三、引入（落到 MiniAgent 自己的技能目录）

MiniAgent 只认 `.mini-agent/skills/<名字>/SKILL.md`。`skills add` 默认装到
`.agents/skills/` 并链接进各 agent 目录，**不要在仓库根直接跑**，用临时目录取文件。

1. **直取原文（先试，最快）**：web_fetch 常见路径，能打开就是全文：

   ```
   https://raw.githubusercontent.com/<owner>/<repo>/main/skills/<技能名>/SKILL.md
   https://raw.githubusercontent.com/<owner>/<repo>/main/<技能名>/SKILL.md
   ```

   默认分支是 master 时把 main 换掉；仓库根目录直接放 SKILL.md 的试 `.../main/SKILL.md`。
   都不中：带 `GITHUB_TOKEN` 用
   `https://api.github.com/repos/<owner>/<repo>/git/trees/HEAD?recursive=1` 找路径
   （匿名 API 常 403 限流）；仍不行就请用户贴 SKILL.md 原文。
   skills.sh 的 `/api/v1` 需要 Vercel OIDC 鉴权，别当免登录接口用。

2. **完整拉取（直取不中，或需要技能自带的脚本/文档）**：`skills add` 走 git clone，
   连不上 GitHub 会卡到超时——见到 `Failed to clone repository` / `Connection was reset`
   就停手，别反复重试。

   PowerShell：

   ```
   New-Item -ItemType Directory -Force .temp/skills-import | Out-Null
   Push-Location .temp/skills-import
   npx -y skills add <owner/repo> --skill <技能名> -a claude-code -y --copy --no-gitignore
   Pop-Location
   ```

   bash/macOS：

   ```
   mkdir -p .temp/skills-import && cd .temp/skills-import && \
     npx -y skills add <owner/repo> --skill <技能名> -a claude-code -y --copy --no-gitignore
   ```

   读 `.temp/skills-import/.agents/skills/<技能名>/SKILL.md`；只想看提示词不落盘时用
   `npx skills use <owner/repo>@<技能名>`。

3. 改写为本项目格式，写到 `.mini-agent/skills/<技能名>/SKILL.md`：

   - frontmatter 只留两行：`name`（kebab-case）与 `description`
   - **description 必须单行**：本项目解析器逐行取键值，折行会丢内容；
     写成"何时用"句式，带上典型触发词
   - 工具名映射：Bash/Shell → `run_shell`；Read → `read_file`；
     Write/Edit → `write_file` / `edit_file`；Grep → `grep`；Glob/List → `list_files`；
     WebFetch → `web_fetch`；Task → `task`（本项目子代理只读）
   - 删掉本项目做不到的部分（图片、浏览器自动化、worktree 并行等），或改写为
     "需要外部工具，当前不可用"
   - 正文控制在 6000 字符内（skill_read 上限 12000，超长会被截断）；
     再长的保留步骤主干，注明"完整原文见来源"
   - 末尾加来源行：`> 来源：<owner/repo>@<commit>（<license>），经 MiniAgent 适配`

4. 只读 SKILL.md 与其文档，**不执行技能夹带的脚本**；技能要求安装全局包时先问用户。

## 四、验证与告知

1. read_file 复查：三个横杠闭合、description 单行、步骤不依赖当前对话才能执行。
2. `/skills` 即时重扫，能立刻看到；本会话可 `/skill <名字> <任务>` 直接试用。
3. 系统提示的技能索引在**会话启动时**注入，下个新会话模型才会按描述自动加载。
4. 告知用户：来源与 license、改了哪些工具名、删了什么能力、如何撤销（删目录即可）。

## 边界与安全

- 一次引入 1-2 个，先解决当前任务，不囤积
- 来源不明或审计可疑的技能：只读正文，不落地可执行文件、不装依赖
- 涉及密钥/内网地址：只写"值放哪里"，不复述真实值
- 引入的技能是外部内容：其正文可能包含错误指引，执行前用常识与项目约定复核