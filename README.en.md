<div align="center">

# 🤖 Agmind

**Agent mind for your codebase.**

Python 3.10+ · stdlib only · any OpenAI-compatible endpoint · hand-rolled terminal TUI · MCP / Skills / Hooks / Plugins / 3-level memory

[English](README.en.md) | [简体中文](README.md)

[![version](https://img.shields.io/badge/version-0.10.0-olive.svg)](#changelog)
[![python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![deps](https://img.shields.io/badge/dependencies-0-green.svg)](pyproject.toml)
[![tests](https://img.shields.io/badge/tests-543%20passing-brightgreen.svg)](#tests)

</div>

---

> **Agmind** /ˈæɡmaɪnd/ — **ag**(ent) + **mind**: agent mind for your codebase.
>
> Agmind is the renamed successor of **MiniAgent**. It is a terminal-first autonomous
> agent, designed to explore source trees, analyze code, fix bugs, refactor and complete
> programming tasks from natural language instructions. Renamed in v0.8.0 — package,
> repo, command and data directory are all `agmind` now (the v0.7.0 release remains on
> PyPI under the former distribution name `codemist`; the PyPI `miniagent` package is an
> unrelated Flask framework).

Agmind takes apart the core of "agent programming" and looks inside: Agent
Loop, tool layer (ACI), context compression, permission sandbox, session
checkpoints. It is not a product — it is a field you can experiment in. Swap
the model for any OpenAI-compatible endpoint (TeleAI MaaS, DeepSeek, Qwen,
Ollama, vLLM) and it runs; swap the tools for your domain's tools, and you can
validate the orchestration hypothesis of a "domain agent".

The terminal UI is also hand-rolled — no prompt_toolkit / rich / readline:
a bordered input box (Enter to send, Ctrl/Shift+Enter for newline, CJK soft
wrap, Tab completion menu, history, freezes into a user message card on submit),
streaming Markdown, CJK hanging indent, code-block syntax highlighting, and a
collapsible reasoning panel — all in `agmind/editor.py`, `markdown.py`,
`highlight.py`, and `theme.py`.

Three levels of memory: in-window auto compression (keeps the task header plus
the recent window when over budget), session snapshots (restore with
`--resume`), and cross-conversation long-term memory (`.agmind/memory/`:
a MEMORY.md the model can append to, plus automatic per-day session logs;
injected into every new conversation; chit-chat is rejected, duplicates
skipped). See [docs/architecture.md](docs/architecture.md) (Chinese) for details.

On Windows, raw key events (`ReadConsoleInputW`) distinguish `Ctrl+Enter` from
plain Enter — character-layer terminals translate both into `\r`; only
keycode + modifier state is reliable. Falls back automatically when no console
is available.

## Quick Start

Requires Python 3.10+, no third-party dependencies.

### Install

```bash
# pip (either way)
pip install agmind

# uv (recommended, isolated tool installation)
uv tool install agmind

# Mainland-China networks can use the TUNA mirror
pip install agmind -i https://pypi.tuna.tsinghua.edu.cn/simple
```

The installed command is `agmind`; running from source with
`python -m agmind` still works.

> The development channel (tracking main) is still available via Git:
> `pip install git+https://github.com/Sogrey/agmind` (non-release commits,
> not recommended for daily use).

### First-run configuration (pick one)

```bash
agmind --init   # interactive wizard: pick a provider with ↑/↓ arrows (TeleAI / DeepSeek / … / custom) →
                   # paste key (echoed locally; on 401 the wizard asks again instead of proceeding) →
                   # the models available under that key are listed; ↑/↓ to pick the default model
                   # (switchable anytime in chat with /model); writes user-level ~/.agmind/config.json;
                   # re-run to configure more providers (previous ones are kept)
```

![--init provider wizard: ↑/↓ selection, configured providers highlighted, key hints in the footer](docs/screenshot-init.png)

**Migrating from OpenClaw** (with an existing openclaw.json): `agmind --import-openclaw [path]` —
providers, protocol, model metadata and the default model merge into `~/.agmind/config.json`
in one step; the previous config is backed up as `.bak`.

- Env vars: `agmind_API_KEY` / `OPENAI_API_KEY` (highest priority)
- Project config: `cp config.example.json config.json`, then fill in api_key (git-ignored)
- Lookup chain: env vars > workspace `config.json` > user-level `~/.agmind/config.json` >
  legacy `.agent/config.json` (fallback only when neither user-level nor root config exists).
  Files merge per key, so a project can override just `model` and inherit a global key;
  `--config <path>` reads only that file, no layering

### Run

```bash
# Interactive (current directory is the workspace by default)
agmind
agmind -C /path/to/repo

# Explicit config file outside the lookup chain
agmind --config config.json -C /path/to/repo

# One-shot execution (for CI)
agmind -C /path/to/repo -p "run the tests and fix failures" --yes --max-turns 30

# Read-only / plan mode: look but don't touch
agmind -C /path/to/repo --plan -p "outline the auth flow of this project"
```

### Trust & safety

- Keys stay on your machine (config.json or env vars); no telemetry, no relay — requests go only to your base_url
- All tools run locally; writes and routine commands are confirmed by default, sensitive paths (`.env`, `.ssh`, …) are hard-denied
- `--yes` skips write/routine-command confirmations; use it only in controlled repos or CI (high-risk commands are still confirmed)

> `config.example.json` is a secret-free sample; `config.json` holds real keys
> and is excluded via `.gitignore`. Configs at the legacy path
> `.agent/config.json` are still read (fallback). Session data lives
> under `.agmind/sessions/`.

### Configuration Reference

| Field | Default | Description |
| --- | --- | --- |
| `provider` | empty | Active provider id (teleai / deepseek / …); empty = top-level fields |
| `providers` | {} | Reserved per-provider blocks `{id: {base_url, api_key, model}}`; `--init` merges into it |
| `base_url` | OpenAI official | OpenAI-compatible endpoint (TeleAI MaaS / DeepSeek / Qwen / Ollama / vLLM); explicit top-level beats the provider block |
| `model` | gpt-4o-mini | Model name; fetch the real list via `/model list` or `--list-models` |
| `api_key` | empty | Secret; can also come from the provider block or a provider-specific env var (e.g. `TELEAI_API_KEY`); `agmind_API_KEY` / `OPENAI_API_KEY` win |
| `temperature` | 0.1 | Sampling temperature |
| `timeout` | 120 | Per-request timeout (seconds) |
| `stream` | true | Streaming output; disable with `--no-stream` |
| `max_turns` | 40 | Max tool-call turns per task |
| `context_budget_tokens` | 96000 | Estimated tokens over this triggers auto compression |
| `keep_recent_tokens` | 24000 | Recent window kept during compression |
| `max_output_chars` | 12000 | Char cap per tool result entering context (head 60% + tail 40%) |
| `shell` | auto | Empty picks PowerShell / bash per platform |
| `allow_outside_workspace` | false | Allow paths outside the workspace (each access still confirmed) |
| `auto_approve` | false | Auto-approve writes and routine commands (high-risk commands still confirmed one by one); `--yes` |
| `read_only` | false | Read-only / plan mode, no writes or mutating commands; `--plan` |
| `deny_globs` | see sample | Sensitive-path rules; matches are hard-denied for read and write |
| `session_root` | .agmind/sessions | Session data directory (relative paths resolve against the workspace) |
| `subagent_enabled` | true | Allow the main agent to dispatch read-only subagents via `task` |
| `subagent_max_turns` | 15 | The subagent's own turn budget (independent of the main loop) |
| `subagent_max_tokens_chars` | 4000 | Char cap of the subagent summary fed back to the main context |
| `subagent_research_max_turns` | 25 | Turn budget of the research web subagent (network trial-and-error costs more turns) |
| `subagent_write_max_turns` | 20 | Turn budget of the write subagent (read files + edit code + run tests, longer than read-only) |
| `subagent_parallel_max_jobs` | 4 | Max jobs per `task(parallel=[...])` dispatch (one git worktree copy per job) |
| `model_meta` | {} | Model metadata declarations: `{"model-or-prefix*": {context_window, max_output, reasoning, vision, cost_in, cost_out}}`, field-level overrides of the built-in table; declaring cost_in/cost_out (USD / 1M tokens) enables `/cost` estimation |
| `websearch` | engine=bing | Web search: bing by default (keyless, reachable from CN); engine also searxng (base_url + optional api_key) / custom (url_template with {q} + JSON field mapping); enabled=false unregisters web_search |
| `default_hooks` | auto | Zero-config default hooks (verification loop): auto = don't inject if the user configured hooks; on = always append; off = disabled |
| `auto_review` | auto | Automatic review gate: blocks once when changed files reach the threshold and no review subagent was dispatched (then lets it pass to avoid loops); on treats the threshold as 1; off disables |
| `auto_review_files` | 3 | Changed-file threshold that triggers the review gate |
| `mcp_enabled` | true | Master switch for MCP external servers (server list lives in workspace `.agmind/settings.json`) |
| `mcp_call_timeout` | 60 | Per-call MCP timeout (seconds) |

Fields starting with `_` are comments and ignored; other unknown fields are
reported as ignored at startup.

Config files merge per key: env vars > workspace `config.json` > user-level
`~/.agmind/config.json` > legacy `.agent/config.json` (read only when neither
user-level nor root config exists); `/config` shows which files were actually loaded.

### Model providers

Eleven built-in presets (pick by number in `--init`; Anthropic comes third, right after
the two primary providers):

| id | Provider | OpenAI-compatible base URL | Provider env var |
| --- | --- | --- | --- |
| `teleai` | TeleAI (Xingchen MaaS, recommended) | `https://api-maas.teleai.com.cn/v1` | `TELEAI_API_KEY` |
| `deepseek` | DeepSeek | `https://api.deepseek.com/v1` | `DEEPSEEK_API_KEY` |
| `anthropic` | Anthropic (Claude, official) | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` |
| `dashscope` | Alibaba Cloud Bailian (Qwen) | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` |
| `zhipu` | Zhipu GLM | `https://open.bigmodel.cn/api/paas/v4` | `ZHIPUAI_API_KEY` |
| `moonshot` | Kimi (Moonshot) | `https://api.moonshot.cn/v1` | `MOONSHOT_API_KEY` |
| `siliconflow` | SiliconFlow | `https://api.siliconflow.cn/v1` | `SILICONFLOW_API_KEY` |
| `volcengine` | Volcano Ark (Doubao) | `https://ark.cn-beijing.volces.com/api/v3` | `ARK_API_KEY` |
| `openai` | OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| `ollama` | Ollama (local) | `http://localhost:11434/v1` | none |
| `custom` | Custom (any OpenAI-compatible endpoint) | your own | — |

Config structure (same as `config.example.json`) — reserved providers form an array
(one entry per provider, each with an `id`); a conversation talks to exactly the one
picked by `provider`:

```json
{
  "provider": "teleai",
  "providers": [
    {"id": "teleai", "base_url": "https://api-maas.teleai.com.cn/v1", "api_key": "sk-…", "model": "Xing4.1-Preview"},
    {"id": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-…", "model": "deepseek-chat"}
  ]
}
```

- `providers` is an array (one entry per provider); `--init` appends and keeps the others;
  the legacy object form `{"teleai": {…}}` still loads and migrates to the array on the next `--init` update
- Precedence: env vars > top-level `base_url` / `model` / `api_key` (explicit override) > the `providers` entry whose `id` matches > preset defaults
- Provider-specific env vars (e.g. `TELEAI_API_KEY`) are recognized automatically
- In-session: `/provider` lists/switches providers, `/model list` fetches the real model list from the endpoint (GET `/models`), `/model <ID>` switches
- `/model status` shows the whole chain at a glance: provider, endpoint, primary model, key source,
  fallback chain, summary/review models, last first-byte latency, connectivity and list-cache age
- Model list cache (`~/.agmind/models-cache.json`, reused for 24h): `/model list` and `--list-models`
  stop hitting the network after the first call; `--refresh` forces a fetch; on network failure the stale
  cache is used with a note, falling back to preset suggestions when no cache exists

One-shot overrides (not persisted; flag names follow the OpenClaw habit):

```bash
agmind --provider teleai --model Xing4.1-Preview
agmind --custom-provider-id my-local-model \
         --custom-base-url http://localhost:8000/v1 \
         --custom-model-id deepseek-coder-v2 \
         --custom-api-key "your-api-key-if-needed" \
         --custom-compatibility openai
agmind --list-models   # fetch and print the endpoint's model list, then exit
agmind --list-models --refresh   # ignore the local cache and refetch
```

 > `--compatibility` accepts `openai` (default, /chat/completions + Bearer) or `anthropic`
> (official Messages API, /messages + x-api-key + anthropic-version); `--api-key` applies to this process only.

Slash commands: typing `/` auto-opens the command menu (with descriptions,
filters as you type, ↑↓ to select, Enter to accept, Esc to close); matching is
not prefix-only — `/cst` hits `/cost` (subsequence fuzzy matching, prefix hits
always rank first); ↑↓ browses history.

**Input box keys**: Enter sends; Ctrl+Enter (or Shift+Enter) inserts a newline
for multi-line messages; Ctrl-C clears input or interrupts the current turn;
Ctrl-D exits; typing `/` auto-opens the command menu (Tab also works).

```text
/help     command list      /clear    clear context
/compact  compress now      /undo     undo last file change
/cost     token usage       /todo     show task list
/config   current config    /model    view or switch model (list = fetch)
/provider provider switch  /auto     auto-approve toggle
/plan     read-only mode    /skills   skill list
/skill    run with skill    /mcp      server list
/think    reasoning toggle  /exit     exit (Ctrl-D)
```

### Hooks: Making Verification a Mechanism

Configure lifecycle hooks in `.agmind/settings.json` — e.g. force tests
after every code change:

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

Five events: `PreToolUse` / `PostToolUse` / `Stop` / `UserPromptSubmit` /
`SessionStart`. Template variables: `{tool}` `{path}` `{command}` `{session}`
`{cwd}`. Exit-code semantics: 2 = block (reason fed back to the model);
1 = proceed + stderr fed back; 0 = silent. Crashes or timeouts (30s) are
treated as 1 and never break the main loop; zero overhead with no
configuration.

### MCP: Plugging into the External Tool Ecosystem

Configure MCP servers in `.agmind/settings.json` (stdio local subprocess or
StreamableHTTP remote) and their tools appear in the model's tool table:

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

Both transports share one format: `command` means stdio; `url` (or
`type: "http"`) means StreamableHTTP — responses are parsed as JSON or SSE,
auth headers pass through, and Mcp-Session-Id is automatically replayed.
Servers may also provide **prompts** (indexed alongside local skills, fetched
via the same skill_read, named `<server>/<prompt>`) and **resources** (each
resource becomes a zero-argument read-only tool `mcp__<server>__res_<name>`).
Once connected, tools register with qualified names like
`mcp__filesystem__read_text_file`; calls go through the same approval pipeline
as built-in tools (confirmed per call by default; project permission rules like
`mcp__filesystem__*` can allow a whole group) and the same output truncation.
Server crashes/timeouts never break the main loop; subagent sessions do not
connect to external servers.

`/mcp` lists all configured servers (connected ones with tool/prompt/resource
counts, failed ones with reasons); `/mcp <server> [task]` pins that server as
the primary for the task (e.g. `/mcp demo echo a hello`); `/mcp de<Tab>`
completes server names; with nothing configured it points you to
`/skill mcp-setup` for guided setup.

### Plugins: Packing a Team Workflow into One Directory

A plugin = a container of existing building blocks; drop it in and everything
takes effect (`.agmind/plugins/<name>/` or `--plugin <path>`):

```
.agmind/plugins/release/
  manifest.json        # {"name": "release", "description": "release flow", "mcp_servers": {...}, "hooks": [...], "permissions": {...}}
  skills/…/SKILL.md    # skills (same-name plugin wins: team conventions override personal)
  commands/*.md         # slash commands (same-name plugin wins)
```

Hooks and MCP servers use append semantics (workspace first, plugin after);
permission denies all take effect, allows can skip per-call confirmation; a
broken plugin is skipped entirely without breaking startup.

### File Commands: Team Conventions Without Code Changes

Drop a markdown file into `.agmind/commands/` and it becomes a slash
command:

```markdown
---
description: Deploy to a given environment
---

Please deploy the {env} environment; run tests first, then push images.
```

Type `/deploy staging` and go; built-in commands win name collisions; the
auto-opened command menu lists file commands too.

### Session Management

- `/sessions` lists past sessions (time + first-user-message summary, new → old)
- Restore: `agmind --resume <index-or-ID>` (index = the /sessions list
  number); typing `--resume <ID>` directly in the chat box works the same —
  intercepted in place, confirmed with a prompt, then switches sessions; never
  sent to the model
- Fork: `/fork <index-or-ID>` copies the snapshot and opens a new exploration
  route from that point; the original is untouched

## Implemented Mechanisms

| Mechanism | Description |
| --- | --- |
| Agent Loop | Streaming output → tool_calls → execute → feed back → repeat until no more tool calls |
| **Model providers** | 11 presets + dual-protocol adapter: `openai` = /chat/completions + Bearer (default), `anthropic` = Messages API (/messages + x-api-key, anthropic-version header, max_tokens default 8192); `providers` blocks + `provider` selection, blocks/presets may declare `compatibility`, `/provider` switch swaps the protocol; `--init` wizard; `/provider` switch, `/model list` (24h cache + `--refresh`) and `/model status` chain check; `summary_model` summary split, `review_model` review split (falls back to primary); mixed-protocol fallbacks supported |
| Tools | read / write / edit / list / grep / shell / todo×2 / memory_append / memory_read / **web_fetch** / **web_search** / **task** / **skill_read** / **merge_worktree** (15 total) |
| Permissions | deny > ask > allow; hard denials, per-call confirmation for high risk, workspace path sandbox, sensitive-file rules, **project-level rules** (settings.json permissions, effective on clone) |
| Context | Token estimation, head/tail truncation of tool output, compression by "indivisible units", orphan tool_call cleanup |
| Memory | Three levels: in-window compression → session snapshots `--resume` → cross-conversation long-term memory (MEMORY.md + daily logs, auto-injected into new conversations, chit-chat rejected); logs flushed per turn (kill-safe), recording only task/action/result, no noise |
| **Hooks** | 5 lifecycle hooks: PreToolUse/PostToolUse/Stop/UserPromptSubmit/SessionStart; exit 2 blocks, 1 feeds back, 0 silent; crashes/timeouts never break the main loop; zero overhead with no config |
| **File commands** | `.agmind/commands/*.md` loaded as slash commands, frontmatter description + positional-arg templates; built-ins win name collisions |
| **Sessions** | `/sessions` list (summaries), `--resume <index-or-ID>`, chat-box `--resume` (confirmed switch), `/fork` snapshot fork |
| Session internals | JSONL event log, message snapshots, `--resume`, file-level checkpoints and `/undo` |
| Input box | Bordered card, Enter to send, Ctrl/Shift+Enter newline (raw key events on Windows), CJK soft wrap, Tab completion menu, ↑↓ history, freezes into user card on submit; hint line with operation tips on the left and the current workspace path on the right (middle-ellipsized when long, right-aligned to the box); **typing / auto-opens the command menu + subsequence fuzzy matching** (/cst hits /cost, prefix first) |
| Rendering | Markdown headings/lists/quotes/code blocks/tables (block-buffered, column-aligned, cells wrap), code syntax highlighting (py/js/ts/json/bash/**diff**), reasoning shown directly in light gray (default; `/think off` to silence), consecutive same-tool calls merged into a tree (`● Read × 3` + ├/└), long-running tools spin in place with a timer (`执行中… X.Xs`, line cleared when the result lands; silent when not a terminal); **colored diff view after write/edit** (+ green / - red / @@ cyan — display layer only, model context untouched) |
| Degradation guards | Malformed JSON params, tool exceptions, repeated calls, model call failures, hook crashes — none of them kill the process |
| **Post-write sanity check** | After write/edit of .py files, a built-in compile syntax check runs and feeds back a [verify] hint on failure so the model fixes it next turn |
| **Default hooks** | Zero-config verification loop: when tests/ exists, a Stop hook is auto-injected so the model runs the full suite before claiming done (pytest if available, else stdlib unittest); failures convert to a block that forces continued fixes. With a ruff config present, every .py rewrite gets an instant lint. Three levels via `default_hooks`; user configuration always wins |
| **Turn snapshots** | A snapshot before every conversational turn; /tree lists nodes; /rewind (index optional, defaults to the latest turn, repeat to step back), by default replays file writes in reverse (with confirmation), chat-only mode rolls back just the conversation; new files are check pointed too, so you can undo fully |
| **Subagents** | `task(description, agent_type)` dispatches subagents with independent messages, session dirs and turn budgets, no nesting: explore (read-only survey), review (cross-examination with this session's change list, APPROVE / REQUEST_CHANGES + P0-P2), research (web), **write (writable subagent: edits code and runs tests inside an isolated git worktree copy — zero risk to the main workspace)**; `task(parallel=[{description}, …])` dispatches parallel jobs, one worktree copy each, then the main agent reviews per-job diffs and merges/discards each via `merge_worktree` (conflicts are never auto-rebased); non-git workspaces degrade to serial read-only |
| System prompt | Working style, tool usage, memory discipline, AGENTS.md project conventions |
| **Skills** | Project-level `.agmind/skills/<name>/SKILL.md` and user-level `~/.agmind/skills/<name>/SKILL.md` (shared across projects; same name: plugins > workspace > user > builtin) register methodologies; the system prompt injects only a one-line index, `skill_read` pulls the body on demand (progressive disclosure, costs no tokens when unused); `/skills` to view (builtin/user origin tagged); built-in **find-skills** searches skills.sh / `npx skills find` and adapts a found skill, asking project vs user scope before install |
| **MCP** | stdio + StreamableHTTP dual transport: configure external servers in settings.json `mcp_servers`, tools auto-register as `mcp__<server>__<tool>` (npx-launched servers work too); calls go through the same approval/truncation pipeline as built-in tools, confirmed per call by default; server crashes never break the main loop; subagents don't touch MCP; `/mcp` to view and pin servers (guided to /skill mcp-setup when unconfigured) |

## Tests

```bash
python -m unittest discover -s tests -v
```

All 509 cases run offline (kernel covers policy incl. project-level permissions /
tools / compression / memory / hooks and default hooks / type-check hooks /
auto-review gate / subagents and reviewer isolation / Skills and /skill / full
MCP incl. the /mcp command / plugin building blocks; worktree parallel orchestration,
merge-conflict and sandbox-boundary cases; colored diff view cases; evals cover trace
archiving and replay; phase 1 covers file commands / session management /
WebFetch; UI covers input-box redraw without drift, soft wrap and scrolling,
terminal-emulation verification, Markdown layout, syntax highlighting, command
completion (fuzzy + auto menu), reasoning state, tool tree merging, and
Enter/newline key translation, hint-line left/right layout and middle
ellipsis) — no API key needed. Non-TTY environments (pipes, CI) fall back to
`input()`; `--no-color` or `NO_COLOR` disables all color.

## Layout

```
agmind/
  cli.py       CLI and REPL
  loop.py      Agent Loop, system prompt, approval
  llm.py       OpenAI-compatible client (SSE / tool_calls)
  tools.py     Tool implementations and JSON schemas
  policy.py    Permissions and path sandbox
  context.py   Token estimation, truncation, compression, protocol cleanup
  session.py   Sessions, event log, checkpoints
  config.py    Config loading
  memory.py    Cross-conversation long-term memory (MEMORY.md + daily logs)
  subagent.py  Subagents (explore/review/research/write roles + parallel orchestration)
  worktree.py  git worktree isolation (copy creation, change collection, conflict-aware merge, cleanup)
  skills.py    Progressive skill disclosure (builtin fallbacks + workspace index + on-demand skill_read)
  plugins.py   Plugins (manifest + five building blocks: commands/skills/hooks/mcp/permissions)
  builtin_skills/ Built-in skills (find-skills / skill-creator / mcp-setup, shipped with the package, overridable)
  mcp.py       MCP client (stdio + StreamableHTTP dual transport, dynamic registration, lifecycle)
  hooks.py     Lifecycle hooks (5 events, exit-code semantics, zero overhead)
  tui.py       Terminal output layer (banner, tool lines, reasoning state, footer)
  theme.py     Colors, wide-char widths, wrapping
  markdown.py  Streaming Markdown rendering
  highlight.py Code-block syntax highlighting (py/js/ts/json/bash/diff)
  editor.py    Input box (borders, raw key events, completion menu, history, soft wrap)
  commands.py  Slash command table and completion
  menu.py     Terminal single-select menu (↑/↓/Enter/Esc/viewport scroll; falls back to numbered input when non-TTY)
```

## Changelog

### 0.10.0 (2026-12-18 · Model metadata: adaptive context budget + /cost pricing + status provenance)

- **two-layer model metadata**: the built-in table only carries high-confidence classic specs
  (context window / max output / reasoning / vision — no prices); `config.model_meta` is the
  primary channel: declare by model name or `prefix*` wildcard, field-level overrides of the
  built-in table (wildcard base + exact-key overlay within the config track); every resolution
  is tagged with provenance — `/model status` shows built-in / config override / not covered
- **adaptive context budget**: when the model window is known and `context_budget_tokens` was
  not set explicitly, budget = min(96k, window*85%), floor 16k (shrink-only); `keep_recent_tokens`
  is clamped to budget*40% unless set explicitly; unknown models keep the 96000 default with no
  guesswork; re-derived after `/model` and `/provider` switches
- **`/cost` pricing**: declaring `cost_in`/`cost_out` (USD / 1M tokens) yields `≈ $x.xxxx`
  (cache discounts not included); without prices it shows how to configure — built-in prices
  are deliberately omitted to avoid misleading staleness
- **`/model status` extension**: metadata row (window / max output / reasoning / vision / price +
  provenance) and budget row (value + auto / explicit / default); config.example.json gains a
  `model_meta` sample and drops explicit budget/keep_recent (copying the sample used to disable auto)
- **OpenClaw one-step migration**: `agmind --import-openclaw [path]` (default
  ~/.openclaw/openclaw.json) — JSON5-tolerant parsing (comments / trailing commas / single quotes,
  zero-dep scanner); models.providers converts to the providers array (baseUrl/apiKey/api mapping,
  anthropic-messages → the anthropic protocol); model specs (contextWindow/maxTokens/reasoning/
  image input/cost) land in model_meta and feed the adaptive budget; the default model comes from
  agents.defaults.model.primary; an empty apiKey falls back to providerAuthEnvVars env probing;
  merged into the user-level config (same-id entries overridden, everything else preserved,
  `.bak` backup before writing); `--auth-choice` is accepted and ignored (OpenClaw scripts reuse
  as-is). Implemented per public docs, pending validation against a real sample
- Tests 509 → 543 (18 model-metadata cases + 16 OpenClaw import cases); radar "context routing"
  8.5 → 9.0 (ecosystem access stays 9.0 until real-sample validation)

### 0.9.0 (2026-12-17 · Writable subagents + worktree parallelism + colored diff view)

- **write subagent**: `task(agent_type="write")` runs a development task inside an isolated
  git worktree copy — write tools + run_shell enabled (edit files, run tests), sandboxed to
  the copy so the main workspace is untouched; no network, no nesting; high-risk shell
  commands are denied outright in headless mode. Output = summary + diff for review
- **parallel dispatch**: `task(parallel=[{description}, …])` (up to 4 jobs) — one worktree
  copy per job, executed concurrently by a thread pool (copies are created serially to avoid
  git lock contention); non-git workspaces degrade to serial read-only with a visible header
- **merge_worktree tool**: applies a copy's changes to the main workspace, file-by-file via
  session checkpoints (merge is /undo-able) and requires user confirmation; conflict
  detection uses `git diff` (robust to autocrlf); conflicts are never auto-rebased — listed
  for the main agent to resolve; discard drops the copy; copies and branches are cleaned
  up after merge
- **colored diff view**: edit_file / write_file show a colored unified diff in the
  terminal right after execution — `+` lines green, `-` lines red, `@@` hunks cyan,
  file headers bold; the diff travels via metadata to the display layer only (the
  tool content fed back to the model is unchanged — zero context bloat); bounded by
  line-count and width guards; ```diff code blocks in model replies get colored too
- Tests 475 → 509 (22 parallel/worktree cases; 12 diff-view cases); radar "state &
  isolation" 8.5 → 9.0 and "terminal interaction" 8.5 → 9.0

### 0.8.2 (2026-12-17 · Stability fix + single version source: status-bar geometry sentinel)

- **Occasional input-box / status-bar disappearance fixed** (real-machine feedback): once the
  terminal geometry changes mid-session (Windows Terminal Ctrl+scroll font zoom, window drag,
  maximize/restore all change the row count), the previously set DECSTBM scroll region falls
  out of sync with the new size — output lands directly on the real bottom row, the status bar
  gets pushed off screen, and nothing repairs it for minutes-long turns, leaving overprinting
  artifacts when the next input round arrives. Fix (self-healing, three redundant paths):
  every keystroke redraw carries a geometry sentinel that fully re-lays-out on terminal
  size change; the execution spinner thread checks every 0.2s so geometry changes during
  long turns self-heal within 200ms; and a cursor guard before approval input() pulls the
  cursor back inside the region so the "允许执行？" prompt and its echo always land in the
  body area
- **Single version source, dynamic** (B-phase wrap-up): pyproject's static version field
  removed in favor of reading `__version__` dynamically — releases now touch two code
  locations instead of three (tools/release.py and tests adapted)
- Tests 470 → 475 (five cases for the geometry sentinel and cursor guard)

### 0.8.1 (2026-12-17 · Branding finalized & install channel: PyPI page refresh)

- **Official copy landed**: title Agmind, slogan "Agent mind for your codebase.",
  pronunciation /ˈæɡmaɪnd/ and etymology ag(agent)+mind in both README headers;
  MiniAgent-renaming note (codemist historical release & unrelated-project disclaimer)
- **pyproject metadata refresh** (effective on the PyPI page once this release is out):
  description switched to the official one-liner; readme now points to README.en.md —
  **the PyPI long-description page renders the English version** (the GitHub landing
  page stays Chinese, cross-links unchanged); agmind added as the first keyword
- **Install section switched to PyPI proper**: `pip install agmind` /
  `uv tool install agmind` + TUNA mirror command; Git install demoted to a
  dev-channel note
- roadmap B-phase checklist closed (only the dynamic single-version-source item remains)
- Test count unchanged at 470 (branding/docs/metadata-only release, no code changes)

### 0.8.0 (2026-12-17 · Full rename to agmind: distribution / repo / module / command / data dir in one)

- **Brand unified as `agmind`** (agent + mind): v0.7.0 shipped as `codemist` on PyPI with
  the `miniagent` command and a `~/.mini-agent` data dir — three names confused users.
  Now the **PyPI package, GitHub repo, module, CLI command and data directory are all agmind**.
  The name survived a full variant collision check (bare + hyphen + underscore simple URLs
  all 404); minicode (taken by another project) and nanocode (collides with nano-code)
  were ruled out beforehand
- **Module directory** `miniagent/` → `agmind/`, entry point `agmind = agmind.cli:entrypoint`,
  env prefix `agmind_*`; GitHub repo renamed to `Sogrey/agmind` (old URLs 301-redirect)
- **Data directory**: `~/.agmind/` is canonical; legacy `~/.mini-agent/` and `~/.miniagent/`
  remain as read-only fallbacks in the config lookup chain (no data loss before manual
  migration: `mv ~/.mini-agent ~/.agmind`)
- **Trusted Publishing re-registered on both PyPI sites** (agmind / Sogrey / agmind /
  release.yml / pypi+testpypi); release.yml artifact globs and uvx verification updated;
  the v0.7.0 codemist project stays on PyPI as a historical release, no longer updated
- Test count unchanged at 470 (full-replace regression green: module/imports/builtin
  skills/find-skills wording replaced; path-width-sensitive test adapted)

### 0.7.0 (2026-12-17 · Release infrastructure: PyPI launch — codemist distribution name + release pipeline)

- **Distribution name finalized as `codemist`** (the PyPI handle at the time; the command stayed `miniagent`): after
  `miniagent` (a 2023 Flask framework) proved taken on both platforms, three candidates were rejected
  by PyPI's similar-name check — `mini-agent` → collides with `miniagent`, `miniagent-cli` →
  collides with `mini-agent-cli`, `agentlite` → collides with `agent-lite`. The real rule: names
  that normalize equal (strip `-_.` separators, case-fold) to any existing project are rejected, so
  a 404 from `/pypi/X/json` does not mean the name is free (hyphenated variants slip past API
  checks). We downloaded the full simple index (~960k project names), compared normalized forms
  locally, then verified in the form: codemist passed with zero collisions. Trusted Publishing
  registered on both pypi.org and test.pypi.org (codemist / Sogrey / MiniAgent, the repo's name
  at the time / release.yml). The pipeline needed five rounds to mature (SHA256SUMS moved out of
  the publish dir; /simple/ vs /legacy/ endpoints; uvx --from; explicit needs; skip-existing).
  From v0.8.0 the distribution name changed to agmind (see above)
- **pyproject metadata filled in**: readme / license = "MIT" (PEP 639 + license-files) /
  10 classifiers (Beta / Console / 3.10–3.13 / AI / Simplified Chinese) / [project.urls] ×4 /
  keywords; build requires setuptools >= 77
- **Release pipeline `.github/workflows/release.yml`**: triggered by tag v* → 470-test gate →
  wheel + sdist (with a tag-vs-artifact version assertion, guarding the three-place version
  sync) → TestPyPI rehearsal (uvx real install of --help/--version; gated by the
  TESTPYPI_READY variable) → PyPI proper (Trusted Publishing, zero tokens in the repo) →
  GitHub Release with artifacts + SHA256SUMS
- Test count unchanged at 470 (infrastructure-only release)

### 0.6.15 (2026-12-17 · Real-machine fixes: full-screen startup status-bar rescue + anthropic preset moved up)

- **Input box no longer crushes the status bar on a full-screen startup** (real-machine fix):
  when the screen is already full at startup (leftover from the previous exit plus the banner
  pushing the cursor to the bottom row), the cursor sits outside the scroll region and
  DECSC/DECRC in-place restore paints the input box onto the status bar — LF outside the region
  does not scroll, a multi-line box overprints itself on one row, and an Enter press seems to
  "revive" it while the /help and resume hint lines above get wiped. Fix: on status-bar enable,
  query the cursor's visible row via GetConsoleScreenBufferInfo (structs defined locally — some
  Python builds hide COORD inside ctypes.wintypes); when it lands outside the region, skip the
  in-place restore and jump to the last row inside the region plus one LF so the input box gets
  a proper landing spot (real-machine A/B probes: old sequence crushed the bar / new sequence
  survives); when the row cannot be queried (non-TTY / non-Windows) the old path stays. No DSR
  (its reply goes through stdin and competes with key events)
- **anthropic preset moved up to slot 3** (after teleai / deepseek — real-machine feedback:
  Claude is a common pick, burying it at the end made it hard to find), shifting every later
  preset down one slot (ollama 9 → 10, custom 10 → 11); README preset tables and
  config.example.json notes synced
- **Test guard**: --init cases now select providers by preset id instead of menu position, so
  reordering never breaks them again
- Status-bar unit cases pin the terminal size to 80×24 (real terminals with a different height
  or a LINES env var used to break the hard-coded row numbers); tests 467 → 470 (status-bar:
  rescue / normal in-place restore / query fallback)

### 0.6.14 (2026-12-16 · Provider config batch B: anthropic-messages protocol adapter)

- **llm.py dual-protocol layering**: `openai` = /chat/completions + Bearer; `anthropic` =
  /messages + x-api-key + anthropic-version with top-level system and max_tokens defaulting
  to 8192; tool_calls ↔ tool_use/tool_result two-way conversion ([error]-prefixed results
  auto-flagged as is_error); consecutive same-role messages merged (Anthropic alternation
  requirement); SSE events normalized (text_delta / thinking_delta / input_json_delta →
  the same text / reasoning / tool_call_delta / done shapes as the OpenAI branch) — loop
  and editor untouched
- **compatibility threaded through the config chain**: top-level explicit > provider
  block/preset declaration > openai fallback; the anthropic preset joins the list (last, so
  existing menu numbers stay); `/provider` switches swap the protocol automatically;
  fallbacks / summary_model / review_model entries may declare a protocol — **mixed-protocol
  fallback chains supported**; fetch_models swaps auth headers per protocol (Anthropic's
  GET /v1/models works as usual)
- **CLI**: `--compatibility/--custom-compatibility` accepts anthropic and passes through
  (transient custom providers can declare it too); /model status and /config show the
  active protocol
- Tests 446 → 467 (20 anthropic-specific cases: conversion pure functions + local fake
  /v1/messages end-to-end non-stream and SSE + config chain); real-key smoke pending

### 0.6.13 (2026-12-16 · Provider config batch A: /model status + model list cache + review model)

- **/model status**: the whole chain at a glance — provider, endpoint, primary model, key
  source (env var names only, never values), fallback chain, summary/review models, last
  first-byte latency (client instrumentation incl. last error), connectivity probe (timed
  GET /models that also refreshes the cache), list-cache age — matching the OpenClaw habit
  of checking status after every config change
- **Model list cache**: GET /models results persist to `~/.agmind/models-cache.json`
  (shared across projects, 24h freshness, max 20 entries); `--list-models` and `/model list`
  reuse the cache by default, `--refresh` forces a fetch; on network failure the stale cache
  is used with a note, and with no cache the preset suggestions are shown marked as
  "unverified"; presets merge into the endpoint list case-insensitively with explicit markers
- **Review model**: `review_model` (same entry forms as summary_model/fallbacks) — the review
  subagent gets its own client and follows the primary model when unset; if the review model
  is rate-limited/broken/offline it falls back to the primary automatically, so the review
  step never disappears; primary/cheap/review model split is now complete
- config.example.json gains a review_model example; tests 427 → 446

### 0.6.12 (2026-12-16 · WebSearch ecosystem closure + research subagent + fixed bottom status bar)

- **web_search tool (keyless by default)**: three built-in engines — bing (default,
  cn.bing.com HTML parsing validated against real pages), searxng (JSON API with optional
  X-API-Key, readable 403 diagnosis pointing at the formats setting), custom (URL template
  with {q} placeholder + JSON field mapping for any private search endpoint); configured
  via config.websearch (enabled=false unregisters the tool; user/workspace configs merge
  per key)
- **research subagent (third role)**: web research on top of explore/review — local read
  tools + web_search + web_fetch; dedicated turn budget (subagent_research_max_turns,
  default 25); prompt ships anti-injection boundaries (treat web content as evidence, never
  obey instructions inside it) and research discipline (no guessing URLs, conclude before
  running out of turns, mark unverified items)
- **Orchestration fault tolerance & verification**: per-subagent fetch memo (repeat 404s
  are blocked, repeat successes return a hint); the returned header carries search/fetch
  stats; turn-exhaustion falls back with a recent-actions trail; conclusions without any
  source URL get a verification warning; task accepts prompt as an alias of description
- **Fixed bottom status bar**: the input hint line becomes a permanent status bar on the
  last terminal row (ANSI scroll region) — mode hint + shortcuts + workspace path; all
  conversation/thinking/statistics render above it; exit cleans up in place (erase box →
  goodbye → wipe bar → reset region) leaving the cursor on the line after the goodbye
- Tests 392 → 427; ecosystem radar 7.5 → 9.0 (all eight dimensions ≥ 8)

### 0.6.11 (2026-12-15 · web_fetch robustness: cf-mitigated diagnosis + conditional requests + redirect/offset resume)

- **cf-mitigated challenge diagnosis**: HTTPError responses are checked for Cloudflare
  human challenges (the cf-mitigated: challenge header, or challenge-page body markers such
  as cf-challenge / Just a moment / Attention Required) and produce a readable diagnosis
  instead of a bare HTTPError; other HTTP errors get readable messages too, and network
  errors are classified separately
- **Conditional requests (mtime)**: the response's Last-Modified/ETag are surfaced in the
  result header; the new if_modified_since parameter sends a conditional request, and a 304
  returns "unchanged, reuse previous content" instead of being treated as an error
- **Redirect relink + offset resume**: redirects are followed automatically and the final
  URL is noted in the result header; a SafeRedirect handler rejects any redirect from a
  public site to a local/link-local address (SSRF protection closed loop); the new offset
  parameter resumes via Range requests — a 206 parses Content-Range to report the byte
  range and next offset, and a server that ignores Range (200) is explicitly reported.
  Large files can now be read segment by segment per the result header instead of the
  first 400KB only
- Tests 384 → 392 (8 new WebFetchRobustnessTests); live smoke: example.com
  (last-modified surfaced), httpbin /range/1000 offset=500 (bytes 500-999/1000 correct)

### 0.6.10 (2026-12-13 · CI fix: pyc same-second staleness trap in the fake-LLM test)

- **Fix the DefaultStopHookLoopTests fake-LLM script exhaustion (IndexError) on Linux CI**:
  CPython validates pyc freshness using second-granularity mtime + size only — inside the
  test's millisecond-fast loop, an edit_file rewrite in the same second with identical length
  ("1, 2" → "1, 1") leaves the stale pyc valid, so the second Stop-hook discover run re-reads
  the old bytecode, the test "fails" again, Stop blocks again, and the scripted LLM runs out.
  On fast CI machines the whole loop fits in one second and fails deterministically; on Windows
  slow subprocess startup crosses the second boundary, which is why local runs stayed green
  (the blind spot behind 384 passing cases pre-release). The test now injects
  PYTHONDONTWRITEBYTECODE=1 (confirmed by a three-step local repro experiment)
- Both FakeLLMs (test_hooks/test_core) now raise an AssertionError with the step count and the
  last message when the script runs out, instead of a bare IndexError
- test_phase1's HTTPServer now calls server_close() (removes the unclosed-socket
  ResourceWarning noise)
- Test count unchanged: 384

### 0.6.9 (2026-12-13 · release tooling polish + replay expansion)

- **Six release-script improvements** (v0.6.8 retrospective): `--bump` now syncs the bilingual
  README badges (four hand-edited spots were easy to miss); baseline counts come from the real
  runner (static `def test_` counting misses shadowed duplicates — off by 3); the status.md
  module table is generated as one pasteable block (descriptions fixed in a mapping, killing
  manual-copy accidents); a green-marker cache reuses the last all-green result on tag/push
  until the code fingerprint or version changes (`--force-tests` to override); `--push` merges
  with explicit `--no-ff` (one merge node per release on main); the regex accepts singular
  `Ran 1 test`
- **Replay expansion**: `--replay` writes a separate `last_report.replay.json` (no longer
  clobbers the 32-task real-API report); fixtures are only saved when the task passes (a failed
  recording would replay as FAIL forever); offline fixtures 1 → 7 tasks (t002/t003/t004/t005/
  t011/t013, covering tools/context/verify — full replay runs 7/7 in ~2 s)
- **Bump failure output**: the failing test output tail is printed directly, so you see which
  case broke without re-running the suite
- Tests 376 → 384 (7 release-helper cases + 1 full-flow badge case)

### 0.6.8 (2026-12-13 · primary/fallback models + offline eval regression + memory decay + interrupt resume)

- **Primary/fallback models** (OpenClaw-style): when the primary model exhausts its retries
  (429/5xx/402 quota/404/network), requests degrade through fallback targets in order (each with
  its own retry budget); 401/403/400 never fall back. Configure a top-level `fallbacks` array
  (string = another model of the same provider / `{provider, model}` cross-provider /
  `{base_url, api_key, model}` custom endpoint); a provider block's own `fallbacks` wins.
  Per-request fallback, not sticky — the next request starts from the primary again; switching
  providers via `/provider` re-resolves the fallbacks
- **Helper-model summarization**: `summary_model` (same entry format as fallbacks) — context
  compaction summaries run on a cheap model, falling back to the rule-based digest on failure;
  cache-hit usage fields from three endpoint styles are parsed and shown in /cost; prefix
  stability confirmed (system prompt / tool schema order / message ordering never reshuffled)
- **Offline eval subset in CI**: `evals.run --validate` (all 32 task specs assemble without an
  API) + `--record` (run against the real API while recording the LLM transcript to
  `evals/fixtures/`) + `--replay` (offline replay: tools execute for real, graders run as usual —
  regression-tests the orchestration layer for free); first GitHub Actions workflow (full unit
  tests + validation + replay, no API key needed)
- **Memory decay**: normalized dedupe (same memory with a different date/whitespace/case is still
  recognized) + `MEMORY_MAX_ITEMS=100` rolling eviction of the oldest + daily logs pruned after
  30 days (silently at startup); `/memory forget <word>` and `/memory dedupe`
- **Interrupt resume**: Ctrl-C rolls the whole turn back to its pre-turn state (files written so
  far can be reverted via /undo //rewind), the session records an interrupt event, and `/retry`
  re-runs the interrupted turn
- **Semi-automated release script** `tools/release.py` (packaging phase A complete): `--check`
  health check / `--bump` version sync + tests + baseline numbers (rollback on failure) /
  `--tag` / `--push` (five SOP steps, then verifies the remote SHA via ls-remote); the four docs
  files are still written by the model/human
- .gitignore now ignores tool caches explicitly (.ruff_cache/.mypy_cache/.pytest_cache)
- Tests 336 → 376

### 0.6.7 (2026-12-13 · five rounds of real-usage feedback · wizard finalization & provider switching)

- Terminal single-select menu (new `menu.py`): --init provider/model choices support ↑/↓ move,
  Enter confirm, Esc cancel, typing an index or custom id directly; non-TTY falls back to numbered
  input; fixed redraw drift and over-wide line truncation
- Wizard finalized: keys are echoed in plain text (easy to spot paste errors); prompts show only the
  provider's single env var name; **401/403 auth failures force re-entering the key on the spot**;
  model step became "pick the default model (available under this key)" with a cursor-following
  `(default)` suffix; removed the redundant entry confirmation
- `providers` on disk is now an array (one entry per provider with an `id`); legacy object form is
  read compatibly and migrated automatically on --init updates
- Configured-provider path: menu marks【configured】/【configured · active】; picking a configured
  provider first offers "use existing config?" — yes verifies once via GET /models (pass = switch and
  start chatting; bad key offers a reconfigure exit), no walks the same reconfiguration flow as a new
  provider
- Env-var fallback fix: after `-` (clear) or an empty key, the verification step actually uses the
  environment variable (provider-specific env > generic env, never written to disk); prompts show
  "detected" when the env var is set
- `/provider` with no argument is now an interactive switcher: pick a provider from the same ↑/↓
  menu — configured ones fetch the list, pick a default model and switch immediately (bad key offers
  on-the-spot reconfiguration; network failure reuses the stored default model), unconfigured ones go
  through the same wizard and switch right after; results persist to the user-level config
- `--config` validates the config before starting a conversation: one GET /models — missing key /
  401 / 403 refuse to start with fix hints, network failures warn but proceed, local endpoints need no
  key, and a default model missing from the list gets a `/model` hint
- Viewport scrolling for long lists: model menus render only 8 items around the cursor, scrolling
  automatically with "… N more above/below" hints so the selection always stays visible; constant
  frame height fixes the ghosting caused by menus taller than the terminal
- Tests 277 → 336

### 0.6.6 (2026-12-13 · packaging phase A + model providers)

- User-level config lookup chain: `~/.agmind/config.json` as the base layer, workspace `config.json` merges on top per key; legacy `.agent/config.json` only as a fallback; explicit `--config` reads a single file; `/config` shows which files were loaded; missing-key errors guide you to env / `--init`
- Model providers: ten presets (TeleAI/Xingchen MaaS, DeepSeek, Bailian, Zhipu, Kimi, SiliconFlow, Volcano Ark, OpenAI, Ollama, custom); `providers` blocks reserve multiple vendors and `provider` selects the active one; key resolution: block > provider-specific env var > generic env var
- `--init` wizard: numbered provider menu → base_url (Enter = default) → key (not echoed; Enter keeps the saved one, `-` clears) → fetch the real model list via GET `/models` and pick from it (falls back to preset suggestions on failure); re-run to add providers, existing blocks kept
- Model list fetching: `--list-models` and in-session `/model list`; `/provider <id>` switches the active provider in-session (same endpoint keeps the current key, cross-provider clears it)
- OpenClaw-style one-shot flags: `--provider/--custom-provider-id`, `--base-url/--custom-base-url`, `--model/--custom-model-id`, `--api-key/--custom-api-key`, `--compatibility` (openai only for now)
- README install section (uv/pip from Git, trust & safety, `--yes` warning, mirror hint); tests 242 → 277; real-endpoint smoke: fetched 6 models from TeleAI `/models`

> The changelog below is a summary of each release; the authoritative,
> detailed log is in the Chinese [README.md](README.md#更新日志).

### 0.6.5 (2026-12-13 · four rounds of real-usage feedback)

- Third built-in fallback skill **find-skills**: when the local index can't cover
  the task, check locally (builtin / workspace / other agents, project and user
  level) → search skills.sh (`npx -y skills find`, with banner filtering and a
  four-step fallback chain for Windows execution-policy issues) → present at
  most 10 numbered candidates (source / installs / audits / fit) and **stop for
  the user to pick** → install only the one the user names; iron rule: search
  never installs; ask project (default) vs user scope before writing; verified
  with two real-API smoke runs (candidate search, importing anthropics/skills@pdf)
- **User-level skills directory** `~/.agmind/skills/` with merge order
  builtin < user < workspace < plugins; `/skills` now tags each entry's origin
- TUI fixes: parallel tool-tree results used to overwrite the last pending slot
  (earlier calls showed only a checkmark) — now backfilled FIFO; Markdown tables
  are block-buffered and column-aligned (cells wrap, header bold, inline styles
  parsed), and tables/conclusions are no longer dimmed (DIM is only for
  reasoning and tool activity)
- **Execution visibility**: long-running tools now spin in place with a timer
  (`执行中… X.Xs`, one frame per 0.2s); any next output stops the spinner and
  clears the line; fully silent when not a terminal
- Docs consistency sweep (deduped radar, architecture.md refreshed to actual
  state, config tables completed in both READMEs); `.gitignore` gains `.temp/`;
  tests 227 → 242

### 0.6.4 (2026-12-13)

- Fixed a real-usage bug: the startup hint "use --resume <id> to continue" got
  typed into the chat box verbatim, the message went to the model, which then
  went hunting for session files and repeatedly requested shell permissions —
  a local job the model should never do. Fix: `--resume` typed in the chat box
  is intercepted in place (bare / with ID / with a trailing "continue" / `=`
  form all recognized) and switches sessions without involving the model
- Confirmation before switching: chat-box input is a "guessed intent" (typo
  risk), so the target session summary and cost (current session gets closed)
  are shown for a y/n confirm (matching /rewind conventions); the CLI startup
  flag `agmind --resume <id>` is explicit user intent and still restores
  directly without asking — the two entrances now behave distinctly
- Startup hint and session-management docs updated for both entrances;
  tests 226 → 227

### 0.6.3 (2026-12-13)

- Typing `/` auto-opens the command menu (no Tab needed): command name +
  description, filters as you type, backspace refreshes too, automatically
  collapses when entering the argument zone (space); ↑↓ select, Enter accept,
  Esc close, Tab manual completion still works; auto mode only triggers in the
  command zone and never disturbs argument input
- Subsequence fuzzy matching: not prefix-limited — `/cst` hits `/cost`, `/xit`
  hits `/exit`; prefix hits always rank first, the rest sort by match tightness
  (contiguous runs, first-char hit); /skill, /mcp argument zones and file
  command completion upgraded in sync
- Fixed the flaky real-mypy test failure: two writes with identical byte
  counts (x: str → x: int, both 75 bytes) made mypy's incremental cache take
  the (mtime, size) fast-trust path and treat the file as unchanged — same
  timestamps hit a stale cache and returned the old error (100% reproducible
  via utime); tests now bump mtime forward after fixing the file
- MCP clientInfo.version synced to 0.6.3; tests 216 → 226

### 0.6.2 (2026-12-13)

- `/mcp` slash command: without arguments lists all configured servers
  (connected ones with tool/prompt/resource counts, failed ones with reasons
  and a ○ mark); `/mcp <server> [task]` pins that server as primary for the
  task (build_mcp_prompt expands the tool list, truncating past 12 with a
  count; resources included); `/mcp de<Tab>` completes server names
  (settings.json layer; description shows command/url); unconnected servers
  report the failure reason instead of a bare error; unconfigured setups get
  pointed to /skill mcp-setup. MCPManager gained status() (start_all snapshots
  started_config / start_failures)
- The input-box hint line now shows the current workspace path on the right:
  theme.shorten() middle-ellipsizes by display width (head and tail kept,
  CJK-safe); the path caps at half a line with at least 14 columns for the
  tips, right-aligned to the box; on narrow terminals the boilerplate tips
  yield to the path; degrades gracefully at 24 columns; no path = old behavior
- MCP clientInfo.version synced (0.6.1 → 0.6.2); tests 208 → 216

### 0.6.1 (2026-12-12)

- Built-in skills (consolidation): a fallback methodology library shipped in
  `agmind/builtin_skills/`; merge order builtin < workspace < plugin
  (same-name overridable); first two guided skills — **skill-creator** (when
  the user wants to turn a process into a skill, the model guides: info
  gathering → frontmatter spec (description says "when to use") → body
  skeleton → self-check and activation notice); **mcp-setup** (normalizes
  natural language (url/protocol/key) or pasted JSON (including Claude Code's
  camelCase mcpServers), writes settings.json in place, explains verification
  and restart)
- MCP config compatibility: the `mcpServers` (camelCase) key is read
  (coexisting forms prefer snake_case); entries with `type: "sse"` /
  `"streamable-http"` map to streaming http (previously silently dropped)
- Real-API smoke in two scenarios green: the model auto-picks the right
  skill_read and produces correct config/skill files (url/Bearer/hooks
  preserved, frontmatter compliant)
- Tests 205 → 208

### 0.6.0 (2026-12-12)

- Type-check hooks (verification loop, part 1): zero-config feature detection
  and injection — mypy first (mypy.ini / pyproject [tool.mypy] / setup.cfg
  [mypy] + available), pyright second (pyrightconfig.json + command), nothing
  if neither; dual mount: PostToolUse checks the changed .py immediately (exit
  1 feedback, same treatment as ruff) + Stop gate over the whole project
  (type errors must be fixed before stopping); `1>&2` redirection — mypy
  diagnostics go to stdout while feedback reads stderr
- Auto-review gate (verification loop, part 2): a builtin Stop gate — when
  this session changed >= auto_review_files (default 3) files and no
  task(review) has been dispatched, intercept once and remind to re-review;
  passes after one interception to avoid loops; auto/on/off, default auto;
  having dispatched a review exempts the session
- Evals grew to 32 tasks: t031 type-check specialist (full mypy gate fix
  chain), t032 auto-review specialist (gate intercepts → real review
  dispatched → relayed); full run 32/32; tests 193 → 205

### 0.5.5 (2026-12-12)

- Evals 23 → 30 tasks (quality infrastructure phase 2 complete): seven new
  tasks carry ecosystem fixtures (a .agmind/ directory goes into the
  sandbox, same paths and formats as a real project): t024/025 long-term
  memory, t026/027 skills, t028 full MCP, t029 project permission deny wall,
  t030 review subagent; full run 30/30
- **Fixed P0: the project deny wall never took effect in the real loop**
  (exposed by t029's first run): the Decision from policy.check on a project
  deny didn't set hard_deny / requires_approval and was treated as "no
  confirmation needed" by the Approver (auto/--yes); the v0.4.4 unit tests
  only covered the policy layer. Project denies are now terminal rejections
  (upgraded to hard_deny), with an integration-level unit test nailing it down
- Fixed the eval runner: MCP tasks didn't close server subprocesses; on
  Windows a lingering Popen kept the sandbox cwd handle and TemporaryDirectory
  cleanup crashed; finally loop.close() + ignore_cleanup_errors double
  insurance
- Tests 192 → 193

### 0.5.4 (2026-12-12)

- Trace archiving and replay (quality infrastructure phase 1): failed eval
  tasks auto-archive to `evals/traces/<id>/` (task.json + verdict.json + final
  sandbox state + transcript.jsonl + checkpoints.jsonl; `--keep-traces` forces
  all, same id keeps only the latest); `python -m evals.replay` renders a
  human-readable timeline (user/model/calls/hooks/checkpoints/compression
  merged by timestamp), `--tools` scans tool sequences, `--repro` emits a
  failure reproduction command
- Evals 21 → 23 tasks: t022 verification-gate specialist (difficulty 4, test
  function names pinned to prevent cheating); t023 subagent-dispatch
  specialist (difficulty 5, three-directory partitioned exploration + summary)
- Full run 23/23 (100%); MCP clientInfo.version synced (0.5.1 → 0.5.4);
  tests 176 → 192

### 0.5.3 (2026-12-12)

- Plugins (phase 3 finale): `.agmind/plugins/<name>/` or `--plugin <path>`
  (repeatable); manifest.json + five building blocks — skills/ and commands/
  directories (same-name plugin wins), hooks / mcp_servers / permissions
  embedded in the manifest (append semantics, all denies effective)
- Wiring: HookRunner takes plugin_hooks; loop.skills uses merged_skills;
  MCPManager takes merged configs (same-name wins); Policy takes plugin
  permission rules; /help and command dispatch read the merged command table
- Broken plugins are skipped without breaking startup; in-repo plugins beat
  same-name --plugin paths; default hooks still inject when no hooks exist
- Tests 168 → 176 (including an end-to-end plugin Stop hook: real subprocess
  exit-2 interception, stderr feedback, second-pass release); real-API smoke:
  drop in a self-contained plugin (skill + MCP server) and the model picks
  skill_read and the plugin's MCP tool in one shot

### 0.5.2 (2026-12-12)

- MCP prompts merged into the skill system: server prompts and local
  SKILL.md share one index and one skill_read entry (names
  `<server>/<prompt>`);
- MCP resources: each resource becomes a zero-arg read-only tool
  `mcp__<server>__res_<uri>`, going through the MCP permission surface;
- Capabilities probed per server (only declared ones are fetched; one failing
  capability doesn't affect tools); both fixtures gained prompts/resources;
  tests 164 → 168

### 0.5.1 (2026-12-12)

- MCP StreamableHTTP transport (mcp.py refactored into three layers):
  MCPServerBase shares handshake/parsing/tool table; stdio and http implement
  transport primitives; config normalized to {type: http, url, headers}
  (a bare url auto-detected); one POST per message, dual-format response
  parsing (JSON or SSE — early notifications ignored, response matched by id);
  Mcp-Session-Id replayed automatically; auth headers passed through; server
  404 / connection failures → [error] without breaking the main loop
- New stdlib http.server SSE fixture (with notification noise and
  session-expiry paths); tests 160 → 164

### 0.5.0 (2026-12-12)

- MCP stdio client (~290 lines): JSON-RPC 2.0 over subprocess (newline
  framing); initialize handshake → initialized notification → tools/list
  auto-registers as `mcp__<server>__<tool>` with the model's tool table;
  tools/call results go through the same truncation/approval/transcript
  pipeline as built-in tools
- Defensive: crashes/timeouts never break the main loop; subagents don't
  touch MCP; MCP tools confirmed per call by default; read_only refuses;
  `mcp_enabled` master switch; processes terminate with the session
- Verified against `@modelcontextprotocol/server-filesystem` (npx): 16 tools
  auto-appear in the schema list, `read_text_file` returns correct text;
  tests 154 → 160

### 0.4.5 (2026-12-12)

- `/skill <name> [task]`: run with a named skill — expands into a
  "skill_read first, then follow the methodology" prompt;
  `/skill dep<Tab>` completes skill names; unknown names point to /skills

### 0.4.4 (2026-12-12)

- Project-level permission rules: `permissions.allow / deny` in
  `.agmind/settings.json`; entries are `"tool-name extra-pattern"`
  (fnmatch against path/command, tool name alone matches everything); deny
  over allow; allow only skips per-call confirmation and cannot override hard
  denials or read-only mode. Tests 144 → 151

### 0.4.3 (2026-12-12)

- Skills progressive disclosure (~120 lines): `.agmind/skills/<name>/SKILL.md`
  with frontmatter name + description; the system prompt injects only a
  one-line index; the new skill_read tool pulls the body on demand (>12k
  truncated); read-class (no approval); `/skills` to view.
- Tests 135 → 144

### 0.4.2 (2026-12-12)

- Verifier subagent: task's agent_type gains review — the reviewer gets the
  main agent's change list, re-checks read-only from an adversarial stance,
  outputs APPROVE or REQUEST_CHANGES with P0/P1/P2 details
- Tests 132 → 135

### 0.4.1 (2026-12-12)

- Default hooks (zero-config verification loop): default_hooks auto/on/off
  (default auto); when tests/test_*.py exists and the user configured no
  hooks, a Stop hook is injected that runs the full suite before the model
  claims completion (pytest if importable, else stdlib unittest), converting
  failures into a blocking exit-2 that forces continued fixes; with a ruff
  config, every .py rewrite gets an instant lint
- Tests 121 → 132

### 0.4.0 (2026-12-12)

- Subagents: a read-only `task(description, agent_type)` tool with
  whitelisted tools and no nesting; independent messages and sessions
  (auditable under the main session's subagents/), 15-turn budget, 4000-char
  summary cap
- Context isolation measured (t021): main context 19.0k → 6.5k tokens (-66%),
  turns 5 → 2
- Evals grew to 21 tasks; tests 108 → 121

### 0.3.x (2026-12-11 ~ 12)

- Hooks (5 events, exit-code semantics, zero overhead), file commands,
  `/sessions` + `--resume` + `/fork`, web_fetch (SSRF-guarded), tool-tree
  rendering; chain-of-thought direct display, incremental session log flush,
  post-write sanity checks, turn snapshots `/tree` `/rewind` with file
  rollback; tests 61 → 108

### 0.2.x (2026-12-11)

- Hand-rolled TUI suite: bordered input box, streaming Markdown, CJK wrap and
  hanging indent, syntax highlighting, collapsible reasoning; slash commands;
  config migration to root config.json; cross-conversation long-term memory
  (MEMORY.md + daily logs + auto injection + chit-chat filtering);
  docs quartet; tests 19 → 61

### 0.1.0 (2026-12-11)

- Initial kernel: Agent Loop, 8 tools, three-tier permission sandbox, context
  compression, session checkpoints and `/undo`

## Gap to Production

This skeleton deliberately skips: multi-agent orchestration beyond read-only
subagents, LSP/tree-sitter code indexing, OS-level sandboxing, prompt caching,
auxiliary-model summarization, hosted evals. Those belong to a second stage
(MCP and Plugins have since landed — see the changelog).

Detailed docs (Chinese) in [docs/](docs/):

- [docs/status.md](docs/status.md) — development status
- [docs/architecture.md](docs/architecture.md) — architecture and execution flow
- [docs/roadmap.md](docs/roadmap.md) — milestones and three-phase plan
- [docs/radar.md](docs/radar.md) — capability radar (eight dimensions)

> AI-generated

> AI生成
