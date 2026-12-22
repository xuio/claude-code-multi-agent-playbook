# Changelog

## 2026-11-10: first public edition

- PLAYBOOK.md: 139 rules in twelve areas (routing, context, waiting, briefs, handoffs,
  coordinator loop, bookkeeping, monitoring, compute, evidence, user interaction, safety), a
  failure-mode catalogue and the governance of the playbook itself.
- One adjustable context limit per lane (R-ctx-3): 120k by default, set by workload, raised or
  lowered by the coordinator on stated signals.
- RULES.md: the generated one-line digest for agents.
- STARTER-KIT.md, example agent files, a minimal token-saver skill and the `bgrun.sh` /
  `bgwait.sh` helpers.

## 2026-11-10: wait rule in the starter kit

- STARTER-KIT.md, engineer example: a lane with a wait above 45 minutes updates its handoff and ends, and a
  successor collects the result. The example still said "background + end turn", against R-wait-1.

## 2026-11-10: hooks, agent scan and the self-compact plugin

- `hooks/`: the context guard (context notices per agent, the 270 s foreground wait cap,
  slow-call and background-job reminders), `context_guard_ctl.py` (the coordinator changes a
  limit for one agent, one agent type, all lanes or itself while agents run, with an expiry and
  a change record), the Bash guard (no `cd`, configurable blocked commands), a reminder after
  every compaction, a settings example and tests. The guards are generalized versions of the
  hooks behind the playbook's numbers; the run-time limit layer and the compaction reminder are
  new and have not yet run in a long session.
- `tools/agent_scan.py`: one line per agent of a session (context against its limit, idle time,
  polling, hung tool calls, cache rewrites), with the flags of R-loop-5.
- `plugins/self-compact/` (0.4.0) and a marketplace file, so the plugin installs from this
  repository. Changes against 0.3.2: a burst limit instead of the fixed 10-minute rule,
  `alwaysInstructions` / `alwaysCarry` now reach self-compactions, sub-agents are refused, one
  "still pending" note per turn, over-long fields are refused and not cut, a dropped request is
  reported, log lines carry the session id.
- PLAYBOOK.md, STARTER-KIT.md and README.md point to these files where a rule's check names a
  hook or a tool (R-ctx-3, R-wait-1, R-loop-5, R-loop-6, R-safe-6, R-safe-8, monitoring table).

## 2026-11-10: self-compact 0.5.0, the turn ends

- `plugins/self-compact/`: an agent often requested a compaction and then kept working, so the
  turn did not end and the automatic compaction fired first. Now the main agent's other tool
  calls are refused while a request waits (sub-agents are not touched), also in a turn that a
  prompt starts before the compaction ran; after six refused calls the plugin ends the turn
  itself. Options `blockToolsAfterRequest` and `allowAfterRequest`.
- R-loop-6 names this behaviour.

## 2026-11-10: default limits 150k / 130k / 180k, self-compact 0.5.1

- The default lane limit is 150k with the wrap-up point at 130k (it was 120k and 90k), and the
  coordinator's compaction point is 180k (it was 190k): R-ctx-3, R-loop-6, the context guard's
  built-in defaults, the agent scan's fallback values, the starter kit and the examples. This is
  the maintainer's chosen setting, not a new measurement; the measured numbers in R-ctx-3 are
  unchanged. A project sets its own values in `context_guard.json`, and the coordinator changes
  them at run time with `context_guard_ctl.py`.
- self-compact 0.5.1: `burstLimit` and `minContextTokens` default to 0 (off). They stay as
  options for sessions that fall into a compact-resume loop. The refusal of other tool calls
  after a request stays on by default.

## 2026-11-10: a stop that holds, the hooks as a plugin, self-compact 0.6.0

- `hooks/context_guard.py`: past its limit a lane gets the stop notice again for every 10k of
  growth (`stop_repeat_every`); 20k past the limit (`hard_stop_margin`) it gets ten last tool
  calls (`hard_stop_grace_calls`) and then every tool call is refused until the coordinator
  raises its limit or its context falls. The coordinator gets one line per lane that passed its
  limit or reached the hard stop, with the command that raises the limit
  (`coordinator_lane_alerts`). Reason: of 580 lanes that got a notice, 22 ended more than 20k
  past their limit. Both are on by default; existing installs must change the context guard's
  PreToolUse matcher to `*` for the refusal to cover every tool (hooks/README.md).
- The guard finds `.claude/hooks/context_guard.json` by walking up from the project folder (a
  worktree below the project uses the project's file), does nothing with `--require-config`
  when there is none, and handles a tool call once when it is registered twice (it remembers
  the last 32 tool calls, so parallel calls are covered).
- `hooks/compaction_log.py`: a `PreCompact` hook that logs one line per compaction with its
  trigger (manual or automatic). No transcript content.
- The hooks are also a plugin, `playbook-hooks` (root `.claude-plugin/plugin.json`,
  `hooks/hooks.json`, `hooks/plugin-run.sh`, `bin/context-guard-ctl`): installed once, updated
  with one command, active only in projects that have a config file in `.claude/hooks/`. A hook
  that a project registers in its own settings is left to the project, so nothing runs twice
  while a project moves from copied scripts to the plugin.
- `plugins/self-compact/` 0.6.0, three options that are off by default: `remindAtTokens` (a
  note asks the main agent to request a compaction; it comes again in a long turn after every
  20k of growth), `autoCompactAtTokens` (the plugin compacts by itself at the end of a turn as a
  safety net, carrying only the fixed texts) and `instructionsFile` (the fixed summary
  instructions are read from a file at each compaction).
- All of this has run under the tests (92 for the hooks, 54 for the plugin) and from the command
  line, not yet in a long live session.

## 2026-11-10: report lanes, restart commands, one orientation script, self-compact 0.6.1

Six fixes from one coordinator's notes after two compactions and a planning round, and one trial.

- New rules R-loop-15 to R-loop-18. A recurring background job is started by a script that
  prints its own restart command as its last line, and the carry lists that command
  (`tools/sweep_timer.sh`): after one compaction neither the summary nor the carry held the
  timer's command. Orientation after a compaction is one script that also checks the caps of
  the capped files (`tools/orient.sh`). An agent whose deliverable is a report writes its report
  file first (limit 200k, wrap-up from 170k): in one planning round 2 of 5 consultants reached
  the 150k limit before their report was finished. A late notice for a lane that is already
  closed is checked by its activity since the closing time, not by reading its output.
- R-route-8, a trial that is not yet measured: a reader builds a source index (path, line range,
  verbatim quote, why) before a consultant starts; the consultant opens the ranges itself and
  lists what the index missed. Stop if those lists are not short.
- R-loop-6: where the summary and the carry disagree, the carry wins.
- `hooks/context_guard.py` (plugin `playbook-hooks` 0.2.0): `"deliverable": "report"` in an
  `agent_types` entry gives that type report wording. Its notices ask it to write and finish
  its report file, not to update a HANDOFF block, commit or push. Types without the key get the
  same texts as before. `context_guard_ctl.py show` marks such types; the example config has a
  `consultant` type.
- `tools/agent_scan.py`: `--agent <id or prefix>` prints one sub-agent in detail (state, context,
  first and last activity, tool calls, its last text); `--since HH:MM|ISO|90m|2h` adds its
  activity since then and names the date and time it used; both work with `--json`. A transcript
  timestamp without an offset is read as UTC.
- `plugins/self-compact/` 0.6.1: when a queued message starts the turn after a compaction
  first, the resume prompt is held back. It is dropped if the main agent made 10 or more tool
  calls by the end of that turn, and sent then if it made fewer
  (`resumeSkipAfterToolCalls`, default 10; 0 = send at once, as in 0.6.0). The default is above
  what orienting after a compaction takes (7 or 8 calls with the starter kit's checklist),
  because a wrong drop leaves an unattended agent idle and a wrong send costs one turn. If
  that turn's end is never reported, the next main turn's end decides, or the plugin does
  when it finds no tool call of the main agent in a 10-minute window (so 10 to 20 minutes
  after the last one). A new request, `cancel_compaction` or the session ending drops a held prompt, and a
  dropped prompt no longer swallows a later prompt with the same text. The carry block says
  that it wins over the summary.
- `plugins/self-compact/` 0.6.1, fixed: a sub-agent's turn that started while a request waited
  was taken for a turn of the main agent. The compaction then waited until the main agent's
  next turn ended (seen in the plugin's log). Only the main agent's turns count now.
- STARTER-KIT.md: lane ledger and duties log files, a "Restart commands" line in the carry
  template, a source-index brief template (3.5), a consultant agent definition.
- Tests: 100 for the hooks, 31 for the tools, 74 for the plugin. None of this has yet run in a
  long live session; the order of queued messages after a compaction, and whether 1.5 s is
  enough for one to start its turn, cannot be tested outside one.

## 2026-11-10: self-compact 0.6.2

From a third independent review of 0.6.1's resume-prompt code.

- `plugins/self-compact/` 0.6.2, fixed: a resume prompt that was sent can wait behind another
  turn. Where the host asks the plugin again before the prompt starts, the plugin counted every
  tool call since the compaction a second time. A turn of 9 calls, then one call in the next
  turn, dropped a prompt it had just decided to send, and the agent sat idle (reproduced in the
  test engine, not seen in use; the count came with 0.6.1). Only the calls made after the
  prompt was sent count now.
- Tests: 78 for the plugin. Two are for the fix. Two are for 0.6.1's order "send the prompt,
  then write the log line": a request that drops the prompt while that line is being written
  finds it sent and marks it. No test failed without that order before.
- Docs: the starter kit's checklist after a compaction takes 7 to 9 tool calls, more when a
  watcher or the timer has to be started again (the texts said 7 or 8). The default of 10 for
  `resumeSkipAfterToolCalls` stays; raise it if your routine is longer.

## 2026-11-22: a second advisor from another vendor

- PLAYBOOK.md: R-loop-19. Where an error is costly, a model from another vendor reads the
  consultant's brief in parallel. Neither advisor sees the other's report, and the second one
  approves nothing. One new row in the failure-mode catalogue. 145 rules.
- `tools/gemini-advisor/`: `gemini_consult.sh` runs Gemini through the Antigravity plugin's
  `agy-delegate` under deny rules (no writes, edits, shell commands, URL fetches or MCP tools, no
  path of a no-go file, also through a link). It refuses to run when a no-go entry is not on disk
  under its exact spelling. It saves the reply as a report file and prints one line with the
  seconds, the tokens and the tools the run called. With `role-template.md` and a README that says
  what was tested and gives the probes to repeat on another version.
- Tested with the plugin 0.31.1 and `agy` 1.5.14 on made-up projects: four runs with planted
  errors (all found) and probes of each deny rule, for the model and for a sub-agent. Web search
  and sub-agents cannot be switched off in that version. An earlier version of the script is in
  use on one real project; whether it finds errors the consultant misses there is not measured.
- A limit found in those probes: a deny rule holds for a path's spelling on disk only. On a volume
  that ignores letter case (the macOS default), Gemini read both no-go files when the brief named
  them in another letter case. What must stay private in any case belongs outside the folders the
  advisor is given; the README says so.
- Tests: 61 for the tools; the 30 new ones run offline with a stand-in for `agy-delegate`.

## 2026-11-26: self-compact 0.7.0, a reminder point per chat

- `plugins/self-compact/` 0.7.0: `remindAtTokens` was one value for every chat. A chat can now
  have its own reminder point, which replaces the option in that chat only: the command
  `/compact-reminder [tokens | off | on | default]` for the person (10k tokens or more), and the tool
  `compaction_reminder` for Claude (main agent only; refused like any other tool while a
  compaction request waits). The value is kept in the plugin's store under the session id, so
  it comes back when the chat is resumed; entries of chats not used for 180 days are removed.
  A chat that sets no value behaves as before.
- Tests: 104 for the plugin, 26 of them new. The new command and tool have only run in the test
  engine.

## 2026-12-02: self-compact 0.7.1, the reply comes before the compaction

- `plugins/self-compact/` 0.7.1: a turn that a person's message started could end with the
  answer saved to a file, a compaction request and one line of text, so the person got no
  answer and the chat waited (seen in use in two chats; in one, three of four compactions).
  The plugin's texts said "call request_compaction as the last action" and "end your turn with
  one short line", and nowhere that the reply comes first. Now every text that asks for a
  compaction says it: the reminder note, the tool's description and answer, the refusal of
  further tool calls and the note beside a later prompt.
- New option `askForReply` (on by default), a safety net: when such a turn ends with a request,
  no `resume` and no text block of 200 characters or more, the plugin does not compact yet. It
  sends one prompt that quotes the person's message and asks for the reply, and compacts when
  that turn ends. Asked once per request; if the prompt is dropped or starts no turn within 60
  seconds, the compaction runs anyway. Not asked: a request with `resume`, a stopped turn, a
  turn the plugin had to end, the plugin's own compaction, and turns that a notification, a
  schedule, another session, a plugin or a slash command started.
- Two new log lines say why a turn was not asked: which kind of prompt started it, or how many
  characters of text it wrote.
- Tests: 120 for the plugin, 16 of them new; each new test fails against the 0.7.0 source. Not
  tested: the path where the plugin's own prompt fails with an error (the test engine cannot
  make a prompt fail). The reply check has only run in the test engine.

## 2026-12-08: playbook-hooks 0.3.0, agent types and a guard on by default

- `agents/`: three agent types shipped by the plugin, `playbook-hooks:lane`,
  `playbook-hooks:reviewer` and `playbook-hooks:reader`.
- Built-in mode: in a project without `context_guard.json` the context guard runs on its
  defaults for these three types and for the session that launches them. Its files live in
  `~/.cache/context-guard/projects/<name>/`.
- Limit classes (lane, reviewer, reader, batch, long, consultant): `"class"` per agent type in
  the config; the plugin's types take the class of their name.
- Successor check: a `SendMessage` to an agent that has ended its turn is refused once when it
  is idle past the prompt cache, past its wrap-up point or has sent its final report. The guard
  now also runs on `SubagentStart` and `SubagentStop`.
- Unit cap: a `UNIT: <name>` line in the launch prompt counts the lanes per deliverable; a
  notice at lane 3, a refusal after lane 5 until the user agrees to more.
- Waiting text: the point from which a background job is handed over depends on the agent's
  context (45 minutes, 15 from 100k). A notice after a compaction when the coordinator's context
  is still large.
- Control command: `check`, `units`, `unit NAME --more N | --reset --reason`, `--project`, and
  `--reason` for a raise.
- 132 tests.

## 2026-12-08: playbook-hooks 0.3.1, a final report stays given

- Successor check: a final report stays given. In 0.3.0 the record was written again at every
  end of turn, so a lane that was woken after its final report and answered in one line counted
  as open again, and further messages within 5 minutes passed without a check. Now
  `SubagentStop` keeps the record once it is set, and every later message to that lane is
  checked again. Found in the first live test of 0.3.0.
- 133 tests.

## 2026-12-08: playbook-hooks 0.3.2, the refusal names the final report correctly

- Successor check: the reason in the refusal now reads "it has given its final report". It
  read "its last message was its final report", which is no longer exact since 0.3.1: after a
  wake the lane's last message is its one-line answer. No change in behaviour.
- The 0.3.1 fix was confirmed in a live session: a second message to a lane that had been woken
  after its final report was refused.
- 133 tests.

## 2026-12-08: playbook-hooks 0.3.3, only the same message passes on the second send

- Successor check: after a refusal, only the same message passes when it is sent again within
  `successor_resend_s`. Since 0.3.0 the guard remembered the refusal per agent, not per message,
  so any message to that agent passed for 15 minutes, also a different one that had never been
  refused. Now the guard keeps a hash of the refused text. A message with another text is
  refused like a first one and then is the one that passes. Line breaks and spacing do not
  count as a difference. Found in a live session: a refused message was not sent again, and a
  different message five minutes later woke the agent without a check.
- The refusal says so: "Send this message again, with the same text, only if ...; that second
  send passes, a changed text is refused again."
- The fix was confirmed in a live session: a different message was refused, the same message
  sent again passed.
- 137 tests.

## 2026-12-08: playbook-hooks 0.3.4, the control command follows the hook into a worktree

- Defect: in a session that works in a worktree, `context-guard-ctl` could read another copy of
  `context_guard.json` than the guard hook. The hook starts from the session's project folder,
  which can be the main folder; the command started from the current folder, the worktree, and a
  committed config has a copy there. `check` then printed "FAIL the guard hook did not fire"
  although the hook had fired, and a limit set with `set` went into the worktree's overrides
  file, which the hook never reads. Found in a live session in a worktree.
- Fix: at every Bash call that names the control command the hook notes its project folder for
  the session, with and without a project config (until now only in built-in mode, once). The
  command starts from that folder when `$CLAUDE_CODE_SESSION_ID` is set. `--project DIR` and
  `--config PATH` still win; without a note the lookup is as before.
- `check`: where the command still reads another config than the hook, the line names both
  files and the `--project` folder to pass, in place of the advice to restart. A fresh
  heartbeat of another session no longer counts as this session's.
- 140 tests. Not yet run in a live session: checked with the tests and with the hook and the
  command called by hand for a real worktree.

## 2026-12-09: playbook-hooks 0.3.5, a lane can act on a ruling after its final report

- Defect in the `lane` agent type: its file told a lane that gave its final report to do nothing
  when it is woken. The guard lets the coordinator send a finished agent one kind of message, a
  ruling or a result for the step it just reported (while its cache is warm and its context is
  below the wrap-up point). A lane that followed its file ignored that message.
- Now: woken by a job end or a notice, the lane still makes no commits, submits or cancels and
  answers in one line. A message from the coordinator with a ruling or a result for the step it
  just reported is the one exception: the lane acts on it and reports again.
- Two rules in the lane file now carry their reason: no `cd` (a shell's working directory does
  not carry over to the next call), and the length of the final message (the coordinator pays
  for every word of it on each of its later calls, so detail goes into the notes file).
- Only `agents/lane.md` changed, no hook code. 140 tests. A running session reads the new file
  after a restart. A project's own agent type that copied the lane file keeps its own text.
- Found by reading the files against each other, not in a live session.

## 2026-12-21: self-compact 0.8.0, T3 Code delegates keep working

- `plugins/self-compact/` 0.8.0: a T3 Code delegate that compacted itself ended its turn, and T3
  Code reported the unfinished task as completed (13 self-compactions of 12 delegates, 8 with
  `resume`). The plugin now tells delegates apart by `T3CODE_THREAD_ID` and treats them like
  sub-agents: requests are refused, with no reminder and no own compaction. A thread that another
  agent launched is asked once for a `resume`. Option `t3ThreadRules` (on by default).
- R-safe-6 covers T3 Code delegates; STARTER-KIT.md says the tool is for the coordinator only.
- 132 tests. In a live delegate the request was refused and the delegate worked on in the same
  turn. The rule for launched threads has only run in the test engine.

## 2026-12-21: self-compact 0.9.0 and R-ctx-15, delegates through a compaction

- `plugins/self-compact/` 0.9.0: a T3 Code delegate is asked to update its notes from 150k tokens on
  (`t3DelegateNotesAt`) and to keep working; after the automatic compaction it finds its brief
  verbatim and the advice to read its notes; the log names each compaction of a delegate.
- New rule R-ctx-15: in T3 Code, `freshContext` only for a new task.
- 137 tests. Live: one headless Claude Code session marked as a delegate, with a 200k window, was
  compacted three times inside one turn and finished its 12-file task correctly. Not yet seen in
  a delegate that T3 Code itself started.

## 2026-12-21: playbook-hooks 0.3.6, the current rules reach installed copies

- The plugin carries PLAYBOOK.md, RULES.md and STARTER-KIT.md. The two changes above edited them
  without a new plugin version, so `claude plugin update` kept the old files. This version only
  delivers them (R-safe-6, R-ctx-15); no hook code and no agent type changed.

## 2026-12-22: self-compact 0.9.1, T3 Code delegates started from another machine

- `plugins/self-compact/` 0.9.1: a delegate that was started from another machine has a thread id
  beginning with `mcp:launch:`. 0.8.0 and 0.9.0 took it for a launched thread and let it compact
  itself. T3 Code closed the session about 0.2 s after the turn ended, so the compaction never
  finished and its `carry` and `resume` were lost (all 44 on one machine in three days). Such
  delegates are now treated like local ones; launched threads are recognized by `mcp:<uuid>`.
- The README names a second case the plugin cannot prevent: with T3 Code's auto-settle on merge
  switched on, a compaction right after a merge is cut off in ordinary threads too.
- R-safe-6 covers both kinds of delegate. 141 tests.
- playbook-hooks 0.3.7 delivers the changed rule; no hook code and no agent type changed.
