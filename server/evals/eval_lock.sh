# Sourced by a script that runs server/evals/earth_eval.py. One build on this machine at a time is earth_eval's own:
# it takes the machine's heavy-run lock (server/tests/heavylock.py, #326), which drivability.py and the whole test suite
# take too, so none of them runs beside another (agents' builds side by side died of memory, "memory allocation of N
# bytes failed", 2026-11-18; two drivability runs and an eval build at once, std::bad_alloc, 2026-12-03). The operating
# system releases that lock with the process, however it ends. Run the build as `rr_run <command>`: a TERM, INT or HUP
# sent to the script stops the build with its processes at once (a plain foreground command would finish first, the
# trap waiting for it).
RR_CHILD=

rr_kill_tree() {    # a background job and its processes (a Windows process tree: python starts earth_view, which starts Earth's server)
  w=$(cat /proc/$1/winpid 2>/dev/null)
  if [ -n "$w" ]; then taskkill //T //F //PID $w >/dev/null 2>&1; fi
  kill -9 $1 2>/dev/null
}

rr_stop() {
  [ -n "$RR_CHILD" ] && rr_kill_tree $RR_CHILD
  exit $1
}

rr_run() {      # the build, as a job that a signal can stop: rr_run python server/evals/earth_eval.py ... > log 2>&1; its status
  "$@" &
  RR_CHILD=$!
  wait $RR_CHILD
  rc=$?
  RR_CHILD=
  return $rc
}

trap 'rr_stop 143' TERM
trap 'rr_stop 130' INT
trap 'rr_stop 129' HUP
