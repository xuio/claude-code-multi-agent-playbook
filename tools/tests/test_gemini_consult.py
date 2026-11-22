"""Tests for tools/gemini-advisor/gemini_consult.sh.

Offline: a stand-in for `agy-delegate` is put first on PATH, and HOME is a temp folder, so no
model is called and no real transcript is read.

Run: python3 -m unittest discover -s tools/tests
"""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = TOOLS / "gemini-advisor" / "gemini_consult.sh"
TEMPLATE = TOOLS / "gemini-advisor" / "role-template.md"

CID = "11111111-2222-3333-4444-555555555555"
SUB_CID = "66666666-7777-8888-9999-000000000000"
FIXED_DENY = ["write_file(*)", "edit_file(*)", "command(*)", "read_url(*)", "execute_url(*)",
              "download_url(*)", "mcp(*)"]

# The stand-in records how it was called, then answers as the test asks through STUB_* variables.
STUB = r'''#!/bin/bash
out="$STUB_OUT"
pwd -P > "$out/cwd"
: > "$out/args"
for a in "$@"; do printf '%s\0' "$a" >> "$out/args"; done
cat > "$out/stdin"
rc="${STUB_EXIT:-0}"
if [ "$rc" -ne 0 ]; then
  # The two lines a refused run wrote with the plugin 0.31.1 and agy 1.5.14 (model name replaced).
  cat >&2 <<'EOF'
AGY_SIGNAL {"status":"PERMISSION_DENIED","reason":"agy denied a permissioned tool in headless (denied: read_file) — add a permissions.allow rule or pass --yolo","model":"stub","retry":""}
agy-delegate: agy denied a tool that needs permission (headless can't prompt) — denied: read_file — the denied action was not performed.
EOF
  exit "$rc"
fi
printf '%s' "$STUB_REPLY"
echo 'AGY_USAGE {"status": "SUCCESS", "error": "", "usage": {"input": 900, "output": 334, "thinking": 100, "cache_read": 5, "total": 1234}, "conversation_id": "'"$STUB_CID"'", "model": "stub", "duration_seconds": 0.1, "num_turns": 1}' >&2
'''


class GeminiConsultTest(unittest.TestCase):
    def setUp(self):
        # Spaces in every path: the script must quote all of them.
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="gemini consult "))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home dir"
        self.repo = self.tmp / "my repo"
        self.second = self.tmp / "second root"
        self.stub_dir = self.tmp / "stub bin"
        self.stub_out = self.tmp / "stub out"
        self.scratch = self.tmp / "tmp dir"
        for d in (self.home, self.repo / "notes", self.repo / "keys", self.second,
                  self.stub_dir, self.stub_out, self.scratch):
            d.mkdir(parents=True)
        (self.repo / "keys" / "token.txt").write_text("marker\n")
        (self.repo / "keys-link").symlink_to(self.repo / "keys")
        self.role = self.repo / "notes" / "gemini-advisor.md"
        self.role.write_text("ROLE TEXT for the test project.\n")
        self.nogo = self.repo / "notes" / "gemini-nogo.txt"
        self.nogo.write_text("# what must not leave the machine\n%s\n\n%s  # through a link\n"
                             % (self.repo / "keys", self.repo / "keys-link"))
        self.brief = self.repo / "notes" / "brief.md"
        self.brief.write_text("KIND: check\nQUESTION: is the note right?\n")
        self.report = self.repo / "notes" / "report.md"
        stub = self.stub_dir / "agy-delegate"
        stub.write_text(STUB)
        stub.chmod(0o755)

    def env(self, with_stub=True, **extra):
        # PATH without any real agy-delegate, so the tests never reach a model.
        dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep)
                if d and not os.path.exists(os.path.join(d, "agy-delegate"))]
        if with_stub:
            dirs.insert(0, str(self.stub_dir))
        env = dict(os.environ, PATH=os.pathsep.join(dirs), HOME=str(self.home), TMPDIR=str(self.scratch),
                   STUB_OUT=str(self.stub_out), STUB_REPLY="# Check: the note (Gemini)\n\nAll in order.",
                   STUB_CID=CID)
        env.update(extra)
        return env

    def consult(self, *args, env=None, cwd=None):
        return subprocess.run(["bash", str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                              env=env or self.env(), cwd=str(cwd or self.tmp), timeout=60)

    def std_args(self, *more):
        return ["-d", self.repo, "-r", self.role, "-x", self.nogo, *more, self.brief, self.report]

    def stub_args(self):
        return (self.stub_out / "args").read_text().split("\0")[:-1]

    def write_transcript(self, cid, tool_names, subagents=()):
        base = self.home / ".gemini" / "antigravity-cli" / "brain" / cid / ".system_generated"
        (base / "logs").mkdir(parents=True)
        lines = [json.dumps({"type": "model", "message": {"tool_calls": [{"name": n, "args": {}}]}})
                 for n in tool_names]
        (base / "logs" / "transcript.jsonl").write_text("\n".join(lines + ["not json", ""]))
        if subagents:
            (base / "subagents").mkdir()
            for n, sub in enumerate(subagents):
                (base / "subagents" / ("%d.json" % n)).write_text(json.dumps({"conversationId": sub}))

    # --- checks before anything is sent -------------------------------------------------------

    def test_syntax(self):
        res = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_usage_error_without_arguments(self):
        res = self.consult()
        self.assertEqual(res.returncode, 1)
        self.assertIn("GEMINI_CONSULT fail: usage:", res.stderr)
        self.assertFalse((self.stub_out / "args").exists())

    def test_no_go_file_is_required(self):
        res = self.consult("-d", self.repo, "-r", self.role, self.brief, self.report)
        self.assertEqual(res.returncode, 1)
        self.assertIn("usage:", res.stderr)
        self.nogo.unlink()
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 1)
        self.assertIn("missing " + str(self.nogo), res.stderr)
        self.assertFalse((self.stub_out / "args").exists())

    def test_folder_that_does_not_exist_is_refused(self):
        res = self.consult("-d", self.tmp / "nowhere", "-r", self.role, "-x", self.nogo,
                           self.brief, self.report)
        self.assertEqual(res.returncode, 1)
        self.assertIn("not a folder", res.stderr)

    def test_unfilled_role_template_is_refused(self):
        res = self.consult("-d", self.repo, "-r", TEMPLATE, "-x", self.nogo, self.brief, self.report)
        self.assertEqual(res.returncode, 1)
        self.assertIn("[[...]]", res.stderr)
        self.assertFalse((self.stub_out / "args").exists())
        self.assertFalse(self.report.exists())

    def test_each_template_marker_left_in_the_role_file_is_refused(self):
        markers = [line[line.index("[["):line.index("[[") + 12] for line in TEMPLATE.read_text().splitlines()
                   if "[[" in line]
        self.assertGreaterEqual(len(markers), 3, markers)
        for marker in markers:
            self.role.write_text("ROLE TEXT.\nScope: %s ...]]\n" % marker)
            res = self.consult(*self.std_args())
            self.assertEqual(res.returncode, 1, marker)
            self.assertIn("[[...]]", res.stderr, marker)
        self.assertFalse((self.stub_out / "args").exists())

    def test_wiki_links_in_the_role_file_are_accepted(self):
        self.role.write_text("ROLE TEXT. See [[project rules]] and [[glossary|the word list]].\n")
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("See [[project rules]]", (self.stub_out / "stdin").read_text())

    def test_existing_report_is_never_overwritten(self):
        self.report.write_text("an earlier report\n")
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 1)
        self.assertIn("exists", res.stderr)
        self.assertEqual(self.report.read_text(), "an earlier report\n")
        self.assertFalse((self.stub_out / "args").exists())

    def test_report_folder_must_exist(self):
        res = self.consult("-d", self.repo, "-r", self.role, "-x", self.nogo, self.brief,
                           self.repo / "no such folder" / "report.md")
        self.assertEqual(res.returncode, 1)
        self.assertIn("cannot write into", res.stderr)

    def test_relative_no_go_entry_is_refused(self):
        self.nogo.write_text("keys\n")
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 1)
        self.assertIn("no-go line 1: keys is not an absolute path", res.stderr)
        self.assertFalse((self.stub_out / "args").exists())
        self.assertFalse(self.report.exists())

    def test_missing_launcher_is_reported(self):
        res = self.consult(*self.std_args(), env=self.env(with_stub=False))
        self.assertEqual(res.returncode, 1)
        self.assertIn("agy-delegate not found", res.stderr)

    def test_launcher_is_found_in_the_plugin_cache_newest_version(self):
        base = self.home / ".claude/plugins/cache/antigravity-for-claude-code/antigravity"
        for version in ("0.9.0", "0.10.0"):
            (base / version / "bin").mkdir(parents=True)
            shutil.copy(self.stub_dir / "agy-delegate", base / version / "bin" / "agy-delegate")
        res = self.consult(*self.std_args("-n"), env=self.env(with_stub=False))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("launcher: %s" % (base / "0.10.0" / "bin" / "agy-delegate"), res.stdout)

    # --- dry run ------------------------------------------------------------------------------

    def test_dry_run_prints_folders_and_deny_rules_and_sends_nothing(self):
        res = self.consult("-d", self.repo, "-d", self.second, "-r", self.role, "-x", self.nogo,
                           "-n", self.brief, self.report)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout.splitlines()
        self.assertEqual(out[0], "GEMINI_CONSULT dry run: nothing is sent")
        self.assertIn("folder: %s" % os.path.realpath(self.repo), out)
        self.assertIn("folder: %s" % os.path.realpath(self.second), out)
        for rule in FIXED_DENY:
            self.assertIn("deny: " + rule, out)
        # Each no-go entry as written and with its links resolved.
        keys = self.repo / "keys"
        for path in (str(keys), os.path.realpath(keys), str(self.repo / "keys-link")):
            self.assertIn("deny: read_file(%s)" % path, out)
        self.assertIn("Access in this run (set by the launch script):", out)
        self.assertFalse((self.stub_out / "args").exists())
        self.assertFalse(self.report.exists())

    # --- the no-go file -----------------------------------------------------------------------

    def deny_rules(self, text):
        """The read_file rules a dry run prints for a no-go file with this text."""
        self.nogo.write_text(text)
        res = self.consult(*self.std_args("-n"))
        self.assertEqual(res.returncode, 0, res.stderr)
        return [line[len("deny: "):] for line in res.stdout.splitlines() if line.startswith("deny: read_file(")]

    def assert_no_go_refused(self, text, *expected):
        self.nogo.write_text(text)
        for more in ((), ("-n",)):
            res = self.consult(*self.std_args(*more))
            self.assertEqual(res.returncode, 1, (text, res.stdout))
            for part in expected:
                self.assertIn(part, res.stderr)
            self.assertIn("no-go file %s not usable" % self.nogo, res.stderr)
            self.assertNotIn("deny:", res.stdout)
        self.assertFalse((self.stub_out / "args").exists())
        self.assertFalse(self.report.exists())

    def test_no_go_entry_that_is_not_on_disk_is_refused(self):
        missing = self.repo / "kyes"
        self.assert_no_go_refused("%s\n%s\n" % (self.repo / "keys", missing),
                                  "GEMINI_CONSULT fail: no-go line 2: %s is not on disk" % missing)

    def test_no_go_entry_in_another_letter_case_is_refused(self):
        # On a volume that ignores letter case this path exists; on one that does not, it is simply missing.
        shouted = self.repo / "KEYS" / "token.txt"
        self.assert_no_go_refused("%s\n" % shouted, "no-go line 1: %s is not on disk under this spelling" % shouted)

    def test_hash_inside_a_path_is_part_of_the_path(self):
        names = ("run#3", "#drafts", "c#")
        for name in names:
            (self.repo / name).mkdir()
        rules = self.deny_rules("".join("%s\n" % (self.repo / name) for name in names))
        for name in names:
            self.assertIn("read_file(%s)" % (self.repo / name), rules)
        self.assertFalse([r for r in rules if "#" not in r], rules)

    def test_hash_after_a_blank_or_at_the_line_start_is_a_comment(self):
        keys = self.repo / "keys"
        rules = self.deny_rules("# a comment line\n   # an indented one\n%s # after a blank\n%s\t#after a tab\n"
                                "#%s\n" % (keys, self.repo / "keys-link", self.second))
        self.assertIn("read_file(%s)" % keys, rules)
        self.assertIn("read_file(%s)" % (self.repo / "keys-link"), rules)
        self.assertFalse([r for r in rules if "second root" in r or "#" in r or "after" in r], rules)

    def test_no_go_entry_with_rule_or_glob_characters_is_refused(self):
        for name in ("d[1]", "sec(x)", "all*", "what?", "{a,b}"):
            (self.repo / name).mkdir()
            self.assert_no_go_refused("%s\n" % (self.repo / name),
                                      "no-go line 1: %s has one of ( ) [ ] { } * ?" % (self.repo / name))
        # Also when only the link target has one.
        (self.repo / "plain-link").symlink_to(self.repo / "d[1]")
        self.assert_no_go_refused("%s\n" % (self.repo / "plain-link"), "d[1] has one of ( ) [ ] { } * ?")

    def test_trailing_slash_and_doubled_slashes_are_normalised(self):
        keys = self.repo / "keys"
        rules = self.deny_rules("%s/\n/%s//token.txt\n" % (keys, keys))
        self.assertIn("read_file(%s)" % keys, rules)
        self.assertIn("read_file(%s)" % (keys / "token.txt"), rules)
        self.assertFalse([r for r in rules if r.endswith("/)") or "//" in r], rules)

    def test_no_go_file_without_paths_gives_a_warning(self):
        self.nogo.write_text("# nothing listed yet\n\n")
        res = self.consult(*self.std_args("-n"))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("GEMINI_CONSULT warn: the no-go file lists no paths", res.stderr)
        self.assertEqual([line for line in res.stdout.splitlines() if line.startswith("deny: ")],
                         ["deny: " + rule for rule in FIXED_DENY])
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("GEMINI_CONSULT warn: the no-go file lists no paths", res.stderr)

    def test_no_go_file_with_paths_gives_no_warning(self):
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("warn", res.stderr)

    # --- a run with the stand-in -----------------------------------------------------------------

    def test_run_saves_the_reply_and_reports_one_ok_line(self):
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.report.read_text(), "# Check: the note (Gemini)\n\nAll in order.\n")
        lines = res.stdout.splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("GEMINI_CONSULT ok report=%s bytes=%d seconds="
                                            % (self.report, self.report.stat().st_size)), lines)
        self.assertIn(" tokens=1234 ", lines[0])
        # HOME holds no transcript of this conversation.
        self.assertIn(" tools=unknown ", lines[0])
        self.assertTrue(lines[0].endswith('model="Gemini 4 Neon (XHigh)"'), lines)

    def test_call_runs_from_the_first_folder_wherever_the_script_is_started(self):
        res = self.consult("-d", self.repo, "-d", self.second, "-r", self.role, "-x", self.nogo,
                           "-m", "Some Model (Low)", "-t", "7m", self.brief, self.report, cwd=self.home)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((self.stub_out / "cwd").read_text().strip(), os.path.realpath(self.repo))
        args = self.stub_args()
        self.assertEqual(args[:2], ["-m", "Some Model (Low)"])
        self.assertEqual(args[2:6], ["-d", os.path.realpath(self.repo), "-d", os.path.realpath(self.second)])
        self.assertEqual(args[6:8], ["--timeout", "7m"])
        self.assertEqual(args[8], "--settings")
        self.assertEqual(args[10:], ["-"])
        self.assertNotIn("--read-only", args)
        self.assertIn('model="Some Model (Low)"', res.stdout)

    def test_settings_deny_writes_commands_urls_and_the_no_go_paths(self):
        self.assertEqual(self.consult(*self.std_args()).returncode, 0)
        args = self.stub_args()
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertEqual(settings["toolPermission"], "request-review")
        self.assertEqual(settings["agentMode"], "")
        self.assertEqual(settings["permissions"]["allow"], [])
        deny = settings["permissions"]["deny"]
        self.assertEqual(deny[:len(FIXED_DENY)], FIXED_DENY)
        keys = self.repo / "keys"
        for path in (str(keys), os.path.realpath(keys), str(self.repo / "keys-link")):
            self.assertIn("read_file(%s)" % path, deny)
        self.assertTrue(all(r.startswith("read_file(/") for r in deny[len(FIXED_DENY):]), deny)

    def test_prompt_is_role_then_access_note_then_brief(self):
        self.assertEqual(self.consult(*self.std_args()).returncode, 0)
        prompt = (self.stub_out / "stdin").read_text()
        role = prompt.index("ROLE TEXT for the test project.")
        note = prompt.index("Access in this run (set by the launch script):")
        folder = prompt.index("    " + os.path.realpath(self.repo))
        brief = prompt.index("KIND: check")
        self.assertTrue(role < note < folder < brief, (role, note, folder, brief))
        self.assertIn("The brief follows.", prompt)
        self.assertTrue(prompt.endswith("QUESTION: is the note right?\n"))

    def test_relative_paths_are_taken_from_the_starting_folder(self):
        res = self.consult("-d", "my repo", "-r", "my repo/notes/gemini-advisor.md",
                           "-x", "my repo/notes/gemini-nogo.txt", "my repo/notes/brief.md",
                           "my repo/notes/report.md", cwd=self.tmp)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(self.report.exists())

    def test_tool_calls_are_counted_from_the_transcripts_sub_agents_included(self):
        self.write_transcript(CID, ["read_file", "read_file", "search_web", "invoke_subagent"],
                              subagents=[SUB_CID, "no-such-conversation"])
        self.write_transcript(SUB_CID, ["read_file", "write_file"])
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(" tools=read_file:3,invoke_subagent:1,search_web:1,write_file:1 subagents=2 ",
                      res.stdout)

    def test_run_without_tool_calls_says_none(self):
        self.write_transcript(CID, [])
        res = self.consult(*self.std_args())
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(" tools=none subagents=0 ", res.stdout)

    # --- failures -------------------------------------------------------------------------------

    def test_refused_run_writes_no_report_and_names_the_tool(self):
        res = self.consult(*self.std_args(), env=self.env(STUB_EXIT="15"))
        self.assertEqual(res.returncode, 15)
        self.assertEqual(res.stdout, "")
        self.assertIn("GEMINI_CONSULT fail: exit 15 after", res.stderr)
        self.assertIn("no report written. denied: read_file (15 =", res.stderr)
        self.assertFalse(self.report.exists())

    def test_empty_reply_is_a_failure(self):
        res = self.consult(*self.std_args(), env=self.env(STUB_REPLY=""))
        self.assertEqual(res.returncode, 3)
        self.assertIn("GEMINI_CONSULT fail: exit 3 after", res.stderr)
        self.assertFalse(self.report.exists())


if __name__ == "__main__":
    unittest.main()
