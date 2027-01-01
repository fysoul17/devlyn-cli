# Task completion: recovery, follow-ups and cleanup

Read with [task-completion.md](task-completion.md), which names when.

## Other writers and unexplained changes

Changes present at the start are the user's work in progress: preserve them, and continue unless their ownership or the task's dependence on them is unclear. Re-read a file before overwriting it, and check `git status` and the diff at verification and commit points. On changes you cannot explain, stop writing to the shared checkout, leave them as they are and isolate, moving only your own edits. When the task's context cannot be rebuilt in a worktree, continuing is not yours to decide: ask, or with no one to ask leave the checkout and report the task blocked. Allocate before editing when concurrency requires isolation; if isolation is unavailable, do not write to the shared checkout.

## A parked slice, a missing approval

A slice parked under [review-loop.md](review-loop.md) stays out; the independent rest is delivered.

Verification and delivery obey the session's actual permissions. When an operation needs unavailable approval, finish permitted work, preserve the edits and evidence, and report that operation and its retry action. Before allocation, identify the original checkout and outstanding operation; after allocation, include the receipt-based resume command. Headless execution neither waives permissions nor silently changes delivery policy.

## Existing receipts, corrections and follow-ups

Existing branches/trees cannot be adopted, even when their names look generated. Nor can an interrupted standalone receipt that never reached `allocation: owned`: remove its worktree and branch if present, delete its receipt directory, then allocate again. Unreceipted tasks remain owner-managed.

Except on `rejoin`, changed accepted source or evidence requires a new accepted task, never implicit descendant approval. Resume an existing receipt only for its unchanged candidate. After merge, implement follow-ups from the updated base. An additive follow-up depending on an open PR waits for that predecessor to merge.

If a correction invalidates an open candidate, run `complete --mode pr` against its unchanged receipt, with its task tree clean, to cancel owned auto-merge, then reobserve the PR. If it remains open, close it as superseded and retain its receipt and custody; do not resume its delivery. Allocate a replacement from the current remote base, include only the still-needed task changes and correction, and verify and accept it anew. If the predecessor has merged, make a new follow-up instead.

## Helper answers

Missing source identity is BLOCKED:skill-source-unresolved; a missing task-complete.py is BLOCKED:shared-dir-unresolved. Never select another installation.

A non-default base is refused at allocation. Remote allocation first cleans earlier merged deliveries, then allocation refuses with `BLOCKED:disk` without creating a receipt, branch or worktree when that filesystem has less than max(10 GiB, 2%) free; free space and allocate again.

`devlyn.completionMode`: Invalid local values fail before external effects, even with an override. `--mode`, `--local-only` and `--no-push`: These per-task choices persist in the receipt; `--local-only` is refused once the task ref is pushed or delivery is `COMPLETE`.

With no matching PR and the accepted commit already on the fetched base, either publication mode pushes no task commit and opens no PR. Delivery is `COMPLETE` with no `pr`; cleanup and retention work as for a merged delivery. Merge policy remains authoritative: no admin bypass, strategy fallback or repository setting changes. When the repository disallows merge commits or refuses the merge, delivery reports `PR` with `merge_refused` and the PR waits for a person.

`PENDING` retains the workspace; its receipt-based resume command merges once required checks or reviews pass, or a person merges it. `BLOCKED` names the cause and retry action; repair that condition before retrying. Resume reobserves Git/PR state under a per-receipt lock, reuses the original acceptance and performs only missing eligible effects.

## Checks, build directories and scratch

Reuse prior check evidence only when the checked source and relevant execution inputs are unchanged; changed bases, conflict resolutions or other relevant differences require the affected checks again.

Build in the task worktree's own default build directory, never in one another checkout builds in, even one build at a time: tools such as Cargo take one checkout's outputs as fresh for the other. When the shared repository-local Git config `devlyn.warmBuildDirs` is true, or it is unset and the Cargo workspace's Cargo.toml sets `[workspace.metadata.devlyn] warm-build-dirs = true`, allocation seeds that directory from a built checkout of the repository, so the first build does not rebuild every dependency; `build_dirs` in its result and receipt says what it did, and a skip means an ordinary cold build. Seeding keeps dependency outputs that may hold the other checkout's paths, and those follow that checkout's later rebuilds. `warm-build-dirs.py <worktree>` does the same for a worktree made without allocation. A warmed directory leaves with the worktree after merge, so a pending, failed or local-only task keeps it.

Allocation also returns a receipt-owned `scratch` directory for other disposable build files, such as writable tool caches. Keep source checkouts, Git data, lockfiles, reports and restart evidence outside scratch. Direct work keeps its temporary files (logs, downloads, review outputs and build trees) outside the checkout: use scratch when allocated, otherwise the system temporary directory, and never create new top-level `.devlyn/<name>` folders for them. Do not preserve temporary build trees by copying them into evidence custody.

After waiting for task writers, `complete --writers-stopped` empties this scratch on delivery returns, including local-only and pending-PR routes. To release build caches when parking or after a failed run, use:

```sh
python3 "$DEVLYN_SHARED_DIR/task-complete.py" clean-scratch \
  --receipt '<returned receipt.json>' --writers-stopped
```

A refused cleanup does not block source delivery; it stays visible in the handoff with its receipt and retry command (`CLEANUP_PENDING` after delivered source). No task is described as cleaned while owned disposable files remain. On resumption, finish any pending scratch cleanup before allocating more temporary storage; the next allocation also retries it for completed deliveries with released writers. Rebuild from retained inputs when needed; cleanup is not an instruction to restart parked work.

## Yield and retain recoverability

Cleanup requires actual matching MERGED evidence or, with no PR, the accepted commit on the fetched base; linked-tree removal also requires the owner's recorded release. OS observation supplements it; neither the receipt nor a scan guarantees exclusion of future writers. Processes with cwd or open files inside the tree, inaccessible process state (on Linux, other users' processes unless run as root), caller cwd inside the tree, dirty/untracked files, a nested repository or worktree, or changed refs/Gitdir/registration retain affected resources. Use `git worktree lock` to keep a tree. A VM that shared the tree (Docker Desktop after a bind mount) can keep files open until it restarts; the helper names it when identifiable and retries cleanup on the next allocation or resume after the restart. On native Windows, a tree a program has a file open in, or runs in, is kept until that program lets go; one a program only watches may be removed. A managed tree instead waits for removal by hand, as its reason says; scratch that holds files is retained. Do not kill unknown processes or force worktree removal to make completion pass.

The receipt directory holds byte-verified `custody/`, `manifest.json` and a guarded `refs/devlyn/completed/<id>` recovery ref (for a rejoined commit, below `rejoined-<commit>/` and `<id>.<commit>`). Check evidence is copied there before publication; removal rechecks it, the recovery ref and the merge or accepted commit on base. Ignored build output and other ignored files are disposable under native non-force worktree removal. The tree's `.devlyn/` files are byte/mode-verified and preserved as `<receipt dir>/records/.devlyn`; changes after an earlier copy are preserved beside it as `records.<digest>/.devlyn`, never rewriting earlier copies. Non-regular files or symlinks there, partial/corrupt custody, an unreadable earlier copy or a mismatched `records.<digest>` copy retain the tree for repair.

A changed remote branch is retained. Retry uses the external receipt/evidence after removal. Recovery refs/evidence have no automatic expiry.
