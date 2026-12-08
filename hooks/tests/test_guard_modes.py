"""Tests for lane classes, the built-in mode (plugin without a project config), the control command's
lookup and `check`, the successor check, the unit tripwire and the waiting texts.

Run: python3 -m unittest discover -s hooks/tests
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.dirname(HERE)
sys.path.insert(0, HOOKS)
import context_guard as cg  # noqa: E402

SCRIPT = os.path.join(HOOKS, "context_guard.py")
CTL = os.path.join(HOOKS, "context_guard_ctl.py")
RUN = os.path.join(HOOKS, "plugin-run.sh")
AID = "a2d9d28370c07ab93"
LANE = cg.PLUGIN_PREFIX + "lane"


def assistant(prompt):
    return {"type": "assistant", "timestamp": "2026-10-09T20:00:00.000Z", "message": {
        "model": "claude-test", "id": "m%d" % prompt, "content": [],
        "usage": {"input_tokens": 5, "cache_read_input_tokens": prompt - 5, "cache_creation_input_tokens": 0}}}


class Env(unittest.TestCase):
    """A temp HOME (the guard's state root), a project folder without a config and transcripts."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = os.path.join(self.tmp, "home")
        self.project = os.path.join(self.tmp, "my project")
        os.makedirs(self.home)
        os.makedirs(self.project)
        self.main_tp = os.path.join(self.tmp, "t", "sess.jsonl")
        self.sub_tp = os.path.join(self.tmp, "t", "sess", "subagents", "agent-%s.jsonl" % AID)
        for p, ctx in ((self.main_tp, 240_005), (self.sub_tp, 100_000)):
            self.set_ctx(p, ctx)
        self.saved = {k: os.environ.get(k) for k in ("HOME", "CLAUDE_PROJECT_DIR", "CONTEXT_GUARD_CONFIG",
                                                     "CLAUDE_CODE_SESSION_ID", "CLAUDE_PLUGIN_ROOT")}
        os.environ["HOME"] = self.home
        for k in ("CLAUDE_PROJECT_DIR", "CONTEXT_GUARD_CONFIG", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PLUGIN_ROOT"):
            os.environ.pop(k, None)
        self.addCleanup(self.restore)
        self.n = 0

    def restore(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def set_ctx(self, path, prompt):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(assistant(prompt)) + "\n")

    @property
    def guard_dir(self):
        return cg.guard_folder(self.project)

    @property
    def state_dir(self):
        return os.path.join(self.home, ".cache", "context-guard")

    def call(self, event="PostToolUse", sub=True, agent_type=LANE, tool="Bash", **kw):
        self.n += 1
        d = {"hook_event_name": event, "session_id": "sess", "transcript_path": self.main_tp,
             "cwd": self.project, "tool_name": tool, "tool_use_id": "toolu_%d" % self.n,
             "tool_input": {"command": "ls"}}
        if sub:
            d.update(agent_id=AID, agent_type=agent_type)
        d.update(kw)
        return d

    def guard(self, inp, *argv, env=None):
        e = dict(os.environ, CLAUDE_PROJECT_DIR=self.project)
        e.update(env or {})
        r = subprocess.run([sys.executable, SCRIPT, *argv], input=json.dumps(inp), capture_output=True,
                           text=True, env=e, timeout=20)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def builtin(self, inp, env=None):
        return self.guard(inp, "--builtin", env=env)

    def ctl(self, *argv, env=None, cwd=None):
        e = dict(os.environ, **(env or {}))
        return subprocess.run([sys.executable, CTL, *argv], capture_output=True, text=True, env=e,
                              cwd=cwd or self.tmp, timeout=30)

    def text(self, out):
        if not out:
            return ""
        h = json.loads(out)["hookSpecificOutput"]
        return h.get("additionalContext") or h.get("permissionDecisionReason")

    def write_config(self, **kw):
        hooks = os.path.join(self.project, ".claude", "hooks")
        os.makedirs(hooks, exist_ok=True)
        p = os.path.join(hooks, "context_guard.json")
        kw.setdefault("state_dir", self.state_dir)
        with open(p, "w") as f:
            json.dump(kw, f)
        return p


class TestClasses(unittest.TestCase):
    CFG = cg.load_config("/nonexistent/context_guard.json")

    def cfg(self, **types):
        return dict(self.CFG, agent_types=types)

    def test_plugin_types_take_their_class(self):
        c = self.CFG
        self.assertEqual(cg.limits_for(c, LANE), (None, 130_000, 150_000))
        self.assertEqual(cg.limits_for(c, cg.PLUGIN_PREFIX + "reviewer"), (None, 130_000, 150_000))
        self.assertEqual(cg.limits_for(c, cg.PLUGIN_PREFIX + "reader"), (None, 85_000, 100_000))
        self.assertEqual(cg.limits_for(c, cg.PLUGIN_PREFIX + "consultant"), (None, 170_000, 200_000))
        self.assertEqual(cg.limits_for(c, cg.PLUGIN_PREFIX + "nosuch"), (None, 130_000, 150_000))
        self.assertFalse(cg.is_report(c, LANE))
        for t in ("reviewer", "reader", "consultant"):
            self.assertTrue(cg.is_report(c, cg.PLUGIN_PREFIX + t), t)
        self.assertFalse(cg.is_report(c, cg.PLUGIN_PREFIX + "batch"))
        self.assertIsNone(cg.agent_class(c, "reader"))              # no prefix, no entry: no class

    def test_class_key_and_own_keys_win(self):
        c = self.cfg(w={"class": "batch"}, x={"class": "reader", "limit": 120_000},
                     y={"class": "reviewer", "deliverable": "code"}, z={"class": "nosuch", "limit": 90_000},
                     **{LANE: {"wrapup_margin": 5_000}})
        self.assertEqual(cg.limits_for(c, "w"), (None, 65_000, 80_000))
        self.assertEqual(cg.limits_for(c, "x"), (None, 105_000, 120_000))
        self.assertTrue(cg.is_report(c, "x"))
        self.assertFalse(cg.is_report(c, "y"))
        self.assertEqual(cg.limits_for(c, "z"), (None, 70_000, 90_000))
        self.assertIsNone(cg.agent_class(c, "z"))
        self.assertEqual(cg.limits_for(c, LANE), (None, 145_000, 150_000))
        c2 = dict(c, lane_limit=120_000)
        self.assertEqual(cg.limits_for(c2, LANE)[2], 120_000)       # the lane class follows lane_limit

    def test_override_without_wrapup_takes_the_class_margin(self):
        ovs = {"default": None, "agents": {}, "coordinator": None,
               "types": {cg.PLUGIN_PREFIX + "reader": {"limit": 120_000}, "plain": {"limit": 120_000}}}
        self.assertEqual(cg.resolve(self.CFG, ovs, "a", cg.PLUGIN_PREFIX + "reader")[1:3], (105_000, 120_000))
        self.assertEqual(cg.resolve(self.CFG, ovs, "a", "plain")[1:3], (100_000, 120_000))


class TestBuiltinMode(Env):
    def test_other_agent_types_are_left_alone(self):
        wait = dict(command="sleep 1", timeout=400_000)
        self.assertEqual(self.builtin(self.call("PreToolUse", agent_type="engineer", tool_input=wait)), "")
        self.assertEqual(self.builtin(self.call("PreToolUse", agent_type=None, tool_input=wait)), "")
        self.assertIn("outlives the 5-minute prompt cache",
                      self.text(self.builtin(self.call("PreToolUse", tool_input=wait))))
        with open(os.path.join(self.guard_dir, "context_guard.log.jsonl")) as f:
            self.assertEqual(len(f.readlines()), 1)                 # the denial, in the guard folder

    def test_guard_folder_and_session_file(self):
        self.assertTrue(self.guard_dir.endswith(os.path.join("projects", cg.project_slug(self.project))))
        self.assertNotIn(" ", os.path.basename(self.guard_dir))
        self.builtin(self.call("PreToolUse", sub=False, tool="Read"))
        with open(cg.session_file("sess")) as f:
            self.assertEqual(f.read(), self.project + "\n")
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
        e = {"CLAUDE_PROJECT_DIR": ""}
        self.assertEqual(self.builtin(dict(self.call("PreToolUse", tool_input={"timeout": 400_000}),
                                           cwd="relative/x"), env=e), "")

    def test_main_session_notices_only_after_a_plugin_launch(self):
        post = lambda: self.text(self.builtin(self.call(sub=False)))   # noqa: E731
        self.assertEqual(post(), "")                                 # context 240k, but no plugin lane yet
        self.builtin(self.call("PreToolUse", sub=False, tool="Agent", tool_input={"subagent_type": "engineer"}))
        self.assertEqual(post(), "")
        self.builtin(self.call("PreToolUse", sub=False, tool="Agent", tool_input={"subagent_type": LANE}))
        self.assertIn("compact at the next natural point", post())

    def test_sub_agent_notices_for_plugin_types(self):
        self.set_ctx(self.sub_tp, 140_000)
        self.assertIn("left before your 150k limit", self.text(self.builtin(self.call())))
        self.assertEqual(self.builtin(self.call(agent_type="engineer")), "")
        self.set_ctx(self.sub_tp, 90_000)
        self.assertIn("before your 100k limit",
                      self.text(self.builtin(self.call(agent_type=cg.PLUGIN_PREFIX + "reader"))))

    def test_heartbeat(self):
        hb = os.path.join(self.guard_dir, "heartbeat.json")
        self.builtin(self.call("PreToolUse", sub=False, tool_input={"command": "ls"}))
        self.assertFalse(os.path.exists(hb))
        self.builtin(self.call("PreToolUse", sub=False, tool_input={"command": "context-guard-ctl check"}))
        with open(hb) as f:
            self.assertEqual(json.load(f)["session_id"], "sess")
        cfgp = self.write_config()
        self.guard(self.call("PreToolUse", tool_input={"command": "python3 context_guard_ctl.py show"}),
                   "--config", cfgp)
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(cfgp), "heartbeat.json")))

    def test_with_a_project_config_nothing_is_restricted(self):
        cfgp = self.write_config()
        wait = dict(command="sleep 1", timeout=400_000)
        self.assertIn("outlives", self.text(self.guard(self.call("PreToolUse", agent_type="engineer",
                                                                  tool_input=wait), "--config", cfgp)))
        self.set_ctx(self.sub_tp, 90_000)
        self.assertIn("before your 100k limit", self.text(self.guard(
            self.call(agent_type=cg.PLUGIN_PREFIX + "reader"), "--config", cfgp)))


class TestControlLookup(Env):
    def test_builtin_mode_finds_the_folder_through_the_session_file(self):
        self.builtin(self.call("PreToolUse", sub=False, tool="Read"))      # writes the session file
        r = self.ctl("set", "--default", "--limit", "120000", env={"CLAUDE_CODE_SESSION_ID": "sess"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.guard_dir, "context_guard.overrides.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.guard_dir, "context_guard.changes.jsonl")))
        self.assertFalse(os.path.exists(os.path.join(HOOKS, "context_guard.overrides.json")))
        out = self.ctl("show", "--project", self.project).stdout
        self.assertIn("built-in, no project config", out)
        self.assertIn("limit 120k", out)
        self.assertIn("reader      limit 100k, wrap-up from 85k, deliverable report; types: "
                      + cg.PLUGIN_PREFIX + "reader", out)
        # the guard reads the same file
        self.set_ctx(self.sub_tp, 101_000)
        self.assertIn("before your 120k limit", self.text(self.builtin(self.call())))

    def test_project_folder_order(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        out = self.ctl("show", env={"CLAUDE_PROJECT_DIR": other}, cwd=self.project).stdout
        self.assertIn("project %s," % other, out)
        out = self.ctl("show", cwd=self.project).stdout
        self.assertIn("project %s," % os.path.realpath(self.project), out)
        cfgp = self.write_config(agent_types={"w": {"class": "batch"}})
        out = self.ctl("show", "--project", self.project).stdout
        self.assertIn("project config " + cfgp, out)
        self.assertIn("type w                limit 80k, wrap-up from 65k, class batch", out)
        self.assertIn("batch       limit 80k, wrap-up from 65k; types: w", out)

    def test_a_raise_needs_a_reason(self):
        p = ["--project", self.project]
        for argv in (["--default", "--limit", "150001"], ["--agent", "x", "--limit", "160000"],
                     ["--type", cg.PLUGIN_PREFIX + "reader", "--limit", "110000"],
                     ["--coordinator", "--limit", "190000"]):
            r = self.ctl("set", *argv, *p)
            self.assertNotEqual(r.returncode, 0, argv)
            self.assertIn("needs --reason", r.stderr)
            self.assertEqual(self.ctl("set", *argv, *p, "--reason", "r").returncode, 0, argv)
        r = self.ctl("set", "--type", cg.PLUGIN_PREFIX + "reader", "--limit", "90000", *p)
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("Above 200k", r.stdout)
        r = self.ctl("set", "--default", "--limit", "210000", "--reason", "user ok", *p)
        self.assertIn("Above 200k: get the user's word first and name it in --reason.", r.stdout)

    def test_check(self):
        env = {"CLAUDE_CODE_SESSION_ID": "sess"}
        self.builtin(self.call("PreToolUse", sub=False, tool_input={"command": "context-guard-ctl check"}))
        lines = self.ctl("check", env=env).stdout.splitlines()
        self.assertTrue(lines)
        for ln in lines:
            self.assertRegex(ln, r"^(OK|WARN|FAIL) ")
        out = "\n".join(lines)
        self.assertIn("OK mode: built-in, no project config", out)
        self.assertIn("OK hooks live in this session", out)
        self.assertIn("OK the guard script answers", out)
        self.assertIn("OK If the Agent tool does not list a type, run /reload-plugins", out)
        self.assertIn("OK units: none", out)
        self.assertIn("reader", out)
        for root, _, files in os.walk(self.tmp):      # the sample call leaves no refusal record
            for n in files:
                with open(os.path.join(root, n), errors="replace") as f:
                    self.assertNotIn('"agent_id": "check"', f.read(), n)
        with open(os.path.join(self.guard_dir, "heartbeat.json"), "w") as f:
            json.dump({"ts": time.time() - 600}, f)
        self.assertIn("FAIL the guard hook did not fire", self.ctl("check", env=env).stdout)

    def worktree(self):
        """A worktree below the project that holds its own copy of the config, as a checkout does.
        Returns the main config, the worktree folder and the worktree's config."""
        cfgp = self.write_config(agent_types={"w": {"class": "batch"}})
        wt = os.path.join(self.project, ".claude", "worktrees", "w")
        hooks = os.path.join(wt, ".claude", "hooks")
        os.makedirs(hooks)
        shutil.copy(cfgp, hooks)
        return cfgp, wt, os.path.join(hooks, "context_guard.json")

    def ctl_call(self, **kw):
        return self.call("PreToolUse", tool_input={"command": "context-guard-ctl check"}, **kw)

    def noted(self):
        with open(cg.session_file("sess")) as f:
            return f.read()

    def test_session_note_follows_the_hook(self):
        cfgp = self.write_config()
        self.guard(self.call("PreToolUse", sub=False), "--config", cfgp)     # no control command: no note
        self.assertFalse(os.path.exists(cg.session_file("sess")))
        self.guard(self.ctl_call(), "--config", cfgp)                        # a sub-agent's call notes it too
        self.assertEqual(self.noted(), self.project + "\n")
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        self.guard(self.ctl_call(sub=False), "--config", cfgp, env={"CLAUDE_PROJECT_DIR": other})
        self.assertEqual(self.noted(), other + "\n")                         # written again when it differs
        self.guard(self.ctl_call(sub=False), "--config", cfgp, env={"CLAUDE_PROJECT_DIR": ""})
        self.assertEqual(self.noted(), other + "\n")                         # no folder: the note stays

    def test_from_a_worktree_the_command_follows_the_hook(self):
        cfgp, wt, wcfg = self.worktree()
        env = {"CLAUDE_CODE_SESSION_ID": "sess"}
        # the hook of a worktree session starts from the main folder and reads the main config
        self.guard(self.ctl_call(sub=False), "--config", cfgp)
        out = self.ctl("check", env=env, cwd=wt).stdout
        self.assertIn("OK mode: project config " + cfgp, out)
        self.assertIn("OK hooks live in this session", out)
        self.assertIn("OK the guard script answers", out)
        self.assertNotIn("FAIL", out)
        r = self.ctl("set", "--default", "--limit", "120000", env=env, cwd=wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        name = "context_guard.overrides.json"
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(cfgp), name)))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(wcfg), name)))
        self.set_ctx(self.sub_tp, 101_000)                                   # the hook reads that file
        self.assertIn("before your 120k limit", self.text(self.guard(self.call(), "--config", cfgp)))
        # --project still names another folder
        self.assertIn("project config " + wcfg, self.ctl("show", "--project", wt, env=env).stdout)

    def test_check_names_the_config_the_hook_reads(self):
        cfgp, wt, wcfg = self.worktree()
        real = os.path.realpath
        self.guard(self.ctl_call(sub=False), "--config", cfgp)
        out = self.ctl("check", cwd=wt).stdout            # no session id: the lookup starts from the current folder
        self.assertIn("OK mode: project config " + real(wcfg), out)
        self.assertIn("FAIL the guard hook fired, but it reads another config", out)
        self.assertIn("the hook reads %s," % real(cfgp), out)
        self.assertIn("--project %s (" % real(self.project), out)
        self.assertNotIn("did not fire", out)
        # a fresh heartbeat of another session does not count as this session's
        out = self.ctl("check", env={"CLAUDE_CODE_SESSION_ID": "other"}, cwd=wt).stdout
        self.assertIn("FAIL the guard hook did not fire", out)
        self.assertNotIn("another config", out)
        out = self.ctl("check", "--project", self.project, env={"CLAUDE_CODE_SESSION_ID": "other"}).stdout
        self.assertIn("FAIL the guard hook did not fire", out)

    def test_frontmatter(self):
        sys.path.insert(0, HOOKS)
        import context_guard_ctl as ctl
        p = os.path.join(self.tmp, "a.md")
        with open(p, "w") as f:
            f.write("---\nname: lane\nmodel: sonnet\ntools: Read, Bash\ndescription: x: y\n---\nmodel: no\n")
        self.assertEqual(ctl.frontmatter(p), {"name": "lane", "model": "sonnet", "tools": "Read, Bash",
                                              "description": "x: y"})


class TestPluginRunBuiltin(Env):
    def run_sh(self, inp, project=None):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.project if project is None else project,
                   CLAUDE_PLUGIN_ROOT=os.path.dirname(HOOKS))
        r = subprocess.run(["sh", RUN, "guard"], input=json.dumps(inp), capture_output=True, text=True,
                           env=env, cwd=self.tmp, timeout=20)
        return r.returncode, r.stdout, r.stderr

    def test_plugin_lanes_are_guarded_without_a_project_config(self):
        wait = dict(command="sleep 1", timeout=400_000)
        code, out, _ = self.run_sh(self.call("PreToolUse", tool_input=wait))
        self.assertEqual(code, 0)
        self.assertIn("deny", out)
        self.assertEqual(self.run_sh(self.call("PreToolUse", agent_type="engineer", tool_input=wait)),
                         (0, "", ""))
        for folder in ("", ".", "rel/x"):
            self.assertEqual(self.run_sh(self.call("PreToolUse", tool_input=wait), folder), (0, "", ""), folder)

    def test_other_calls_do_not_start_python(self):
        shutil.rmtree(self.state_dir, ignore_errors=True)
        self.assertEqual(self.run_sh({"hook_event_name": "PreToolUse", "session_id": "s2", "tool_name": "Read"}),
                         (0, "", ""))
        self.assertFalse(os.path.exists(self.state_dir))              # no session file: Python did not run
        self.run_sh({"hook_event_name": "PreToolUse", "session_id": "s2", "tool_name": "Agent",
                     "tool_input": {"subagent_type": "x"}})
        self.assertTrue(os.path.isfile(cg.session_file("s2")))


class TestSubagentEvents(Env):
    def test_start_tells_the_limits_and_records(self):
        out = json.loads(self.builtin(self.call("SubagentStart", tool_name=None)))["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SubagentStart")
        self.assertEqual(out["additionalContext"], "[context-guard] limits for this agent: stop at 150k context, "
                         "wrap-up from 130k. Notices will tell you when you get there. Waits: foreground polls "
                         "of at most 240 s; no call above 270 s.")
        self.assertIn("stop at 100k context, wrap-up from 85k", self.builtin(
            self.call("SubagentStart", agent_type=cg.PLUGIN_PREFIX + "reader")))
        self.assertEqual(self.builtin(self.call("SubagentStart", agent_type="engineer")), "")
        st = cg.read_state(os.path.join(self.state_dir, "sess_%s.json" % AID))
        self.assertEqual((st["agent_type"], st["agent_id"]), (cg.PLUGIN_PREFIX + "reader", AID))
        self.assertIsInstance(st["started"], float)
        cfgp = self.write_config(lane_limit=0)
        self.assertEqual(self.guard(self.call("SubagentStart"), "--config", cfgp), "")

    def test_stop_prints_nothing_and_records(self):
        for i, (msg, final) in enumerate((("**Flags:** none\nall done", True), ("## Flags\n", True),
                                          ("x\nHANDOFF ready", True), ("I will wait for the job", False),
                                          (None, False))):
            aid = AID if msg is None else "a%016d" % i              # one agent per message
            inp = self.call("SubagentStop", agent_id=aid, last_assistant_message=msg, stop_hook_active=False)
            self.assertEqual(self.builtin(inp), "")
            st = cg.read_state(os.path.join(self.state_dir, "sess_%s.json" % aid))
            self.assertEqual(st["final"], final, msg)
            self.assertTrue(cg.is_finished(st))
        self.builtin(self.call())                                   # a later tool call: running again
        self.assertFalse(cg.is_finished(cg.read_state(os.path.join(self.state_dir, "sess_%s.json" % AID))))

    def test_a_final_report_stays_given_after_a_wake(self):
        path = os.path.join(self.state_dir, "sess_%s.json" % AID)
        for msg, final in (("I will wait for the job", False), ("Flags: none\nall done", True),
                           ("received", True), (None, True)):       # woken twice after its final report
            self.builtin(self.call("SubagentStart", tool_name=None))
            self.builtin(self.call("SubagentStop", last_assistant_message=msg, stop_hook_active=False))
            st = cg.read_state(path)
            self.assertEqual(st["final"], final, msg)
            self.assertTrue(cg.is_finished(st))


class TestSuccessor(unittest.TestCase):
    NOW = 1_791_000_000.0

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.a = cg.parse_args(["--state-dir", self.tmp])
        self.cfg = dict(cg.load_config(os.path.join(self.tmp, "absent.json")))

    def agent(self, stopped_ago=None, ctx=100_000, final=False, atype=LANE, updated_ago=1000, aid=AID):
        st = {"agent_id": aid, "agent_type": atype, "updated": self.NOW - updated_ago, "last_ctx": ctx}
        if stopped_ago is not None:
            st.update(stopped=self.NOW - stopped_ago, final=final)
        cg.write_state(os.path.join(self.tmp, "sess_%s.json" % aid), st)

    def send(self, to=AID, now=None, cfg=None, key="to", message="go on", field="message"):
        ti = {key: to}
        if field:
            ti[field] = message
        inp = {"hook_event_name": "PreToolUse", "session_id": "sess", "transcript_path": "/nonexistent.jsonl",
               "tool_name": "SendMessage", "tool_input": ti}
        out, rec = cg.successor_pre(inp, self.a, cfg or self.cfg, now or self.NOW)
        if out:
            self.assertEqual(rec["deny"], "successor")
            return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
        return ""

    def test_running_agent_passes(self):
        self.agent(stopped_ago=None)
        self.assertEqual(self.send(), "")
        self.agent(stopped_ago=2000, updated_ago=1000, final=True)     # a tool call after the stop
        self.assertEqual(self.send(), "")

    def test_idle_denies_once_then_passes(self):
        self.agent(stopped_ago=600)
        r = self.send()
        self.assertTrue(r.startswith('[context-guard] agent "%s" (%s) has ended its turn (idle 10 min, the '
                                     '5-minute prompt cache is gone)' % (LANE, AID[:8])), r)
        self.assertIn("its whole context of 100k is written to the cache again", r)
        self.assertIn("Send this message again, with the same text, only if", r)
        self.assertIn("that second send passes, a changed text is refused again.", r)
        self.assertEqual(self.send(now=self.NOW + 30), "")
        self.assertNotEqual(self.send(now=self.NOW + 60), "")           # a later, new message: asked again
        self.assertNotEqual(self.send(key="recipient", now=self.NOW + 2000), "")

    def test_only_the_same_message_passes(self):
        self.agent(stopped_ago=60, ctx=20_000, final=True)
        self.assertNotEqual(self.send(message="ruling: keep the old name"), "")
        self.assertNotEqual(self.send(message="start phase 2", now=self.NOW + 30), "")   # another text
        self.assertNotEqual(self.send(message="ruling: keep the old name", now=self.NOW + 40), "")
        self.assertEqual(self.send(message="ruling: keep the old name", now=self.NOW + 50), "")
        self.assertNotEqual(self.send(message="start phase 2", now=self.NOW + 60), "")   # the pass is used up
        self.assertEqual(self.send(message="start phase 2", now=self.NOW + 70), "")

    def test_same_message_is_the_text_not_its_spacing(self):
        self.agent(stopped_ago=600)
        self.assertNotEqual(self.send(message="the result:\n  42 passed"), "")
        self.assertEqual(self.send(message=" the result: 42 passed\n", now=self.NOW + 10), "")
        self.assertNotEqual(self.send(message="the result: 42 passed", now=self.NOW + 20), "")
        self.assertNotEqual(self.send(message="The result: 43 passed", now=self.NOW + 30), "")

    def test_resend_window_and_other_message_shapes(self):
        self.agent(stopped_ago=600)
        self.assertNotEqual(self.send(), "")
        self.assertNotEqual(self.send(now=self.NOW + 901), "")          # too late: a first send again
        self.assertEqual(self.send(now=self.NOW + 910), "")
        self.assertNotEqual(self.send(field="content", now=self.NOW + 920), "")
        self.assertEqual(self.send(field="content", now=self.NOW + 930), "")   # the older field name
        self.assertNotEqual(self.send(message={"type": "shutdown_request", "reason": "done"},
                                      now=self.NOW + 940), "")
        self.assertNotEqual(self.send(message={"type": "shutdown_request", "reason": "other"},
                                      now=self.NOW + 950), "")
        self.assertEqual(self.send(message={"reason": "other", "type": "shutdown_request"},
                                   now=self.NOW + 960), "")
        self.assertNotEqual(self.send(field=None, now=self.NOW + 970), "")     # no message at all
        self.assertNotEqual(self.send(message="", now=self.NOW + 980), "")
        self.assertEqual(self.send(message="", now=self.NOW + 990), "")

    def test_marker_of_an_older_version_does_not_pass(self):
        self.agent(stopped_ago=600)
        marker = os.path.join(self.tmp, "sess_%s.sm" % AID)
        with open(marker, "w"):
            pass                                                        # up to 0.3.2: an empty file
        os.utime(marker, (self.NOW - 60, self.NOW - 60))
        self.assertNotEqual(self.send(), "")
        self.assertEqual(self.send(now=self.NOW + 10), "")
        self.assertFalse(os.path.exists(marker))

    def test_fresh_stop_below_wrapup_passes_past_it_denies(self):
        self.agent(stopped_ago=60, ctx=120_000)
        self.assertEqual(self.send(), "")
        self.agent(stopped_ago=60, ctx=141_000)
        self.assertIn("(context 141k, past its 130k wrap-up point)", self.send())
        self.agent(stopped_ago=60, ctx=90_000, atype=cg.PLUGIN_PREFIX + "reader", aid="a99")
        self.assertIn("past its 85k wrap-up point", self.send(to="a99"))

    def test_final_denies(self):
        self.agent(stopped_ago=60, ctx=20_000, final=True)
        self.assertIn("(it has given its final report)", self.send())

    def test_unknown_target_and_off_switch(self):
        self.assertEqual(self.send(to="lane-name"), "")
        self.assertEqual(self.send(to=None), "")
        self.agent(stopped_ago=600)
        self.assertEqual(self.send(cfg=dict(self.cfg, successor_check=False)), "")
        self.assertEqual(self.send(cfg=dict(self.cfg, skip_agent_types=[LANE])), "")

    def test_builtin_mode_ignores_other_types(self):
        b = dict(cg.builtin_config(self.tmp))
        self.agent(stopped_ago=600, atype="engineer")
        self.assertEqual(self.send(cfg=b), "")
        self.assertNotEqual(self.send(), "")                            # with a config: all types
        self.agent(stopped_ago=600)
        self.assertNotEqual(self.send(now=self.NOW + 1000, cfg=b), "")

    def test_through_the_hook(self):
        self.agent(stopped_ago=600)
        cfgp = os.path.join(self.tmp, "c.json")
        with open(cfgp, "w") as f:
            json.dump({"state_dir": self.tmp, "log": "log.jsonl"}, f)
        inp = {"hook_event_name": "PreToolUse", "session_id": "sess", "tool_name": "mcp__x__SendMessage",
               "tool_input": {"to": AID}}
        st = os.path.join(self.tmp, "sess_%s.json" % AID)
        d = cg.read_state(st)
        d.update(stopped=time.time() - 600, updated=time.time() - 700)
        cg.write_state(st, d)
        r = subprocess.run([sys.executable, SCRIPT, "--config", cfgp], input=json.dumps(inp),
                           capture_output=True, text=True, timeout=20)
        self.assertIn('"deny"', r.stdout)
        with open(os.path.join(self.tmp, "log.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["deny"], "successor")


class TestUnits(Env):
    def setUp(self):
        super().setUp()
        self.cfgp = self.write_config(agent_types={"auditor": {"deliverable": "report"}})
        self.cfg = cg.load_config(self.cfgp)
        self.a = cg.parse_args([])

    def launch(self, unit="ui-rework", st=LANE, tuid=None, cfg=None, now=1_791_000_000.0):
        self.n += 1
        ti = {"prompt": "Brief.\nUNIT: %s\nGo." % unit if unit else "Brief.", "description": "d"}
        if st is not None:
            ti["subagent_type"] = st
        inp = {"hook_event_name": "PreToolUse", "session_id": "sess", "tool_name": "Agent",
               "tool_use_id": tuid or "toolu_l%d" % self.n, "tool_input": ti, "transcript_path": self.main_tp}
        out, rec = cg.unit_pre(inp, self.a, cfg or self.cfg, now)
        self.last = inp
        return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""

    def count(self, name="ui-rework", cfg=None):
        u = cg.read_units(cg.units_path(cfg or self.cfg)).get(name)
        return u["n"] if u else 0

    def test_count_cap_and_more(self):
        for i in range(5):
            self.assertEqual(self.launch(), "")
        self.assertEqual(self.count(), 5)
        r = self.launch()
        self.assertTrue(r.startswith('[context-guard] unit "ui-rework" has had 5 lanes (cap 5): no further lane.'))
        self.assertIn('After the user\'s word: python3 ', r)
        self.assertIn(' --config %s unit ui-rework --more 2 --reason "..."' % shlex.quote(self.cfgp), r)
        self.assertEqual(self.count(), 5)
        self.assertNotEqual(self.ctl("unit", "ui-rework", "--more", "2", "--config", self.cfgp).returncode, 0)
        r = self.ctl("unit", "ui-rework", "--more", "2", "--reason", "user: two more", "--config", self.cfgp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launch(), "")
        self.assertEqual(self.launch(), "")
        self.assertIn("has had 7 lanes (cap 7)", self.launch())
        out = self.ctl("units", "--config", self.cfgp).stdout
        self.assertRegex(out, r"\n  unit ui-rework: 7 lanes, cap 7, last launch \d+ min ago")
        self.assertEqual(self.ctl("unit", "ui-rework", "--reset", "--reason", "new plan", "--config",
                                  self.cfgp).returncode, 0)
        self.assertEqual(self.count(), 0)
        with open(os.path.join(os.path.dirname(self.cfgp), "context_guard.changes.jsonl")) as f:
            self.assertEqual([json.loads(x)["scope"] for x in f], ["unit ui-rework"] * 2)

    def test_what_counts(self):
        self.launch(st=cg.PLUGIN_PREFIX + "reader")
        self.launch(st=cg.PLUGIN_PREFIX + "reviewer")
        self.launch(st="auditor")
        self.assertEqual(self.count(), 0)                            # report types and readers do not count
        self.launch(st="engineer")
        self.launch(st=None)
        self.assertEqual(self.count(), 2)                            # with a project config: all lanes
        self.launch(tuid="toolu_same")
        self.launch(tuid="toolu_same")
        self.assertEqual(self.count(), 3)                            # one tool call counts once
        self.launch(unit=None)
        self.launch(unit="x" * 80)
        self.assertEqual(self.count("x" * 64), 1)                     # names are cut at 64 characters
        off = dict(self.cfg, unit_lane_cap=0)
        self.launch(cfg=off)
        self.assertEqual(self.count(), 3)

    def test_builtin_counts_only_plugin_lanes(self):
        b = cg.builtin_config(self.project)
        self.launch(st="engineer", cfg=b)
        self.launch(st=None, cfg=b)
        self.assertEqual(self.count(cfg=b), 0)
        self.launch(cfg=b)
        self.assertEqual(self.count(cfg=b), 1)
        self.assertTrue(cg.units_path(b).startswith(self.guard_dir))
        for _ in range(4):
            self.launch(cfg=b)
        r = self.launch(cfg=b)
        self.assertIn('After the user\'s word: python3 ', r)
        self.assertNotIn("--config", r)

    def test_entries_expire(self):
        self.launch(unit="old", now=1_000_000.0)
        self.launch(unit="new")
        self.assertEqual(sorted(cg.read_units(cg.units_path(self.cfg))), ["new"])

    def test_post_tool_use_notices(self):
        self.set_ctx(self.main_tp, 50_000)
        def post(inp):
            out = cg.run(dict(inp, hook_event_name="PostToolUse"), cg.parse_args(["--state-dir", self.state_dir]),
                         self.cfg)
            return self.text(out)
        texts = []
        for i in range(5):
            self.launch()
            texts.append(post(self.last))
        self.assertEqual(texts[:2] + texts[3:4], ["", "", ""])
        self.assertEqual(texts[2], '[context-guard] unit "ui-rework": lane 3 of 5 without a stop. Write one line '
                         'on what blocks and cut the slice before the next one.')
        self.assertEqual(texts[4], '[context-guard] unit "ui-rework": lane 5 of 5. The next launch for this unit '
                         'is refused; report to the user first.')
        self.launch(unit=None)
        self.assertIn('names no "UNIT: <name>" line', post(self.last))
        self.launch(unit=None)
        self.assertEqual(post(self.last), "")                          # once per session
        self.launch(unit=None, st=cg.PLUGIN_PREFIX + "reader")
        self.assertEqual(post(self.last), "")


class TestWaitingAndCompaction(Env):
    CFG = cg.load_config("/nonexistent/context_guard.json")

    def test_background_notice_minutes_follow_the_context(self):
        th = (None, 130_000, 150_000)
        low = cg.decide({}, 60_000, True, th, None, 1.0e9, self.CFG, "job1")
        self.assertIn("longer than about 45 minutes, update your HANDOFF, stop your own waiters, tell the "
                      "coordinator and end; a fresh agent collects the result. Never end your turn with a "
                      "waiter of yours still running.", low[0])
        high = cg.decide({}, 100_000, True, th, None, 1.0e9, self.CFG, "job1")
        self.assertIn("longer than about 15 minutes", high[0])
        known = cg.decide({"last_ctx": 120_000}, None, True, th, None, 1.0e9, self.CFG, "job1", report=True)
        self.assertIn("longer than about 15 minutes, write what you have into your report file, stop your own "
                      "waiters, tell the coordinator and end. Never end your turn", known[0])
        c = dict(self.CFG, long_wait_min=30, long_wait_min_high=10, long_wait_ctx=50_000)
        self.assertIn("about 10 minutes", cg.decide({}, 60_000, True, th, None, 1.0e9, c, "job1")[0])

    def test_compaction_notice_once_per_fall(self):
        cfgp = self.write_config(coordinator_lane_alerts=False)
        cfg = cg.load_config(cfgp)
        a = cg.parse_args(["--state-dir", self.state_dir])
        post = lambda: self.text(cg.run(self.call(sub=False), a, cfg))   # noqa: E731
        self.set_ctx(self.main_tp, 150_000)
        post()
        self.set_ctx(self.main_tp, 70_000)
        self.assertEqual(post(), "[context-guard] context 70k after the compaction (was 150k). Above about 60k: "
                         "find what refilled it (a long carry block, files read again) before going on.")
        self.set_ctx(self.main_tp, 72_000)
        self.assertEqual(post(), "")
        self.set_ctx(self.main_tp, 95_000)
        post()
        self.set_ctx(self.main_tp, 30_000)
        self.assertEqual(post(), "")                                  # from below 100k: no notice
        self.set_ctx(self.main_tp, 160_000)
        post()
        self.set_ctx(self.main_tp, 100_000)
        self.assertEqual(post(), "")                                  # not below 60 %


if __name__ == "__main__":
    unittest.main()
