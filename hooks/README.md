# Hooks

Four small hooks that enforce playbook rules which agents otherwise forget, plus the control
command the coordinator uses to change context limits while agents run. Python 3.8+, standard
library only, no network. Copy them into a project ([Install](#install)) or install them once as
a plugin ([Install as a plugin](#install-as-a-plugin)).

| File | What it does | Playbook rule |
|---|---|---|
| `context_guard.py` | Tells each agent how full its context is (agents cannot see that themselves) and when to wrap up; refuses the tool calls of a lane far past its limit; tells the coordinator which lanes are over; denies foreground waits that outlive the prompt cache; reminds about slow calls and background jobs; refuses once a message that would wake a finished agent at a high price; caps the lanes per deliverable | R-ctx-3, R-wait-1, R-ho-1, R-loop-6 |
| `context_guard_ctl.py` | The coordinator's command to raise or lower a limit at run time: for all lanes, one agent type, one agent, or its own compaction point, with an optional expiry. Also checks the setup before a fan-out and lifts a unit's lane cap | R-ctx-3 |
| `compaction_log.py` | Logs one line per compaction (manual or automatic), so you can count how often the automatic one still fires | R-ctx-3 |
| `bash_guard.py` | Rejects `cd`/`pushd` and the commands you list (for example heavy builds that belong on a build host) | R-safe-8 |
| `after-compaction.example.txt` | Text a `SessionStart` hook prints after every compaction, so the coordinator re-reads its rules digest before it acts | R-loop-6, R-book-3 |
| `settings.example.json` | The hook entries for `.claude/settings.json` | |
| `*.example.json` | Example configs | |
| `hooks.json`, `plugin-run.sh`, `../bin/context-guard-ctl` | The same hooks packaged as the plugin `playbook-hooks` | |
| `../agents/` | The plugin's three agent types: `lane`, `reviewer`, `reader` ([Agent types of the plugin](#agent-types-of-the-plugin)) | |
| `tests/` | `python3 -m unittest discover -s hooks/tests` (137 tests) | |

## Install

From your project folder, with `PB` set to your copy of this repository:

```bash
mkdir -p .claude/hooks
cp "$PB"/hooks/context_guard.py "$PB"/hooks/context_guard_ctl.py "$PB"/hooks/bash_guard.py \
   "$PB"/hooks/compaction_log.py .claude/hooks/
cp "$PB"/hooks/context_guard.example.json .claude/hooks/context_guard.json
cp "$PB"/hooks/bash_guard.example.json .claude/hooks/bash_guard.json
cp "$PB"/hooks/after-compaction.example.txt .claude/hooks/after-compaction.txt
```

Then:

1. Merge the `hooks` block of `settings.example.json` into `.claude/settings.json` (shared with
   the team) or `.claude/settings.local.json` (only you). It registers the context guard for four
   events: `PreToolUse`, `PostToolUse`, `SubagentStart` and `SubagentStop`. An older install
   that has only the first two must add the other two, or the [successor
   check](#successor-check-a-message-to-a-finished-agent) has nothing to go on.
2. Edit the three files you copied without the `.example` part: the limits per agent type, the
   blocked commands (the two in the example are placeholders), and the reminder text (it names
   files such as `ops/rules-digest.md`; use your paths).
3. Start a new session. Hooks are read when a session starts.

Check that they are live:

- Ask the agent to run `cd /tmp` in Bash. It must come back with
  "Blocked: `cd` is not allowed in Bash calls".
- Ask a sub-agent to run `sleep 1` with the Bash timeout set to 400000. It must be denied with
  "Bash timeout above 270 s outlives the 5-minute prompt cache".

Without a session, the same two checks from a shell:

```bash
echo '{"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":"cd /tmp"}}' | python3 .claude/hooks/bash_guard.py; echo "exit $?"
```

```bash
echo '{"hook_event_name":"PreToolUse","agent_id":"a1","tool_name":"Bash","tool_input":{"command":"sleep 1","timeout":400000}}' | python3 .claude/hooks/context_guard.py
```

The first prints the reason and `exit 2`; the second prints a JSON object with
`"permissionDecision": "deny"`.

## Install as a plugin

Copied scripts have to be copied again into every project after each fix. The repository is
therefore also a Claude Code plugin, `playbook-hooks`: the scripts are installed once, updated
with one command, and each project keeps only its own config files.

```
/plugin install playbook-hooks --marketplace xuio/claude-code-multi-agent-playbook
```

From a shell: `claude plugin install playbook-hooks --marketplace
xuio/claude-code-multi-agent-playbook`. On a build without `--marketplace`:
`/plugin marketplace add xuio/claude-code-multi-agent-playbook`, then
`/plugin install playbook-hooks@claude-code-multi-agent-playbook`. Then start a new session.

The plugin registers the hooks of `settings.example.json` for every session. It also ships three
agent types ([Agent types of the plugin](#agent-types-of-the-plugin)). For the plugin's own agent
types the context guard is on by default, in every project ([Built-in
mode](#without-a-project-config-built-in-mode)). Everything else acts only in a project that has
opted in with a file in its `.claude/hooks/` folder:

| File in `<project>/.claude/hooks/` | What it switches on |
|---|---|
| `context_guard.json` | the context guard for every agent type and every tool call, and the compaction log |
| `bash_guard.json` | the Bash guard |
| `after-compaction.txt` | the reminder after a compaction |

Copy them from the `*.example.*` files here and edit them; `{}` is a valid `context_guard.json`
(all defaults). The files are looked up walking up from the session's project folder
(`$CLAUDE_PROJECT_DIR`), so a session in a worktree below the project uses the project's files
when the worktree has none of its own or when the session's project folder is the main folder
(see [Config](#config-context_guardjson)). In a project without them the hooks exit at
once and print nothing, except the context guard's built-in mode.

- **The control command** is on the Bash tool's `PATH` as `context-guard-ctl`, with the same
  arguments as `context_guard_ctl.py`: `context-guard-ctl show`, `context-guard-ctl set --agent
  <id> --limit 200000 --for 90m --reason "..."`. It finds the project's config from the current
  folder. Without a project config it works on the built-in mode's folder.
- **Update**: `claude plugin marketplace update claude-code-multi-agent-playbook`, then
  `claude plugin update playbook-hooks@claude-code-multi-agent-playbook`, then start new
  sessions.
- **Moving from copied scripts.** A hook that the project registers itself is left to the
  project: when a `"command"` line in the project's `.claude/settings.json` or
  `.claude/settings.local.json` names `context_guard.py`, `bash_guard.py`, `compaction_log.py` or
  `after-compaction.txt`, the plugin does nothing for that hook there. This holds for the
  built-in mode too. So installing the plugin changes nothing in a project that runs copied
  scripts, and nothing runs twice. Plugin hooks load when a session starts, so keep the
  project's entries until its sessions were restarted; then remove them, and the plugin takes
  over at the next tool call. The copied scripts can then be deleted; the config files stay.
- **A config in your home folder** (`~/.claude/hooks/context_guard.json`) is found from every
  project below it, because the lookup walks up. Put one there only if you want the guard in all
  of them.
- **For maintainers**: installed copies update only when `version` in
  `.claude-plugin/plugin.json` changes. Raise it with every change under `hooks/`, `bin/` or
  `agents/`.

### Agent types of the plugin

The plugin ships three agent types in `agents/`. The Agent tool lists them as
`playbook-hooks:<name>`. All three start without the project's `CLAUDE.md`
(`omitClaudeMd: true`), so the launch prompt names the project's rules file and the brief.

| Type | Model | Tools | What for |
|---|---|---|---|
| `playbook-hooks:lane` | opus | Bash, Read, Edit, Write, Grep, Glob | One deliverable in any project (code, a build, a data run, a document). Starts at about 10k tokens instead of the 45-60k of a general-purpose agent. The launch prompt names the rules file, the brief and a `UNIT:` line. |
| `playbook-hooks:reviewer` | opus | Bash, Read, Grep, Glob | Read-only review of one piece of work against the brief and the rules; writes a findings report to a file. |
| `playbook-hooks:reader` | haiku | Read, Grep, Glob, Bash | One narrow read-only job: summarize a log, extract numbers, check whether a run finished. Reports facts, does not judge. |

Each type takes the [limit class](#limit-classes) of its name. If the Agent tool does not list
them, run `/reload-plugins` or restart the session.

### Without a project config: built-in mode

In a project without `context_guard.json`, the plugin's context guard runs on its defaults for
the plugin's own agent types. It acts on these calls only:

- every tool call of a sub-agent of type `playbook-hooks:<name>`, plus its `SubagentStart` and
  `SubagentStop`: all notices, the wait cap and the hard stop, as with a config;
- the main session's launches (`Agent`, `Task`): the [unit cap](#unit-cap-lanes-per-deliverable)
  counts lanes of the plugin's types only;
- the main session's `SendMessage`: the [successor
  check](#successor-check-a-message-to-a-finished-agent) for agents of the plugin's types only;
- the main session's own notices (compaction point, lane alerts, unit notices, the notice after
  a compaction), once it has launched an agent of a plugin type.

Agents of other types (`general-purpose`, the project's own types) are left alone. The Bash guard,
the reminder after a compaction and the compaction log stay off.

**Its files.** The project's guard folder is
`~/.cache/context-guard/projects/<name>/`, where `<name>` is the absolute project folder with
every character other than a letter or a digit replaced by `-`. It holds the overrides file,
the change log, the units file, the heartbeat of `context-guard-ctl check` and a log of every
notice and denial (`context_guard.log.jsonl`; the log is on in this mode). The state files stay
in `~/.cache/context-guard/`. The main session also writes
`~/.cache/context-guard/sessions/<session id>.project` (one line: the project folder), so the
control command finds the same guard folder.

**Its limit.** The wrapper `plugin-run.sh` starts Python only for a call whose input names a
plugin agent type, a launch, a `SendMessage` or the control command. Every other call ends in
the shell, in a few milliseconds. So the main session's notices (compaction point, lane alerts,
unit notices) come only on launch, message and control-command calls. A project config gives
full coverage and covers every agent type: `{}` in `.claude/hooks/context_guard.json` is enough.

## context_guard.py

One script, registered for four events: `PreToolUse`, `PostToolUse`, `SubagentStart` and
`SubagentStop`.

**Before a tool call (PreToolUse).** Four checks. The hard stop for a lane that does not stop
is described in [When a lane does not stop](#when-a-lane-does-not-stop). The [successor
check](#successor-check-a-message-to-a-finished-agent) and the [unit
cap](#unit-cap-lanes-per-deliverable) have their own sections. The fourth: a foreground Bash call with a `timeout` above 270 s is
denied, with the reason and what to do instead (a shorter timeout, or a background job polled in
steps of at most 240 s). Why: the prompt cache lives 5 minutes. A call that waits longer makes
the agent's next call write its whole context to the cache again, at 1.25 times the input price
instead of 0.1 times for a read. Sub-agents only by default: the coordinator waits through
background tasks and is exempt unless `wait_cap_applies_to_coordinator` is true.

**After every tool call (PostToolUse).** The hook reads the token counts of the agent's last
model call from its transcript and adds a one-line `[context-guard]` notice to the tool result
when one of these is true:

| Who | When | The notice says |
|---|---|---|
| sub-agent | context within `wrapup_margin` of its limit | how much is left; finish the step in hand, start nothing new, bring the HANDOFF block up to date |
| sub-agent | context at or past its limit | stop now, update the HANDOFF block, commit what is tested, end with "HANDOFF ready" |
| sub-agent | still running, each `stop_repeat_every` tokens past the limit | the same, with how far past the limit it is and from which context its calls will be refused |
| sub-agent | context at its hard stop, and on each call after | how many tool calls it has left before every call is refused |
| coordinator | one of its lanes passed its limit, or reached its hard stop | the lane, its context and limit, and the command that raises the limit |
| sub-agent | its limit was changed by the coordinator | the old and the new limit; this replaces the brief |
| coordinator | context at `coordinator_compact_at` | compact at the next natural point, with a carry block |
| coordinator | context fell below 60 % of its last value, and that value was at least 100k (a compaction) | the context after the compaction and before it; above about 60k, find what refilled it before going on |
| coordinator | a launch reached `unit_warn_at` lanes of its unit, or the unit's cap, or named no unit | see [Unit cap](#unit-cap-lanes-per-deliverable) |
| any | a tool call took longer than `slow_call_s` | the next call rewrites the whole context; keep foreground waits at 240 s |
| sub-agent | it started a background job | poll in the foreground in steps of at most 240 s; for a job longer than about `long_wait_min` minutes (45), or `long_wait_min_high` (15) once the context is at `long_wait_ctx` (100k), update the HANDOFF, stop its own waiters, tell the coordinator and end |

**When a sub-agent starts (SubagentStart).** The guard tells the new agent its limits, before its
first call:

```
[context-guard] limits for this agent: stop at 150k context, wrap-up from 130k. Notices will tell you when you get there. Waits: foreground polls of at most 240 s; no call above 270 s.
```

Nothing is printed when the agent's limit is 0 or its type is in `skip_agent_types`. The part
"no call above 270 s" comes from `wait_cap_ms` and is left out when the cap is off.

**When a sub-agent ends its turn (SubagentStop).** The guard records the time, and whether the
last message was a final report: it starts with `Flags` or contains `HANDOFF ready`. A final
report stays given: when the agent is woken after it and ends its turn again, the record is
kept. The guard prints nothing here. The successor check uses these records.

**The waiting text.** The background-job notice names the point from which a job is handed over
instead of waited for. A large context makes each idle 5 minutes more expensive, so the point is
lower then. The agent's context is that of the current call, else the last one recorded.

**The notice after a compaction.** In the main session, the notice comes once per fall: when the
context drops below 60 % of its previous value and that value was at least 100k. A context that
refills to more than about 60k soon after a compaction points at a long carry block or files read
again.

Each context notice is given once per agent and comes back only after the context fell again
(a compaction) or the limit changed. The two reminders have cooldowns. When the same hook is
registered twice (for example in the project's settings and in your user settings), the second
run for a tool call does nothing: the state file records the `tool_use_id` of the last 32 calls
it handled, under a file lock, so parallel tool calls are covered too.

### Config: `context_guard.json`

Found in this order: `--config PATH`; the environment variable `CONTEXT_GUARD_CONFIG`; the first
`.claude/hooks/context_guard.json` found walking up from `$CLAUDE_PROJECT_DIR` to the filesystem
root (so a session in a worktree below the project finds the project's file); the file next to
the script, if it exists. `context_guard_ctl.py` looks the same way, from the folder the hook
noted for the session (below); without such a note it walks up from `$CLAUDE_PROJECT_DIR` and
then from the current folder; with `--project DIR` it walks up from that folder only.

The hook and the control command must read the same file, or a limit set with the command never
reaches the hook. They can start from different folders: the Bash tool does not always pass
`$CLAUDE_PROJECT_DIR` on, and a session that works in a worktree can have the main folder as its
project folder while its commands run in the worktree (seen in the Claude desktop app, December
2026). When the config is committed, the worktree holds its own copy, and until 0.3.3 the
command read that copy while the hook read the main folder's. Since 0.3.4 the hook notes its
project folder for the session (`~/.cache/context-guard/sessions/<session id>.project`) each
time a Bash call names the control command, and the command starts from that folder when
`$CLAUDE_CODE_SESSION_ID` is set. So in a session the command works on the files the hook uses,
whatever the current folder is; to look at another folder's files pass `--project DIR`. Where
the command still reads another config than the hook, `check` says so and names both. With `--require-config`
the guard does nothing at all when no file is found: a copy installed for all projects stays
silent in a project that has not opted in. With `--builtin` (what the plugin uses when no file is
found) it runs on the defaults, see [Built-in mode](#without-a-project-config-built-in-mode).
Relative paths in the config (`overrides_file`, `units_file`, `state_dir`, `log`) are relative
to the config file's folder. All keys are optional.

| Key | Default | Meaning |
|---|---|---|
| `lane_limit` | 150000 | Context limit of a sub-agent. 0 = no context notices for sub-agents. |
| `wrapup_margin` | 20000 | The wrap-up notice comes this many tokens before the limit. |
| `agent_types` | `{}` | Limits per agent type: `{"batch-worker": {"limit": 80000, "wrapup_margin": 10000}}`, or a [limit class](#limit-classes): `{"batch-worker": {"class": "batch"}}`. `"deliverable": "report"` gives that type report wording: its notices ask it to write and finish its report file, not to update a HANDOFF block, commit or push. A read-only agent whose only output is a report has none of those, and without this it can reach its limit with the report unwritten. Overrides change its limits, never its wording. |
| `skip_agent_types` | `[]` | Agent types the hook leaves alone. |
| `coordinator_compact_at` | 180000 | Compaction notice for the main session. 0 = off. |
| `overrides_file` | `context_guard.overrides.json` | The dynamic layer, see below. |
| `wait_cap_ms` | 270000 | Longest foreground Bash timeout. |
| `wait_cap_applies_to_coordinator` | false | Apply the wait cap to the main session too. |
| `slow_call_s`, `slow_call_cooldown_s` | 300, 3600 | Slow-call notice and how often at most. |
| `bg_reminder_cooldown_s` | 1800 | Background-job reminder: how often at most. |
| `rearm_margin` | 10000 | A notice comes back after the context fell this far below its point. |
| `notes_hint` | `your notes file` | How the notices name the place of the HANDOFF block. Not used for report types. |
| `state_dir` | `~/.cache/context-guard` | One small state file per (session, agent). Files older than 7 days are removed when the guard next gives a notice. |
| `log` | off | A JSON-lines file with one line per notice and denial. On in built-in mode, in the guard folder. |
| `stop_repeat_every` | 10000 | Past its limit, the stop notice comes again each time the context grew this much. 0 = once only. |
| `hard_stop_margin` | 20000 | From limit + this, the lane gets its grace calls and then every tool call is refused. 0 = no hard stop. |
| `hard_stop_grace_calls` | 10 | Tool calls a lane still has after reaching the hard stop (notes, commit, push, stopping its jobs). |
| `coordinator_lane_alerts` | true | The coordinator gets one line per lane that passed its limit or reached its hard stop. |
| `successor_check` | true | Check a `SendMessage` to an agent that has ended its turn. |
| `successor_idle_s` | 300 | The check refuses when the agent has been idle longer than this. |
| `successor_resend_s` | 900 | The same message sent again within this time passes; a different message is refused again. |
| `long_wait_min` | 45 | Background-job notice: hand over a job longer than this many minutes. |
| `long_wait_min_high` | 15 | The same, once the agent's context is at `long_wait_ctx`. |
| `long_wait_ctx` | 100000 | The context from which `long_wait_min_high` applies. |
| `unit_lane_cap` | 5 | Lanes per unit before a launch is refused. 0 = no unit cap. |
| `unit_warn_at` | 3 | The coordinator gets a notice at this lane of a unit. |
| `units_file` | `context_guard.units.json` | The lane counts per unit. |

The limits by workload (80k for many small tasks, 150k for a standard lane, 160k for long and
complex work) and the reasons are in the playbook, R-ctx-3.

### Limit classes

A limit class holds the limit, the wrap-up point and the wording of one kind of work:

| Class | Limit | Wrap-up point | Report |
|---|---|---|---|
| `lane` | `lane_limit` (150k) | limit minus `wrapup_margin` (130k) | no |
| `reviewer` | `lane_limit` (150k) | limit minus `wrapup_margin` (130k) | yes |
| `reader` | 100k | 85k | yes |
| `batch` | 80k | 65k | no |
| `long` | 160k | 140k | no |
| `consultant` | 200k | 170k | yes |

"Report" means `"deliverable": "report"`: the notices ask for the report file, not for a HANDOFF
block and a commit. `batch` is for many short, similar tasks; `long` for work that must hold much
context at once.

- **A project's agent type** takes a class with `"class"` in its `agent_types` entry:
  `{"batch-worker": {"class": "batch"}}`.
- **The plugin's types** take the class of their name: `playbook-hooks:lane` is a `lane`,
  `playbook-hooks:reviewer` a `reviewer`, `playbook-hooks:reader` a `reader`.
- **A key in the type's own entry wins** over its class: `{"reviewer-x": {"class": "reviewer",
  "limit": 120000}}` is a reviewer with a 120k limit. A key the class leaves out comes from
  `lane_limit` and `wrapup_margin`.
- A type without a class behaves as before.
- `context-guard-ctl show` prints the table in force, with the types of the config that map to
  each class:

```
  classes:
    lane        limit 150k, wrap-up from 130k; types: playbook-hooks:lane
    reviewer    limit 150k, wrap-up from 130k, deliverable report; types: playbook-hooks:reviewer
    reader      limit 100k, wrap-up from 85k, deliverable report; types: playbook-hooks:reader
    batch       limit 80k, wrap-up from 65k
    long        limit 160k, wrap-up from 140k
    consultant  limit 200k, wrap-up from 170k, deliverable report
```

### Changing limits while agents run: `context_guard_ctl.py`

The guard reads both of its files on every tool call. So a change takes effect at the next tool
call of every running agent, with no restart, and the guard tells an agent whose limit changed.

```bash
python3 .claude/hooks/context_guard_ctl.py show
```

```bash
python3 .claude/hooks/context_guard_ctl.py set --default --limit 160000 --for 3h --reason "wave 3: long refactors"
```

```bash
python3 .claude/hooks/context_guard_ctl.py set --agent <agent id> --limit 200000 --label lane-x --for 90m --reason "one more module to read"
```

```bash
python3 .claude/hooks/context_guard_ctl.py clear --agent <agent id>
```

- **Scopes**, most specific first: `--agent ID` (the id the Agent tool returned), `--type T`
  (an agent type), `--default` (all lanes), `--coordinator` (its own compaction point). The most
  specific entry wins, and any entry wins over `context_guard.json`.
- **Expiry**: `--for 45m|3h|1d` or `--until <ISO time with offset>`. Without either, the entry
  stays until `clear`. `clear --expired` removes the ones that ran out, `clear --all` everything.
- **More fields**: `--wrapup N` (wrap-up point, default limit minus the margin), `--note N` (an
  extra early notice that only asks for an updated HANDOFF block), `--label` and `--reason` (for
  the log).
- **A raise needs `--reason`.** A limit above the base value of its scope is refused without
  one. The base value is the type's limit for `--type`, the lane limit for `--agent` and
  `--default`, and `coordinator_compact_at` for `--coordinator`. Above 200k the command still
  sets the limit and prints one more line:
  `Above 200k: get the user's word first and name it in --reason.`
- **Without a project config** the command works on the [built-in
  mode's](#without-a-project-config-built-in-mode) guard folder. The project folder is
  `--project DIR`, else the one the session recorded in
  `~/.cache/context-guard/sessions/$CLAUDE_CODE_SESSION_ID.project`, else
  `$CLAUDE_PROJECT_DIR`, else the current folder. `show` says which mode and which folder.
- **Units**: `units` lists each unit with its lane count, its cap and its last launch.
  `unit NAME --more N --reason "..."` lets N more lanes through; `unit NAME --reset --reason
  "..."` counts the unit's lanes from 0 again. Both need `--reason` and go into the change log.
  See [Unit cap](#unit-cap-lanes-per-deliverable).
- The command writes only `context_guard.overrides.json` and the units file (atomically) and
  appends every change to `context_guard.changes.jsonl` beside them: time, action, scope, and the old and the new entry
  with reason and expiry. That file is the record R-ctx-3 asks for. The base config is never
  edited.
- `tools/agent_scan.py --config .claude/hooks/context_guard.json` reads the same two files, so
  its CTX and OVER flags follow a changed limit.

The coordinator runs these commands itself. Put the three lines it needs into your rules digest
(see `STARTER-KIT.md`, section 2).

### Before the first fan-out: `context-guard-ctl check`

The coordinator runs `context-guard-ctl check` once per session, before it launches its first
lanes. It prints one item per line, each starting with `OK`, `WARN` or `FAIL`, and always exits 0.
In a fresh project without a config:

```
OK mode: built-in, no project config: project ~/src/<project>, guard folder ~/.cache/context-guard/projects/<name>
OK hooks live in this session (the guard fired 0 s ago)
OK the guard script answers (a test call with a 400 s wait was refused)
OK agent type playbook-hooks:lane: model opus, tools Bash, Read, Edit, Write, Grep, Glob
OK agent type playbook-hooks:reader: model haiku, tools Read, Grep, Glob, Bash
OK agent type playbook-hooks:reviewer: model opus, tools Bash, Read, Grep, Glob
OK project agent types: none
OK user agent types: none
OK If the Agent tool does not list a type, run /reload-plugins or restart the session.
OK base config (built-in defaults)
...
OK units: none
```

- **mode**: the project config in use, or built-in mode with the project and guard folders.
- **hooks live**: the guard writes a heartbeat when a Bash call runs the control command. `OK`
  if it is at most 120 s old. Else `FAIL the guard hook did not fire for this call: the plugin
  is not loaded in this session (run /reload-plugins or restart), or the project runs an older
  copied script`. Run from a plain shell, outside a session, this line is always `FAIL`.
- **script answers**: a test call of `plugin-run.sh guard` (a `playbook-hooks:lane` with a 400 s
  Bash wait) must be refused. `WARN` when `plugin-run.sh` is not beside the script (copied
  scripts) or the config turns the wait cap off.
- **agent types**: the plugin's types with the `model` and `tools` of each file (`WARN no agents
  folder` when there is none), then the types in `<project>/.claude/agents/` and
  `~/.claude/agents/`.
- **classes and overrides**: the same lines as `show`.
- **units**: each unit with its lane count, its cap and its last launch, or `none`. `WARN` for a
  unit at its cap.

### When a lane does not stop

Most lanes stop at the first stop notice. Some do not: of 580 lanes that got a notice, 86 reached
the stop notice and 22 of those ended more than 20k tokens past their limit (the worst by 153k
and 181k), because after that one notice nothing more happened. So:

- **Repeat.** Past the limit the stop notice comes again for every `stop_repeat_every` tokens of
  growth (default 10k), saying how far past the limit the lane is and from which context its
  tool calls will be refused.
- **Hard stop.** At limit + `hard_stop_margin` (default 170k for a 150k limit) the lane is told it
  has `hard_stop_grace_calls` more tool calls (default 10) for its notes, a commit, a push and
  stopping its jobs, and each later notice says how many remain. After that every tool call is
  refused in PreToolUse, with the reason: context N against limit L, end your turn now with your
  handoff report as your final message, the coordinator can lift this by raising your limit.
- **Lifting it.** The coordinator raises the lane's limit with `context_guard_ctl.py set --agent
  <id> --limit N --for 60m --reason "..."`. The block lifts at the lane's next call, because the
  overrides file is read on every call. It also lifts when the context fell (a compaction). If
  the raised limit still leaves the lane past the new hard stop, the lane is not locked out: it
  is told the new limit and gets a new set of grace calls.
- **Who is never refused.** The main session, agent types in `skip_agent_types`, and every lane
  when the lane limit is 0.
- **Switching it off.** `"hard_stop_margin": 0` turns off the refusal; `"stop_repeat_every": 0`
  brings back the single stop notice.

The PreToolUse check reads only the small state file that PostToolUse writes (the last known
context) plus the config and the overrides. Only when it is about to refuse a call does it read
the end of the transcript once more, to see whether the context fell since the last call. A
lane whose transcript cannot be read is never refused.

**The coordinator's line.** The coordinator learns of a lane over its limit without running a
scan: in its own PostToolUse the guard looks at the state files of the same session's lanes (at
most once every 30 s) and adds one line per lane when the lane passed its limit and one more when
it reached the hard stop; a lane that later passes a raised limit is reported again. Only lanes
updated in the last 15 minutes count. The line names the lane
(the description it was started with, else its agent type, plus the first 8 characters of its id)
and holds the exact command that raises its limit (paths quoted; from the plugin the command
is `context-guard-ctl`):

```
[context-guard] lane "Port the parser" (a1b2c3d4) is past its limit: context 160k, limit 150k. To raise it: python3 /…/.claude/hooks/context_guard_ctl.py --config /…/.claude/hooks/context_guard.json set --agent <id> --limit 190000 --for 60m --reason "..."
```

`"coordinator_lane_alerts": false` turns these lines off.

**Existing installs: change the matcher.** The refusal covers every tool, so the context guard's
PreToolUse entry needs the matcher `*`. If you installed it with `Bash|.*_Bash`, move the context
guard into its own PreToolUse entry with `"matcher": "*"`, as in `settings.example.json`; the Bash
guard keeps its Bash matcher. With the old matcher only Bash calls are refused.

### Successor check: a message to a finished agent

A `SendMessage` from the coordinator to an agent that has ended its turn wakes that agent, and
its whole context is written to the cache again. A new phase, a review-fix round or a resume
after a pause is cheaper in a fresh agent started from the old one's notes. So the guard checks
such a message in PreToolUse.

- **Finished** means: the agent's last `SubagentStop` came after its last tool call and after its
  last `SubagentStart`. A message to a running agent queues at no extra cost and always passes.
- **Refused** when the agent is finished and one of these holds: it has been idle longer than
  `successor_idle_s` (300 s, the prompt cache is gone); its context is at or past its wrap-up
  point; it has given its final report (a message that starts with `Flags` or contains `HANDOFF
  ready`; the report stays given when the agent is woken after it). The reason names the facts
  that apply:

```
[context-guard] agent "Port the parser" (a1b2c3d4) has ended its turn (idle 12 min, the 5-minute prompt cache is gone). A message wakes it and its whole context of 141k is written to the cache again. A new phase, a review-fix round, a resume after a pause or a GO after a machine wait goes to a fresh agent started from this one's notes. Send this message again, with the same text, only if it is a ruling or a result the agent asked for and it needs about 5 requests or fewer; that second send passes, a changed text is refused again.
```

- **The same message sent again passes.** The guard refuses a message once. The same message
  sent again within `successor_resend_s` (900 s) passes. This is for a ruling or a result the
  agent asked for. A message with another text is refused like a first one, and then it is the
  one that passes when sent again. "The same" means the same text; line breaks and spacing do
  not count. The guard keeps a hash of the refused text, not the text.
- **Off**: `"successor_check": false`.
- **Limits.** The guard finds the target by agent id, in `to` or `recipient` of the tool input.
  A message addressed by a name is not checked. Agent types in `skip_agent_types` are not
  checked. In built-in mode only agents of the plugin's types are checked. A project that runs
  copied scripts must also register `SubagentStart` and `SubagentStop` (see
  `settings.example.json`); without them no agent counts as finished.

### Unit cap: lanes per deliverable

A deliverable that takes lane after lane without shipping costs more with each lane. The guard
counts the lanes per deliverable and stops the count at a cap, so the user decides on more.

- **The unit.** The launch prompt names its deliverable in a line `UNIT: <name>` (letters,
  digits, `_`, `.`, `-`, `/`, at most 64 characters). The first such line counts.
- **Which launches count**: a launch (`Agent` or `Task`) of a type that is not in
  `skip_agent_types` and not a report type. Reviewers, readers and consultants do not count. A
  launch without a `subagent_type` counts only with a project config. In built-in mode only the
  plugin's types count, so in practice `playbook-hooks:lane`. A second run of the hook for one
  tool call counts once.
- **The notices** (main session, after the launch): at lane `unit_warn_at` (3)
  `unit "<name>": lane 3 of 5 without a stop. Write one line on what blocks and cut the slice
  before the next one.`; at the cap `unit "<name>": lane 5 of 5. The next launch for this unit
  is refused; report to the user first.` A counting launch with no `UNIT:` line gets, once per
  session, a notice that its lanes are not counted.
- **The refusal.** Once a unit has had its cap of lanes (`unit_lane_cap`, 5), the next launch
  for it is refused:

```
[context-guard] unit "parser" has had 5 lanes (cap 5): no further lane. Stop and report to the user: what ships now, what blocks, what the rest costs. After the user's word: context-guard-ctl unit parser --more 2 --reason "..."
```

- **Lifting it**: `context-guard-ctl unit NAME --more N --reason "..."` raises the unit's cap by
  N; `--reset` counts from 0 again. `context-guard-ctl units` lists the units. A unit not
  launched for 30 days is dropped.
- **Its file**: `units_file` (`context_guard.units.json`) beside the config, or in the guard
  folder in built-in mode. `"unit_lane_cap": 0` turns the cap off.

### Other flags

`--log PATH` and `--state-dir PATH` override the config. `--trace PATH` writes one line per call
(for measuring). `--tag TEXT` keeps a second registration of the hook apart from the first.
`--only-if-prompt-contains TEXT` gives the notices only to agents whose first prompt holds that
text (the wait cap applies to all sub-agents either way). `--require-config`: see the config
section.

## compaction_log.py

A `PreCompact` hook. It appends one JSON line per compaction to
`~/.cache/context-guard/compactions.jsonl` (`--log PATH` to change it): the time, the session id,
the trigger as Claude Code gives it (`manual` or `auto`), the length of the custom instructions
(never their text) and the context size read from the end of the transcript. No transcript
content goes into the log. It prints nothing and always exits 0, so it never blocks or shapes a
compaction. Its purpose is to count how often the automatic compaction still fires:

```bash
python3 -c 'import json,collections,os; print(collections.Counter(json.loads(l)["trigger"] for l in open(os.path.expanduser("~/.cache/context-guard/compactions.jsonl"))))'
```

## bash_guard.py

Runs before every Bash call of the coordinator and of all sub-agents. It rejects a command
(exit code 2; the reason goes to the agent) when, at a command position (the start, or after
`&&`, `||`, `;`, `|`, `&`, `(` or a newline), it

- runs `cd` or `pushd`. The rule is absolute paths and `git -C <dir>`. A `cd` by the
  coordinator moved the start folder of a sub-agent launched later; that is how the rule came
  about.
- runs a command listed under `blocked_commands` with a subcommand that is not allowed there.
  Typical use: builds and test runs that belong on a build host or in a job queue.

Text inside quotes counts as one word, so `queue run "cargo test"` passes while `cargo test` does
not. Heredoc bodies are ignored. `block_cd: false` turns the first check off. Config:
`bash_guard.json` next to the script, `--config PATH`, or `BASH_GUARD_CONFIG`. Without a config
only `cd` and `pushd` are blocked.

## The reminder after a compaction

A compaction keeps state and drops rules: after one, a coordinator "simplified" a waiting rule
into the expensive form. `settings.example.json` therefore registers a `SessionStart` hook with
the matcher `compact` that prints `after-compaction.txt`. Claude Code adds a `SessionStart`
hook's output to the context, so the reminder is meant to follow every compaction, whoever
started it: the user, the automatic one, or the `self-compact` plugin in
`plugins/self-compact/`.

## How they behave when something is wrong

- **They fail open.** A missing or broken config, an unreadable transcript, a command the parser
  does not understand, a missing script: the tool call goes through, with no notice. The only
  blocks are the five described above (the wait cap, the hard stop, the successor check, the
  unit cap, the Bash guard). The command lines in `settings.example.json` are written
  so that a deleted script blocks nothing either.
- **Cost.** One short Python process per hook and tool call, 20 to 50 ms on a laptop; the
  context guard now runs twice per call (before and after). After a call it reads only the end of
  the transcript (256 KB, 2 MB at most) and rewrites its small state file; before a call it reads
  the state file only. The coordinator's scan of its lanes runs at most every 30 s and opens only
  the files of its own session written in the last 15 minutes. In built-in mode a call that
  involves no plugin agent type ends in the shell without starting Python.
- **What the guard reads.** Token counts and timestamps from the transcript of the agent that
  made the call. It never prints or stores transcript content.
- **Shell.** The command lines use a POSIX shell and `python3`. On Windows, run them through
  Git Bash or rewrite the three lines.
- **Tool names.** The Bash guard's matcher `Bash|.*_Bash` also catches a Bash tool that a
  harness exposes under a longer name; the context guard's wait cap checks the same names itself
  under its `*` matcher.

## What has been used in the field and what has not

`context_guard.py` (context notices, wait cap, slow-call and background reminders) and
`bash_guard.py` are generalized versions of hooks that ran through the projects the playbook's
numbers come from (for example "9 long waits denied, soft-limit notices 37 -> 3" in R-wait-1).
The versions here were rewritten to remove project specifics.

New in this repository, and so far run only under the tests and from the command line, not in
a long session:

- the dynamic layer (`context_guard.overrides.json`, `context_guard_ctl.py`) and the "your limit
  changed" notice;
- the `SessionStart` reminder after a compaction;
- the generalized `blocked_commands` config of the Bash guard;
- the repeated stop notice, the hard stop with its grace calls and the refusal of every tool
  call, the coordinator's line per lane, the config lookup that walks up from the project folder
  with `--require-config`, the guard's no-op on a second run for the same tool call, and
  `compaction_log.py`. These have run only under the tests, not in a session yet;
- the plugin packaging (`hooks.json`, `plugin-run.sh`, `bin/context-guard-ctl`): validated with
  `claude plugin validate` and tested by running the registered command lines, not yet loaded
  by a live session;
- version 0.3.0: limit classes in a project's own config, the wrap-up notice and the stop of a
  lane at its limits in built-in mode, the waiting text by context and the notice after a
  compaction. These have run only under the tests and from the command line. One short live
  session in December 2026 covered the plugin's agent types, built-in mode, the limits line at
  an agent's start, the successor check, the unit cap and `context-guard-ctl check`; it found
  the defect that 0.3.1 fixes, and a second short session confirmed the fix. A third short
  session showed that after a refusal any message to that agent passed; 0.3.3 lets only the
  refused message pass, and a fourth short session confirmed it: a different message was
  refused, the same message sent again passed. A session in a worktree then showed a false FAIL
  of `context-guard-ctl check` (the command read the worktree's copy of the config, the hook the
  main folder's); 0.3.4 makes the command follow the hook. That fix has run under the tests and
  with the hook and the command called by hand for a real worktree, not yet in a live session.

Please open an issue when something breaks: the hook contract (field names in the hook input) is the part most likely
to change between Claude Code releases. It was checked against the hooks reference at
https://code.claude.com/docs/en/hooks in November 2026.
