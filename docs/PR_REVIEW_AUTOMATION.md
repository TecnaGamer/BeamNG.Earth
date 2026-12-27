# PR review automation

Two workflows help maintainers review pull requests. Neither approves, blocks or merges. The copy that runs is the one on
the default branch (`main`), also for PRs that target `dev`: since 2025-12-08
[`pull_request_target` reads it from there](https://github.blog/changelog/2025-11-07-actions-pull_request_target-and-environment-branch-protections-changes/).
So a change to either file takes effect once it is on `main`. **Run workflow** also needs the file on `main`, but runs the
copy on the branch chosen in its form: choose `main` (the environment below, once limited to `main`, refuses the key to
any other branch).

**GitHub blocks `pull_request_target` by default in public repositories** (announced for
[2026-12-02](https://github.blog/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2/)): without the
event policy under [One-time setup](#one-time-setup), neither workflow runs on a PR.

## Sensitive paths (`sensitive-paths.yml`)

- Runs when a PR (draft or not) is opened, reopened, pushed to, marked ready or moved to another base branch. No AI, no
  secrets.
- Matches CI config, AI agent and editor files (in any folder), native code, binaries, archives, dependency lists, version
  numbers, the CDN switch, self-update, add-ons, telemetry, install, launch and hosting files, everything in `tools/`
  (releases and their test gate run code from there) and the server modules the build scripts load. Upper and lower case
  count as the same. The AI review has a copy of the list: change both.
- Not matched: the rest of the server, the mod and the tests, though the release's test gate and smoke tests run them too.
- On a match: the `sensitive-paths` label and one comment, edited in place. Otherwise silent. If a later push no longer
  matches, the label goes and the comment becomes a one-line note. A PR with more than 1,000 files is flagged as not
  checked, without reading its file list: the request quota is shared by the whole repository.
- **No label is not proof of a clean PR.** It means "nothing found" only if the newest `sensitive paths` run, for the PR's
  current commit and base branch, finished its scan. A run that finds the PR closed or changed also ends green, without a
  result; a cancelled run or one out of time reports nothing.
- When the check fails (API error, rate limit), it retries, then tries to add the label and a "did not finish" comment
  (which replaces an earlier warning). Those can fail too, as they use the same request quota; if the PR cannot be read,
  only the label is tried. Nothing re-runs it by itself: re-run the newest run from the Actions tab. Re-running an older
  one cancels a newer check under way and checks nothing.

## AI review (`ai-review.yml`)

| Started by | On which PRs | Model | Per review, estimated | At the caps |
|---|---|---|---|---|
| itself: PR opened, reopened, marked ready, new commit, other base branch | outside contributors' | Claude Sonnet 5.6 | $0.09 | $0.24 |
| label `ai-review`, or **Run workflow** | any | Claude Sonnet 5.6 | $0.09 | $0.24 |
| label `ai-review-deep`, or **Run workflow** with `deep` | any | Claude Opus 5.6 | $0.18 | $0.48 |

- **Automatic**: skipped when the PR's author has write or admin permission (the owner's account and the agents that use
  it), for drafts, and for bot authors (apps such as Dependabot: nobody waits for that feedback, they can push often, and
  strangers can prompt some of them). A maintainer can still label such PRs, except drafts. What counts is the PR's
  author, not who pushed. If the author's permission cannot be read, the run fails (red) and nothing is sent. It is read
  once, at the start: an author who gets write access while the review waits in line still gets that one review.
- Every new head commit is reviewed again. A new base branch is too, unless the diff is still the one reviewed. There is
  **no limit per PR or per day** (the owner's decision, 2026-12-21).
- **On request**: only a person (no app or bot) with write or admin permission can start it: apply a label (triage is not
  enough), or use **Run workflow** with the PR number, the full head commit SHA and, optionally, `deep` or `force`.
- The PR must be open and not a draft. A request is for the commit and base branch it was made on; an automatic run takes
  the newest commit when its turn comes. This is read again before each paid attempt (nothing is sent if the PR was closed,
  made a draft or changed) and before publishing (nothing is posted).
- The comment's hidden first line holds a hash of the diff the model read. If the PR's diff is another one at publishing
  time, nothing is posted, even at the same commit: the base branch may have taken in part of the PR. That starts no new
  run by itself (a push does): the run has a warning; apply a label. **Accepted limit:** this includes a base branch that
  takes in a commit of the PR while a review waits to retry after HTTP 429 (the retry is still paid). If that happens
  just after the last read of the diff, the review of the older diff is posted, without a warning; a label re-runs it.
- GitHub lists at most 3,000 files of a PR. When the list is shorter than the PR's file count, the hash proves nothing:
  such a PR never counts as already reviewed (every event or label is a paid review), and before publishing only the
  listed files are compared. The comment counts the files not sent.
- Already reviewed: an automatic run is skipped when the comment now on the PR is for that commit and the diff it has now,
  by either model (it never replaces a deep review of the same diff). A request is skipped, unless forced, only when the
  base branch and the model are the same too: Sonnet, then Opus, then Sonnet again on one commit is three paid reviews.
  The label is then removed. One comment per PR, edited in place: "Automated review, not a verdict".
- Sent: title, author, branches, commit, the description (first 4,000 characters), file names and patches (40,000
  characters a file, 200,000 bytes in all, file headers included). Vendored crates, `server/data/`, files without a patch
  and patches over budget are only named (at most 12,000 bytes of names). The same
  prompt and PR content first go to the token-count endpoint. The model sees nothing else of the repo and has no tools.
- The comment's header counts the files not sent and the files cut at the per-file limit; the list at the end names them
  (up to 12,000 bytes, then a count). These numbers come from the workflow, not from the model.
- A diff over the token limit, an API error or a reached spend limit gives no review and no comment: the run stays green,
  with a warning and the reason in its job summary. To try again, use **Re-run all jobs** or apply a label.

## Security properties

- No checkout, no PR code run, no third-party actions. PR content is read through the API and treated as data.
- Only one step gets the API key, in a job with a read-only GitHub token; the jobs that write never see the key.
- PR text is fenced with a random id. The answer is shown literally in a code block, with control and invisible
  characters replaced, mentions defused and the size capped. Bot comments are matched by author and a hidden marker.
- A PR can still try to steer the model (prompt injection), so a review never replaces reading the diff.

## Cost and limits

- Estimates come from recent PR sizes, not measurements (prices read 2026-12-21). Per review: 90,000 input tokens at most
  (counted first, or no paid call), 16,000 output tokens (thinking and text together), one paid call. Only HTTP 429 (rate limit: refused before
  the model runs) is tried again, twice. Cost goes to the run's job summary.
- **The only cap on the total is a $25 monthly spend limit on a dedicated Claude Console workspace** that owns the API
  key: about 70 Sonnet reviews at the caps (34¢ each), more for typical PRs. One contributor who pushes often, or opens many PRs,
  can use it up; then nobody gets a review, labels included, until it resets or is raised. To stop someone, block the
  account or use the switch below.
- Nothing is cancelled to make room. Runs wait in line, up to
  [100 per line](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
  (`queue: max`):
  - per PR, with automatic runs and requests in separate lines. Automatic runs that waited review the newest commit once;
    the others find it reviewed and stop;
  - for the paid step, one automatic and one requested review at a time in the whole repo. Outsiders cannot
    displace a request or put it behind their own; they share only the API's rate limit and the spend limit. **Known
    limit:** with 100 reviews already waiting in one of these two lines, GitHub cancels the next one (it shows as
    cancelled) and nothing starts it again: re-run it, or apply a label, when the line is shorter;
  - for posting, one at a time per PR, so there is one comment.
- A push while the model is working: that review is paid but not posted, and the new commit is reviewed next. An automatic
  run and a request for the same commit at the same time can both be paid.

## One-time setup

In the Claude Console, create a workspace used for nothing else, set its monthly spend limit to $25 and create an API key
in it. In the repo, create the environment `ai-review`, limit its deployment branches to `main`, and add
`ANTHROPIC_API_KEY` as a secret **of that environment**, not of the repository (a repository secret can be read by a
workflow pushed to any branch). Keep default workflow permissions read-only, do not let Actions create or approve PRs, and
create these labels.

Allow the event, for these two files only: **Settings > Actions > Policies**, new policy, target the workflow files
`.github/workflows/ai-review.yml` and `.github/workflows/sensitive-paths.yml`, restrict events to `pull_request_target`
and `workflow_dispatch` (the second is for **Run workflow**), enforcement **Active**. Add no actor rule: outside
contributors must be able to trigger them. Do not allow `pull_request_target` for the whole repository. **Policy insights**
shows blocked runs ([GitHub's guide](https://docs.github.com/en/actions/how-tos/administer/control-workflow-execution)).

Last, set the Actions variable `AI_REVIEW_ENABLED` = `true`: from then on outside PRs are sent to Anthropic by themselves.
PRs already open are reviewed at their next push, or when labelled.

| Label | Colour | Description |
|---|---|---|
| `sensitive-paths` | `#B60205` | touches workflows, native code, binaries, deps, version gates or install scripts |
| `ai-review` | `#5319E7` | write access: request one automated Claude review (Sonnet 5.6, about $0.09) |
| `ai-review-deep` | `#3E1F8C` | write access: request one automated Claude review (Opus 5.6, about $0.18) |

## How to stop it

Set `AI_REVIEW_ENABLED` to anything but `true`, or disable the workflow: no new reviews. For one under way, also cancel
the `ai review` runs and remove leftover labels; disable the API key to stop it at Anthropic. A request already accepted
may still be billed. The sensitive-path flag has no switch: disable its workflow.

## First-run tests

1. A PR touching a sensitive path gets the label and one comment, still one after another push. Revert the change: the
   one-line note appears and the label goes. A PR touching no such path gets nothing.
2. Apply `ai-review`: one comment, cost in the job summary, label removed. Again: skipped. `ai-review-deep`: replaced.
3. Apply a label and push at once: a run that sees the new commit posts nothing.
4. From an account without write access, open a PR from a fork: one Sonnet review by itself. Push twice quickly: the comment
   ends at the newest commit. Edit the title: nothing. A PR by the owner or a draft: nothing.

## Not yet verified

First live runs (2026-12-21): `sensitive-paths` labelled and commented on a PR. The first AI review (25,772 input tokens)
used all of the old 6,000-token output cap on thinking and published nothing; the cap was raised to 16,000. The waiting
rules were replayed locally with made-up events only. Still to check: the event policy, and whether GitHub's default block still covers the other workflow files next to it;
that the token can read a user's permission (if not, no request runs and automatic runs fail), whether the job permissions
are right, that the `ai-review` environment gives the key to a run started by an outsider's PR, how `queue: max` behaves,
how the spend limit behaves when reached, when a running job sees a changed variable, and whether 16,000 output tokens are
enough.

## Data sent to Anthropic

[Privacy center](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data)
(page dated July 1, 2026; read 2026-12-21):

> For Anthropic API users, we automatically delete inputs and outputs on our backend within 30 days of receipt or
> generation, except:
> - When you use a service with longer retention under your control (e.g. Files API)
> - When you and we have agreed otherwise (e.g. zero data retention agreement)
> - If we need to retain them for longer to enforce our Usage Policy (UP)
> - In compliance with the law

> We retain inputs and outputs for up to 2 years and trust and safety classification scores for up to 7 years if your
> chat is flagged by our automated trust and safety systems as violating our Usage Policy.

> Additionally, for Covered Models, we require limited data retention and review as a part of our safety work.

[API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention) (read 2026-12-21)
names Claude Opus 5.6 as a Covered Model and does not name Sonnet 5.6. It says:

> Retained data is never used for model training without your express permission.

> Conversation content (your prompts and Claude’s outputs) is not retained by default. The exception is Covered Models,
> which require 30-day retention unless your organization qualifies to use them with zero data retention.

> A Claude API organization with standard data retention already meets the 30-day requirement.

The commercial terms and Anthropic's article on model training were not checked.
