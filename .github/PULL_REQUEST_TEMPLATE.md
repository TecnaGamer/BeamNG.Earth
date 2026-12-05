<!-- For everyone opening a PR. Guide: CONTRIBUTING.md. AI agents: docs/AI_AGENT_GUIDE.md. Target the dev branch. -->

## What and why

<!-- One paragraph. Link the issue: Fixes #N or GitHub #N. -->

## How it was tested

- Tests run (commands and result lines):
- In game (what you checked, or "not tested in game"):
- Not tested:

## Checklist

- [ ] Based on the current `dev` (rebased right before opening), one topic, no unrelated reformatting
- [ ] No binaries, build output, `VERSION` or workflow changes (or explained below); a needed new Rust kernel is
      requested above, with the exports added and signatures changed listed (no rebuilt module, no version bump)
- [ ] `CHANGELOG.md` line under Unreleased for a change players notice (unverified fixes hedged), or not user-visible
- [ ] Performance claim: before/after numbers, machine, method and runs included, or no claim made
- [ ] Determinism: no platform maths, hash/set iteration order, reduction-order or thread-order change in output
- [ ] A "same output" or "same order" claim is exact and tested on exact ties, near ties and rounding boundaries
- [ ] Cache keys complete (each affected key's inputs named above); if a cached output changed: format number
      bumped, goldens refreshed, and a test that changes an input after the cache is filled
- [ ] Mod: no per-frame work when the feature is off; no Forest or collision rebuilds in loops
- [ ] Security: nothing new downloaded, run, unpacked or deserialised, or: fixed hosts, the first URL and every
      redirect target checked before the request goes to it, size and path limits (unpacking too), digest from
      authenticated metadata or a signature with a trusted key, no pickle
- [ ] New data, assets or code: their terms allow how we ship, download or repackage them; their licence and
      attribution are kept and listed in `CREDITS.md` / `SOURCES.md`
- [ ] No secrets, player data or private logs in the diff or this description

## AI assistance

<!-- None, or the tool and model used and what you reviewed yourself. -->
