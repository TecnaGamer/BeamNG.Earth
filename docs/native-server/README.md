# Native world server: goal, plan and audits

Working notes for moving the world server to Rust and removing Python. Written with Claude Code on 2026-12-27 against `dev` at `c329067d`. **This is a proposal. No maintainer has reviewed or accepted it.**

| File | Content |
|---|---|
| [GOAL.md](GOAL.md) | what "done" means, and the baseline numbers |
| [PLAN.md](PLAN.md) | the route, the first step, the decisions needed, the risks |
| [PLAN_CHECK.md](PLAN_CHECK.md) | what an independent check confirmed and corrected |
| [AUDIT_PRS.md](AUDIT_PRS.md) | state of the 246 open `rust/*` PRs |
| [AUDIT_COVERAGE.md](AUDIT_COVERAGE.md) | what the native server of #2120 can and cannot do |
| [AUDIT_RUN.md](AUDIT_RUN.md) | the native server built, run and compared with the Python server on Linux |

`PLAN-1.md` (an earlier plan), the `hostrun_*.py` scripts and the raw logs named in the texts are not in this folder.
