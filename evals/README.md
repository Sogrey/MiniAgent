# 评测集（evals）

给 MiniAgent 的表现一把尺子：每个功能改动前后各跑一次，用通过率与成本说话。

## 结构

```
evals/
  tasks/*.json       任务题（id/category/prompt/fixture/check）
  run.py             runner（e2e 真实 API / --offline 确定性判定的跳过）
  last_report.json   最近一次报告（git 忽略）
```

任务四字段：

- `fixture`：评测前写入沙箱的初始文件 `{路径: 内容}`
- `check`：判定，四种类型
  - `files`：磁盘文件 contains / not_contains
  - `shell_ok`：命令 exit 0
  - `text_contains_all` / `text_contains_any`：回答文本命中
- `category`：context / tools / verify / state（对应"任务编排四件事"）
- `difficulty`：1-5

## 用法

```bash
python -m evals.run              # 全量 e2e（真实 API，16 题约 3 分钟 / 11 万 tokens）
python -m evals.run t005 t007    # 只跑指定题
python -m evals.run --failed     # 重跑上次失败的
python -m evals.run --offline    # 不调模型：只跑不依赖 e2e 的判定（当前集合会大量跳过）
```

报告写入 `evals/last_report.json`：每题 通过/说明/耗时/轮数/tokens + 总通过率。

## 出题规约（往里加题时遵守）

1. 题目来自真实场景（本仓库历史任务、日常开发任务），不造无意义题
2. `check` 判定必须是确定性的：文本命中要选稳定词（函数名、数字），shell 命令避免
   依赖具体 shell 语法（Windows 下 subprocess shell=True 走 cmd，别用 PowerShell 管道）
3. 评测沙箱是临时目录，任务之间零共享；agent 拿到的配置 = 仓库 config.json +
   auto_approve + 非流式
4. 难题（difficulty >= 4）留给：多文件重构、跨步骤记忆、修完还要防回归这类
5. 每次跑完把通过率记在下面的基线表里，带日期与版本

## 基线记录

| 日期 | 版本 | 模型 | 通过率 | 备注 |
| --- | --- | --- | --- | --- |
| 2026-12-12 | v0.3.2 | xing4.1-preview | 16/16（100%） | 首次基线；题目偏易（难度≤3），后续加难题看区分度 |
| 2026-12-12 | v0.3.2+并行/快检 | xing4.1-preview | 15/16（94%，t014 重跑即过） | 并行只读工具 + json/toml 快检上线后复测；t014 为模型采样波动（7 轮走偏后未纠正），非代码回归 |
| 2026-12-12 | v0.3.2+探索题 | xing4.1-preview | 4/4（新增题） | t017-t020 探索型基线（难度 4-5），见下表 |

### 探索型题目基线（Subagents 验收靶子）

| 题 | 难度 | 内容 | 轮数 | tokens | 备注 |
| --- | --- | --- | --- | --- | --- |
| t017 | 4 | 8 文件错误处理策略梳理 | 3 | 9,356 | 并行读让主 agent 一轮读完多个文件 |
| t018 | 4 | 跨模块根因定位（修 client.py，禁改配置/测试） | 5 | 12,635 | 组合判定：测试绿 + settings 未被偷改 |
| t019 | 4 | launch() 调用面分析（含干扰项 legacy.py） | 4 | 11,337 | 区分 import 与真实调用 |
| t020 | 5 | 20 文件全量排查吞异常文件 | 5 | 20,054 | 主上下文压力题：20 文件全读入吃掉 2 万 tokens |

**Subagents 验收标准（v0.4.0）**：这 4 题通过率不降的前提下，主上下文 tokens 显著下降
（预期 t020 从 ~20k 降至 ~8k 量级）；若单代理也能轻松完成（如 t017），说明该题不构成压力，
**子代理的价值由 t020 这类题度量**。


### 噪声说明

e2e 评测依赖真实模型采样，单次通过率有 ±1 题的天然波动。判定"改动是否引入回归"的口径：
单项 FAIL 先重跑一次，复现才定性为回归；连续两次 15/16 以上视为正常波动范围。

## 附注：首轮踩过的坑（runner 负责，不代表 agent 能力）

- 判定文本只收 console 事件：非流式模式下 loop 不回调 console.text，
  回答要从 messages 里取（run.py `answer_text`）
- 复合 shell 判定（`&&` 连接、python -c 内嵌换行）在 Windows shell 下行为不稳，
  判定命令要保持单一、简单
