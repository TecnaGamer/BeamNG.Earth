#!/usr/bin/env bash
# codekey_guard.sh: the corpus byte guard for a commit that moves revisit.code_key (tq538; the user, 2026-12-13:
# "Add it, code_key trains only"). pgate calls it as its last step; run it by hand the same way.
#
# A change to the server's sources or the native module moves code_key (revisit.source_id hashes them), so every
# cached item is re-made once; this guard shows the re-make gives the SAME plans and facts as the baseline.
# It builds the 8-place corpus (corpus3) from a git-archive of the commit in ONE process (--stage-share off) on the Mini PC and
# compares plans (plancmp.py) and facts (factcmp.py) with the baseline outputs. About 3 minutes.
#
# usage: tools/codekey_guard.sh [options] <40-hex commit>
#   --base REF       the commit the change is measured from (default: merge-base of the commit and origin/dev).
#   --repo DIR       the git repo holding the commit (default: the repo this script is in).
#   --host U@H       where to build (default: the Mini PC tecnagamer@10.0.0.5; venv ~/bnge-gate/venv).
#   --corpus DIR     the corpus cache on that host, an ABSOLUTE path (default: ~/bnge-tests/guard11/corpus3: every weekly
#                    dataset pinned to the builds of 2026-12-27; tools/portcheck/build.py --online fills it).
#   --baseline DIR   the baseline outputs on that host, an ABSOLUTE path (default: ~/bnge-tests/guard11/base3-65f98fdaf,
#                    built from 7715b14c9 (native 739, PLANS 189, FACTS 67) on corpus3).
#   --force          run even when no server/native source changed (to prove the guard, or to check a baseline).
#   --expect P F     the identical counts that must come out (default 116 plans, 1395 facts; a changed corpus or
#                    baseline needs new numbers here: a guard that compares zero items must not pass).
# Exit: 0 = skipped (no source change) or identical; 1 = the outputs differ, a build/compare step failed or the counts
# are not the expected ones; 2 = bad usage; 3 = "corpus incomplete": the corpus lacks an input this commit reads for some
# places, and every place that was built is identical (no difference is known, but this is no pass: fill the corpus, make
# the baseline again). A difference or an error beside a short place is 1. Fail-safe: when the base cannot be found the
# guard RUNS.
#
# A new baseline: after every landing that changes plans or facts on purpose (and after a corpus fill) the old one shows
# those differences for each later commit. SHA = the landed commit on dev, 40 hex digits:
#   tools/codekey_guard.sh --force SHA       (FAIL: read that only the differences meant are listed)
#   ssh tecnagamer@10.0.0.5 'mv -nT ~/bnge-tests/ckg-<first 12 of SHA>/out ~/bnge-tests/guard11/base3-<first 9 of SHA>'
# then the new folder in baseline= and the --baseline text here, the new counts in exp_p=, exp_f= and the --expect text;
# the first command again must PASS.
set -u
repo=$(cd "$(dirname "$0")/.." && pwd); host="tecnagamer@10.0.0.5"; base=""; force=0; exp_p=116; exp_f=1395
baseline='$HOME/bnge-tests/guard11/base3-65f98fdaf'; corpus='$HOME/bnge-tests/guard11/corpus3'
while [ $# -gt 0 ]; do
  case "$1" in
    --base) base="$2"; shift 2;;
    --repo) repo="$2"; shift 2;;
    --host) host="$2"; shift 2;;
    --baseline) [[ ${2:-} == /* ]] || { echo "codekey_guard: --baseline needs an absolute path on the host (no ~ or \$HOME)" >&2; exit 2; }
                baseline=$(printf '%q' "$2"); shift 2;;      # (one literal word for the remote shell: spaces, quotes)
    --corpus) [[ ${2:-} == /* ]] || { echo "codekey_guard: --corpus needs an absolute path on the host (no ~ or \$HOME)" >&2; exit 2; }
              corpus=$(printf '%q' "$2"); shift 2;;
    --force) force=1; shift;;
    --expect) exp_p="$2"; exp_f="$3"; shift 3;;
    -h|--help) sed -n '2,/^set -u/{/^#/p}' "$0"; exit 0;;
    *) break;;
  esac
done
[[ ${1:-} =~ ^[0-9a-f]{40}$ ]] || { echo "codekey_guard: give the full 40-hex SHA of a commit" >&2; exit 2; }
sha=$1
[[ $exp_p =~ ^[1-9][0-9]*$ && $exp_f =~ ^[1-9][0-9]*$ ]] || { echo "codekey_guard: --expect needs positive numbers" >&2; exit 2; }
git -C "$repo" cat-file -e "$sha^{commit}" 2>/dev/null || { echo "codekey_guard: $sha is not a commit in $repo" >&2; exit 2; }

# Did code_key move? Conservative: any change to a file directly in server/ (the sources, earthfast*, data files read by
# source_closure) or to native/ counts; server/tests/ and the rest of the repo do not. Over-triggering costs 3 minutes.
if [ -z "$base" ]; then base=$(git -C "$repo" merge-base "$sha" origin/dev 2>/dev/null) || base=""; fi
if [ "$force" -eq 0 ] && [ -n "$base" ]; then
  git -C "$repo" cat-file -e "$base^{commit}" 2>/dev/null || { echo "codekey_guard: base $base is not a commit" >&2; exit 2; }
  # (--no-renames: a rename out of a watched path lists its old name too; a failed diff must run the guard, never skip)
  if ! diffout=$(git -C "$repo" diff --no-renames --name-only "$base" "$sha"); then
    echo "codekey_guard: git diff failed: running the guard to be safe" >&2
    changed="(git diff failed)"
  else
    changed=$(printf '%s\n' "$diffout" | grep -E '^(server/[^/]+|native/.*)$' || true)
  fi
  if [ -z "$changed" ]; then
    echo "codekey_guard: SKIP: no server/ or native/ source differs between ${base:0:12} and ${sha:0:12} (code_key does not move)"
    exit 0
  fi
  echo "codekey_guard: code_key moves ($(echo "$changed" | wc -l) file(s), e.g. $(echo "$changed" | head -2 | tr '\n' ' ')): running the corpus byte guard"
elif [ -z "$base" ]; then
  echo "codekey_guard: no base found (origin/dev missing?): running the guard to be safe"
fi

ssh_=(ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 "$host")
w="\$HOME/bnge-tests/ckg-${sha:0:12}"
"${ssh_[@]}" "rm -rf \"$w\" && mkdir -p \"$w/tree\"" || { echo "codekey_guard: cannot reach $host" >&2; exit 1; }
trap '"${ssh_[@]}" "rm -rf \"$w/tree\"" >/dev/null 2>&1 || true' EXIT      # (outputs and build.log stay for the report)
git -C "$repo" archive "$sha" | "${ssh_[@]}" "tar -x -C \"$w/tree\""
st=("${PIPESTATUS[@]}")
[ "${st[0]}" -eq 0 ] && [ "${st[1]}" -eq 0 ] || { echo "codekey_guard: archive transfer failed (git ${st[0]}, tar/ssh ${st[1]})" >&2; exit 1; }
start=$(date +%s)
res=$("${ssh_[@]}" "bash -s" <<EOF
set -u
W="$w"; T="\$W/tree"; PY="\$HOME/bnge-gate/venv/bin/python"; B=$baseline; C=$corpus
cd "\$T" || exit 1
out="\$W/out"
env BNE_TELEMETRY=off nice -n 19 "\$PY" tools/portcheck/build.py --cache "\$C" --out "\$out" --server-dir "\$T/server" --jobs 4 --stage-share off > "\$W/build.log" 2>&1
rc=\$?; echo "build rc=\$rc"
only=()
if [ \$rc -ne 0 ]; then        # (the places that were built are compared all the same)
  grep -hE 'corpus incomplete|no result' "\$W/build.log" | cut -c1-300
  built=\$(ls "\$out/plans" 2>/dev/null | paste -sd, -)
  echo "places built: \${built:-none}"
  [ -n "\$built" ] || exit 0
  only=(--places "\$built")
fi
nice -n 19 "\$PY" tools/portcheck/plancmp.py "\$B" "\$out" "\${only[@]}" 2>&1; echo "plancmp rc=\$?"
nice -n 19 "\$PY" tools/portcheck/factcmp.py "\$B" "\$out" "\${only[@]}" 2>&1; echo "factcmp rc=\$?"
EOF
) || { echo "codekey_guard: the remote run failed" >&2; echo "$res" | tail -5 >&2; exit 1; }
echo "$res"
rcs=$(echo "$res" | grep -c -E '^(build|plancmp|factcmp) rc=0$')
pl=$(echo "$res" | grep -E '^plans: ' | head -1)
fa=$(echo "$res" | grep -E '^facts: ' | head -1)
want_p="plans: $exp_p identical, 0 differ, 0 only in A, 0 only in B"
want_f="facts: $exp_f identical, 0 differ, 0 only in A, 0 only in B"
if [ "$rcs" -eq 3 ] && [ "$pl" = "$want_p" ] && [ "$fa" = "$want_f" ]; then
  echo "codekey_guard: PASS: $exp_p plans / $exp_f facts identical to the baseline ($(( $(date +%s) - start )) s) [$sha]"
  exit 0
fi
if grep -q -x 'build rc=4' <<<"$res" && { [ "$rcs" -eq 2 ] || grep -q -x 'places built: none' <<<"$res"; }; then
  echo "codekey_guard: CORPUS INCOMPLETE: the corpus lacks an input this commit reads (places above); no difference in the places built. Fill it (tools/portcheck/build.py --online) and make the baseline again (see this script's head; build log: $host:$w/build.log) [$sha]" >&2
  exit 3
fi
echo "codekey_guard: FAIL: expected '$want_p' and '$want_f' with all steps rc=0; got rc-ok=$rcs/3, '$pl', '$fa' (build log: $host:$w/build.log) [$sha]" >&2
exit 1
