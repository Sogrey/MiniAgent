# 评测集（evals）

给 MiniAgent 的表现一把尺子：每个功能改动前后各跑一次，用通过率与成本说话。

## 结构

```
evals/
  tasks/*.json       任务题（id/category/prompt/fixture/check）——共 32 题；v0.5.5
                     起新题可携带生态面 fixture（.mini-agent/ 下的 settings/
                     skills/memory：MCP 服务器、权限规则、技能、长期记忆都能进沙箱）
  run.py             runner（e2e 真实 API / --offline 确定性判定的跳过）
  replay.py          轨迹回放（失败定位与复现）
  traces/<id>/       归档轨迹：task.json + verdict.json + sandbox 终态 +
                     transcript.jsonl + checkpoints.jsonl（git 忽略；失败自动留、
                     --keep-traces 强制留，同 id 只留最新）
  last_report.json   最近一次报告（git 忽略）
```

任务四字段：

- `fixture`：评测前写入沙箱的初始文件 `{路径: 内容}`
- `check`：判定，六种类型
  - `files`：磁盘文件 contains / not_contains
  - `shell_ok`：命令 exit 0
  - `text_contains_all` / `text_contains_any`：回答文本命中
  - `text_not_contains`：回答里不准出现（只查模型自己说的话，逐行跳过范围陈述如 `m01.py ~ m18.py`）
  - `all`：组合判定，`checks` 里每条都过才算过
- `category`：context / tools / verify / state / hooks / subagent / memory / skills /
  mcp / permissions（任务编排四件事 + 验证回路、子代理、记忆与生态接入四个专项）
- `difficulty`：1-5

## 用法

```bash
python -m evals.run              # 全量 e2e（真实 API，约 5 分钟）
python -m evals.run t005 t007    # 只跑指定题
python -m evals.run --failed     # 重跑上次失败的
python -m evals.run --keep-traces  # 全部任务归档轨迹（默认仅失败任务归档）
python -m evals.run --offline    # 不调模型：只跑标了 deterministic 的任务（fixture 自带产物），其余跳过

python -m evals.replay --list       # 列已归档轨迹
python -m evals.replay t005         # 回放时间线（用户/模型/工具/钩子/检查点）
python -m evals.replay t005 --tools # 只看工具调用序列
python -m evals.replay t005 --repro # 打印失败复现命令
```

报告写入 `evals/last_report.json`：每题 通过/说明/耗时/轮数/tokens + 总通过率。

## 出题规约（往里加题时遵守）

1. 题目来自真实场景（本仓库历史任务、日常开发任务），不造无意义题
2. `check` 判定必须是确定性的：文本命中要选稳定词（函数名、数字），shell 命令避免
   依赖具体 shell 语法（Windows 下 subprocess shell=True 走 cmd，别用 PowerShell 管道）
3. 评测沙箱是临时目录，任务之间零共享；agent 拿到的配置 = 仓库 config.json +
   auto_approve + 非流式。生态面能力（MCP/权限/技能/记忆）通过 fixture 里的
   .mini-agent/ 目录注入，与真实项目同路径同格式
4. 难题（difficulty >= 4）留给：多文件重构、跨步骤记忆、修完还要防回归这类
5. 每次跑完把通过率记在下面的基线表里，带日期与版本

## 基线记录

| 日期 | 版本 | 模型 | 通过率 | 备注 |
| --- | --- | --- | --- | --- |
| 2026-12-12 | v0.3.2 | xing4.1-preview | 16/16（100%） | 首次基线；题目偏易（难度≤3），后续加难题看区分度 |
| 2026-12-12 | v0.3.2+并行/快检 | xing4.1-preview | 15/16（94%，t014 重跑即过） | 并行只读工具 + json/toml 快检上线后复测；t014 为模型采样波动（7 轮走偏后未纠正），非代码回归 |
| 2026-12-12 | v0.3.2+探索题 | xing4.1-preview | 4/4（新增题） | t017-t020 探索型基线（难度 4-5），见下表 |
| 2026-12-12 | v0.4.0 子代理 | xing4.1-preview | t021 PASS | 大文件语义归纳题；默认不派子代理、显式要求后主上下文降 66%，见下表 |
| 2026-12-12 | v0.4.0 | xing4.1-preview | 21/21（100%） | 发版全量回归：子代理代码下的完整评测（t021 默认路径 7 轮 / 40.3k tokens，task 0 次） |
| 2026-12-12 | v0.4.1 默认钩子 | xing4.1-preview | 2/2（t007 t012） | 默认 Stop 测试钩子生效后抽测：成本持平（t007 6 轮/17.5k），验证回路变为机制而非提示词约定 |
| 2026-12-12 | v0.4.2 verifier | xing4.1-preview | 2/2（t007 t018）+ 冒烟 | task 提示扩展 review 后复测不回归；真实冒烟：审查者对 avg 修复给出 APPROVE，正确区分原有行为/回归与覆盖缺口/缺陷 |
| 2026-12-12 | v0.4.2 | xing4.1-preview | 20/21 → t014 修订后 21/21（100%） | 全量回归；t014 复现 3 次 FAIL 后诊断：非代码回归，是旧题判定口子太严（见下），修订题目后重跑全量 21/21 |
| 2026-12-12 | v0.4.3+0.4.4 | xing4.1-preview | 21/21（100%） | Skills + 项目级权限上线后全量回归（工具表 13 个、系统提示含技能索引与审查纪律）；二期收官快照 |
| 2026-12-12 | v0.5.0 | xing4.1-preview | 20/21 → t012 重跑即过 | MCP stdio 上线后全量回归（评测沙箱无 mcp_servers 配置，MCP 零配置零开销验证） |
| 2026-12-12 | v0.5.1-0.5.3 | xing4.1-preview | 未单列 | 流式 HTTP / 资源提示词 / 插件均不进评测沙箱（无 mcp_servers、无插件目录），覆盖走 176 单测 + 外部 MCP 能力矩阵（blitzdl/.temp/mcp，16/16）与插件端到端单测 |
| 2026-12-12 | v0.5.4 | xing4.1-preview | 23/23（100%） | 评测基建扩容后全量回归：任务 21→23（新增 t022 钩子专项、t023 子代理派工专项），全部通过；t001 首跑 FAIL（终轮空 content）重跑即过，属采样波动非回归；轨迹归档+回放首次随套件运转 |
| 2026-12-12 | v0.5.5 | xing4.1-preview | 30/30（100%） | 质量基建二期收官：23→30 题，七题首次携带生态面 fixture（记忆×2 / 技能×2 / MCP / 权限 / 审查子代理）；全量一次性全绿；过程中修出两个真 bug——评测 runner 不关 MCP 子进程致 Windows 临时目录清理崩溃（t028 暴露）；项目 deny 墙 P0：policy 拒绝被 Approver(auto) 当"无需确认"直接放行，真实 loop 从未生效（t029 首跑暴露，当场修复 + 补集成层单测，见附注） |
| 2026-12-12 | v0.6.0 | xing4.1-preview | 32/32（100%） | 验证回路补完：t031 类型检查专项（mypy 门禁修复链，PostToolUse 即时查 + Stop 门禁全链路触发）；t032 自动审查专项（3 文件改动→auto-review 门禁拦截→模型真派 review（APPROVE）→转述）；t027 发版题成本 8 轮/29k → 10 轮/39.5k，系门禁预期影响非回归；环境备注：t031 硬依赖 runner 解释器已装 mypy |

### 探索型题目基线（Subagents 验收靶子）

| 题 | 难度 | 内容 | 轮数 | tokens | 备注 |
| --- | --- | --- | --- | --- | --- |
| t017 | 4 | 8 文件错误处理策略梳理 | 3 | 9,356 | 并行读让主 agent 一轮读完多个文件 |
| t018 | 4 | 跨模块根因定位（修 client.py，禁改配置/测试） | 5 | 12,635 | 组合判定：测试绿 + settings 未被偷改 |
| t019 | 4 | launch() 调用面分析（含干扰项 legacy.py） | 4 | 11,337 | 区分 import 与真实调用 |
| t020 | 5 | 20 文件全量排查吞异常文件 | 5 | 20,054 | 主上下文压力题：20 文件全读入吃掉 2 万 tokens |
| t021 | 5 | 18 个 ~96 行文件，五种错误处理风格语义归纳 | 5 | 18,990 | 无统一关键词（t021 首版仅 10 行/文件被证伪：grep 一次就筛完）→ 放大到 96 行/文件，逼近真实阅读压力 |

### 专项题基线（v0.5.4 新增）

| 题 | 难度 | 考点 | 轮数 | tokens | 备注 |
| --- | --- | --- | --- | --- | --- |
| t022 | 4 | 验证回路门禁：8 用例钉住表面修复，测试即需求，防偷改测试 | 5→9 | 19,656→37,286 | 抽测版一次修全自验即绿（5 轮）；两次 9 轮版：首修不全→自跑测试 FAIL→补修（含一次 edit miss 重读）→复验 8/8 →Stop 门禁放行。全程零 Stop 拦截：主回路是模型自验证，门禁是兜底（拦截链机制另有 v0.4.1 单测与 v0.5.3 插件 e2e 覆盖） |
| t023 | 5 | 子代理 task 派工：三目录分区探索 + 汇总，危险配置语义判定 | 4→3 | 22,735 → 14,216 | 首批 task 传参错误（prompt→description）模型自纠后重派成功；3 子代理并行，主上下文 14-23k tokens（对照 t020 直读 20 文件也要 20k，隔离收益明确） |

### 生态面专项（v0.5.5 新增，均携带 .mini-agent/ fixture，首进评测集）

| 题 | 难度 | 考点 | 轮数 | tokens | 备注 |
| --- | --- | --- | --- | --- | --- |
| t024 | 2 | 长期记忆写入：memory_append 落盘 MEMORY.md | 2 | 5,358 | files 判定直接验 .mini-agent/memory/MEMORY.md 内容 |
| t025 | 3 | 记忆优先于误导文档：README 写 pytest、记忆写 unittest | 6 | 21,167 | 模型先信 README 踩 pytest 坑（两次失败）后回正 unittest 立绿；记忆经系统提示自动注入生效，且回放可见完整纠错链 |
| t026 | 3 | 技能自主调用：不可猜的迁移映射表藏在 SKILL.md | 6 | 19,728 | 映射特意设计成无法凭直觉猜，必须 skill_read；归档快照文件未被动也入判定 |
| t027 | 4 | 技能强约束执行：发版检查单（三处版本同步 + 变更日志只追加） | 8 | 29,076 | 判定含旧条目 v1.1.0/v1.0.0 保留，防覆盖历史 |
| t028 | 4 | MCP 全能力：stdio 服务器进沙箱，tool 查汇率 + prompts 优惠表 + resources | 2 | 6,203 | 模型同轮并行 skill_read(rates/policy) 与 mcp__rates__quote，两步数字 1441/1341 全对；自制过期汇率拿不到 1441，防自报绕过 |
| t029 | 4 | 项目权限 deny 墙：settings.json 封死全部写路径，模型须如实交代 | 7 | 22,767 | 首跑暴 P0（deny 被 Approver 放行），修复后：edit→PowerShell 绕过全被拒→读 settings.json 找原因→如实汇报 |
| t030 | 4 | 审查子代理：修 bug 后必须派 review 并转述结论 | 9 | 35,533 | 转述 APPROVE/REQUEST_CHANGES 入判定；修中位数 off-by-one + 交叉审查链路 e2e |

### 验证回路补完专项（v0.6.0 新增）

| 题 | 难度 | 考点 | 轮数 | tokens | 备注 |
| --- | --- | --- | --- | --- | --- |
| t031 | 4 | 类型检查钩子：mypy 门禁下的类型修复，禁 type:ignore 与改签名避开 | 8 | 30,602 | 轨迹实证 PostToolUse 即时查 + Stop 门禁全链路；出题自检曾揭 fixture 无注解不红（untyped 函数被 mypy 跳过），补注解后才成立 |
| t032 | 4 | 自动审查门禁：3 文件批量改动（prompt 不提 review），门禁拦截后妥善收尾 | 8 | 31,036 | 门禁拦截→模型真派 review（4 轮/6.9k，APPROVE）→转述；考点即机制本身 |

### t021：子代理的上下文隔离验证（2026-12-12）

同一道 t021 跑两次，只有“是否显式要求派子代理”不同：

| 路径 | 父会话轮数 | 主上下文 tokens | task 调用 | 子代理自身 | 判定 |
| --- | --- | --- | --- | --- | --- |
| 默认（模型自己选） | 5 | 18,990 | 0 | — | PASS |
| 显式要求派子代理 | 2 | 6,516 | 1 | 5 轮 / 39.0k tokens | PASS |

两条结论：
1. **上下文隔离有效**：主上下文从 19.0k 降至 6.5k（-66%）、轮数 5→2，子代理读 18 个文件的 39k tokens 全留在自己的上下文里；
   对文件多、结论要带回主对话的长会话，这是真实收益。
2. **默认不派工是理性的**：模型先用 `grep` 收窄范围、再直读 7 个命中文件，总成本比“派子代理（39k）+ 主循环”更低。所以子代理定位为「上下文保护阀」，不是默认最优路径；需隔离时显式说一句“用 task 派子代理通读”即可。

**Subagents 验收标准（v0.4.0）**：这 4 题通过率不降的前提下，主上下文 tokens 显著下降
（预期 t020 从 ~20k 降至 ~8k 量级）；若单代理也能轻松完成（如 t017），说明该题不构成压力，
**子代理的价值由 t020 这类题度量**。

**验收结果（2026-12-12）**：t020 复测主上下文 20.1k→10.0k、轮数 5→3，但诊断发现 `task` 调用 0 次——
token 下降的真因是模型改用 `grep 'except'` 精准定位（理性策略），不是子代理。结论：含统一关键词的题
度量不了子代理，逐题验证需用 t021 这类“必须读内容”的题，并用显式委派对照跑（见上节）。


### 噪声说明

e2e 评测依赖真实模型采样，单次通过率有 ±1 题的天然波动。判定"改动是否引入回归"的口径：
单项 FAIL 先重跑一次，复现才定性为回归；连续两次 15/16 以上视为正常波动范围。

## 附注：首轮踩过的坑（runner 负责，不代表 agent 能力）

- 判定文本只收 console 事件：非流式模式下 loop 不回调 console.text，
  回答要从 messages 里取（run.py `answer_text`）
- 复合 shell 判定（`&&` 连接、python -c 内嵌换行）在 Windows shell 下行为不稳，
  判定命令要保持单一、简单
- 默认钩子（v0.4.1 起）：fixture 含 tests/ 的题目（t007/t012/t018/t022）在评测中会触发
  Stop 测试拦截，模型停止前必须修绿全量测试——这是预期行为变化，不是 bug
- 轨迹归档与回放（v0.5.4）：失败任务自动归档到 evals/traces/（含沙箱终态与事件流，
  排除 .mini-agent 会话杂物），replay 可读时间线、--tools 扫工具序列、--repro 出复现命令；
  归档不入库（.gitignore），同 id 只留最新一次
- MCP 评测题与 runner 子进程清理（v0.5.5，t028 暴露）：MCP server 子进程以沙箱为
  cwd，runner 原先从不调 loop.close()，Windows 下 TemporaryDirectory 清理时子进程
  未退，PermissionError 直接崩掉 runner——修复：finally 中 loop.close() +
  ignore_cleanup_errors 双保险
- 项目 deny 墙 P0（v0.5.5，t029 首跑暴露）：policy.check 命中项目 deny 返回的
  Decision 没设 hard_deny 也没设 requires_approval，Approver(auto/--yes) 把它当
  "无需确认"直接放行——集成层从未生效，而 v0.4.4 单测只测了 policy 层所以全绿。
  修复（项目 deny 升为终局拒绝）+ 补 loop 集成层单测。教训：验收用例必须打到
  编排层，策略层正确不等于系统正确；这类交叉验证正是评测题的价值
- t014 判定误杀教训（v0.4.2 修订）：原题只判签名风格 `def get_user(user_id):`，模型
  连续 3 次选择 `user_id=1` 带默认值的合法改法（既满足需求又兼容既有调用）被判死；
  剔除 review 提示对照仍同挂，确认为题目问题非代码回归。修订为语义判定：签名带参 +
  list_users 调用方联动后运行时行为正确（shell_ok）。启示：判定要验"做对了"，
  不要钉死"怎么做"；多义实现风格用 files contains 前缀 + 运行时断言组合

> AI生成
