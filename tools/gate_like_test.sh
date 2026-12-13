#!/usr/bin/env bash
# gate_like_test.sh: run test modules the way pgate runs them, so "my tests pass" means "they pass the gate's way" (tq536).
# The gate runs each module from a CLEAN extract of the commit (git archive: no .git, no untracked or ignored files,
# no stray PYTHONPATH), cwd = <tree>/server/tests, TMPDIR a fresh short dir, BNE_TELEMETRY=off, BNE_ROADSURF=off, its
# venv first on PATH (pgate_workers.py, "env = dict(os.environ ..." and the Popen with cwd=tree/server/tests).
# Own invocations from server/ or with PYTHONPATH set hid "import dem" errors (train 11, train 17).
#
# usage: tools/gate_like_test.sh [--host user@host|local] [--so DIR] <commit-ish> <test_module> [<test_module> ...]
#   --host  where to run (default: the Mini PC tecnagamer@10.0.0.5, venv ~/bnge-gate/venv; 'local' = this machine:
#           avoid while a game or gate runs).
#   --so    a dir holding the built earthfast native module (.so/.pyd) to copy into the extract's server/ (git archive
#           carries no build output; the gate builds its own).
# Additive tool: nothing in pgate changes. Exit status: 0 when all modules pass, else the last failing module's status.
set -u
host="tecnagamer@10.0.0.5"; so=""
while [ $# -gt 0 ]; do
  case "$1" in
    --host) host="$2"; shift 2;;
    --so) so="$2"; shift 2;;
    -h|--help) sed -n 2,14p "$0"; exit 0;;
    *) break;;
  esac
done
[ $# -ge 2 ] || { sed -n 2,14p "$0" >&2; exit 2; }
sha=$(git rev-parse --verify "$1^{commit}") || exit 2; shift
work="gate-like-${sha:0:12}"
if [ "$host" = local ]; then
  run() { bash -c "$1"; }; push() { tar -x -C "$1"; }
  root="${TMPDIR:-/tmp}/$work"; py="python3"; venv=""
else
  run() { ssh -o BatchMode=yes "$host" "$1"; }; push() { ssh -o BatchMode=yes "$host" "tar -x -C \"$1\""; }
  root="\$HOME/bnge-tests/$work"; py="\$HOME/bnge-gate/venv/bin/python"; venv="\$HOME/bnge-gate/venv/bin:"
fi
run "rm -rf $root && mkdir -p $root/tree $root/tmp" || exit 2
git archive "$sha" | push "$root/tree" || exit 2
if [ -n "$so" ]; then
  for f in "$so"/earthfast*.so "$so"/earthfast*.pyd; do
    [ -e "$f" ] || continue
    if [ "$host" = local ]; then cp "$f" "$root/tree/server/"; else scp -q "$f" "$host:$(run "echo $root")/tree/server/"; fi
  done
fi
rc=0
for m in "$@"; do
  m="${m%.py}"
  run "cd $root/tree/server/tests && env -i HOME=\$HOME PATH=${venv}/usr/bin:/bin TMPDIR=$root/tmp BNE_TELEMETRY=off BNE_ROADSURF=off nice -n 10 $py -m unittest $m 2>&1 | tail -n 5; exit \${PIPESTATUS[0]}"
  r=$?; echo "gate_like_test: $m rc=$r"
  [ $r -eq 0 ] || rc=$r
done
run "rm -rf $root" >/dev/null 2>&1
exit $rc
