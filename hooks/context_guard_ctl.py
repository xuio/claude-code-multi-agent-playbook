#!/usr/bin/env python3
"""context_guard_ctl -- the coordinator's control for the context guard's limits.

The guard reads its files on every tool call, so a change made here takes effect at the next
tool call of every running agent, and an agent whose limit changed is told so by the guard.

  context_guard_ctl.py check                           (before the first fan-out: is the guard live?)
  context_guard_ctl.py show
  context_guard_ctl.py set --default --limit 160000 --for 3h --reason "wave 3: long refactors"
  context_guard_ctl.py set --type batch-worker --limit 80000
  context_guard_ctl.py set --agent <agent id> --limit 200000 --note 120000 --label lane-x --for 90m \
                           --reason "one long merge"
  context_guard_ctl.py set --coordinator --limit 250000 --for 30m --reason "finish the report chain"
  context_guard_ctl.py clear --agent <agent id>        (also: --type T, --default, --coordinator,
                                                        --expired, --all)
  context_guard_ctl.py units
  context_guard_ctl.py unit <name> --more 2 --reason "the user agreed to two more lanes"
  context_guard_ctl.py unit <name> --reset --reason "new plan"

Scopes, most specific first: one agent (the id the Agent tool returned), one agent type, all
lanes (--default), and the coordinator's own compaction point (--coordinator). Without --for or
--until an entry stays until it is cleared. A limit above its base value (the type's limit, the
lane limit, or the compaction point) needs --reason; above 200k, get the user's word first.
Entries go to the overrides file named in the guard's config (context_guard.overrides.json next
to it by default); the base config is never edited. Every change is appended to
context_guard.changes.jsonl beside it.

`show` prints the mode, the base config, the lane classes with the types that take them and the
overrides. `check` prints one line per item, each starting with OK, WARN or FAIL: mode and folder,
whether the guard hook fired for this very call, whether the guard script refuses a test call,
the plugin's agent types and the project's and user's own, the limits in force, and the units.
`units` lists the lane counts per deliverable; `unit` lifts a unit's cap or resets its count.

Options: --config PATH, --project DIR. Lookup: --config, $CONTEXT_GUARD_CONFIG, the first
.claude/hooks/context_guard.json walking up from --project, else from the folder the guard hook
noted for $CLAUDE_CODE_SESSION_ID (the folder the hook itself starts from, so that both read the
same file also when this command runs in a worktree), else from $CLAUDE_PROJECT_DIR and the
current folder; a context_guard.json next to this script if it exists. Without one: built-in
mode for the project folder (--project, else the folder the guard noted for
$CLAUDE_CODE_SESSION_ID, else $CLAUDE_PROJECT_DIR, else the current folder), with its files in
~/.cache/context-guard/projects/<project folder as a name>/. Python 3.8+, standard library only.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import context_guard as cg  # noqa: E402

UNITS = {"m": 60, "h": 3600, "d": 86400}


def parse_for(text):
    m = re.fullmatch(r"(\d+)([mhd])", text.strip())
    if not m:
        raise SystemExit("--for takes a number and a unit, e.g. 45m, 3h or 1d")
    return int(m.group(1)) * UNITS[m.group(2)]


def parse_until(text):
    try:
        t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit("--until takes an ISO time with a UTC offset, e.g. 2030-01-31T18:00:00+01:00")
    if t.tzinfo is None:
        raise SystemExit("--until needs a UTC offset (a time without one is ambiguous)")
    return t


def read_raw(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except ValueError:
        raise SystemExit(f"{path} is not valid JSON; fix or remove it first")


def write_raw(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def slot(args):
    """(group, key) of the entry the command addresses; group None = top level."""
    chosen = [bool(args.default), bool(args.type), bool(args.agent), bool(args.coordinator)]
    if sum(chosen) != 1:
        raise SystemExit("name exactly one scope: --default, --type T, --agent ID or --coordinator")
    if args.default:
        return None, "default"
    if args.coordinator:
        return None, "coordinator"
    return ("types", args.type) if args.type else ("agents", args.agent)


def get_entry(data, group, key):
    return (data.get(group) or {}).get(key) if group else data.get(key)


def put_entry(data, group, key, entry):
    if group:
        data.setdefault(group, {})
        if entry is None:
            data[group].pop(key, None)
            if not data[group]:
                del data[group]
        else:
            data[group][key] = entry
    elif entry is None:
        data.pop(key, None)
    else:
        data[key] = entry


def remaining(entry, now):
    until = entry.get("until")
    if until is None:
        return "until cleared"
    try:
        left = datetime.fromisoformat(str(until).replace("Z", "+00:00")).timestamp() - now
    except ValueError:
        return "bad until: ignored"
    if left <= 0:
        return "EXPIRED"
    return "%dh %02dm left" % (left // 3600, (left % 3600) // 60)


def describe(entry):
    parts = []
    for k in ("limit", "compact_at", "wrapup", "note"):
        if entry.get(k) is not None:
            parts.append("%s %dk" % (k, entry[k] // 1000) if isinstance(entry[k], int) else f"{k} {entry[k]!r}")
    for k in ("label", "reason"):
        if entry.get(k):
            parts.append(f"{k}: {entry[k]}")
    return ", ".join(parts)


HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(HERE)
ABOVE_200K = "Above 200k: get the user's word first and name it in --reason."
NO_HEARTBEAT = ("FAIL the guard hook did not fire for this call: the plugin is not loaded in this session "
                "(run /reload-plugins or restart), or the project runs an older copied script")
OTHER_CONFIG = ("FAIL the guard hook fired, but it reads another config than this command: the hook reads %s, "
                "this command read %s. Limits set here do not reach the hook. Run this command with "
                "--project %s (a restart does not change this)")
RELOAD = "If the Agent tool does not list a type, run /reload-plugins or restart the session."


def session_project():
    """The folder the guard hook noted for this session ($CLAUDE_CODE_SESSION_ID): the folder the
    hook starts its own lookup from. None without a session id or a note."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not sid:
        return None
    try:
        with open(cg.session_file(sid)) as f:
            p = f.readline().strip()
    except OSError:
        return None
    return p if os.path.isabs(p) else None


def builtin_project(args):
    """Built-in mode: --project, else the project file the guard wrote for this session, else
    $CLAUDE_PROJECT_DIR, else the current folder."""
    if args.project:
        return os.path.abspath(args.project)
    return session_project() or os.path.abspath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def find_config(args):
    """--config, $CONTEXT_GUARD_CONFIG, the project config walking up from --project, else from the
    folder the guard noted for this session, else from $CLAUDE_PROJECT_DIR and the current folder;
    a context_guard.json beside this script if one exists; else built-in mode for the project
    folder. The noted folder comes before the current folder because the hook does not start from
    the current folder: in a worktree session the two can hold different copies of the config."""
    if args.config or os.environ.get("CONTEXT_GUARD_CONFIG"):
        return cg.load_config(args.config or os.environ["CONTEXT_GUARD_CONFIG"])
    noted = None if args.project else session_project()
    starts = (args.project,) if args.project else (noted,) if noted else (
        os.environ.get("CLAUDE_PROJECT_DIR"), os.getcwd())
    for start in starts:
        p = cg.find_up(start, cg.PROJECT_CONFIG)
        if p:
            return cg.load_config(p)
    beside = os.path.join(HERE, "context_guard.json")
    if os.path.isfile(beside):
        return cg.load_config(beside)
    return cg.builtin_config(builtin_project(args))


def mode_line(cfg):
    if cfg.get("_builtin"):
        return "built-in, no project config: project %s, guard folder %s" % (cfg["_project"], cfg["_dir"])
    return "project config %s" % cfg["_path"]


def class_table(cfg):
    """One line per class: limit, wrap-up point, report or not, and the agent types that take it."""
    out = ["classes:"]
    for c in cg.CLASSES:
        lim, margin = cg.class_limits(cfg, c)
        types = sorted(t for t in cfg["agent_types"] if cg.agent_class(cfg, t) == c)
        if c in cg.PLUGIN_AGENTS:
            types = [cg.PLUGIN_PREFIX + c] + [t for t in types if t != cg.PLUGIN_PREFIX + c]
        out.append("  %-11s limit %dk, wrap-up from %dk%s%s" % (
            c, lim // 1000, cg._wrapup(lim, margin) // 1000,
            ", deliverable report" if cg.CLASSES[c].get("deliverable") == "report" else "",
            "; types: " + ", ".join(types) if types else ""))
    return out


def cmd_show(cfg, path, now):
    n, w, lim = cg.limits_for(cfg, None)
    print("mode: " + mode_line(cfg))
    print("base config (%s)" % (cfg["_path"] or "built-in defaults"))
    print("  lanes: limit %dk, wrap-up from %dk" % (lim // 1000, w // 1000) if lim else "  lanes: no context notices")
    for t, e in sorted(cfg["agent_types"].items()):
        _, tw, tl = cg.limits_for(cfg, t)
        c = cg.agent_class(cfg, t)
        print("  type %-16s limit %dk, wrap-up from %dk%s%s" % (
            t, tl // 1000, tw // 1000, ", deliverable report" if cg.is_report(cfg, t) else "",
            ", class " + c if c else ""))
    for line in class_table(cfg):
        print("  " + line)
    print("  coordinator: compaction notice at %dk" % (cfg["coordinator_compact_at"] // 1000)
          if cfg["coordinator_compact_at"] else "  coordinator: no compaction notice")
    data = read_raw(path)
    rows = []
    for key in ("default", "coordinator"):
        if isinstance(data.get(key), dict):
            rows.append((key, data[key]))
    for group in ("types", "agents"):
        for key, e in sorted((data.get(group) or {}).items()):
            if isinstance(e, dict):
                rows.append((f"{group[:-1]} {key}", e))
    print("overrides (%s)" % path)
    if not rows:
        print("  none")
    for name, e in rows:
        print("  %-28s %s  [%s]" % (name, describe(e), remaining(e, now)))
    ovs = cg.load_overrides(cfg, now)
    _, w, lim, _, src = cg.resolve(cfg, ovs, None, None)
    print("in effect now: lanes limit %dk, wrap-up from %dk (%s); coordinator compaction notice at %dk"
          % (lim // 1000, w // 1000, src, cg.compact_point(cfg, ovs) // 1000))


def cmd_set(args, cfg, path, now):
    group, key = slot(args)
    if args.limit is None or args.limit < 0:
        raise SystemExit("set needs --limit N (tokens)")
    if key == "coordinator":
        base = cfg["coordinator_compact_at"]
    elif group == "types":
        base = cg.limits_for(cfg, key)[2]
    else:
        base = cfg["lane_limit"]
    if args.limit > base and not (args.reason or "").strip():
        raise SystemExit('a limit above its base value (%dk) needs --reason "..."' % (base // 1000))
    if key == "coordinator":
        if args.wrapup is not None or args.note is not None:
            raise SystemExit("--coordinator takes --limit only (its compaction point)")
        entry = {"compact_at": args.limit}
    else:
        entry = {"limit": args.limit}
        if args.wrapup is not None:
            entry["wrapup"] = args.wrapup
        if args.note is not None:
            entry["note"] = args.note
        if args.label:
            entry["label"] = args.label
        if cg._limit_entry(entry, cfg["wrapup_margin"]) is None:
            raise SystemExit("not valid: limit must be above 0 and wrapup must not exceed it")
    if args.for_ and args.until:
        raise SystemExit("give --for or --until, not both")
    if args.for_:
        until = datetime.fromtimestamp(now + parse_for(args.for_), timezone.utc).astimezone()
        entry["until"] = until.isoformat(timespec="seconds")
    elif args.until:
        entry["until"] = parse_until(args.until).isoformat(timespec="seconds")
    if args.reason:
        entry["reason"] = args.reason
    data = read_raw(path)
    old = get_entry(data, group, key)
    put_entry(data, group, key, entry)
    write_raw(path, data)
    record(path, now, "set", group, key, old, entry)
    print("set %s: %s  [%s]" % (key if not group else f"{group[:-1]} {key}", describe(entry), remaining(entry, now)))
    print("In force at the next tool call of each affected agent; the guard tells an agent whose limit changed.")
    if args.limit > 200_000:
        print(ABOVE_200K)


def cmd_clear(args, path, now):
    data = read_raw(path)
    if args.all:
        removed = [k for k in data]
        data = {}
    elif args.expired:
        removed = []
        for key in ("default", "coordinator"):
            if isinstance(data.get(key), dict) and remaining(data[key], now) == "EXPIRED":
                removed.append(key)
                del data[key]
        for group in ("types", "agents"):
            for key in [k for k, e in (data.get(group) or {}).items()
                        if isinstance(e, dict) and remaining(e, now) == "EXPIRED"]:
                removed.append(f"{group[:-1]} {key}")
                put_entry(data, group, key, None)
    else:
        group, key = slot(args)
        old = get_entry(data, group, key)
        removed = [key if not group else f"{group[:-1]} {key}"] if old is not None else []
        put_entry(data, group, key, None)
    write_raw(path, data)
    record(path, now, "clear", None, ", ".join(removed) or "nothing", None, None)
    print("cleared: " + (", ".join(removed) or "nothing to clear"))


def frontmatter(path):
    """{key: value} of the plain `key: value` lines between the first two `---` lines."""
    out = {}
    try:
        with open(path) as f:
            lines = f.read(64 * 1024).splitlines()
    except (OSError, UnicodeDecodeError):
        return out
    if not lines or lines[0].strip() != "---":
        return out
    for ln in lines[1:]:
        if ln.strip() == "---":
            break
        k, sep, v = ln.partition(":")
        if sep and k.strip() and not k.startswith((" ", "\t")):
            out[k.strip()] = v.strip()
    return out


def md_names(folder):
    try:
        return sorted(n[:-3] for n in os.listdir(folder) if n.endswith(".md"))
    except OSError:
        return None


def project_of(cfg, args):
    """The project folder the check runs for."""
    if cfg.get("_builtin"):
        return cfg["_project"]
    tail = os.sep + cg.PROJECT_CONFIG
    if cfg["_path"].endswith(tail):
        return cfg["_path"][:-len(tail)]
    return os.path.abspath(args.project or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def check_answers(cfg, project):
    """Runs plugin-run.sh guard with a sample call that the guard must refuse."""
    run_sh = os.path.join(HERE, "plugin-run.sh")
    if not os.path.isfile(run_sh):
        return "WARN plugin-run.sh is not beside this script: the test call was skipped"
    if cfg["wait_cap_ms"] <= 0:
        return "WARN the wait cap is off in this config: the test call was skipped"
    sample = {"hook_event_name": "PreToolUse", "session_id": cg.CHECK_SESSION, "agent_id": "check",
              "agent_type": cg.PLUGIN_PREFIX + "lane", "tool_name": "Bash", "tool_use_id": "check",
              "cwd": project, "tool_input": {"command": "sleep 1", "timeout": 400_000}}
    env = dict(os.environ, CLAUDE_PROJECT_DIR=project, CLAUDE_PLUGIN_ROOT=PLUGIN_ROOT)
    env.pop("CONTEXT_GUARD_CONFIG", None)
    try:
        import subprocess
        r = subprocess.run(["sh", run_sh, "guard"], input=json.dumps(sample), capture_output=True, text=True,
                           env=env, timeout=20)
        ok = '"deny"' in r.stdout
    except Exception:
        ok = False
    if ok:
        return "OK the guard script answers (a test call with a 400 s wait was refused)"
    return ("FAIL the guard script did not refuse a test call with a 400 s wait: check that python3 runs, "
            "and that the project does not run its own copy of context_guard.py")


def unit_lines(cfg, now):
    """One line per unit of the units file (a deliverable with a lane cap), each with OK or WARN."""
    out = []
    base = cfg["unit_lane_cap"]
    for name, u in sorted(cg.read_units(cg.units_path(cfg)).items()):
        if not isinstance(u, dict):
            continue
        n, cap, last = u.get("n") or 0, cg.unit_cap(cfg, u), u.get("last")
        ago = "%d min ago" % ((now - last) // 60) if isinstance(last, (int, float)) else "never"
        # n == 0: made by `unit NAME --more` before a launch, or reset; its "last" is not a launch time
        out.append("%s unit %s: %d lanes, cap %s%s" % (
            "WARN" if base > 0 and n >= cap else "OK", name, n, cap if base > 0 else "off",
            ", last launch " + ago if n else ""))
    return out or ["OK units: none"]


def cmd_units(cfg, now):
    print("units (%s)" % cg.units_path(cfg))
    for line in unit_lines(cfg, now):
        print("  " + line.split(" ", 1)[1])


def cmd_unit(args, cfg, now):
    if not args.name:
        raise SystemExit("unit needs a name: unit NAME --more N --reason \"...\" (or --reset)")
    if not (args.reason or "").strip():
        raise SystemExit('unit needs --reason "..."')
    if (args.more is None) == (not args.reset):
        raise SystemExit("give --more N or --reset")
    if args.more is not None and args.more < 1:
        raise SystemExit("--more takes a number above 0")
    path = cg.units_path(cfg)
    if not path:
        raise SystemExit('the config sets "units_file" to "": name a file there first')
    with cg.locked(path):
        units = cg.read_units(path)
        old = units.get(args.name)
        u = dict(old) if isinstance(old, dict) else {"n": 0, "more": 0, "first": now, "last": now, "tuids": []}
        if args.reset:
            u["n"] = 0
        else:
            u["more"] = (u.get("more") if isinstance(u.get("more"), int) else 0) + args.more
        units[args.name] = u
        write_raw(path, {"units": units})
    record(path, now, "unit", None, "unit " + args.name, old,
           dict({k: u.get(k) for k in ("n", "more")}, reason=args.reason))
    print("unit %s: %d lanes, cap %d" % (args.name, u.get("n") or 0, cg.unit_cap(cfg, u)))


def heartbeat_age(folder, now):
    """Seconds since the guard hook fired for a control-command call, by the heartbeat file in
    `folder`; None when there is none, it is too old, or it is another session's."""
    hb = cg.read_state(os.path.join(folder, "heartbeat.json"))
    ts, sid = hb.get("ts"), os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not isinstance(ts, (int, float)) or not 0 <= now - ts <= cg.HEARTBEAT_S:
        return None
    if sid and hb.get("session_id") not in (None, sid):
        return None
    return now - ts


def live_config_above(project, now):
    """A project config in a folder above `project` with a fresh heartbeat beside it: the config the
    hook of this session reads when this command read another one. None when there is none."""
    tail = os.sep + cg.PROJECT_CONFIG
    d = os.path.dirname(os.path.abspath(project))
    while True:
        p = cg.find_up(d, cg.PROJECT_CONFIG)
        if not p:
            return None
        if heartbeat_age(os.path.dirname(p), now) is not None:
            return p
        root = p[:-len(tail)]
        if os.path.dirname(root) == root:
            return None
        d = os.path.dirname(root)


def cmd_check(cfg, args, path, now):
    project = project_of(cfg, args)
    print("OK mode: " + mode_line(cfg))
    age = heartbeat_age(cfg["_dir"], now)
    other = None if age is not None else live_config_above(project, now)
    if age is not None:
        print("OK hooks live in this session (the guard fired %d s ago)" % age)
    elif other:
        print(OTHER_CONFIG % (other, mode_line(cfg), other[:-len(os.sep + cg.PROJECT_CONFIG)]))
    else:
        print(NO_HEARTBEAT)
    print(check_answers(cfg, project))
    agents = os.path.join(PLUGIN_ROOT, "agents")
    names = md_names(agents)
    if names is None:
        print("WARN no agents folder (%s)" % agents)
    for n in names or []:
        fm = frontmatter(os.path.join(agents, n + ".md"))
        print("OK agent type %s%s: model %s, tools %s" % (cg.PLUGIN_PREFIX, n, fm.get("model") or "inherited",
                                                          fm.get("tools") or "all"))
    for label, folder in (("project", os.path.join(project, ".claude", "agents")),
                          ("user", os.path.join(os.path.expanduser("~"), ".claude", "agents"))):
        print("OK %s agent types: %s" % (label, ", ".join(md_names(folder) or []) or "none"))
    print("OK " + RELOAD)
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        cmd_show(cfg, path, now)
    for line in buf.getvalue().splitlines()[1:]:          # the mode line is printed above
        print("OK " + line)
    for line in unit_lines(cfg, now):
        print(line)


def record(path, now, action, group, key, old, new):
    cg.append_line(os.path.join(os.path.dirname(path), "context_guard.changes.jsonl"),
                   {"ts": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                    "action": action, "scope": key if not group else f"{group[:-1]} {key}",
                    "old": old, "new": new})


def main(argv=None):
    p = argparse.ArgumentParser(description="Show or change the context guard's limits.")
    p.add_argument("command", choices=["show", "set", "clear", "check", "units", "unit"])
    p.add_argument("name", nargs="?", help="unit: the unit's name")
    p.add_argument("--more", type=int, help="unit: more lanes for this unit")
    p.add_argument("--reset", action="store_true", help="unit: count its lanes from 0 again")
    p.add_argument("--config", default="")
    p.add_argument("--project", default="", help="the project folder (when there is no project config)")
    p.add_argument("--default", action="store_true", help="all lanes")
    p.add_argument("--type", help="one agent type")
    p.add_argument("--agent", help="one agent, by the id the Agent tool returned")
    p.add_argument("--coordinator", action="store_true", help="the coordinator's compaction point")
    p.add_argument("--limit", type=int)
    p.add_argument("--wrapup", type=int)
    p.add_argument("--note", type=int)
    p.add_argument("--label")
    p.add_argument("--for", dest="for_", help="how long the entry holds: 45m, 3h, 1d")
    p.add_argument("--until", help="ISO time with a UTC offset")
    p.add_argument("--reason")
    p.add_argument("--expired", action="store_true")
    p.add_argument("--all", action="store_true")
    args = p.parse_args(argv)
    cfg = find_config(args)
    path = cg._path(cfg, cfg["overrides_file"])
    now = time.time()
    if args.command == "check":
        cmd_check(cfg, args, path, now)
        return 0
    if args.command == "units":
        cmd_units(cfg, now)
        return 0
    if args.command == "unit":
        cmd_unit(args, cfg, now)
        return 0
    if not path:
        raise SystemExit('the config sets "overrides_file" to "": name a file there first')
    if args.command == "show":
        cmd_show(cfg, path, now)
    elif args.command == "set":
        cmd_set(args, cfg, path, now)
    else:
        cmd_clear(args, path, now)
    return 0


if __name__ == "__main__":
    sys.exit(main())
