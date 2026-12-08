#!/usr/bin/env python3
"""context_guard -- Claude Code hook: context-size notices, a foreground wait cap, cache reminders,
a check on messages to finished agents and a lane cap per deliverable.

Register the same command for PreToolUse, PostToolUse, SubagentStart and SubagentStop (see
settings.example.json; the plugin's hooks.json does this).

PreToolUse (all tools, matcher "*"):
  - denies a foreground Bash call whose `timeout` is above the wait cap (default 270 s). Such a
    call outlives the 5-minute prompt cache, so the agent's next call would write its whole
    context again. Sub-agents only, unless the config says otherwise.
  - hard stop: denies every tool call of a sub-agent whose context is at or past its limit plus
    `hard_stop_margin` and that has used its `hard_stop_grace_calls`. Decided from the state file;
    a raised limit or a fallen context lifts it at the next call.
  - successor check (main session, SendMessage): denies once a message to an agent that has ended
    its turn when waking it costs much: idle past the prompt cache, context past its wrap-up
    point, or it has given its final report. The same message sent again passes; a different
    message is refused like a first one.
  - unit cap: a launch whose prompt names "UNIT: <name>" counts as a lane of that deliverable;
    past `unit_lane_cap` lanes (plus what the coordinator added) the launch is denied until the
    user agrees to more.
  - a Bash call that runs the control command leaves a heartbeat for `context-guard-ctl check`.

PostToolUse (all tools): puts a one-line "[context-guard] ..." notice next to the tool result when
  - a sub-agent comes within the wrap-up margin of its context limit, and again at the limit;
    past the limit, again for every `stop_repeat_every` tokens; at the hard stop, with the
    grace calls left;
  - the coordinator (the main session) reaches its compaction point, or its context fell far
    after a compaction and is still large;
  - one of the coordinator's lanes passed its limit or reached its hard stop (with the command
    that raises its limit);
  - a launch reached the warning point or the cap of its unit, or named no unit (once);
  - a tool call took longer than the prompt cache lives;
  - a sub-agent started a background job (the notice says how to wait for it, and to hand over
    a long job; sooner when its context is large).

SubagentStart: tells the new agent its limits. SubagentStop: records when it ended its turn and
whether it has given its final report (prints nothing).

Agents cannot see their own context size; this hook tells them. A context notice fires once per
(session, agent) and re-arms after the context fell again (compaction). A second run for the same
tool call (the hook registered twice) does nothing.

Lane classes (CLASSES): lane, reviewer, reader, batch, long, consultant, each with its own limit
and wording. An agent type takes one with "class" in its agent_types entry; the plugin's own types
("playbook-hooks:<class>") take theirs by name. A key in the type's own entry wins.

Config: --config, then $CONTEXT_GUARD_CONFIG, then the first .claude/hooks/context_guard.json
walking up from $CLAUDE_PROJECT_DIR, then context_guard.json next to this script. With
--require-config the hook does nothing when none of these exists. With --builtin (the plugin in a
project without a config) it runs on the defaults, acts only where the plugin's own agent types
are involved, and keeps the project's overrides, change log, units file and log in
~/.cache/context-guard/projects/<project folder as a name>/. Limits come from two files, both read
on every call, so a change takes effect at the next tool call of every running agent:
  - context_guard.json: the project's base config (default lane limit, limits per agent type);
  - context_guard.overrides.json: the coordinator's dynamic layer (a limit for all lanes, for one
    agent type or for one agent, each with an optional expiry, and its own compaction point).
    The coordinator writes it with context_guard_ctl.py. An agent whose limit changed is told so.

The hook must never get in the way of a tool call: every error path exits 0 with no output, the
only blocks are the PreToolUse denials, and it uses no network. Python 3.8+, standard library only.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from types import SimpleNamespace

DEFAULTS = {
    "lane_limit": 150_000,              # sub-agent: stop here (0 = no context notices for sub-agents)
    "wrapup_margin": 20_000,            # sub-agent: wrap-up notice this many tokens before the limit
    "coordinator_compact_at": 180_000,  # main session: compaction notice (0 = off)
    "agent_types": {},                  # {"<agent type>": {"limit": int, "wrapup_margin": int, "deliverable": "report"}}
    "skip_agent_types": [],             # agent types this hook leaves alone
    "overrides_file": "context_guard.overrides.json",   # the coordinator's dynamic layer, see load_overrides()
    "wait_cap_ms": 270_000,             # PreToolUse: foreground Bash timeout above this is denied
    "wait_cap_applies_to_coordinator": False,
    "slow_call_s": 300,                 # notice when a tool call took longer than this
    "slow_call_cooldown_s": 3600,       # ... at most once per agent in this time
    "bg_reminder_cooldown_s": 1800,     # background-job reminder: at most once per agent in this time
    "rearm_margin": 10_000,             # a notice re-arms when the context fell this far below it
    "notes_hint": "your notes file",    # how the notices name the place of the HANDOFF block
    "state_dir": "~/.cache/context-guard",
    "log": "",                          # JSON lines: one per notice and per denial ("" = off)
    "stop_repeat_every": 10_000,        # sub-agent past its limit: repeat the stop notice per this growth (0 = once)
    "hard_stop_margin": 20_000,         # sub-agent: refuse tool calls from limit + this (0 = no hard stop)
    "hard_stop_grace_calls": 10,        # ... after this many further tool calls (notes, commit, push)
    "coordinator_lane_alerts": True,    # main session: one line per lane past its limit / at its hard stop
    "successor_check": True,            # main session: SendMessage to a finished agent, see successor_pre()
    "successor_idle_s": 300,            # ... refused when the agent has been idle longer than this
    "successor_resend_s": 900,          # ... the same message sent again within this time passes
    "long_wait_min": 45,                # background-job notice: hand over a job longer than this (minutes)
    "long_wait_min_high": 15,           # ... and this, once the agent's context is at long_wait_ctx
    "long_wait_ctx": 100_000,
    "unit_lane_cap": 5,                 # launches per deliverable ("UNIT: <name>" in the prompt); 0 = off
    "unit_warn_at": 3,                  # ... notice at this lane
    "units_file": "context_guard.units.json",   # the lane counts per unit (beside the config)
}

# Lane classes: one limit per kind of work. An agent type takes a class with "class": "<name>" in its
# agent_types entry; the plugin's own agent types ("playbook-hooks:<class>") take theirs by name. A key
# set in the type's own entry wins over the class; a key the class leaves out comes from the config.
PLUGIN_PREFIX = "playbook-hooks:"
PLUGIN_AGENTS = ("lane", "reviewer", "reader")     # the agent types the plugin ships
CLASSES = {
    "lane": {},                                                          # lane_limit / wrapup_margin
    "reviewer": {"deliverable": "report"},
    "reader": {"limit": 100_000, "wrapup_margin": 15_000, "deliverable": "report"},
    "batch": {"limit": 80_000, "wrapup_margin": 15_000},                 # many short, similar tasks
    "long": {"limit": 160_000},                                          # work that must hold much context at once
    "consultant": {"limit": 200_000, "wrapup_margin": 30_000, "deliverable": "report"},
}

CONFIG_MAX_BYTES = 64 * 1024
TAIL_BYTES = 256 * 1024                 # first read; one retry with TAIL_MAX if no usage line was found
TAIL_MAX = 2 * 1024 * 1024
STATE_TTL_S = 7 * 86400
BG_JOBS_KEPT = 50                       # job ids remembered for the once-per-job rule

WRAPUP = ("context {k}k: {m}k left before your {f}k limit. Finish the step in hand and start nothing "
          "new. Bring the HANDOFF block at the top of {notes} up to date, commit what is tested and report.")
LIMIT = ("context {k}k is past your {f}k limit: stop now. Update the HANDOFF block at the top of {notes} "
         "(state, commits, live job ids, numbered next steps), commit what is tested and end with "
         "\"HANDOFF ready\".")
NOTE = ("context {k}k: update the HANDOFF block at the top of {notes} now, so that a later handoff stays "
        "cheap, then continue (limit {f}k).")
MAIN = ("context {k}k: compact at the next natural point (after a push or a fully processed report), "
        "with a carry block that names the next step.")
CHANGED = ("the coordinator changed your context limit from {o}k to {f}k (wrap-up from {w}k). This replaces "
           "the limit in your brief and any earlier notice.")
SLOW = ("that call took {s} s, longer than the 5-minute prompt cache, so your next call writes your whole "
        "context again. Keep foreground waits at 240 s per call; start longer work in the background and poll it.")
BG = ("a background job is running. Poll it in the foreground with checks of at most 240 s (for example "
      "bgwait.sh <log> 240). Do not end your turn to be woken later: after 5 idle minutes your whole context "
      "is written again. If the job will run longer than about {m} minutes, update your HANDOFF, stop your "
      "own waiters, tell the coordinator and end; a fresh agent collects the result. Never end your turn "
      "with a waiter of yours still running.")
DENY = ("Bash timeout above {s} s outlives the 5-minute prompt cache: your next call would write your whole "
        "context again. Re-run with timeout <= {ms}, or set run_in_background and poll with checks of at "
        "most 240 s.")
REPEAT = ("context {k}k is {p}k past your {f}k limit: stop now. Update the HANDOFF block at the top of {notes}, "
          "commit what is tested and end with \"HANDOFF ready\".{h}")
REPEAT_HARD = " From {h}k your tool calls will be refused."
HARD_START = ("context {k}k: hard stop ({f}k limit + {m}k). You have {n} more tool calls for notes, commit, "
              "push and stopping your jobs; after that every tool call is refused. End with your handoff report.")
HARD_LEFT = "hard stop: {n} tool calls left, then every tool call is refused. End with your handoff report."
HARD_DENY = ("context {k}k against your {f}k limit: your tool calls are refused. End your turn now with your "
             "handoff report as your final message. The coordinator can lift this by raising your limit.")
# Report lanes ("deliverable": "report" in their agent type): a read-only agent whose only output is a
# report file has no HANDOFF block and nothing to commit, so its notices ask for the report instead.
R_WRAPUP = ("context {k}k: {m}k left before your {f}k limit. Open no new sources. Write your report file now "
            "from what you have, and list in it what you did not read.")
R_LIMIT = ("context {k}k is past your {f}k limit: stop now. Finish your report file (findings, what you left "
           "unread, open questions) and end your turn.")
R_NOTE = ("context {k}k: write what you have found so far into your report file now, then continue "
          "(limit {f}k).")
R_REPEAT = ("context {k}k is {p}k past your {f}k limit: stop now. Finish your report file (findings, what you "
            "left unread, open questions) and end your turn.{h}")
R_HARD_START = ("context {k}k: hard stop ({f}k limit + {m}k). You have {n} more tool calls to finish your "
                "report file; after that every tool call is refused.")
R_HARD_LEFT = ("hard stop: {n} tool calls left to finish your report file, then every tool call is refused.")
R_HARD_DENY = ("context {k}k against your {f}k limit: your tool calls are refused. End your turn now and say "
               "in your final message what is missing from your report file. The coordinator can lift this "
               "by raising your limit.")
R_BG = ("a background job is running. Poll it in the foreground with checks of at most 240 s (for example "
        "bgwait.sh <log> 240). Do not end your turn to be woken later: after 5 idle minutes your whole context "
        "is written again. If the job will run longer than about {m} minutes, write what you have into your "
        "report file, stop your own waiters, tell the coordinator and end. Never end your turn with a "
        "waiter of yours still running.")
LANE_OVER = ("lane {name} is past its limit: context {k}k, limit {f}k. To raise it: {cmd}")
LANE_HARD = ("lane {name} has reached its hard stop (context {k}k, limit {f}k): its tool calls are refused "
             "after its grace calls. To lift it: {cmd}")
START = ("limits for this agent: stop at {f}k context, wrap-up from {w}k. Notices will tell you when you "
         "get there. Waits: foreground polls of at most 240 s{c}.")
START_CAP = "; no call above {s} s"
SUCCESSOR = ("[context-guard] agent {name} has ended its turn ({facts}). A message wakes it and its whole "
             "context{size} is written to the cache again. A new phase, a review-fix round, a resume after a "
             "pause or a GO after a machine wait goes to a fresh agent started from this one's notes. Send this "
             "message again, with the same text, only if it is a ruling or a result the agent asked for and "
             "it needs about 5 requests or fewer; that second send passes, a changed text is refused again.")
FACT_IDLE = "idle {m} min, the 5-minute prompt cache is gone"
FACT_CTX = "context {k}k, past its {w}k wrap-up point"
FACT_FINAL = "it has given its final report"
UNIT_DENY = ("[context-guard] unit \"{u}\" has had {n} lanes (cap {c}): no further lane. Stop and report to "
             "the user: what ships now, what blocks, what the rest costs. After the user's word: {cmd}")
UNIT_WARN = ("unit \"{u}\": lane {n} of {c} without a stop. Write one line on what blocks and cut the slice "
             "before the next one.")
UNIT_CAP = ("unit \"{u}\": lane {n} of {c}. The next launch for this unit is refused; report to the user first.")
UNIT_NONE = ("this launch names no \"UNIT: <name>\" line, so the lanes on its deliverable are not counted "
             "(cap {c} per unit).")
UNIT_RE = re.compile(r"\bUNIT:\s*([\w.\-/]{1,64})")
UNIT_TUIDS_KEPT = 16
UNIT_TTL_S = 30 * 86400                 # a unit not launched for this long is dropped
COMPACTED = ("context {k}k after the compaction (was {o}k). Above about 60k: find what refilled it (a long "
             "carry block, files read again) before going on.")
COMPACT_FALL_FROM = 100_000             # main session: a fall from at least this ...
COMPACT_FALL_TO = 0.6                   # ... to below this share of it is a compaction
LANE_FRESH_S = 900                     # coordinator alerts only for lanes updated this recently
LANE_SCAN_EVERY_S = 30                  # ... and scan for them at most this often
LANE_ALERTS_KEPT = 200
TUIDS_KEPT = 32                         # tool calls remembered, so that a second run for one of them does nothing

HEARTBEAT_S = 120                       # `context-guard-ctl check`: the hook fired this recently
CTL_NAMES = ("context-guard-ctl", "context_guard_ctl.py")
CHECK_SESSION = "context-guard-check"   # session id of the sample call that `context-guard-ctl check` sends

FLAGS = ("--config", "--state-dir", "--log", "--trace", "--tag", "--only-if-prompt-contains")
BOOL_FLAGS = ("--require-config", "--builtin")


def _true(v) -> bool:
    return v is True or (isinstance(v, str) and v.strip().lower() == "true")


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def _int(v, minimum=0):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= minimum else None


def is_bash(name) -> bool:
    """Bash, or a Bash tool that a wrapper renamed (for example "mcp__<server>__<x>_Bash")."""
    return isinstance(name, str) and (name == "Bash" or name.endswith("_Bash"))


def is_launch(name) -> bool:
    """The tool that starts a sub-agent: Agent (older: Task), or one that a wrapper renamed."""
    return isinstance(name, str) and (name in ("Agent", "Task") or name.endswith(("_Agent", "_Task")))


def is_send(name) -> bool:
    return isinstance(name, str) and (name == "SendMessage" or name.endswith("_SendMessage"))


def parse_args(argv) -> SimpleNamespace:
    """--flag value pairs only. No argparse: this runs on every tool call."""
    a = {f[2:].replace("-", "_"): "" for f in FLAGS}
    a.update({f[2:].replace("-", "_"): False for f in BOOL_FLAGS})
    i = 0
    while i < len(argv):
        if argv[i] in BOOL_FLAGS:
            a[argv[i][2:].replace("-", "_")] = True
            i += 1
            continue
        if argv[i] not in FLAGS or i + 1 >= len(argv):
            raise ValueError("bad argument: " + argv[i])
        a[argv[i][2:].replace("-", "_")] = argv[i + 1]
        i += 2
    return SimpleNamespace(**a)


def find_up(start, rel: str):
    """The first `rel` below `start` or one of its parent folders, up to the filesystem root, else None."""
    if not start:
        return None
    d = os.path.abspath(os.path.expanduser(start))
    while True:
        p = os.path.join(d, rel)
        if os.path.isfile(p):
            return p
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


PROJECT_CONFIG = os.path.join(".claude", "hooks", "context_guard.json")


def config_path(arg: str, extra_starts=()) -> str:
    """--config, then $CONTEXT_GUARD_CONFIG, then the first .claude/hooks/context_guard.json walking up
    from $CLAUDE_PROJECT_DIR (and from each of `extra_starts`), then the file beside this script."""
    if arg or os.environ.get("CONTEXT_GUARD_CONFIG"):
        return arg or os.environ["CONTEXT_GUARD_CONFIG"]
    for start in (os.environ.get("CLAUDE_PROJECT_DIR"),) + tuple(extra_starts):
        p = find_up(start, PROJECT_CONFIG)
        if p:
            return p
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "context_guard.json")


def load_config(path: str) -> dict:
    """Defaults, overlaid with the well-typed keys of the config file. Any problem: defaults."""
    cfg = dict(DEFAULTS)
    cfg["_dir"] = os.path.dirname(os.path.abspath(path)) if path else ""
    cfg["_path"] = os.path.abspath(path) if path else ""
    try:
        with open(path, "rb") as f:
            raw = f.read(CONFIG_MAX_BYTES + 1)
        d = json.loads(raw) if len(raw) <= CONFIG_MAX_BYTES else None
    except Exception:
        return cfg
    if not isinstance(d, dict):
        return cfg
    for key, default in DEFAULTS.items():
        v = d.get(key)
        if isinstance(default, bool):
            ok = isinstance(v, bool)
        elif isinstance(default, int):
            ok = _int(v) is not None
        elif isinstance(default, list):
            ok = isinstance(v, list) and all(isinstance(x, str) for x in v)
        else:
            ok = isinstance(v, type(default))
        if ok:
            cfg[key] = v
    return cfg


def state_root() -> str:
    """The guard's own folder in the user's cache (HOME is read at run time)."""
    return os.path.expanduser(DEFAULTS["state_dir"])


def project_slug(folder: str) -> str:
    return "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in folder)


def guard_folder(project: str) -> str:
    """Built-in mode: the folder that holds a project's overrides, change log, units file and log."""
    return os.path.join(state_root(), "projects", project_slug(os.path.abspath(project)))


def session_file(session_id) -> str:
    """Names the project folder of a session, so that the control command finds the guard folder."""
    sid = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(session_id))
    return os.path.join(state_root(), "sessions", sid + ".project")


def builtin_config(project: str) -> dict:
    """Built-in mode (the plugin in a project without a config file): the defaults, with the
    overrides file, the change log, the units file and the log in the project's guard folder."""
    cfg = dict(DEFAULTS)
    cfg["_dir"] = guard_folder(project)
    cfg["_path"] = ""
    cfg["_builtin"] = True
    cfg["_project"] = project
    cfg["log"] = "context_guard.log.jsonl"
    return cfg


def builtin_project(inp: dict):
    """The project folder of a built-in call: $CLAUDE_PROJECT_DIR, else the input's cwd; absolute only."""
    p = os.environ.get("CLAUDE_PROJECT_DIR") or inp.get("cwd")
    return p if isinstance(p, str) and os.path.isabs(p) else None


def note_session(inp: dict, project) -> None:
    """Writes the session's project file: the folder this hook starts its lookup from. The control
    command reads it, so that it works on the files the hook uses, also when it is run from another
    folder (a worktree of the project, for one). Written again only when the folder differs."""
    sid = inp.get("session_id")
    if not sid or not isinstance(project, str) or not os.path.isabs(project):
        return
    p = session_file(sid)
    try:
        with open(p) as f:
            if f.readline().strip() == project:
                return
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f"{p}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            f.write(project + "\n")
        os.replace(tmp, p)
    except OSError:
        pass


def _path(cfg: dict, value: str) -> str:
    """~ expanded; a relative path is relative to the config file's folder."""
    if not value:
        return ""
    p = os.path.expanduser(value)
    return p if os.path.isabs(p) else os.path.join(cfg.get("_dir") or "", p)


def _wrapup(limit: int, margin: int) -> int:
    return limit - margin if 0 < margin < limit else limit


def is_plugin_type(agent_type) -> bool:
    return isinstance(agent_type, str) and agent_type.startswith(PLUGIN_PREFIX)


def _type_entry(cfg: dict, agent_type) -> dict:
    e = cfg["agent_types"].get(agent_type) if isinstance(agent_type, str) else None
    return e if isinstance(e, dict) else {}


def agent_class(cfg: dict, agent_type):
    """The class of an agent type: its entry's "class" if that names a class, else the name after
    PLUGIN_PREFIX if that is a class, else None."""
    c = _type_entry(cfg, agent_type).get("class")
    if isinstance(c, str) and c in CLASSES:
        return c
    if is_plugin_type(agent_type) and agent_type[len(PLUGIN_PREFIX):] in CLASSES:
        return agent_type[len(PLUGIN_PREFIX):]
    return None


def class_limits(cfg: dict, name: str) -> tuple:
    """(limit, margin) of a class: its own values, else the config's lane_limit / wrapup_margin."""
    c = CLASSES[name]
    return c.get("limit", cfg["lane_limit"]), c.get("wrapup_margin", cfg["wrapup_margin"])


def _margin_for(cfg: dict, agent_type) -> int:
    """The wrap-up margin of an agent type (own entry, class, config)."""
    margin = cfg["wrapup_margin"]
    c = agent_class(cfg, agent_type)
    if c:
        margin = class_limits(cfg, c)[1]
    m = _type_entry(cfg, agent_type).get("wrapup_margin")
    return m if _int(m) is not None else margin


def limits_for(cfg: dict, agent_type) -> tuple:
    """(note, wrapup, limit) of a sub-agent from the base config; limit 0 = no context notices.
    The type's own entry wins, then its class, then lane_limit / wrapup_margin."""
    limit = cfg["lane_limit"]
    c = agent_class(cfg, agent_type)
    if c:
        limit = class_limits(cfg, c)[0]
    e = _type_entry(cfg, agent_type)
    if _int(e.get("limit")) is not None:
        limit = e["limit"]
    return None, _wrapup(limit, _margin_for(cfg, agent_type)), limit


def is_report(cfg: dict, agent_type) -> bool:
    """True when the agent type's deliverable is a report file ("deliverable": "report" in its entry,
    else in its class): its notices ask for the report instead of a HANDOFF block and a commit.
    Overrides never change this."""
    e = _type_entry(cfg, agent_type)
    if "deliverable" in e:
        return e.get("deliverable") == "report"
    c = agent_class(cfg, agent_type)
    return bool(c) and CLASSES[c].get("deliverable") == "report"


def _active(entry, now: float):
    """The entry if it is a dict that has not expired, else None. `until`: ISO time with UTC offset."""
    if not isinstance(entry, dict):
        return None
    until = entry.get("until")
    if until is None:
        return entry
    try:
        from datetime import datetime
        t = datetime.fromisoformat(str(until).replace("Z", "+00:00"))
        if t.tzinfo is None or not now < t.timestamp():
            return None                       # a time without offset is ambiguous; expired: ignored
    except Exception:
        return None
    return entry


def load_overrides(cfg: dict, now: float) -> dict:
    """The coordinator's dynamic layer, expired entries removed:
    {"default": {...}, "types": {"<agent type>": {...}}, "agents": {"<agent id>": {...}},
     "coordinator": {"compact_at": int}}
    A limit entry is {"limit": int, "wrapup": int (optional), "note": int (optional), "label": str
    (optional), "until": "<ISO time with UTC offset>" (optional), "reason": str (optional)}.
    Fails open: a missing or bad file means no overrides."""
    out = {"default": None, "types": {}, "agents": {}, "coordinator": None}
    path = _path(cfg, cfg["overrides_file"])
    if not path:
        return out
    try:
        with open(path, "rb") as f:
            raw = f.read(CONFIG_MAX_BYTES + 1)
        d = json.loads(raw) if len(raw) <= CONFIG_MAX_BYTES else None
    except Exception:
        return out
    if not isinstance(d, dict):
        return out
    out["default"] = _active(d.get("default"), now)
    out["coordinator"] = _active(d.get("coordinator"), now)
    for group in ("types", "agents"):
        entries = d.get(group)
        if isinstance(entries, dict):
            for key, entry in entries.items():
                if _active(entry, now):
                    out[group][str(key)] = entry
    return out


def _limit_entry(entry, margin: int):
    """(note, wrapup, limit, label) from a limit entry, or None when it is not valid."""
    if not isinstance(entry, dict):
        return None
    limit = _int(entry.get("limit"), 1)
    if limit is None:
        return None
    wrapup = entry.get("wrapup")
    if wrapup is None:
        wrapup = _wrapup(limit, margin)
    if _int(wrapup, 1) is None or wrapup > limit:
        return None
    note = _int(entry.get("note"), 1)
    if note is not None and note >= wrapup:
        note = None                           # a note at or after the wrap-up notice adds nothing
    label = entry.get("label")
    return note, wrapup, limit, label if isinstance(label, str) and label.strip() else None


def resolve(cfg: dict, ovs: dict, agent_id, agent_type) -> tuple:
    """(note, wrapup, limit, label, source) of a sub-agent. The most specific valid entry wins:
    agent override, type override, default override, then the base config. An override without
    "wrapup" takes the margin of the agent's class (if it has one), else wrapup_margin."""
    margin = _margin_for(cfg, agent_type) if agent_class(cfg, agent_type) else cfg["wrapup_margin"]
    for source, entry in (("agent", ovs["agents"].get(str(agent_id)) if agent_id else None),
                          ("type", ovs["types"].get(agent_type) if isinstance(agent_type, str) else None),
                          ("default", ovs["default"])):
        got = _limit_entry(entry, margin)
        if got:
            return got + (source,)
    return limits_for(cfg, agent_type) + (None, "config")


def compact_point(cfg: dict, ovs: dict) -> int:
    """The coordinator's compaction point: its override if valid, else the base config."""
    e = ovs.get("coordinator")
    v = _int(e.get("compact_at")) if isinstance(e, dict) else None
    return cfg["coordinator_compact_at"] if v is None else v


def hard_point(cfg: dict, limit) -> int:
    """Context from which a sub-agent's tool calls are refused (after its grace calls); 0 = no hard stop."""
    m = cfg["hard_stop_margin"]
    return limit + m if limit and m > 0 else 0


def state_key(inp: dict, tag: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_"
                   for ch in f"{inp.get('session_id', 'nosession')}_{inp.get('agent_id') or 'main'}{tag}")


def read_state(sp: str) -> dict:
    try:
        with open(sp) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(sp: str, state: dict) -> None:
    tmp = f"{sp}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, sp)


class locked:
    """`with locked(path):` an exclusive lock on path + ".lock" (none where fcntl is missing)."""
    def __init__(self, path: str):
        self.path = path

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.f = open(self.path + ".lock", "a")
        try:
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except ImportError:
            pass                              # no fcntl on this platform: run without the lock
        return self

    def __exit__(self, *exc):
        self.f.close()
        return False


def state_dir_of(a: SimpleNamespace, cfg: dict) -> str:
    return a.state_dir or _path(cfg, cfg["state_dir"])


def state_path(inp: dict, a: SimpleNamespace, cfg: dict) -> str:
    return os.path.join(state_dir_of(a, cfg), state_key(inp, a.tag) + ".json")


def main_state_path(inp: dict, a: SimpleNamespace, cfg: dict) -> str:
    return state_path({"session_id": inp.get("session_id")}, a, cfg)


def update_state(sp: str, change) -> None:
    """Runs change(state) under the state file's lock; writes the state back when it returns True."""
    with locked(sp):
        state = read_state(sp)
        if change(state):
            write_state(sp, state)


def heartbeat(inp: dict, cfg: dict, now: float) -> None:
    """PreToolUse of a Bash call that runs the control command: proof for `context-guard-ctl check`
    that the hook fires in this session. It also notes the session's project folder (with and without
    a project config), which the control command then starts from."""
    ti = inp.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    if not is_bash(inp.get("tool_name")) or not isinstance(cmd, str) or not any(n in cmd for n in CTL_NAMES):
        return
    note_session(inp, os.environ.get("CLAUDE_PROJECT_DIR"))
    folder = cfg.get("_dir")
    if not folder:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        write_state(os.path.join(folder, "heartbeat.json"), {"ts": now, "session_id": inp.get("session_id")})
    except OSError:
        pass


def builtin_acts(inp: dict, a: SimpleNamespace, cfg: dict) -> bool:
    """Built-in mode acts only where the plugin's own agent types are involved: calls of such an agent,
    the main session's launches and messages, and the main session's PostToolUse once it has launched
    one of them."""
    if inp.get("agent_id"):
        return is_plugin_type(inp.get("agent_type"))
    ev, tool = inp.get("hook_event_name"), inp.get("tool_name")
    if ev == "PreToolUse":
        return is_launch(tool) or is_send(tool)
    if ev in (None, "PostToolUse"):
        return read_state(main_state_path(inp, a, cfg)).get("playbook") is True
    return False


def mark_playbook(inp: dict, a: SimpleNamespace, cfg: dict) -> None:
    """Built-in mode, main session: a launch of a plugin agent type turns on the main session's notices."""
    ti = inp.get("tool_input")
    if (inp.get("agent_id") or not is_launch(inp.get("tool_name")) or not isinstance(ti, dict)
            or not is_plugin_type(ti.get("subagent_type"))):
        return
    sp = main_state_path(inp, a, cfg)
    if read_state(sp).get("playbook") is True:
        return

    def change(state):
        state["playbook"] = True
        return True
    update_state(sp, change)


def hard_stop_pre(inp: dict, a: SimpleNamespace, cfg: dict, now=None):
    """PreToolUse, all tools: (stdout, log record) denying a sub-agent's call once it is past its hard
    stop and has used its grace calls; ('', None) otherwise. Decided from the state file that
    PostToolUse keeps, with the limit resolved afresh from config and overrides, so a raised limit
    lifts the block at once. Only on the way to a denial is the transcript tail read once more, so
    that a context that fell (compaction) lifts it too. Reaches the same decision when run twice."""
    now = time.time() if now is None else now
    aid = inp.get("agent_id")
    if not aid or inp.get("agent_type") in cfg["skip_agent_types"] or cfg["hard_stop_margin"] <= 0:
        return "", None
    _, _, limit, _, _ = resolve(cfg, load_overrides(cfg, now), aid, inp.get("agent_type"))
    hard = hard_point(cfg, limit)
    if not hard:
        return "", None
    state_dir = a.state_dir or _path(cfg, cfg["state_dir"])
    st = read_state(os.path.join(state_dir, state_key(inp, a.tag) + ".json"))
    h, ctx = st.get("hard"), st.get("last_ctx")
    if not isinstance(h, dict) or not isinstance(ctx, int) or ctx < hard:
        return "", None
    if h.get("limit") != limit:
        return "", None                       # the limit changed: the next PostToolUse starts a new grace count
    used = h.get("used")
    if not isinstance(used, int) or used < cfg["hard_stop_grace_calls"]:
        return "", None
    path = agent_transcript(inp)
    if not path or not os.path.isfile(path):
        return "", None                       # the lane's transcript cannot be read: never refuse blind
    fresh, _ = scan(read_tail(path, TAIL_BYTES), None)
    if fresh is not None:
        if fresh < hard:
            return "", None                   # compacted since the last tool call: lifted
        ctx = fresh
    out = json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "[context-guard] " + (
            R_HARD_DENY if is_report(cfg, inp.get("agent_type")) else HARD_DENY).format(k=ctx // 1000, f=limit // 1000)}})
    return out, {"ts": now, "event": "PreToolUse", "deny": "hard_stop", "agent_id": aid,
                 "agent_type": inp.get("agent_type"), "tool": inp.get("tool_name"), "ctx": ctx, "limit": limit}


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_finished(st: dict) -> bool:
    """The agent has ended its turn: SubagentStop came after its last tool call and its last start."""
    stopped = st.get("stopped")
    if not _is_num(stopped):
        return False
    return all(stopped >= st[k] for k in ("updated", "started") if _is_num(st.get(k)))


def is_final(message) -> bool:
    """The agent's last message is its final report or its handoff."""
    if not isinstance(message, str):
        return False
    return message.lstrip("*# \t\r\n").startswith("Flags") or "HANDOFF ready" in message


def subagent_start(inp: dict, a: SimpleNamespace, cfg: dict, now: float) -> str:
    """SubagentStart: records the agent and tells it its limits (it cannot block)."""
    aid, atype = inp.get("agent_id"), inp.get("agent_type")
    if not aid or atype in cfg["skip_agent_types"]:
        return ""

    def change(state):
        state.update(agent_type=atype or "", agent_id=str(aid), started=now)
        return True
    update_state(state_path(inp, a, cfg), change)
    _, wrapup, limit, _, _ = resolve(cfg, load_overrides(cfg, now), aid, atype)
    if not limit:
        return ""
    cap = cfg["wait_cap_ms"]
    text = START.format(f=limit // 1000, w=wrapup // 1000, c=START_CAP.format(s=cap // 1000) if cap > 0 else "")
    return json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart",
                                              "additionalContext": "[context-guard] " + text}})


def subagent_stop(inp: dict, a: SimpleNamespace, cfg: dict, now: float) -> None:
    """SubagentStop: records when the agent ended its turn and whether it has given its final report.
    A final report stays given: an agent that is woken after it and answers in one line is still closed.
    Prints nothing (stdout of this event is not for the model)."""
    aid, atype = inp.get("agent_id"), inp.get("agent_type")
    if not aid or atype in cfg["skip_agent_types"]:
        return

    def change(state):
        state.update(stopped=now, agent_type=atype or "", agent_id=str(aid),
                     final=state.get("final") is True or is_final(inp.get("last_assistant_message")))
        return True
    update_state(state_path(inp, a, cfg), change)


def message_key(ti) -> str:
    """A short hash of what a SendMessage call sends: its text with runs of whitespace collapsed, a
    structured message as sorted JSON. A call without a message has a key of its own."""
    import hashlib
    m = None
    if isinstance(ti, dict):
        m = ti.get("message") if ti.get("message") is not None else ti.get("content")
    if not isinstance(m, str):
        try:
            m = json.dumps(m, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            m = repr(m)
    return hashlib.sha256(" ".join(m.split()).encode("utf-8", "replace")).hexdigest()[:16]


def successor_pre(inp: dict, a: SimpleNamespace, cfg: dict, now: float):
    """PreToolUse, main session, SendMessage: (stdout, log record) refusing a message to an agent that
    has ended its turn when waking it costs much (idle past the prompt cache, context past its wrap-up
    point, or its final report given); ('', None) otherwise. The same message sent again within
    `successor_resend_s` passes; a different message is refused like a first one."""
    if inp.get("agent_id") or not is_send(inp.get("tool_name")) or not cfg["successor_check"]:
        return "", None
    ti = inp.get("tool_input")
    target = (ti.get("to") or ti.get("recipient")) if isinstance(ti, dict) else None
    if not isinstance(target, str) or not target.strip():
        return "", None
    tinp = {"session_id": inp.get("session_id"), "agent_id": target}
    sp = state_path(tinp, a, cfg)
    st = read_state(sp)
    atype = st.get("agent_type")
    if not st.get("agent_id") or atype in cfg["skip_agent_types"]:
        return "", None
    if cfg.get("_builtin") and not is_plugin_type(atype):
        return "", None
    if not is_finished(st):
        return "", None                       # a message to a running agent queues for free
    facts = []
    idle = now - st["stopped"]
    if idle > cfg["successor_idle_s"]:
        facts.append(FACT_IDLE.format(m=int(idle // 60)))
    ctx = st.get("last_ctx")
    _, wrapup, limit, _, _ = resolve(cfg, load_overrides(cfg, now), target, atype)
    if isinstance(ctx, int) and limit and ctx >= wrapup:
        facts.append(FACT_CTX.format(k=ctx // 1000, w=wrapup // 1000))
    if st.get("final") is True:
        facts.append(FACT_FINAL)
    if not facts:
        return "", None
    marker = sp[:-len(".json")] + ".sm"       # holds the key of the message that was refused last
    key = message_key(ti)
    try:
        if now - os.path.getmtime(marker) < cfg["successor_resend_s"]:
            with open(marker) as f:
                same = f.read().strip() == key
            if same:
                os.remove(marker)
                return "", None               # the same message again: passes
    except (OSError, ValueError):             # no marker, or one that is not text: a first send
        pass
    with open(marker, "w") as f:              # a first or a different message: refused, and remembered
        f.write(key)
    os.utime(marker, (now, now))
    name = lane_name(inp.get("transcript_path") or "", target, atype)
    text = SUCCESSOR.format(name=name, facts="; ".join(facts),
                            size=" of %dk" % (ctx // 1000) if isinstance(ctx, int) else "")
    out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": text}})
    return out, {"ts": now, "event": "PreToolUse", "deny": "successor", "agent_id": target,
                 "agent_type": atype, "facts": facts}


def launch_counts(inp: dict, cfg: dict) -> bool:
    """A launch counts against its unit's lane cap: not a skipped or report type, in built-in mode a
    plugin type; a launch without subagent_type counts only with a project config."""
    if not is_launch(inp.get("tool_name")) or cfg["unit_lane_cap"] <= 0:
        return False
    ti = inp.get("tool_input")
    st = ti.get("subagent_type") if isinstance(ti, dict) else None
    if st is None or st == "":
        return isinstance(ti, dict) and not cfg.get("_builtin")
    if not isinstance(st, str) or st in cfg["skip_agent_types"] or is_report(cfg, st):
        return False
    return is_plugin_type(st) or not cfg.get("_builtin")


def launch_unit(inp: dict):
    ti = inp.get("tool_input")
    p = ti.get("prompt") if isinstance(ti, dict) else None
    m = UNIT_RE.search(p) if isinstance(p, str) else None
    return m.group(1) if m else None


def units_path(cfg: dict) -> str:
    return _path(cfg, cfg["units_file"])


def read_units(path: str) -> dict:
    u = read_state(path).get("units") if path else None
    return u if isinstance(u, dict) else {}


def unit_cap(cfg: dict, u: dict) -> int:
    more = u.get("more")
    return cfg["unit_lane_cap"] + (more if _int(more) is not None else 0)


def unit_pre(inp: dict, a: SimpleNamespace, cfg: dict, now: float):
    """PreToolUse of a counting launch that names a unit: counts the lane, or refuses it once the unit
    has had its cap of lanes. A second run for one tool call counts once."""
    if not launch_counts(inp, cfg):
        return "", None
    name, path = launch_unit(inp), units_path(cfg)
    if not name or not path:
        return "", None
    tuid = inp.get("tool_use_id")
    with locked(path):
        units = read_units(path)
        for k in [k for k, u in units.items()
                  if not isinstance(u, dict) or not _is_num(u.get("last")) or now - u["last"] > UNIT_TTL_S]:
            del units[k]
        u = units.get(name) or {"n": 0, "more": 0, "first": now, "last": now, "tuids": []}
        tuids = u.get("tuids") if isinstance(u.get("tuids"), list) else []
        if tuid and tuid in tuids:
            return "", None
        n, cap = _int(u.get("n")) or 0, unit_cap(cfg, u)
        if n >= cap:
            cmd = '%s unit %s --more 2 --reason "..."' % (ctl_for(cfg), shlex.quote(name))
            out = json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": UNIT_DENY.format(u=name, n=n, c=cap, cmd=cmd)}})
            return out, {"ts": now, "event": "PreToolUse", "deny": "unit", "unit": name, "n": n, "cap": cap,
                         "agent_id": inp.get("agent_id"), "subagent_type": inp["tool_input"].get("subagent_type")}
        u.update(n=n + 1, last=now, tuids=(tuids + [tuid])[-UNIT_TUIDS_KEPT:] if tuid else tuids)
        units[name] = u
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        write_state(path, {"units": units})
    return "", None


def unit_notes(inp: dict, state: dict, cfg: dict) -> list:
    """Main session, PostToolUse of a counting launch: the lane count of its unit at the warning point
    and at the cap; once per session a hint when a launch names no unit."""
    if not launch_counts(inp, cfg):
        return []
    name, cap = launch_unit(inp), cfg["unit_lane_cap"]
    if not name:
        if state.get("unit_hint"):
            return []
        state["unit_hint"] = True
        return [UNIT_NONE.format(c=cap)]
    u = read_units(units_path(cfg)).get(name)
    tuids = u.get("tuids") if isinstance(u, dict) else None
    if not isinstance(tuids, list) or not tuids or tuids[-1] != inp.get("tool_use_id"):
        return []
    n, c = u.get("n"), unit_cap(cfg, u)
    if n == c:
        return [UNIT_CAP.format(u=name, n=n, c=c)]
    if n == cfg["unit_warn_at"]:
        return [UNIT_WARN.format(u=name, n=n, c=c)]
    return []


def lane_alerts(inp: dict, state: dict, state_dir: str, main_key: str, cfg: dict, now: float) -> list:
    """Main session: one line per lane of this session that has passed its limit, and one more when it
    has reached its hard stop. Each once per lane and level; only lanes updated in the last 15 minutes.
    Scans the state dir at most once per 30 s, opening only this session's recently written files."""
    if not cfg["coordinator_lane_alerts"] or now - (state.get("lane_scan_ts") or 0) < LANE_SCAN_EVERY_S:
        return []
    state["lane_scan_ts"] = now
    prefix = state_key({"session_id": inp.get("session_id"), "agent_id": "x"}, "")[:-1]
    alerted = state.get("lane_alerts")
    alerted = alerted if isinstance(alerted, dict) else {}
    out = []
    try:
        entries = list(os.scandir(state_dir))
    except OSError:
        return []
    for e in entries:
        n = e.name
        if not n.startswith(prefix) or not n.endswith(".json") or n == main_key + ".json":
            continue
        try:
            if now - e.stat().st_mtime > LANE_FRESH_S:
                continue                      # cheap pre-filter on the file time
        except OSError:
            continue
        st = read_state(e.path)
        aid, ctx, limit, upd = st.get("agent_id"), st.get("last_ctx"), st.get("limit"), st.get("updated")
        if (not isinstance(aid, str) or not isinstance(ctx, int) or not isinstance(limit, int) or not limit
                or not isinstance(upd, (int, float)) or now - upd > LANE_FRESH_S):
            continue
        levels = list(alerted.get(aid) or [])
        want = []
        over, hard = "over:%d" % limit, "hard:%d" % limit   # per limit: a raised limit is announced again
        if ctx >= limit and over not in levels:
            want.append(over)
        if isinstance(st.get("hard"), dict) and hard not in levels:
            want.append(hard)
        if not want:
            continue
        name = lane_name(inp.get("transcript_path") or "", aid, st.get("agent_type"))
        new_limit = -(-(max(ctx, limit) + 30_000) // 10_000) * 10_000
        cmd = ('%s set --agent %s --limit %d --for 60m --reason "..."'
               % (ctl_for(cfg), shlex.quote(aid), new_limit))
        tpl = LANE_HARD if hard in want else LANE_OVER
        out.append(tpl.format(name=name, k=ctx // 1000, f=limit // 1000, cmd=cmd))
        alerted[aid] = (levels + want)[-8:]
    if out:
        state["lane_alerts"] = dict(list(alerted.items())[-LANE_ALERTS_KEPT:])
    return out


def ctl_command() -> str:
    """How the coordinator calls the control command. From the plugin it is `context-guard-ctl`
    (on the Bash tool's PATH): the plugin's own folder changes with every update."""
    here = os.path.dirname(os.path.realpath(__file__))
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if root and (here + os.sep).startswith(os.path.realpath(root) + os.sep):
        return "context-guard-ctl"
    return "python3 " + shlex.quote(os.path.join(here, "context_guard_ctl.py"))


def ctl_for(cfg: dict) -> str:
    """The control command for this config: with --config in config mode; in built-in mode the
    command finds the project's guard folder itself (through the session's project file)."""
    if cfg.get("_builtin"):
        return ctl_command()
    return "%s --config %s" % (ctl_command(), shlex.quote(
        cfg.get("_path") or os.path.join(cfg.get("_dir") or "", "context_guard.json")))


def lane_name(main_tp: str, aid: str, agent_type) -> str:
    """'"<description>" (<id8>)' from the sub-agent's meta file if readable, else its agent type."""
    desc = None
    if main_tp.endswith(".jsonl"):
        try:
            with open(os.path.join(main_tp[:-len(".jsonl")], "subagents", f"agent-{aid}.meta.json"), "rb") as f:
                m = json.loads(f.read(CONFIG_MAX_BYTES))
            if isinstance(m, dict) and isinstance(m.get("description"), str) and m["description"].strip():
                desc = m["description"].strip()[:80]
        except Exception:
            pass
    return '"%s" (%s)' % (desc or agent_type or "sub-agent", aid[:8])


def pre_tool_use(inp: dict, cfg: dict) -> str:
    """'' (no opinion, normal permission flow) or a deny for an over-long foreground Bash wait."""
    if not is_bash(inp.get("tool_name")):
        return ""
    if not inp.get("agent_id") and not cfg["wait_cap_applies_to_coordinator"]:
        return ""
    if inp.get("agent_type") in cfg["skip_agent_types"]:
        return ""
    ti = inp.get("tool_input")
    if not isinstance(ti, dict) or _true(ti.get("run_in_background")):
        return ""
    t = _num(ti.get("timeout"))
    cap = cfg["wait_cap_ms"]
    if t is None or cap <= 0 or not t > cap:
        return ""
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": DENY.format(s=cap // 1000, ms=cap)}})


def bg_job_id(inp: dict):
    """Id of a background job this tool call started, else None."""
    tr = inp.get("tool_response")
    if isinstance(tr, dict) and tr.get("backgroundTaskId"):
        return str(tr["backgroundTaskId"])
    ti = inp.get("tool_input")
    if is_bash(inp.get("tool_name")) and isinstance(ti, dict) and _true(ti.get("run_in_background")):
        return "tu:" + str(inp.get("tool_use_id") or "")
    return None


def agent_transcript(inp: dict):
    """The calling agent's own transcript: the session file, or its sub-agent file."""
    tp = inp.get("transcript_path") or ""
    aid = inp.get("agent_id")
    if not aid:
        return tp or None
    name = f"agent-{aid}.jsonl"
    if os.path.basename(tp) == name:
        return tp
    if tp.endswith(".jsonl"):
        return os.path.join(tp[:-len(".jsonl")], "subagents", name)
    return None


def read_tail(path: str, nbytes: int) -> list:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        start = max(0, size - nbytes)
        f.seek(start)
        data = f.read()
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]                     # the first line is cut
    return [ln.decode("utf-8", "replace") for ln in lines if ln.strip()]


def scan(lines: list, tool_use_id):
    """-> (prompt tokens of the last real assistant message or None, timestamp of the tool_use or None)."""
    ctx, tu_ts = None, None
    for ln in reversed(lines):
        if ctx is not None and (tu_ts is not None or not tool_use_id):
            break
        if '"assistant"' not in ln:
            continue
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        if o.get("type") != "assistant":
            continue
        m = o.get("message") or {}
        if tool_use_id and tu_ts is None and tool_use_id in ln:
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("id") == tool_use_id:
                    tu_ts = o.get("timestamp")
        u = m.get("usage")
        if ctx is None and u and m.get("model") != "<synthetic>":
            ctx = (int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                   + int(u.get("cache_creation_input_tokens") or 0))
    return ctx, tu_ts


def iso_to_epoch(ts):
    from datetime import datetime
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def first_line_contains(path: str, needle: str) -> bool:
    with open(path, "rb") as f:
        head = f.read(64 * 1024)
    return needle.encode() in head.split(b"\n", 1)[0]


def decide(state: dict, ctx, is_sub: bool, th, wait_s, now: float, cfg: dict, bg_job=None,
           report=False) -> list:
    """Pure decision step: updates `state` in place and returns the notices to emit.
    `th` is (note, wrapup, limit) for a sub-agent and the compaction point for the main session.
    `report`: the sub-agent's deliverable is a report file, so its notices use the report wording."""
    out = []
    fired = set(state.get("fired", []))
    notes = cfg["notes_hint"]
    if report:
        T_LIMIT, T_WRAPUP, T_NOTE, T_REPEAT = R_LIMIT, R_WRAPUP, R_NOTE, R_REPEAT
        T_HARD_START, T_HARD_LEFT, T_BG = R_HARD_START, R_HARD_LEFT, R_BG
    else:
        T_LIMIT, T_WRAPUP, T_NOTE, T_REPEAT = LIMIT, WRAPUP, NOTE, REPEAT
        T_HARD_START, T_HARD_LEFT, T_BG = HARD_START, HARD_LEFT, BG
    if is_sub:
        old, new = state.get("limit"), th[2]
        if old is not None and old != new:
            fired = set()                     # new limit: its notices fire afresh
            state.pop("stop_ctx", None)
            if new:
                out.append(CHANGED.format(o=old // 1000, f=new // 1000, w=th[1] // 1000))
        if old != new:
            state["limit"] = new              # the first call records the limit without a notice
    changed = bool(out)
    if ctx is not None:
        if is_sub:
            note, wrapup, limit = th
            ths = sorted({t for t in (note, wrapup, limit) if t}) if limit else []
        else:
            ths = [th] if th else []
        for t in list(fired):
            if ctx < t - cfg["rearm_margin"]:
                fired.discard(t)              # the context fell (compaction): re-arm
        crossed = [t for t in ths if ctx >= t and t not in fired]
        if crossed:
            top = max(crossed)
            k = ctx // 1000
            if not is_sub:
                out.append(MAIN.format(k=k))
            elif top == limit:
                out.append(T_LIMIT.format(k=k, f=limit // 1000, notes=notes))
                state["stop_ctx"] = ctx
            elif top == wrapup:
                out.append(T_WRAPUP.format(k=k, f=limit // 1000, m=(limit - ctx) // 1000, notes=notes))
            else:
                out.append(T_NOTE.format(k=k, f=limit // 1000, notes=notes))
            fired.update(t for t in ths if ctx >= t)   # a jump past several fires only the top one
        state["fired"] = sorted(fired)
        if is_sub and limit:
            if limit not in fired:
                state.pop("stop_ctx", None)   # below the limit again (or a new limit): no repeats
            hard = hard_point(cfg, limit)
            if hard and ctx >= hard:
                h = state.get("hard")
                grace = cfg["hard_stop_grace_calls"]
                if not isinstance(h, dict) or h.get("limit") != limit:
                    state["hard"] = {"limit": limit, "used": 0}
                    out.append(T_HARD_START.format(k=ctx // 1000, f=limit // 1000,
                                                 m=cfg["hard_stop_margin"] // 1000, n=grace))
                else:
                    h["used"] = min(int(h.get("used") or 0) + 1, grace + 1)
                    out.append(T_HARD_LEFT.format(n=max(grace - h["used"], 0)))
                state["stop_ctx"] = ctx
            else:
                state.pop("hard", None)       # the context fell or the limit was raised: lifted
                every = cfg["stop_repeat_every"]
                sc = state.get("stop_ctx")
                if every > 0 and isinstance(sc, int) and ctx >= sc + every and ctx >= limit:
                    out.append(T_REPEAT.format(
                        k=ctx // 1000, p=(ctx - limit) // 1000, f=limit // 1000, notes=notes,
                        h=REPEAT_HARD.format(h=hard // 1000) if hard else ""))
                    state["stop_ctx"] = ctx
        elif is_sub:
            state.pop("hard", None)
            state.pop("stop_ctx", None)
        if len(out) > changed:
            state["ctx"] = ctx
            if is_sub:
                state["th"] = {"note": note, "wrapup": wrapup, "limit": limit}
    if (wait_s is not None and cfg["slow_call_s"] > 0 and wait_s > cfg["slow_call_s"]
            and now - state.get("wait_ts", 0) >= cfg["slow_call_cooldown_s"]):
        out.append(SLOW.format(s=round(wait_s)))
        state["wait_ts"] = now
    if is_sub and bg_job:
        jobs = state.get("bg_jobs") or []
        if bg_job not in jobs:
            if now - state.get("bg_ts", 0) >= cfg["bg_reminder_cooldown_s"]:
                c = ctx if ctx is not None else state.get("last_ctx")
                high = isinstance(c, int) and c >= cfg["long_wait_ctx"]
                out.append(T_BG.format(m=cfg["long_wait_min_high"] if high else cfg["long_wait_min"]))
                state["bg_ts"] = now
            state["bg_jobs"] = (jobs + [bg_job])[-BG_JOBS_KEPT:]
    return out


def append_line(path: str, record: dict) -> None:
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(record) + "\n")
    except Exception:
        pass


def run(inp: dict, a: SimpleNamespace, cfg: dict, now=None) -> str:
    """PostToolUse: returns the hook's stdout ('' for no notice)."""
    t_start = time.time()
    now = t_start if now is None else now
    if inp.get("hook_event_name") not in (None, "PostToolUse"):
        return ""
    is_sub = bool(inp.get("agent_id"))
    if inp.get("agent_type") in cfg["skip_agent_types"]:
        return ""
    path = agent_transcript(inp)
    have = bool(path) and os.path.isfile(path)
    if a.only_if_prompt_contains and not (have and first_line_contains(path, a.only_if_prompt_contains)):
        return ""
    bg_job = bg_job_id(inp) if is_sub else None
    if not have and not bg_job:
        return ""
    tuid = inp.get("tool_use_id")
    ctx, tu_ts = None, None
    if have:
        ctx, tu_ts = scan(read_tail(path, TAIL_BYTES), tuid)
        if ctx is None and os.path.getsize(path) > TAIL_BYTES:
            ctx, tu_ts = scan(read_tail(path, TAIL_MAX), tuid)
    wait_s = None
    if isinstance(inp.get("duration_ms"), (int, float)) and not isinstance(inp.get("duration_ms"), bool):
        wait_s = inp["duration_ms"] / 1000.0
    elif tu_ts:
        t0 = iso_to_epoch(tu_ts)
        wait_s = (now - t0) if t0 else None

    ovs = load_overrides(cfg, now)
    label, source = None, "config"
    if is_sub:
        note, wrapup, limit, label, source = resolve(cfg, ovs, inp.get("agent_id"), inp.get("agent_type"))
        th = (note, wrapup, limit)
    else:
        th = compact_point(cfg, ovs)
        source = "config" if th == cfg["coordinator_compact_at"] else "coordinator"

    state_dir = a.state_dir or _path(cfg, cfg["state_dir"])
    os.makedirs(state_dir, exist_ok=True)
    key = state_key(inp, a.tag)
    sp = os.path.join(state_dir, key + ".json")
    with locked(sp):                          # parallel tool calls of one agent: fire once
        state = read_state(sp)
        seen = state.get("tuids")
        seen = seen if isinstance(seen, list) else []
        if tuid and (tuid in seen or state.get("last_tuid") == tuid):
            return ""                         # a second registration ran for this call: already done
        notes = decide(state, ctx, is_sub, th, wait_s, now, cfg, bg_job,
                       report=is_sub and is_report(cfg, inp.get("agent_type")))
        if not is_sub:
            notes += lane_alerts(inp, state, state_dir, key, cfg, now)
            notes += unit_notes(inp, state, cfg)
            prev = state.get("last_ctx")
            if (ctx is not None and isinstance(prev, int) and prev >= COMPACT_FALL_FROM
                    and ctx < prev * COMPACT_FALL_TO):
                notes.append(COMPACTED.format(k=ctx // 1000, o=prev // 1000))   # once: last_ctx is now low
        # recorded on every call: what the PreToolUse hard stop and the coordinator's lane alerts read
        state["agent_type"] = inp.get("agent_type") or ("" if is_sub else "main")
        state["updated"] = now
        if is_sub:
            state["agent_id"] = str(inp.get("agent_id"))
        if ctx is not None:
            state["last_ctx"] = ctx
        if tuid:
            state["tuids"] = (seen + [tuid])[-TUIDS_KEPT:]   # several: parallel calls interleave
            state.pop("last_tuid", None)
        write_state(sp, state)
    if a.trace:
        append_line(a.trace, {"ts": round(now, 3), "key": key, "agent_type": inp.get("agent_type"),
                              "tool": inp.get("tool_name"), "ctx": ctx, "wait_s": wait_s,
                              "ms": round((time.time() - t_start) * 1000, 1), "notes": len(notes)})
    if not notes:
        return ""
    append_line(a.log or _path(cfg, cfg["log"]),
                {"ts": now, "key": key, "agent_type": inp.get("agent_type"), "ctx": ctx, "wait_s": wait_s,
                 "tool": inp.get("tool_name"), "source": source, "label": label,
                 "th": state.get("th"), "notes": notes})
    prune(state_dir, now)
    text = " | ".join("[context-guard] " + n for n in notes)
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}})


def prune(state_dir: str, now: float) -> None:
    for n in os.listdir(state_dir):
        p = os.path.join(state_dir, n)
        try:
            if now - os.path.getmtime(p) > STATE_TTL_S:
                os.remove(p)
        except OSError:
            pass


def pre_decide(inp: dict, a: SimpleNamespace, cfg: dict, now: float):
    """PreToolUse: (stdout, log record) of the first check that refuses the call, else ('', None)."""
    out = pre_tool_use(inp, cfg)              # decided from stdin and the config: no transcript, no state
    if out:
        return out, {"ts": now, "event": "PreToolUse", "deny": True, "agent_id": inp.get("agent_id"),
                     "agent_type": inp.get("agent_type"), "timeout": inp["tool_input"].get("timeout")}
    for check in (hard_stop_pre, successor_pre, unit_pre):
        out, rec = check(inp, a, cfg, now)
        if out:
            return out, rec
    return "", None


def main(argv=None) -> int:
    try:
        inp = json.load(sys.stdin)
        if not isinstance(inp, dict):
            return 0
        a = parse_args(sys.argv[1:] if argv is None else argv)
        if a.builtin:
            project = builtin_project(inp)
            if not project:
                return 0
            cfg = builtin_config(project)
            if not inp.get("agent_id"):       # an agent's cwd can be another folder than the session's
                note_session(inp, project)
        else:
            cp = config_path(a.config)
            if a.require_config and not os.path.isfile(cp):
                return 0                      # installed for all projects; this one has not opted in
            cfg = load_config(cp)
        ev = inp.get("hook_event_name")
        if ev == "PreToolUse":
            heartbeat(inp, cfg, time.time())
        if cfg.get("_builtin") and not builtin_acts(inp, a, cfg):
            return 0
        if ev == "PreToolUse":
            if cfg.get("_builtin"):
                mark_playbook(inp, a, cfg)
            out, rec = pre_decide(inp, a, cfg, time.time())
            if out:
                sys.stdout.write(out + "\n")
                sys.stdout.flush()
                if inp.get("session_id") != CHECK_SESSION:   # the control command's sample call leaves no record
                    append_line(a.log or _path(cfg, cfg["log"]), rec)
            return 0
        if ev == "SubagentStop":
            subagent_stop(inp, a, cfg, time.time())
            return 0
        out = subagent_start(inp, a, cfg, time.time()) if ev == "SubagentStart" else run(inp, a, cfg)
        if out:
            sys.stdout.write(out + "\n")
    except BaseException:                     # never fail or block the tool call
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
