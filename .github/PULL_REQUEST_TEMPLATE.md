<!-- For everyone opening a PR. Guide: CONTRIBUTING.md. AI agents: docs/AI_AGENT_GUIDE.md. Target the dev branch. -->

## What and why

<!-- One paragraph. Link the issue: Fixes #N or GitHub #N. -->

## How it was tested

- Tests run (commands and result lines):
- In game (what you checked, or "not tested in game"):
- Not tested:

## Checklist

- [ ] Based on the current `dev` (rebased right before opening), one topic, no unrelated reformatting
- [ ] No binaries, build output, `VERSION` or workflow changes (or explained below)
- [ ] `CHANGELOG.md` line under Unreleased for a change players notice (unverified fixes hedged), or not user-visible
- [ ] Performance claim: before/after numbers, machine, method and runs included, or no claim made
- [ ] Determinism: no platform maths, hash/set iteration order, reduction-order or thread-order change in output
- [ ] Cache keys complete; format number bumped and goldens refreshed if a cached output changed
- [ ] Mod: no per-frame work when the feature is off; no Forest or collision rebuilds in loops
- [ ] Security: nothing new downloaded, run or deserialised, or it is checked (hosts, size, digest or signature)
- [ ] New data, assets or code allow redistribution and are listed in `CREDITS.md` / `SOURCES.md`
- [ ] No secrets, player data or private logs in the diff or this description

## AI assistance

<!-- None, or the tool and model used and what you reviewed yourself. -->
