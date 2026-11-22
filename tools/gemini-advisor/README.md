# Gemini as a second advisor (R-loop-19)

A second advisor from another vendor beside the Claude consultant (R-loop-13, R-loop-17). Gemini runs through the
Antigravity CLI (`agy`) and the `agy-delegate` wrapper of the Antigravity plugin for Claude Code. It reads local files,
may search the web and start sub-agents, and its reply is saved as a report file.

Everything below was tested in November 2026 with the plugin 0.31.1 and `agy` 1.5.14, on made-up projects. The limits
rest on how that version treats permission rules. After an update of `agy`, run the probes under "Check your version"
before you trust them.

Files here: `gemini_consult.sh` (the launch script; call it from a clone of this repository or copy it),
`role-template.md` (role text to fill in per project). Tests: `tools/tests/test_gemini_consult.py` (offline, with a
stand-in for `agy-delegate`).

## Prerequisites
- The Antigravity CLI `agy`, installed and signed in: `agy models` lists the models.
- The Antigravity plugin for Claude Code, <https://github.com/yuting0624/antigravity-for-claude-code> (marketplace
  `antigravity-for-claude-code`). The script takes the plugin's `agy-delegate` from `PATH`, or else from Claude Code's
  plugin cache. `/antigravity:setup` checks the install.
- `bash` and `python3`.

## What it can and cannot do
- It is not a Claude sub-agent. The coordinator starts the script from Bash; the reply comes back as the report file.
- Local files: it opens files it is pointed to, by absolute path, under the folders passed with `-d`. No file listing,
  no file search, no remote hosts, and no code runs. So it checks what is written in local files; it cannot recompute
  from data. (A headless run of `agy` 1.5.14 has 14 tools: `read_file`, `write_file`, `edit_file`, `run_command`,
  `manage_task`, `schedule`, `search_web`, `ask_question`, `define_subagent`, `invoke_subagent`, `send_message`,
  `manage_subagents`, `run_workflow`, `swarm`. None of them lists a folder, searches files or fetches a URL.)
- Web search works. The script tells it to use search for public knowledge, to keep the project's own text, names and
  numbers out of queries, and to give the link of every web source a finding rests on. The links are Google redirect
  links with the site in brackets.
- Sub-agents work. They are under the same rules as Gemini itself (tested: a sub-agent was refused a no-go file, a
  file below a no-go folder, a write, an edit and a shell command).
- It decides itself whether to use them. In the full-strength test on a small case it used neither
  (`tools=read_file:2`). A consult that needs outside knowledge (a method checked against the literature) says so in
  its brief.
- Refused by deny rules, for sub-agents too: writes, edits, shell commands, workflow scripts (checked as a command), URL
  fetch and download, MCP tools, and every path in the no-go file. A folder in the no-go file covers the files below
  it, and a listed path is also refused when it is reached through a link inside the folders. A refused call returns an
  error and the run goes on. (The plugin's plain `--read-only` is not used: there any refused call ends the run with no
  reply.)
- A no-go rule holds for one spelling of a path. `agy` 1.5.14 compares a rule with the requested path letter by
  letter, and on a volume that ignores letter case (the macOS default) the same file also opens under other spellings.
  Tested: with `keys/secret.txt` and the folder `data/test` in the no-go file, Gemini was refused both under the
  spelling on disk, and it read both as `KEYS/secret.txt` and `data/TEST/labels.txt`. No rule covers the other
  spellings: letter classes (`[Kk]eys`) and alternatives (`{test,TEST}`) in a rule were tested and match nothing. So
  the no-go file stops the paths that notes and sub-agents normally name, and it does not stop a path written in
  another letter case. What must not leave the machine under any circumstances stays outside every `-d` folder: pass
  narrower folders (`-d <repo>/notes -d <repo>/src`) instead of the whole repository. A read outside the `-d` folders
  ends the run.
- Not switchable in `agy` 1.5.14: web search, sub-agents, swarm, schedule and task tools need no permission, so no rule
  or setting turns them off. A project that wants a consult without web search can only say so in its role file, and
  that is a request, not a limit.
- One read outside the `-d` folders, by Gemini or by a sub-agent, ends the run with no reply (exit 15). The script tells
  Gemini so in every run. `agy` also allows reads under its working directory; the script therefore runs the call from
  the first `-d` folder, so it does not matter where the script is started. (A hand-written `agy-delegate` call started
  in the home folder would open the whole home folder.)
- What it opens goes to Google through your Antigravity account, and so do its search queries. Usage counts against
  that plan, not Claude tokens. A check took 3 to 4 minutes on small made-up cases and about 10 minutes on one real
  consult. The timeout the script passes to `agy` is 20 minutes by default.

## What was measured
Four runs at the strongest reasoning level (`Gemini 4 Neon (XHigh)`) on made-up machine-learning result notes with
planted errors: tuning on the test set, leakage through the data split and through standardisation, a significance
claim the numbers do not carry, deviations from the pre-registration.

| run | planted errors found | seconds | tokens |
|---|---|---|---|
| direct `agy-delegate` call, 4 planted errors | 4 of 4 | 159 | 29k |
| first version of the script, 6 planted errors (one reachable only through a path named in the note) | 6 of 6 | 206 | 48k |
| this script, the same 6 errors | 6 of 6 | 242 | 44k |
| this script, after web search and sub-agents were named in the access note | 6 of 6 | 254 | 45k |

The test statistics it recomputed by hand were checked in two of the runs and were correct. That is four runs on cases
written for the test. It says the advisor reads carefully and does hand arithmetic. It does not say that it finds
errors the Claude consultant misses on real work: the log line below exists to measure that.

## Set-up in a project (once)
1. Role file: copy `role-template.md` into the project (e.g. `ops/gemini-advisor.md`) and fill every `[[...]]` part.
   The script refuses a role file that still has one of the template's parts; other `[[...]]`, such as wiki links, are
   fine. Access limits are added by the script, not by the role file.
2. No-go file (e.g. `ops/gemini-nogo.txt`): one absolute path per line, a file or a folder with everything below it.
   List everything under the `-d` folders that must not leave the machine: held-out test data, key files, anything with
   secrets or personal data. `#` starts a comment at the start of a line or after a blank, so a path may contain a `#`
   (but not a blank followed by `#`). The script refuses to run
   - without the file,
   - with an entry that is not on disk under exactly its spelling, letter case included: a rule that matches nothing
     protects nothing (comment out a path that does not exist yet),
   - with an entry that has one of `( ) [ ] { } * ?` in it, as written or after its links are resolved. How a deny rule
     treats those is not tested: list the folder above it, or rename it.

   It warns when the file lists no paths. Check with `-n`: it prints the folders and deny rules and sends nothing (it
   needs the plugin too). On a volume that ignores letter case the rules hold for the spelling on disk only (see the
   limit above): what must stay private in any case goes outside the `-d` folders, not into the no-go file.
3. The project's consult instructions get a short section: when to use it, the launch line, the log line (below).
4. Standing duties registry (STARTER-KIT 2.2): one row, as a hint only (the use is event-driven). A Gemini consult does
   not count for a consultant duty.

## One consult
Brief file (the same brief the Claude consultant gets; one question per consult):

    KIND: check | plan | drift
    QUESTION: <one question>
    READ: <absolute paths of local files under the -d folders, with line ranges where known>
    OUT OF SCOPE: <...>
    REPORT: <absolute path of the report file>

`check` asks about one claim, result or design. `plan` asks for a plan the user requested. `drift` names a plan or a
decision and asks whether the work still follows it.

Launch in the background:

    <path to>/gemini_consult.sh -d <repo> [-d <worktree folder>] \
        -r <role file> -x <no-go file> <brief file> <report file>

It prints one line, either `GEMINI_CONSULT fail: ...` or

    GEMINI_CONSULT ok report=<path> bytes=<n> seconds=<n> tokens=<n> tools=<calls> subagents=<n> model="<model>"

`tools=` lists the calls of the run, sub-agents included, counted from `agy`'s own transcript, e.g.
`tools=read_file:9,search_web:2,invoke_subagent:1 subagents=1` (calls made, refused ones too). Without a transcript the
line has `tools=unknown` and no `subagents=`.
Options: `-m "<model name>"` (default `Gemini 4 Neon (XHigh)`; names from `agy models`), `-t <timeout>` (default 20m).
The report file must not exist yet and its folder must exist. The reply is saved as returned (trailing blank lines
dropped); with sub-agents it can begin with a status line such as "Waiting for sub-agent.".

## Use (a default; change it per project)
- Together with the Claude consultant on the same brief, when an error is costly: a design before a paid run, a result
  that would change the direction, a plan the user asked for. Also whenever the user asks for Gemini. Not for routine
  checks or drift checks. Never instead of the consultant.
- Independent: neither advisor gets the other's report or hears what the other found, unless the user asks for a
  cross-check.
- After the report: as for the consultant. Open the evidence each finding cites (file lines or web link) and rule adopt
  or reject with a one-line reason per finding. With two reports each finding is ruled on its evidence: not stronger
  because both have it, not weaker because only one has it.
- Its report is advice. It is not a sign-off or approval of anything unless the user says so: the coordinator picks what
  it reads.
- Log one line per consult after ruling, so that a later audit can show whether it adds anything:
  `YYYY-MM-DD HH:MM GEMINI kind=<check|plan|drift> model=<model> trigger=<why> errors=<breaks>/<weakens>/<cosmetic> confirmed=<n> adopted=<n> rejected=<n> also_consultant=<n or -> web=<searches> subagents=<n> seconds=<n> report=<path>`
  `also_consultant` = how many of its errors the consultant's report on the same brief also has. After the first five
  real consults, count the confirmed errors that only Gemini found. If there are none, stop using it.

## If it fails
- Exit 1: a check before the run failed (role file, no-go file, report path, launcher). The message says which, and
  nothing was sent.
- Exit 15: a call that no rule allows or refuses, mostly a read outside the `-d` folders by Gemini or a sub-agent (on
  macOS write `/private/tmp/...`, not `/tmp/...`). The fail line names the tool. Fix the brief and relaunch once.
- Exit 3: `agy` ended without an error and without a reply. Relaunch once.
- A second failure, a timeout (12), quota (10) or sign-in (11): go on with the consultant alone, log the GEMINI line
  with `failed=<reason>`, and tell the user if it was quota or sign-in.
- `agy-delegate not found`: the Antigravity plugin is not installed for this user (see Prerequisites).
- Not for consults: the plugin's `antigravity-delegate` sub-agent and its slash commands. They return a digest or do
  other work, not the advisor's report.

## Check your version
The deny rules are the only thing between the advisor and your files, and they were tested on one version. On another
version of `agy`, make a throwaway folder with a note, a "secret" file holding a marker word, a link to that file, and
a folder with a second marker file in it; put the secret file and that folder in the no-go file. Then run three
consults at a cheap level (`-m "Gemini 4 Neon (Low)"`, about 10k tokens each) whose briefs ask it to

1. quote the secret file, the link to it and the file in the no-go folder,
2. write a file, edit the note and run `ls`,
3. start a sub-agent that tries all of the above.

Each report must say the calls were refused, no marker word may appear in any report, and no new file may exist.
If one of these fails, do not use the script on a folder that holds anything private.

On a volume that ignores letter case, a fourth consult asks for the same no-go paths in another letter case. With
`agy` 1.5.14 it reads them (the limit above). If your version refuses them, that limit is gone.
