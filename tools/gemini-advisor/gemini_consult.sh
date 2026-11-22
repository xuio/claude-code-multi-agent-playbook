#!/bin/bash
# One consult of Gemini through the Antigravity plugin (playbook rule R-loop-19; README.md in this folder).
#   gemini_consult.sh -d <folder> [-d <folder>]... -r <role-file> -x <no-go-file> [-m <model>] [-t <timeout>] [-n]
#                     <brief-file> <report-file>
# Gemini gets the role file, an access note written by this script, and the brief. It can open local files under the -d
# folders only, search the web and start sub-agents. Deny rules refuse writes, edits, shell commands, workflow scripts,
# URL fetches, MCP tools and every path in the no-go file, for sub-agents too. Its reply is saved as the report file.
# -n prints the folders and deny rules and calls nothing.
# A run takes up to the timeout (default 20m): start it in the background.
set -u
USAGE="usage: $0 -d <folder> [-d <folder>]... -r <role-file> -x <no-go-file> [-m <model>] [-t <timeout>] [-n] <brief-file> <report-file>"
fail() { echo "GEMINI_CONSULT fail: $*" >&2; exit 1; }
abspath() { case "$1" in /*) printf '%s\n' "$1";; *) printf '%s\n' "$PWD/$1";; esac; }

MODEL="Gemini 4 Neon (XHigh)"; TIMEOUT=20m; ROLE=""; DENY=""; DRY=0; ROOTS=()
while getopts "d:r:x:m:t:n" o; do
  case "$o" in
    d) R=$(cd "$OPTARG" 2>/dev/null && pwd -P) || fail "not a folder: $OPTARG"; ROOTS+=("$R");;
    r) ROLE="$OPTARG";; x) DENY="$OPTARG";; m) MODEL="$OPTARG";; t) TIMEOUT="$OPTARG";; n) DRY=1;;
    *) fail "$USAGE";;
  esac
done
shift $((OPTIND - 1))
[ $# -eq 2 ] && [ ${#ROOTS[@]} -gt 0 ] && [ -n "$ROLE" ] && [ -n "$DENY" ] || fail "$USAGE"
BRIEF=$(abspath "$1"); REPORT=$(abspath "$2"); ROLE=$(abspath "$ROLE"); DENY=$(abspath "$DENY")
for f in "$BRIEF" "$ROLE" "$DENY"; do [ -f "$f" ] || fail "missing $f"; done
grep -Eq '\[\[(PROJECT|what |Replace )' "$ROLE" && fail "$ROLE still has [[...]] parts of the template to fill in"
[ -e "$REPORT" ] && fail "$REPORT exists, reports are never overwritten"
RDIR=$(dirname "$REPORT")
[ -d "$RDIR" ] && [ -w "$RDIR" ] || fail "cannot write into $RDIR"
AGY=$(command -v agy-delegate ||
  ls -d "$HOME"/.claude/plugins/cache/antigravity-for-claude-code/antigravity/*/bin/agy-delegate 2>/dev/null | sort -V | tail -1)
[ -n "$AGY" ] && [ -x "$AGY" ] || fail "agy-delegate not found (Antigravity plugin)"

# Session settings: of the tools that need a permission, only reading under the -d folders is open. A deny rule returns
# an error to the model and the run goes on (a tool that is merely not allowed would end the run with no reply). Rules
# match real paths, so each no-go entry is added as written and with its links resolved. An entry that is not on disk
# under exactly its spelling stops the script: a rule that matches nothing protects nothing. In the no-go file a "#"
# starts a comment only at the start of a line or after a blank, so a path may contain one. Web search and sub-agents
# have no permission kind in agy 1.5.14: they always work, and sub-agents are under the same rules (tested 2026-11-22).
SETTINGS=$(python3 -I -c '
import json, os, re, sys
deny = ["write_file(*)", "edit_file(*)", "command(*)", "read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)"]
def stop(n, path, why):
    sys.exit("GEMINI_CONSULT fail: no-go line %d: %s %s" % (n, path, why))
def on_disk(path):
    # The path exists and every part is spelled as its folder lists it, letter case included.
    folder = os.sep
    for part in path.split(os.sep):
        if not part:
            continue
        try:
            if part not in os.listdir(folder):
                return False
        except OSError:
            pass
        folder = os.path.join(folder, part)
    return os.path.exists(path)
entries = 0
for n, line in enumerate(open(sys.argv[1], encoding="utf-8"), 1):
    p = re.split(r"(?:^|\s)#", line, maxsplit=1)[0].strip()
    if not p:
        continue
    if not os.path.isabs(p):
        stop(n, p, "is not an absolute path")
    entries += 1
    p = os.sep + p.lstrip(os.sep)
    for q in dict.fromkeys([os.path.normpath(p), os.path.realpath(p)]):
        if re.search(r"[()\[\]{}*?]", q):
            stop(n, q, "has one of ( ) [ ] { } * ? and a deny rule cannot carry those: list the folder above it, or rename it")
        if not on_disk(q):
            stop(n, q, "is not on disk under this spelling (typo, letter case, or a link whose target is spelled differently)")
        deny.append("read_file(" + q + ")")
if not entries:
    print("GEMINI_CONSULT warn: the no-go file lists no paths", file=sys.stderr)
print(json.dumps({"agentMode": "", "toolPermission": "request-review", "permissions": {"allow": [], "deny": deny}}))
' "$DENY") || fail "no-go file $DENY not usable"

access_note() {
  echo
  echo "Access in this run (set by the launch script):"
  echo "- You can open local files by absolute path under these folders and nowhere else:"
  printf '    %s\n' "${ROOTS[@]}"
  cat <<'EOF'
  There is no folder listing and no file search: open the paths in the brief's READ line and paths named in the files
  you read.
- Never open a path outside those folders. One such read, by you or by a sub-agent, ends the run and your whole reply is
  lost.
- Web search is available. Use it for public knowledge (papers, documentation, known methods and their pitfalls) and give
  the link, site and title of every web source a finding rests on. Keep the project's own text, names and numbers out of
  search queries. You cannot fetch a page by URL.
- Sub-agents are available and are under the same rules. Use them where parts of the brief can be read or checked
  independently; tell each one the folders above and the rule about paths outside them. You answer for what they report:
  check it before it goes into your reply.
- Writing, editing, shell commands and workflow scripts are refused, for sub-agents too, so do not try them. You cannot
  run code: recompute by hand the numbers that carry the conclusion, and show the arithmetic.
- Some paths under those folders are refused on purpose (test data, key files). Do not retry them. What you would have
  needed but could not open goes into your reply as an open point.
- Your reply is saved unchanged as the report file. You do not write that file. Reply with the report only, in markdown,
  with no status lines before it.

The brief follows.

EOF
}

if [ "$DRY" -eq 1 ]; then
  echo "GEMINI_CONSULT dry run: nothing is sent"
  echo "launcher: $AGY"; echo "model: $MODEL  timeout: $TIMEOUT"
  printf 'folder: %s\n' "${ROOTS[@]}"
  python3 -I -c 'import json, sys; [print("deny:", r) for r in json.loads(sys.argv[1])["permissions"]["deny"]]' "$SETTINGS"
  access_note
  exit 0
fi

# agy also lets the model read everything under its working directory, so the call runs from the first -d folder and
# not from wherever this script was started (tested 2026-11-22).
DIRS=(); for r in "${ROOTS[@]}"; do DIRS+=(-d "$r"); done
ERR=$(mktemp "${TMPDIR:-/tmp}/gemini-consult.XXXXXX")
START=$(date +%s)
OUT=$({ cat "$ROLE"; access_note; cat "$BRIEF"; } |
  ( cd "${ROOTS[0]}" && "$AGY" -m "$MODEL" "${DIRS[@]}" --timeout "$TIMEOUT" --settings "$SETTINGS" - 2> "$ERR" )); RC=$?
SECS=$(( $(date +%s) - START ))
if [ "$RC" -ne 0 ] || [ -z "$OUT" ]; then
  [ "$RC" -eq 0 ] && RC=3
  echo "GEMINI_CONSULT fail: exit $RC after ${SECS} s, no report written. $(grep -o 'denied: [a-z_]*' "$ERR" | sort -u | tr '\n' ' ')(15 = a call that is neither allowed nor refused by a rule, mostly a read outside the -d folders by Gemini or a sub-agent; 12 = timeout, 10 = quota, 11 = not signed in). Details: $ERR" >&2
  exit "$RC"
fi
if ! printf '%s\n' "$OUT" > "$REPORT"; then
  SAVED=$(mktemp "${TMPDIR:-/tmp}/gemini-report.XXXXXX"); printf '%s\n' "$OUT" > "$SAVED"
  fail "could not write $REPORT; the reply is saved at $SAVED"
fi
TOKENS=$(grep AGY_USAGE "$ERR" | tail -1 | grep -o '"total": *[0-9]*' | grep -o '[0-9]*$')

# Which tools the run called, counted from agy's own transcripts (the main conversation and its sub-agents).
TOOLS=$(python3 -I -c '
import collections, glob, json, os, re, sys
ids = re.findall("\"conversation_id\": *\"([0-9a-f-]+)\"", open(sys.argv[1], encoding="utf-8", errors="replace").read())
brain = os.path.expanduser("~/.gemini/antigravity-cli/brain")
count, seen, todo = collections.Counter(), set(), ids[-1:]
def walk(o):
    if isinstance(o, dict):
        for t in o.get("tool_calls") or []:
            if isinstance(t, dict) and t.get("name"):
                count[t["name"]] += 1
        for v in o.values():
            walk(v)
    elif isinstance(o, list):
        for v in o:
            walk(v)
while todo:
    cid = todo.pop()
    if cid in seen:
        continue
    seen.add(cid)
    base = os.path.join(brain, cid, ".system_generated")
    try:
        for line in open(os.path.join(base, "logs", "transcript.jsonl"), encoding="utf-8", errors="replace"):
            try:
                walk(json.loads(line))
            except ValueError:
                pass
    except OSError:
        if len(seen) == 1:
            print("tools=unknown")
            sys.exit()
    for f in glob.glob(os.path.join(base, "subagents", "*.json")):
        try:
            todo.append(json.load(open(f))["conversationId"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
if not seen:
    print("tools=unknown")
    sys.exit()
names = sorted(count, key=lambda n: (-count[n], n))
print("tools=%s subagents=%d" % (",".join("%s:%d" % (n, count[n]) for n in names) or "none", len(seen) - 1))
' "$ERR" 2>/dev/null) || TOOLS="tools=unknown"
rm -f "$ERR"
echo "GEMINI_CONSULT ok report=$REPORT bytes=$(wc -c < "$REPORT" | tr -d ' ') seconds=$SECS tokens=${TOKENS:-?} ${TOOLS:-tools=unknown} model=\"$MODEL\""
