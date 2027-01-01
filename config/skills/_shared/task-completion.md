# Outer-owner task completion

In order: 1 allocate; 2 copy, commit, check; 3 complete; 4 bring the result into the original checkout; 5 report. The work is not finished before the user's checkout has it, or the report says why not.

Direct work edits the current checkout, then delivers each completed, verified request with attributable changes. Finish the whole request, including steering received before acceptance; steps within one behavior, messages and conversation end are not delivery boundaries. Honor explicit batching or delivery holds; otherwise deliver completed requests without waiting for later requests.

Without a delivery instruction, use project policy below, default `auto`. A bare commit request uses `--local-only`, a PR request `--mode pr`, and a merge request `--mode auto`. Local-only/no-push restrictions prevent publication; no-commit or just-edit instructions skip delivery. Existing session-wide restrictions remain in force until changed. Read-only work, unchanged work and incidental generated files do not trigger delivery.

Product file limits cover task edits, not delivery bookkeeping (worktree, branch, receipt, uncommitted `.devlyn/` files); delivery restrictions still apply.

Read [task-completion-recovery.md](task-completion-recovery.md) ("recovery" below) first when the work is tied to an existing pull request, receipt or task worktree (a correction, a follow-up, a resume, a reuse), on native Windows, and when an operation needs approval you cannot get.

Work is standalone when `~/.devlyn/storage-client.json` and its recovery marker `~/.devlyn/storage-client-recovery` are both absent and the receipt in hand is not a managed one; otherwise read [managed-storage.md](managed-storage.md) first.

## Concurrent writers

When other sessions or agents are known to write this checkout (the user says so, or you see them), allocate a worktree below before editing. Read recovery first, also on changes you cannot explain. Isolation changes the work location, not delivery scope. Allocate for the resolved delivery policy and reuse that worktree when suitable. A local receipt remains local; later publication requires a fresh publication allocation, candidate and acceptance.

## 1. Allocate

Use the caller's DEVLYN_SHARED_DIR. When this reference is opened directly, bind it to this reference's reader-supplied containing directory, resolving directory symlinks first. If the helper or its source cannot be found, read recovery.

For direct delivery, run the bound task-complete.py after completing the request's edits, before committing the delivery candidate.

```sh
python3 "$DEVLYN_SHARED_DIR/task-complete.py" allocate --repo . \
  --task '<task identity>' --branch '<absent task branch>' \
  --worktree '<repo parent>/.devlyn-worktrees/<repo name>/<task directory>' \
  --remote origin
```

The repository comes from the remote's GitHub URL and the base from the repository's default branch; passing either flag checks it instead. Every delivery allocation owns a linked worktree; `--worktree` is required and must name an absent path. A publication allocation normally starts at the exact fetched remote base, independent of the anchor's branch or dirty state, and leaves the anchor's HEAD, index and files untouched. For a commit request, local-only work or isolation without publication, use `--local-base` with the exact current HEAD and omit `--repository`/`--remote`. Nothing is fetched or pushed; complete with `--local-only` only when committing is allowed.

When delivery is implicit and no GitHub origin is configured, use the existing local-only route and report `LOCAL_ONLY`, the commit and why no PR/merge occurred. An explicit PR/merge request remains blocked. Authentication, network and configuration failures are not grounds for this fallback.

Save the returned receipt path under the common Gitdir. `reconciled` reports earlier accepted, PR-delivered tasks whose merged resources were cleaned or retained; it is informational, so never resume or release a receipt you do not own. On any answer but `ALLOCATED`, read recovery.

## 2. Copy, commit, check

Copy attributable task edits into the allocated worktree as a patch, never a stash. Establish attribution from the pre-edit contents and starting Git state, including staged, unstaged and untracked work. A path-scoped `git diff --binary HEAD` (after `git add -N` for new files), applied with `git -C <worktree> apply --3way`, is suitable only when every included change belongs to this task and its prerequisites exist in the candidate baseline. Otherwise construct the task-only delta; if attribution or independence from unshipped work is unclear, preserve the checkout and report delivery blocked.

Keep the original edits through pending or failed delivery; only reconciliation removes them. Preserve all other work and report anything left behind.

In the allocated worktree, stage and commit only the task's changes: that one commit on its base is the candidate. Run its decisive checks on it; a change the session rules send to review is then reviewed and repaired as [review-loop.md](review-loop.md) says, so delivery never pushes what a review turned down.

Read recovery before reusing earlier check results, changing where or how the worktree builds, or writing caches and other disposable files, and when a slice is parked.

The helper never stages product files. Write a root acceptance file in the task worktree (`.devlyn/acceptance.json`):

```json
{"kind":"direct","task":"<task identity>","source_sha":"<full commit>","checks":[{"command":"<actual check>","evidence":".devlyn/checks.log"}]}
```

The owner accepts these checks; the helper preserves evidence bytes and does not independently prove the assertions. Acceptance binds exact source and evidence before publication. Direct `complete` binds acceptance itself; no separate `accept` call is needed.

## 3. Complete

Wait for your children, stop your dev servers and task writers, then leave the task tree. Make the FIRST completion call from outside it with the installed helper and `--writers-stopped`; this releases the tree for cleanup after merge:

```sh
python3 "$DEVLYN_SHARED_DIR/task-complete.py" complete \
  --receipt '<returned receipt.json>' \
  --acceptance '<task worktree>/.devlyn/acceptance.json' --writers-stopped
```

Project policy is `git config --local devlyn.completionMode auto|pr`; absent means `auto`. Use `complete --mode auto|pr` for one task, or `--local-only`/`--no-push` to honor the user's delivery restriction.

`pr` pushes the exact accepted task ref and creates/reuses its exact repository, head and base PR. While OPEN, it cancels owned auto-merge, reports `PR` with its URL and retains the checkout. Once MERGED by any method, either mode cleans released resources in that call, on resume or at the next allocation. Default `auto` also merges the accepted commit. Command success alone never proves merge.

`PR` with `rejoin` was not merged: the base changed `files` this task changed too, or conflicts with it. In the task worktree `git merge <rejoin.base>`, run again the checks those files can break (after a conflict, all of the task's checks), write the acceptance for that commit and make the same call again. `COMPLETE` with `landed_on` merged onto a base that changed `files` too after the last look: run the checks those files can break on the base now, and repair as a new change.

Read recovery when the answer is anything but `COMPLETE`, `LOCAL_ONLY` or `PR`, is `COMPLETE` without a PR or names `merge_refused`; when cleanup is refused; after a failed run.

## 4. Bring the result into the original checkout

After local completion or confirmed PR merge, reconcile the original checkout only when its branch and changes remain understood and can be preserved. After remote delivery, fetch first. If the branch can fast-forward to the delivered result, recheck the copied edits' current ownership and contents, then remove them: `git restore --source=HEAD --staged --worktree -- <paths>` for tracked paths holding only your edits, and delete copied untracked files. Then run `python3 "$DEVLYN_SHARED_DIR/bring-in.py" --repo . --branch <checked-out branch> --target <task branch> --ff-only` for local delivery, or the same command with `--target <remote>/<base>` on the base branch after remote delivery; a drain's `Bring into` command is its own. Once a local delivery is reconciled, remove its worktree and task branch (`git worktree remove <worktree>`, `git branch -d <task branch>`). Do not switch branches, create a reconciliation merge commit, or discard WIP or ignored files to force this step. If reconciliation is unsafe, retain and report the edits, delivered result and remaining bring-in action.

## 5. Report

Report verification, delivery and checkout reconciliation separately. A delivery error does not rewrite an accepted product result; unperformed verification must never be reported as accepted.

When a pin chose who implemented or who reviewed, the report says so in one line: the names, for each pinned reviewer the exact model it ran on, and for one that could not start, why.
