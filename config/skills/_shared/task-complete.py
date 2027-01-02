#!/usr/bin/env python3
"""Outer-owner delivery and recoverable cleanup (task-completion spec, R1–7).

No phase/state writer, staging, scheduler, or implicit adoption. See
_shared/task-completion.md for the owner acceptance contract.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid


class CompletionError(Exception):
    pass


class WritersUnobservable(CompletionError):
    """Writer cessation cannot be observed here, so owned resources are retained, never deleted."""


class WriterActive(CompletionError):
    """An observed process still uses the owned files: wait for it or stop it, then resume."""


class CommandFailed(CompletionError):
    """A command outside gave an error, so nothing was judged here: asked again later, it may answer."""


def require(condition, message):
    if not condition:
        raise CompletionError(message)


def command(argv, *, cwd=None, ok=(0,), env=None):
    result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")
    if result.returncode not in ok:
        raise CommandFailed(f"{shlex.join(argv[:4])}: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.removesuffix("\n")


def git(work, *args):
    return command(["git", "-C", str(work), *args])


@functools.lru_cache(maxsize=None)
def shared(name):
    return runpy.run_path(str(Path(__file__).with_name(name + ".py")))


def read_json(path):
    require(stat.S_ISREG(path.lstat().st_mode), f"JSON must be a nonsymlink regular file: {path}")
    return shared("expected-contract")["loads_strict_json"](shared("platform-support")["retry_refused"](path.read_text, encoding="utf-8"))


def atomic_json(path, value):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".receipt-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        shared("platform-support")["retry_refused"](os.replace, temporary, path)
        managed = value.get("allocation") in ("managed_pending", "managed_owned")
        if managed:
            directory = path.parent
            boundary = Path(value["common_gitdir"])
            while True:
                storage_call("sync_directory", directory)
                if directory == boundary:
                    break
                require(boundary in directory.parents, "managed receipt durability boundary changed")
                directory = directory.parent
        if os.name != "nt" and not managed:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def safe_path(root, relative):
    require(root == root.resolve(), f"custody/workspace root traverses a symlink: {root}")
    p = Path(relative)
    require(not p.is_absolute() and p.parts and ".." not in p.parts, f"unsafe relative path: {relative}")
    result = root / p
    require(result.resolve().is_relative_to(root.resolve()), f"path escapes custody: {relative}")
    for ancestor in [result, *result.parents]:
        if ancestor == root:
            break
        require(not ancestor.is_symlink(), f"symlink is not owned evidence: {relative}")
    return result


def file_record(path):
    mode = path.lstat().st_mode
    require(stat.S_ISREG(mode), f"evidence is not a regular file: {path}")
    raw = path.read_bytes()
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "mode": stat.S_IMODE(mode)}


def snapshot_files(root, paths):
    result = {}
    for relative in paths:
        p = safe_path(root, relative)
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                rel = str(child.relative_to(root))
                safe_path(root, rel)
                if not child.is_dir():
                    result[rel] = file_record(child)
        else:
            result[str(Path(relative))] = file_record(p)
    require(result, "acceptance has no evidence files")
    return result


def verify_files(root, files):
    for relative, expected in files.items():
        require(file_record(safe_path(root, relative)) == expected, f"evidence bytes/mode changed: {relative}")


def custody(work, destination, files):
    # Publish only a complete copy. A hard crash's private staging directory is never reused.
    with tempfile.TemporaryDirectory(prefix=".custody-", dir=destination.parent) as temporary:
        root = Path(temporary)
        for relative, expected in files.items():
            source = safe_path(work, relative)
            target = safe_path(root, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as incoming, target.open("xb") as outgoing:
                shutil.copyfileobj(incoming, outgoing)
                outgoing.flush()
                os.fsync(outgoing.fileno())
            target.chmod(expected["mode"])
            require(file_record(target) == expected, f"custody copy mismatch; retain original: {relative}")
        verify_files(work, files)
        verify_files(root, files)
        root.rename(destination)
    atomic_json(destination.parent / "manifest.json", files)


def gref(receipt, *args):
    return command(["git", "--git-dir", receipt["common_gitdir"], *args])


def ref_sha(receipt, ref):
    return command(["git", "--git-dir", receipt["common_gitdir"], "rev-parse", "--verify", "--quiet", ref], ok=(0, 1)) or None


def registrations(receipt):
    rows = {}
    for raw in gref(receipt, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        row = dict(field.partition(" ")[::2] for field in raw.split("\0") if field)
        if "worktree" in row:
            rows[str(Path(row["worktree"]).resolve())] = row
    return rows


def worktree_roots(receipt):
    anchor = Path(receipt["anchor"])
    return (anchor.parent / ".devlyn-worktrees" / anchor.name,
            anchor.parent / (anchor.name + ".devlyn.noindex"),
            anchor.parent / (anchor.name + ".devlyn"))


def resolve_for_pruning(path):
    try:
        return path.resolve()
    except RuntimeError as exc:  # Python 3.12 raises RuntimeError for symlink loops.
        raise CompletionError(f"parent cleanup cannot resolve {path}: {exc}") from exc


def prune_empty_parents(receipt, parent, root, *, include_root=False):
    """Remove only empty, unredirected directories within an explicit boundary."""
    require(parent.is_relative_to(root), f"parent cleanup escapes root: {parent}")
    keep_root = Path(receipt["keep_root"]) if receipt.get("keep_root") else None
    registered = registrations(receipt)
    while parent.is_relative_to(root) and (include_root or parent != root):
        if keep_root is not None and keep_root.is_relative_to(parent):
            break
        require(parent == resolve_for_pruning(parent), f"parent cleanup traverses a symlink or junction: {parent}")
        # resolve also checks ancestors; lstat rejects reparse points even when they resolve in place.
        try:
            info = parent.lstat()
        except FileNotFoundError:
            info = None
        require(info is None or not (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)),
                f"parent cleanup traverses a symlink or junction: {parent}")
        if any(Path(path).is_relative_to(parent) for path in registered):
            return f"registered worktree retains parent: {parent}"
        try:
            parent.rmdir()
        except FileNotFoundError:
            pass  # Already removed by another cleanup.
        except OSError as exc:
            if exc.errno in {errno.ENOTEMPTY, errno.EEXIST}:
                break
            raise
        if parent == root:
            break
        parent = parent.parent


def prune_named_parents(receipt):
    work = Path(receipt["worktree"])
    for root in worktree_roots(receipt):
        if work != root and work.is_relative_to(root):
            require(work == resolve_for_pruning(work) and not os.path.lexists(work),
                    f"parent cleanup requires an absent, unredirected worktree: {work}")
            require(str(work) not in registrations(receipt), "missing worktree is still registered; retain")
            prune_empty_parents(receipt, work.parent, root, include_root=True)
            break


def emit_warning(warnings, message):
    print(message, file=sys.stderr, flush=True)
    warnings.append(message)


def create_worktree_directory(receipt, target, directory, warnings):
    container = worktree_roots(receipt)[0].parent
    for attempt in range(3):
        try:
            if target.is_relative_to(container) and target != container:
                try:
                    container.mkdir()
                except FileExistsError:
                    require(container.is_dir(), f"worktree container is not a directory: {container}")
                else:
                    try:
                        shared("platform-support")["mark_hidden"](container)
                    except OSError as exc:
                        emit_warning(warnings, f"visibility unchanged: {container}: could not set FILE_ATTRIBUTE_HIDDEN: {exc}; continuing")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                target.mkdir()
            except FileExistsError as exc:
                raise CompletionError(f"worktree directory {target} already exists and is not devlyn's; leave it; choose another --worktree path, delete receipt directory {directory}, then allocate again") from exc
            return
        except FileNotFoundError:
            if attempt == 2:
                raise


def remote_url(receipt):
    values = [gref(receipt, "remote", "get-url", "--all", receipt["remote"]),
              gref(receipt, "remote", "get-url", "--push", "--all", receipt["remote"])]
    # --get-url expands insteadOf; compare the stored literal remote config as
    # well, while preserving Git's normal transport configuration.
    literal = gref(receipt, "config", "--get-all", "remote." + receipt["remote"] + ".url")
    urls = {"literal": literal, "fetch": values[0], "push": values[1]}
    require(all(repository_from_url(url).lower() == receipt["repository"].lower() for url in urls.values()), "repository differs from remote")
    return urls


def repository_from_url(url):
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?", url)
    require(match is not None, "remote must unambiguously identify one GitHub repository")
    return match.group(1)


def policy(receipt, override):
    config = subprocess.run(["git", "--git-dir", receipt["common_gitdir"], "config", "--local", "--get-all", "devlyn.completionMode"], capture_output=True, text=True, encoding="utf-8")
    require(config.returncode in {0, 1}, "cannot read local completion policy: " + config.stderr.strip())
    require(config.returncode == 1 or config.stdout in {"auto\n", "pr\n"}, "invalid local devlyn.completionMode; use auto|pr")
    value = config.stdout.strip() if config.returncode == 0 else None
    require(override is None or override in {"auto", "pr"}, "invalid task mode; use auto|pr")
    return override or value or "auto"


def ignore_task_records(work):
    """Keep task records ignored without changing existing files or shared Git configuration."""
    ignorecase = command(["git", "-C", str(work), "config", "--type=bool", "--get", "core.ignorecase"], ok=(0, 1)) == "true"
    pathspec = ":(icase)" if ignorecase else ""

    def ignored():
        all_ignored = True
        for probe in (".devlyn/acceptance.json", ".devlyn/loop/evidence"):
            result = subprocess.run(["git", "-C", str(work), "--no-literal-pathspecs", "check-ignore", "-q", "--", probe], capture_output=True, text=True, encoding="utf-8")
            require(result.returncode in (0, 1), f"git check-ignore {probe}: {result.stderr.strip()}")
            if result.returncode == 1:
                all_ignored = False
        return all_ignored

    directory = work / ".devlyn"
    require(not directory.is_symlink() and (not directory.exists() or directory.is_dir())
            and all((path.casefold() if ignorecase else path) != ".devlyn"
                    for path in git(work, "--no-literal-pathspecs", "ls-files", "--", pathspec + ".devlyn").splitlines()),
            f"{directory} is not a real directory; move it out of .devlyn in the starting commit before allocating")
    if ignored():
        return
    rule = directory / ".gitignore"
    require(not os.path.lexists(rule) and not git(work, "--no-literal-pathspecs", "ls-files", "--", pathspec + ".devlyn/.gitignore"),
            f"{rule} already exists or is tracked; make it ignore acceptance.json and loop/evidence in the starting commit before allocating")
    directory.mkdir(exist_ok=True)
    with rule.open("x", encoding="utf-8") as stream:
        stream.write("*\n")
    require(ignored() and not git(work, "--no-literal-pathspecs", "status", "--porcelain", "--untracked-files=all", "--", ".devlyn"),
            f"{directory} records are not ignored or .devlyn is dirty; repair the starting commit's .devlyn paths and ignore rules before allocating")


def storage_call(name, *args, adapter=False, receipt_path=None, resume=None, **kwargs):
    module = shared("storage-checkout" if adapter else "storage-client")
    try:
        return module[name](*args, **kwargs)
    except module["StorageRefusal"] as exc:
        request = args[2] if adapter and len(args) == 3 else kwargs.get("receipt", {}).get("storage", {}).get("request", {})
        path = receipt_path or request.get("external_receipt")
        resume = exc.resume or resume or (storage_resume(path, for_removal=name in ('enrollment', 'recovery_registration')) if path else None)
        message = str(exc)
        if resume:
            if resume not in message:
                message += '; resume ' + resume
        elif exc.code != 'storage_unsupported':  # An update is that refusal's remedy, never a repair.
            message += '; repair Devlyn enrollment and retry'
        error = CompletionError(message)
        error.storage_error = exc.result(receipt=path, resume=resume)
        raise error from exc


def authority_binding(record):
    return {key: record[key] for key in ('control_directory', 'control_identity')}


def managed_registration(receipt, *, recovery=False):
    if not recovery:
        decision = storage_call('enrollment', receipt=receipt)
    require('storage' in receipt, 'managed receipt binding missing; retain and repair enrollment')
    saved = receipt['storage']['decision']['registration']
    if recovery:
        storage_call('retirement_refusal')
        current = storage_call('recovery_registration', receipt_path=receipt['storage'].get('request', {}).get('external_receipt'))
        if authority_binding(current) != authority_binding(saved):
            refuse_moved(receipt)
        require(authority_binding(current) == authority_binding(saved),
                'recovery pins authority binding changed; retain and repair enrollment')
        return {**current, 'helper_path': current['retained_helper']['path']}
    if decision['mode'] != 'managed' or authority_binding(decision['registration']) != authority_binding(saved):
        refuse_moved(receipt)
    require(decision['mode'] == 'managed', 'managed enrollment missing')
    require(authority_binding(decision['registration']) == authority_binding(saved),
            'enrollment authority binding changed; retain original recovery binding')
    return decision['registration']


def reply_matches(actual, expected):
    """Compare requested bindings recursively while accepting additive replies."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and reply_matches(actual[key], value)
                                               for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(reply_matches(a, e) for a, e in zip(actual, expected))
    return actual == expected


def finish_managed_allocation(receipt, path):
    allocation_replayable(receipt, path)
    registration = managed_registration(receipt)
    state = receipt["storage"]
    capabilities = storage_call("call", registration, "capabilities", {}, adapter=True)
    require(capabilities["helper_release"]["sha256"] == registration["helper_release"]["sha256"], "helper release changed")
    storage_rpc(registration, {"op": "hello"}, path)
    request = state["request"]
    result = storage_call("call", registration, "allocate", request, adapter=True)
    binding = result["allocation_binding"]
    expected = {key: request[key] for key in ("baseline", "branch", "owner")}
    require(reply_matches(binding, expected)
            and reply_matches(binding["publication_owner"], request["owner"])
            and binding["destination"] == request["destination"]["path"]
            and reply_matches(binding["destination_mode"], {key: value for key, value in request["destination"].items() if key != "path"})
            and reply_matches(binding["adapter"], {key: request[key] for key in (
                "operation_id", "repository", "control_directory", "external_receipt")})
            and result["receipt"] == str(path.with_name("storage-allocation.json"))
            and binding["receipt"] == result["receipt"], "adapter allocation binding changed")
    require(result["closure_result"]["established_by"] != "legacy_unreserved", "managed allocation lacks reserved closure")
    for publication in result["publications"]:
        require(reply_matches(publication["cache"]["owner"], request["owner"])
                and publication["lease"]["cache_id"] == publication["cache"]["cache_id"], "publication ownership changed")
    state["result"] = result
    # Save the complete public result before post-checkout processing; Rust's
    # private v3 receipt remains untouched even after a lost Python write.
    atomic_json(path, receipt)
    work = Path(receipt["worktree"])
    ignore_task_records(work)
    receipt["worktree_gitdir"] = git(work, "rev-parse", "--absolute-git-dir")
    receipt["worktree_identity"] = workspace_identity(work, Path(receipt["worktree_gitdir"]))
    receipt["build_dirs"] = [{"tool": "cargo", "status": "cold", "reason": "managed warming deferred",
        "path": str(Path(p["cache"]["location"]["parent"]) / p["cache"]["location"]["entry"]),
        "cache_id": p["cache"]["cache_id"], "lease_id": p["lease"]["lease_id"]} for p in result["publications"]]
    receipt["allocation"] = "managed_owned"
    atomic_json(path, receipt)


def allocation_result(receipt, path, reconciled, warnings):
    return {"status": "ALLOCATED", "receipt": str(path), "worktree": receipt["worktree"],
            "scratch": str(path.parent / "scratch"), "build_dirs": receipt.get("build_dirs", []),
            "reconciled": reconciled, "warnings": warnings + receipt.get("storage", {}).get("result", {}).get("warnings", [])}


def path_present(path):
    """Only ENOENT proves absence; permission and other observation errors refuse."""
    try:
        Path(path).lstat()
        return True
    except FileNotFoundError:
        return False


def managed_removal_gate(receipt, path, *, registration=None, begin=True):
    """Durable fence and positive closure, including the exact empty cache set."""
    retained_modules(receipt)
    registration = registration or managed_registration(receipt)
    state = receipt["storage"]
    if "removal_request" not in state:
        work = Path(receipt["worktree"])
        state["removal_request"] = {"adapter_protocol": 1,
            "allocation_operation_id": state["request"]["operation_id"], "external_receipt": str(path),
            "removal_operation_id": storage_call("operation_id"),
            "worktree_identity": storage_call("persistent_identity", work) if path_present(work) else None}
        atomic_json(path, receipt)
    result = storage_call("call", registration, "reconcile-for-removal", state["removal_request"], adapter=True)
    require(result["operation_id"] == state["removal_request"]["removal_operation_id"], "removal fence ID changed")
    require(result["closure_result"]["established_by"] != "legacy_unreserved", "managed removal lacks positive closure")
    if "removal_result" in state:
        require(state["removal_result"]["cache_ids"] == result["cache_ids"], "removal cache set changed")
    state["removal_result"] = result
    atomic_json(path, receipt)
    if result["cache_ids"] and begin:
        if "begin_removal" not in state:
            state["begin_removal"] = {"op": "begin_removal", "operation_id": storage_call("operation_id"),
                                      "cache_ids": result["cache_ids"]}
            atomic_json(path, receipt)
        try:
            removal = storage_rpc(registration, state["begin_removal"], path)
        except CompletionError as exc:
            if getattr(exc, 'storage_error', {}).get('code') != 'storage_not_found' or path_present(receipt['worktree']):
                raise
            state.pop('removal', None)
            state['removal_compacted'] = True
            atomic_json(path, receipt)
            return registration
        require(removal["operation_id"] == state["begin_removal"]["operation_id"]
                and sorted(e["cache_id"] for e in removal["entries"]) == sorted(result["cache_ids"]),
                "authority removal binding or cache set changed")
        require(not removal.get("finished_at") or not path_present(receipt["worktree"]),
                "finished removal path is present; refusing deletion")
        state["removal"] = removal
        atomic_json(path, receipt)
    return registration


def rejoin_flags(receipt):
    """An open rejoin is answered with another acceptance, so its resume names where that one is written."""
    if receipt.get('rejoin') and (receipt.get('acceptance') or {}).get('kind') == 'direct':
        return ['--acceptance', str(Path(receipt['worktree']) / '.devlyn/acceptance.json')]
    return []


def receipt_resume(action, path, receipt=None, *, flags=()):
    receipt = read_json(Path(path)) if receipt is None else receipt
    require(isinstance(receipt, dict) and isinstance(receipt.get('storage', {}), dict)
            and isinstance(receipt.get('storage', {}).get('request', {}), dict),
            f'invalid receipt operation binding: {path}; repair the retained receipt before resuming')
    operation = receipt.get('storage', {}).get('request', {}).get('operation_id')
    return shlex.join([sys.executable, str(Path(__file__).resolve()), action, '--receipt', str(path),
                       *(['--operation-id', operation] if operation else []), *(rejoin_flags(receipt) if action == 'complete' else []), *flags])


def storage_resume(path, *, for_removal=False):
    return receipt_resume('recover-storage', path, flags=['--for-removal'] if for_removal else [])


def allocation_replayable(receipt, path):
    if (receipt.get('status') == 'ABANDONED' or receipt.get('storage', {}).get('removal_finished')
            or 'removal_request' in receipt.get('storage', {})):
        error = CompletionError('allocation is terminal or fenced; resume owner removal: ' + storage_resume(path, for_removal=True))
        error.storage_error = {'receipt': str(path), 'resume': storage_resume(path, for_removal=True)}
        raise error


def storage_rpc(registration, request, path=None):
    module = shared("storage-client")
    try:
        return module["Client"](registration["control_directory"]).call(request)
    except module["StorageRefusal"] as exc:
        error = CompletionError(str(exc) + "; retain the receipt and replay the saved operation")
        error.storage_error = exc.result(receipt=str(path) if path else None, resume=storage_resume(path) if path else None)
        raise error from exc


def refuse_moved(receipt, path=None):
    if receipt['storage'].get('moved') or storage_call('moved_operation', receipt['storage']['decision']['registration']):
        path = Path(receipt['storage']['request']['external_receipt']) if path is None else path
        resume = receipt_resume('recover-storage', path, receipt)
        error = CompletionError('This task moved with Devlyn; release it and keep its files: ' + resume)
        error.storage_error = {'receipt': str(path), 'resume': resume}
        raise error


def release_moved(receipt, path, operation):
    state = receipt['storage']
    if 'moved' not in state:
        registration = storage_call('recovery_registration', receipt_path=str(path),
                                    resume=receipt_resume('recover-storage', path, receipt))
        registration = {**registration, 'helper_path': registration['retained_helper']['path']}
        storage_call('replay_retirement', registration, receipt_path=str(path))
        result = None
        if path_present(path.with_name('storage-allocation.json')):
            if 'removal_request' not in state:
                work = Path(receipt['worktree'])
                state['removal_request'] = {'adapter_protocol': 1,
                    'allocation_operation_id': state['request']['operation_id'], 'external_receipt': str(path),
                    'removal_operation_id': storage_call('operation_id'),
                    'worktree_identity': storage_call('persistent_identity', work) if path_present(work) else None}
                atomic_json(path, receipt)
            result = storage_call('call', registration, 'reconcile-for-removal', state['removal_request'], adapter=True)
            require(result['operation_id'] == state['removal_request']['removal_operation_id'], 'removal fence ID changed')
            require(result['closure_result']['established_by'] != 'legacy_unreserved', 'moved release lacks positive closure')
        state['moved'] = {'operation_id': operation, 'removal_result': result}
        atomic_json(path, receipt)
    root = Path(receipt['common_gitdir']) / 'devlyn-completion'
    moved = root / 'moved'
    moved.mkdir(exist_ok=True)
    require(moved.resolve() == moved and moved.is_dir(), 'moved receipt directory redirected; retain')
    destination = moved / (receipt['id'] + '.' + state['request']['operation_id'])
    if path.parent != destination:
        require(not path_present(destination), 'moved receipt destination already exists; retain both')
        path.parent.rename(destination)
    # Also retry the retired source barrier after a rename whose reply was lost.
    if path_present(root / 'retired'):
        storage_call('sync_directory', root / 'retired')
    storage_call('sync_directory', moved)
    storage_call('sync_directory', root)
    return {'status': 'STORAGE_MOVED', 'receipt': str(destination / 'receipt.json'), **state['moved']}


def recover_storage(args):
    path = resolve_receipt(Path(args.receipt).absolute(), operation_id=getattr(args, "operation_id", None))
    with locked_receipt(path, operation_id=getattr(args, "operation_id", None), resume=True, allow_moved=True) as receipt:
        args.operation_id = receipt.get("storage", {}).get("request", {}).get("operation_id")
        require(storage_call("managed_receipt", receipt), "receipt is not managed")
        operation = receipt['storage'].get('moved', {}).get('operation_id') or storage_call(
            'moved_operation', receipt['storage']['decision']['registration'])
        if operation:
            return release_moved(receipt, path, operation)
        if args.for_removal:
            accepted = receipt.get('acceptance') or receipt.get('pushed') or receipt.get('pr_number')
            if accepted and receipt.get('pr_number') and receipt.get('delivery') not in {'COMPLETE', 'CLOSED'}:
                pr = json.loads(gh(receipt, 'pr', 'view', str(receipt['pr_number']), '--json', PR_FIELDS))
                validate_pr(receipt, pr, allow_closed=True)
                if pr['state'] == 'CLOSED':
                    require(not pr.get('mergedAt') and not pr.get('mergeCommit'), 'closed PR has merge evidence; retain')
                    receipt.update(closed_pr=pr, delivery='CLOSED')
                    atomic_json(path, receipt)
            if accepted and receipt.get('delivery') in {'LOCAL_ONLY', 'FAILED', 'CLOSED'}:
                require(receipt.get('writers_released'), 'release writers before owner removal; resume complete --writers-stopped')
                verify_custody(receipt, path)
                normalize_failed_checkout(receipt)
                try:
                    cleanup_workspace(receipt, path, warnings=[])
                except WritersUnobservable as exc:
                    raise WritersUnobservable(manual_removal(receipt, path, exc)) from exc
                receipt.pop('workspace_cleanup', None)
                return completion_result(receipt, path, receipt['delivery'])
            if receipt['storage'].get('removal_finished') and (accepted or receipt.get('status') == 'ABANDONED'):
                path = retire_terminal(receipt, path)
                if receipt.get('status') == 'ABANDONED':
                    return {'status': 'ABANDONED', 'receipt': str(path)}
                return {'status': 'REMOVAL_RECONCILED', 'receipt': str(path), **receipt['storage'].get('removal_result', {}),
                        'resume': receipt_resume('complete', path, receipt)}
            if accepted:
                managed_removal_gate(receipt, path, registration=managed_registration(receipt, recovery=True), begin=False)
                return {'status': 'REMOVAL_RECONCILED', 'receipt': str(path), **receipt['storage']['removal_result'],
                        'resume': receipt_resume('complete', path, receipt)}
            try:
                return abandon_managed(receipt, path)
            except WritersUnobservable as exc:
                raise WritersUnobservable(manual_removal(receipt, path, exc)) from exc
        allocation_replayable(receipt, path)
        if receipt["allocation"] == "managed_pending":
            finish_managed_allocation(receipt, path)
        return allocation_result(receipt, path, [], [])


def finish_managed_removal(receipt, path, registration):
    state = receipt['storage']
    require(not path_present(receipt['worktree']), 'managed tree reappeared; retain')
    removal = state.get('removal')
    if removal and not removal.get('finished_at'):
        finished = storage_rpc(registration, {'op': 'finish_removal', 'removal_id': removal['removal_id']}, path)
        require(finished['removal_id'] == removal['removal_id']
                and reply_matches(finished['entries'], [{key: entry[key] for key in ('cache_id', 'generation')}
                                                          for entry in removal['entries']]) and finished.get('finished_at'),
                'authority removal completion missing or changed')
        state['removal_finish_result'] = finished
    path.with_name('tree-removal.json').unlink(missing_ok=True)
    storage_call('sync_directory', path.parent)
    state['removal_finished'] = True
    atomic_json(path, receipt)


def abandon_managed(receipt, path):
    """Terminal, fenced disposal of a never-published allocation; retain its audit receipt."""
    require(not receipt.get('acceptance') and not receipt.get('pushed') and not receipt.get('pr_number'),
            'accepted/published allocations must resume complete for removal')
    registration = managed_registration(receipt, recovery=True)
    work = Path(receipt['worktree'])
    state = receipt['storage']
    branch = 'refs/heads/' + receipt['branch']
    require(ref_sha(receipt, branch) in (None, receipt['baseline']), 'abandoned task branch changed; retain source')
    if state.get('removal_finished'):
        # FinishRemoval may have persisted before branch deletion/ABANDONED.
        # A surviving partial tree must still pass the original fenced checks.
        if path_present(work):
            require('removal_request' in state and 'tree_removal_digest' in state,
                    'finished abandonment tree lacks its original fence; retain')
            remove_managed_tree(receipt, path, registration=registration, abandonment=True)
    elif not path_present(path.with_name('storage-allocation.json')):
        require(not path_present(work) and str(work) not in registrations(receipt),
                'allocation without Rust receipt has a tree; retain and repair')
    else:
        if path_present(work):
            if not path_present(work / '.git') and 'tree_removal_digest' not in state:
                # Rust may have reserved/precreated an empty destination before
                # Git established its registration. Closure still precedes deletion.
                require(not any(work.iterdir()) and str(work) not in registrations(receipt),
                        'partial checkout without Git metadata contains unknown files; retain')
                if not shutil.rmtree.avoids_symlink_attacks:
                    raise WritersUnobservable('safe managed tree removal unsupported; retain')
                stopped_writers(work)
                managed_removal_gate(receipt, path, registration=registration)
                require(storage_call('persistent_identity', work) == state['removal_request']['worktree_identity'],
                        'abandoned root changed; retain')
                work.rmdir()
                storage_call('sync_directory', work.parent)
            else:
                if 'worktree_gitdir' not in receipt:
                    receipt['worktree_gitdir'] = git(work, 'rev-parse', '--absolute-git-dir')
                    receipt['worktree_identity'] = workspace_identity(work, Path(receipt['worktree_gitdir']))
                remove_managed_tree(receipt, path, registration=registration, abandonment=True)
        else:
            managed_removal_gate(receipt, path, registration=registration)
        if str(work) in registrations(receipt):
            remove_managed_registration(receipt)
        sync_surviving_directory(Path(receipt['common_gitdir']) / 'worktrees')
        sync_surviving_directory(work.parent)
        finish_managed_removal(receipt, path, registration)
    if state.get('removal_finished') and str(work) in registrations(receipt):
        remove_managed_registration(receipt)
        sync_surviving_directory(Path(receipt['common_gitdir']) / 'worktrees')
    if ref_sha(receipt, branch):
        require(all(row.get('branch') != branch for row in registrations(receipt).values()),
                'abandoned task branch is still checked out; retain')
        gref(receipt, 'update-ref', '-d', branch, receipt['baseline'])
    receipt['status'] = 'ABANDONED'
    state['removal_finished'] = True
    atomic_json(path, receipt)
    path = retire_terminal(receipt, path)
    return {'status': 'ABANDONED', 'receipt': str(path)}


def managed_terminal(receipt):
    return receipt.get('storage', {}).get('removal_finished') and (
        receipt.get('status') == 'ABANDONED' or receipt.get('delivery') in {'COMPLETE', 'LOCAL_ONLY', 'FAILED', 'CLOSED'})


def retained_modules(receipt):
    gitdir = receipt.get('worktree_gitdir')
    if not gitdir:
        common = receipt.get('common_gitdir')
        if not common:
            return
        # A lost allocation reply may leave only Git's retained registration.
        admins = Path(common) / 'worktrees'
        if not path_present(admins):
            return
        matches = [admin for admin in admins.iterdir() if
                   Path((admin / 'gitdir').read_text(encoding='utf-8').strip()) == Path(receipt['worktree']) / '.git']
        require(len(matches) <= 1, 'ambiguous worktree admin directories; retain')
        if not matches:
            return
        gitdir = str(matches[0])
    require(not path_present(Path(gitdir) / 'modules'),
            'retained populated submodules repositories block removal; preserve/publish their source and explicitly resolve '
            + str(Path(gitdir) / 'modules') + '; retain')


def refuse_submodules(receipt, work, gitlinks):
    retained_modules(receipt)
    require(not any(path_present(work / relative / '.git') for relative in gitlinks),
            'working tree contains populated submodules; preserve their source and explicitly resolve them; retain')


def remove_managed_registration(receipt):
    retained_modules(receipt)
    require(not path_present(receipt['worktree']), 'managed tree reappeared; retain registration')
    gref(receipt, 'worktree', 'remove', '--force', receipt['worktree'])


def retire_terminal(receipt, path):
    if not storage_call('managed_receipt', receipt):
        return path
    if not managed_terminal(receipt) or path.parent.parent.name == 'retired':
        return path
    require(not path_present(receipt['worktree']), 'terminal managed tree reappeared; retain')
    if receipt.get('status') == 'ABANDONED':
        require(ref_sha(receipt, 'refs/heads/' + receipt['branch']) is None,
                'abandoned branch remains; resume owner removal')
    retired = path.parent.parent / 'retired'
    retired.mkdir(exist_ok=True)
    require(retired.resolve() == retired and retired.is_dir(), 'retired receipt directory redirected; retain')
    destination = retired / (path.parent.name + '.' + receipt['storage']['request']['operation_id'])
    path.parent.rename(destination)
    storage_call('sync_directory', retired)
    storage_call('sync_directory', retired.parent)
    return destination / path.name


def sync_surviving_directory(path):
    while not path.exists():
        require(not path_present(path) and path.parent != path, "directory durability ancestry changed")
        path = path.parent
    storage_call("sync_directory", path)


def removal_file_record(path):
    # A leaf symlink is data, including a symlink to an external directory.
    if stat.S_ISLNK(path.lstat().st_mode):
        return {'type': 'symlink', 'target': os.readlink(path)}
    return {'type': 'file', **file_record(path)}


def removal_eligibility(receipt, path, *, abandonment, partial):
    work = Path(receipt['worktree'])
    pointer = work / '.git'
    if path_present(pointer):
        require(stat.S_ISREG(pointer.lstat().st_mode)
                and git(work, 'rev-parse', '--absolute-git-dir') == receipt['worktree_gitdir'],
                'managed Git pointer changed; retain')
    else:
        require(partial and not any(work.iterdir()), 'managed Git pointer missing before tree is empty; retain')
    require(same_workspace_identity(workspace_identity(work, Path(receipt['worktree_gitdir'])), receipt['worktree_identity']),
            'partial removal workspace/registration changed')
    row = registrations(receipt).get(str(work), {})
    require(row.get('branch') == 'refs/heads/' + receipt['branch'] and 'locked' not in row,
            'partial removal registration changed')
    argv = ['git', '--git-dir', receipt['worktree_gitdir'], '--work-tree', str(work)]
    baseline = receipt['baseline'] if abandonment else receipt['publish_sha']
    require(command([*argv, 'rev-parse', 'HEAD']) == baseline, 'removal HEAD changed; retain')
    known = {}
    for item in command([*argv, 'ls-tree', '-r', '-z', baseline]).split('\0'):
        if item:
            fields, relative = item.split('\t', 1)
            mode, kind, oid = fields.split()
            known[relative] = (mode, oid)
    indexed = {}
    for item in command([*argv, 'ls-files', '--stage', '-z']).split('\0'):
        if item:
            fields, relative = item.split('\t', 1)
            mode, oid, stage = fields.split()
            require(stage == '0' and known.get(relative) == (mode, oid), 'partial checkout index changed; retain: ' + relative)
            indexed[relative] = (mode, oid)
    require(abandonment or indexed == known, 'removal index changed; retain')
    refuse_submodules(receipt, work, [relative for relative, (mode, oid) in known.items() if mode == '160000'])
    # Git's own comparison applies eol/clean filters and gitlink semantics. A
    # private baseline index also handles an interrupted checkout's missing entries.
    with tempfile.TemporaryDirectory(prefix='.removal-index-', dir=path.parent) as temporary:
        env = {**os.environ, 'GIT_INDEX_FILE': str(Path(temporary) / 'index')}
        command([*argv, 'read-tree', baseline], env=env)
        changes = command([*argv, 'diff', '--no-renames', '--name-status', '-z', baseline, '--'], env=env).split('\0')
        require(all(changes[i] == 'D' and (partial or abandonment) for i in range(0, len(changes)-1, 2)),
                'partial removal source changed; retain')
    nested = command([*argv, 'ls-files', '--others', '--ignored', '--exclude-standard', '-z'])
    require(not any(name.endswith('/') for name in nested.split('\0')), 'managed tree contains a nested repository; retain')
    untracked = command([*argv, 'ls-files', '--others', '--exclude-standard', '-z'])
    # ls-files uses the real index, so a surviving baseline entry missing from
    # a partial-checkout index must not be mistaken for new source.
    others = [name for name in untracked.split('\0') if name and name not in known]
    if abandonment and not partial:
        require(all(name == '.devlyn/.gitignore' and (work / name).read_bytes() == b'*\n' for name in others),
                'partial checkout contains new source; retain')
    return {relative: removal_file_record(work / relative) for relative in others}


def remove_managed_tree(receipt, path, *, registration=None, abandonment=False):
    work = Path(receipt['worktree'])
    state = receipt['storage']
    # No irreversible admission before platform support and all first-pass vetoes.
    partial = 'tree_removal_digest' in state
    abandonment = abandonment or state.get('abandonment', False)
    if not partial and not abandonment:
        removable(receipt, work)
    if state.get('records_custody'):
        saved = state['records_custody']
        require(records_manifest(Path(saved['path'])) == saved['files'], 'retained task records changed; retain tree')
    files = removal_eligibility(receipt, path, abandonment=abandonment, partial=partial)
    sidecar = path.with_name('tree-removal.json')
    if partial:
        require(file_record(sidecar)['sha256'] == state['tree_removal_digest'], 'removal manifest changed; retain')
        expected = read_json(sidecar)
        require(all(relative in expected and record == expected[relative] for relative, record in files.items()),
                'partial removal file changed or new source; retain')
    else:
        expected = files
    stopped_writers(work)
    if not shutil.rmtree.avoids_symlink_attacks:
        raise WritersUnobservable('safe managed tree removal unsupported; retain')
    require(not any(mount.is_relative_to(work) for mount in scratch_mounts()), 'managed tree contains a mount; retain')
    if not partial:
        atomic_json(sidecar, files)
        state['tree_removal_digest'] = file_record(sidecar)['sha256']
        if abandonment:
            state['abandonment'] = True
        atomic_json(path, receipt)
    if not state.get('removal_finished'):
        managed_removal_gate(receipt, path, registration=registration)
    require(storage_call('persistent_identity', work) == state['removal_request']['worktree_identity'], 'managed tree identity changed')
    survivors = removal_eligibility(receipt, path, abandonment=abandonment, partial=True)
    require(all(relative in expected and record == expected[relative] for relative, record in survivors.items()),
            'partial removal file changed or new source; retain')
    stopped_writers(work)
    require(not any(mount.is_relative_to(work) for mount in scratch_mounts()), 'managed tree contains a mount; retain')
    fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(os.path.samestat(os.fstat(fd), work.lstat()), 'managed tree changed before removal; retain')
        empty_owned_tree(fd)
    finally:
        os.close(fd)
    require(storage_call('persistent_identity', work) == state['removal_request']['worktree_identity'], 'managed root replaced; retain')
    work.rmdir()
    require(not path_present(work), 'managed tree removal incomplete; retain receipt')
    storage_call('sync_directory', work.parent)


def empty_owned_tree(fd):
    device = os.fstat(fd).st_dev
    # Keep ignore rules while their children/siblings survive, and the worktree
    # pointer until the entire tree is empty. Symlink directories are leaves.
    for name in sorted(os.listdir(fd), key=lambda name: (name == '.git', name in ('.gitignore', '.gitattributes'), name)):
        before = os.stat(name, dir_fd=fd, follow_symlinks=False)
        require(before.st_dev == device, 'managed tree crosses a filesystem; retain')
        if stat.S_ISDIR(before.st_mode):
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                require(os.path.samestat(before, os.fstat(child)), 'managed directory changed before descent; retain')
                empty_owned_tree(child)
            finally:
                os.close(child)
            require(os.path.samestat(before, os.stat(name, dir_fd=fd, follow_symlinks=False)),
                    'managed directory changed before unlink; retain')
            os.rmdir(name, dir_fd=fd)
        else:
            os.unlink(name, dir_fd=fd)


def allocate(args, *, exclude_receipts=(), warnings=None):
    """Reconcile older tasks, except receipts the queue has identified as invalid."""
    warnings = [] if warnings is None else warnings
    work = Path(git(Path(args.repo).resolve(), "rev-parse", "--show-toplevel")).resolve()
    common = Path(git(work, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    key = hashlib.sha256(args.branch.encode()).hexdigest()[:24]
    path = common / "devlyn-completion" / key / "receipt.json"
    if path.exists() and storage_call("managed_receipt", read_json(path)):
        with locked_receipt(path) as saved:
            if saved.get('status') == 'ABANDONED' and saved.get('storage', {}).get('removal_finished'):
                retire_terminal(saved, path)
            else:
                allocation_replayable(saved, path)
                # A leftover operation never changes mode after unenrollment.
                # Refuse this key with its retained recovery, without gating others.
                managed_registration(saved)
                require(saved["task"] == args.task and saved["branch"] == args.branch
                        and saved["worktree"] == str(Path(args.worktree).resolve())
                        and saved["anchor"] == str(work) and saved["remote"] == args.remote,
                        "managed replay arguments changed; resume the original receipt")
                require((args.base is None or args.base == saved["base"])
                        and (args.repository is None or args.repository == saved["repository"]),
                        "managed replay repository/base changed")
                if args.from_receipt:
                    predecessor = saved.get("allocated_from", {}).get("receipt")
                    require(predecessor and Path(args.from_receipt).resolve() == common / "devlyn-completion" / predecessor / "receipt.json",
                            "managed replay predecessor changed")
                for supplied in (args.local_base, args.start):
                    require(supplied is None or supplied == saved["baseline"], "managed replay baseline changed")
                if saved["allocation"] == "managed_pending":
                    finish_managed_allocation(saved, path)
                return allocation_result(saved, path, [], warnings)
    decision = storage_call("operation_enrollment")

    require(args.task.strip(), "task identity is required")
    git(work, "check-ref-format", "refs/heads/" + args.branch)
    if args.base is not None:
        git(work, "check-ref-format", "refs/heads/" + args.base)
    require(args.branch != args.base and args.branch not in {"main", "master"}, "cannot own a base/default branch")
    require(re.fullmatch(r"[A-Za-z0-9_.-]+", args.remote), "unsafe remote name")
    receipt = {"task": args.task, "repository": args.repository, "remote": args.remote,
               "base": args.base, "branch": args.branch, "common_gitdir": str(common),
               "anchor": str(work), "linked": True, "allocation": "allocating"}
    require(not ref_sha(receipt, "refs/heads/"+args.branch), "existing branch cannot be adopted")
    local = local_baseline(receipt, args)
    if local:
        receipt["local_only"] = True  # Local work needs no remote: nothing is fetched or pushed.
    else:
        if args.repository is None:
            receipt["repository"] = repository_from_url(gref(receipt, "remote", "get-url", "--all", args.remote))
        policy(receipt, None)
        receipt["remote_url"] = remote_url(receipt)
        require("\n" not in receipt["remote_url"]["push"] and receipt["remote_url"]["push"] == receipt["remote_url"]["fetch"], "split/multiple remote URLs are unsupported")
        repo_policy(receipt, allocating=True)
    target = Path(args.worktree).resolve()  # A relative, `..` or symlinked (macOS /tmp) path names its real location.
    require(not target.exists() and all(not target.is_relative_to(p) and not p.is_relative_to(target) for p in map(Path, registrations(receipt))), "linked worktree must be an absent path disjoint from every registered worktree")
    receipt["worktree"] = str(target)
    if getattr(args, "keep_root", None) is not None:
        keep_root = Path(args.keep_root).resolve()
        require(target != keep_root and target.is_relative_to(keep_root), f"worktree must be below kept root: {keep_root}")
        receipt["keep_root"] = str(keep_root)
    key = hashlib.sha256(args.branch.encode()).hexdigest()[:24]
    directory = common / "devlyn-completion" / key
    path = directory / "receipt.json"
    reconciled = [] if local else reconcile(common, path, work, exclude_receipts=exclude_receipts, warnings=warnings)
    if decision["mode"] == "standalone":
        measured = target
        while not measured.exists():
            require(measured.parent != measured, f"no existing ancestor of {target} to measure free space")
            measured = measured.parent
        usage = shutil.disk_usage(measured)
        floor = max(10 * 1024**3, (usage.total + 49) // 50)
        require(usage.free >= floor,
                f"BLOCKED:disk {usage.free} bytes ({usage.free / 1024**3:.2f} GiB) free is below the "
                f"{floor} byte ({floor / 1024**3:.2f} GiB) floor on {measured}; free space "
                "(for example, run Devlyn disk cleanup or remove finished task worktrees' build output), then allocate again")
    receipt["baseline"] = local or exact_commit(receipt, args.start, "--start") or remote_base(receipt)
    receipt["id"] = key
    receipt["recovery_ref"] = "refs/devlyn/completed/" + key
    if decision["mode"] == "managed":
        receipt['mode'] = 'managed'
        operation = storage_call("operation_id")
        receipt['recovery_ref'] += '.' + operation
        receipt.update(allocation="managed_pending", storage={"decision": decision, "request": {
            "adapter_protocol": 1, "operation_id": operation, "control_directory": decision["registration"]["control_directory"],
            "repository": str(work), "baseline": receipt["baseline"], "branch": args.branch,
            "owner": {"repository": storage_call("persistent_identity", work), "allocation_id": operation, "receipt": str(path)},
            "external_receipt": str(path), "destination": {"state": "absent", "path": str(target)},
            "cache_policy": "cargo_worktree_v1"}})
    if decision["mode"] == "managed":
        directory.parent.mkdir(parents=True, exist_ok=True)
    allocation_lock = (shared("platform-support")["file_lock"](directory.with_suffix('.lock'), blocking=True)
                       if decision["mode"] == "managed" else contextlib.nullcontext())
    with allocation_lock:
        directory.mkdir(parents=True, exist_ok=False)
        scratch = directory / "scratch"
        scratch.mkdir()
        receipt["scratch_identity"] = workspace_identity(scratch, directory)
        # Persist prospective intent BEFORE checkout, under the receipt lock.
        atomic_json(path, receipt)
        if decision["mode"] == "managed":
            finish_managed_allocation(receipt, path)
            return allocation_result(receipt, path, reconciled, warnings)
    for root in worktree_roots(receipt)[1:]:
        try:
            prune_empty_parents(receipt, root, root, include_root=True)
        except (CompletionError, OSError) as exc:
            emit_warning(warnings, f"legacy root cleanup retained: {root}: {exc}; continuing")
    create_worktree_directory(receipt, target, directory, warnings)
    try:
        shared("platform-support")["mark_not_content_indexed"](target)
    except OSError as exc:
        warning = f"content indexing unchanged: {target}: could not set FILE_ATTRIBUTE_NOT_CONTENT_INDEXED: {exc}; continuing"
        emit_warning(warnings, warning)
    try:
        gref(receipt, "worktree", "add", "-b", args.branch, str(target), receipt["baseline"])
    except CompletionError as exc:
        raise CompletionError(f"{exc}; remove the empty directory {target} this allocation created; if branch {args.branch} exists, inspect it and delete it only if nothing else owns it; delete receipt directory {directory}, then allocate again") from exc
    try:
        ignore_task_records(target)
    except CompletionError as exc:
        raise CompletionError(f"{exc}; remove worktree {target} and branch {args.branch}, delete receipt directory {directory}, then allocate again") from exc
    receipt["worktree_gitdir"] = git(target, "rev-parse", "--absolute-git-dir")
    receipt["worktree_identity"] = workspace_identity(target, Path(receipt["worktree_gitdir"]))
    receipt["allocation"] = "owned"
    atomic_json(path, receipt)
    # Owned first: an interrupted warm-up leaves a usable allocation whose build starts cold.
    with locked_receipt(path) as owned:
        owned["build_dirs"] = shared("warm-build-dirs")["warm"](target, work, scratch)
        atomic_json(path, owned)
    return {"status": "ALLOCATED", "receipt": str(path), "worktree": str(target), "scratch": str(scratch),
            "build_dirs": owned["build_dirs"],
            "reconciled": reconciled, "warnings": warnings}


def exact_commit(receipt, value, flag):
    require(value is None or re.fullmatch(r"[0-9a-f]{40,64}", value) and ref_sha(receipt, value+"^{commit}") == value,
            f"{flag} must name an exact local commit")
    return value


def local_baseline(receipt, args):
    """A local loop starts from its recorded base commit or a receipt-bound accepted predecessor, never a fetch."""
    require(sum(map(bool, (args.local_base, args.from_receipt, args.start))) <= 1, "use one of --local-base, --from-receipt or --start")
    if args.from_receipt:
        with locked_receipt(Path(args.from_receipt).absolute(), blocking=False) as predecessor:
            require(predecessor["common_gitdir"] == receipt["common_gitdir"], "predecessor receipt belongs to another repository")
            require(predecessor.get("acceptance") and predecessor["acceptance"].get("verdict") != "FAILED", "predecessor has no accepted result")
            require(ref_sha(predecessor, predecessor["recovery_ref"]) == predecessor["publish_sha"], "predecessor recovery ref changed")
            gref(predecessor, "merge-base", "--is-ancestor", predecessor["source_sha"], predecessor["publish_sha"])
            receipt["allocated_from"] = {"receipt": predecessor["id"], "source_sha": predecessor["source_sha"]}
            return predecessor["source_sha"]
    return exact_commit(receipt, args.local_base, "--local-base")


def refuse_retired_pipeline(receipt, path, supplied, local, flags):
    """Refuse an unbound acceptance of an archived resolve run before anything is written: binding its archive
    needed the retired helpers. An unreadable acceptance is not classified here; binding reports it as before."""
    if receipt.get("acceptance") or not supplied:
        return
    acceptance_path = Path(supplied).absolute()
    try:
        acceptance = read_json(acceptance_path)
    except (CompletionError, OSError, ValueError):
        return
    if not isinstance(acceptance, dict) or acceptance.get("kind") != "pipeline":
        return
    command = shlex.join(["python3", "package/config/skills/_shared/task-complete.py", "complete", "--receipt", str(path),
                          "--acceptance", str(acceptance_path), *(["--local-only"] if local else []), *flags])
    raise CompletionError(
        "pipeline acceptance (an archived resolve run) was retired after devlyn-cli 4.1.0; nothing was changed. Finish the run "
        f"with that release: run `npm pack devlyn-cli@4.1.0`, extract the tarball, then run `{command}` there. "
        + ("That local-only completion ends as LOCAL_ONLY without binding the acceptance, as every 4.1.0 local-only completion did."
           if local else "That completion binds the pipeline acceptance before publishing; delivery of a receipt it binds then "
           "resumes with this helper."))


BINDING = ("acceptance", "acceptance_digest", "source_sha", "publish_sha", "files", "recovery_ref", "bound")


def binding_root(receipt, path):
    return path.parent / receipt.get("bound", "")


def bind_acceptance(receipt, path, supplied):
    work = Path(receipt["worktree"])
    held = receipt if receipt.get("acceptance") else None
    if held:
        changed = supplied and file_record(Path(supplied))["sha256"] != receipt["acceptance_digest"]
        require(not changed or receipt.get("rejoin"), "acceptance changed; resume with the original acceptance")
        if not changed:
            verify_files(binding_root(receipt, path) / "custody", receipt["files"])
            return
    require(supplied, "first completion requires explicit root acceptance")
    named = Path(supplied).absolute()
    acceptance_path = named.parent.resolve() / named.name  # Its directory's real path, as allocate names the worktree.
    require(acceptance_path.is_relative_to(work), "acceptance must be a regular file in its task checkout")
    safe_path(work, str(acceptance_path.relative_to(work)))
    acceptance = read_json(acceptance_path)
    require(acceptance.get("task") == receipt["task"], "acceptance belongs to another task")
    sha = acceptance.get("source_sha")
    require(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40,64}", sha), "acceptance must name an exact commit")
    require(gref(receipt, "rev-parse", sha+"^{commit}") == sha, "source is not a commit")
    gref(receipt, "merge-base", "--is-ancestor", receipt["baseline"], sha)
    if held:
        require(acceptance.get("kind") == held["acceptance"]["kind"] == "direct", "a rejoin takes another direct acceptance, with its checks, of a directly accepted task")
        inspect_workspace(dict(receipt, publish_sha=sha))
        for commit in (held["publish_sha"], receipt["rejoin"]["base"]):
            require(not gref(receipt, "rev-list", "-n", "1", commit, "^"+sha), f"{sha} does not hold {commit}: merge the rejoin's base into the task branch, never rewrite it, then check and accept that commit")
    # A failed loop result is never published, so its checkout stays as the executor left it (as in attach).
    failed = acceptance.get("kind") == "loop" and acceptance.get("verdict") == "FAILED"
    require(ref_sha(receipt, "refs/heads/"+receipt["branch"]) == sha and (failed or git(work, "rev-parse", "HEAD") == sha),
            "unverified source delta or changed task ref")
    paths = [str(acceptance_path.relative_to(work))]
    kind = acceptance.get("kind")
    if kind == "direct":
        checks = acceptance.get("checks")
        require(isinstance(checks, list) and checks, "direct acceptance must name actual root-accepted checks")
        for check in checks:
            require(isinstance(check.get("command"), str) and check["command"].strip(), "direct check must name its command")
            paths.append(check["evidence"])
    elif kind == "loop":
        require(acceptance.get("verdict") in {"ACCEPTED", "FAILED"}, "loop result verdict must be ACCEPTED or FAILED")
        evidence = acceptance.get("evidence")
        require(isinstance(evidence, list) and all(isinstance(p, str) for p in evidence), "loop result must list its evidence files")
        paths.extend(evidence)
    else:
        raise CompletionError("acceptance kind must be direct|loop")
    files = snapshot_files(work, paths)
    root, recovery_ref, renewed = path.parent, receipt["recovery_ref"], {}
    if held:
        # Beside the earlier binding, which stays whole: the one receipt write below replaces it.
        renewed = {"bound": "rejoined-" + sha, "earlier": {key: held.get(key, "") for key in BINDING}}
        root, recovery_ref = path.parent / renewed["bound"], recovery_ref.removesuffix("." + held["publish_sha"]) + "." + sha
        root.mkdir(exist_ok=True)
    destination = safe_path(root, "custody")
    if destination.exists():
        # An unbound copy is never authoritative; retain it like an orphan staging directory.
        require(destination.is_dir(), "custody is not a directory; retain and inspect")
        destination.rename(path.parent / (".custody-" + uuid.uuid4().hex))
    custody(work, destination, files)
    recovery = ref_sha(receipt, recovery_ref)
    if recovery != sha:
        # A bind that ended before its receipt left the ref at its own commit, which only a commit that holds it may take on.
        require(not recovery or not gref(receipt, "rev-list", "-n", "1", recovery, "^"+sha),
                f"recovery ref changed: it keeps {recovery}, which {sha} does not hold; merge that into the task branch, then check and accept the commit that holds both")
        gref(receipt, "update-ref", recovery_ref, sha, recovery or "0"*len(sha))
    receipt.pop("rejoin", None)
    receipt.update(renewed, recovery_ref=recovery_ref, acceptance=acceptance, acceptance_digest=file_record(acceptance_path)["sha256"], source_sha=sha, publish_sha=sha, files=files)
    if acceptance.get("verdict") == "FAILED":
        # Failed results keep custody and a recovery ref, but never become a frontier or a publishable product.
        receipt["product"] = "FAILED"
    atomic_json(path, receipt)


def queue_commit(receipt, work, queue, source):
    safe_path(work, queue["file"])
    commit = queue["commit"]
    require(gref(receipt, "rev-list", "--parents", "-n", "1", commit).split() == [commit, source], "queue commit must be directly atop verified source with one parent")
    require(gref(receipt, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", commit).strip("\0") == queue["file"], "queue commit must change exactly the declared queue file")


def accept(args):
    """Bind a result's source and evidence custody before terminal metadata or any delivery decision."""
    path = resolve_receipt(Path(args.receipt).absolute())
    with locked_receipt(path) as receipt:
        refuse_retired_pipeline(receipt, path, args.acceptance, receipt.get("local_only"), [])
        bind_acceptance(receipt, path, args.acceptance)
        return {"status": "FAILED" if receipt["acceptance"].get("verdict") == "FAILED" else "ACCEPTED", "receipt": str(path),
                "source_sha": receipt["source_sha"], "recovery_ref": receipt["recovery_ref"]}


def attach(args):
    """Attach the queue-only terminal commit to an already bound result; the recovery ref moves with it."""
    path = resolve_receipt(Path(args.receipt).absolute())
    queue = {"commit": args.commit, "file": args.file}
    with locked_receipt(path) as receipt:
        require(receipt.get("acceptance"), "bind the result before attaching its terminal commit")
        if receipt.get("queue") != queue:
            require(not receipt.get("queue"), "a different terminal commit is already attached")
            work = Path(receipt["worktree"])
            queue_commit(receipt, work, queue, receipt["source_sha"])
            # A failed result is never published, so its checkout stays as left; a publishable one must be checked out.
            require(ref_sha(receipt, "refs/heads/"+receipt["branch"]) == args.commit
                    and (receipt["acceptance"].get("verdict") == "FAILED" or git(work, "rev-parse", "HEAD") == args.commit),
                    "task ref and HEAD must be the terminal commit")
            recovery = ref_sha(receipt, receipt["recovery_ref"])
            require(recovery in {receipt["source_sha"], args.commit}, "recovery ref changed")
            if recovery != args.commit:
                gref(receipt, "update-ref", receipt["recovery_ref"], args.commit, receipt["source_sha"])
            receipt.update(queue=queue, publish_sha=args.commit)
            atomic_json(path, receipt)
        return {"status": "ATTACHED", "receipt": str(path), "source_sha": receipt["source_sha"], "terminal_sha": args.commit}


PR_FIELDS = "number,url,headRefName,baseRefName,headRefOid,headRepository,headRepositoryOwner,isCrossRepository,state,mergedAt,mergeCommit,autoMergeRequest"


def gh(receipt, *args):
    return command(["gh", *args, "--repo", "github.com/"+receipt["repository"]])


def repository_info(repository):
    info = json.loads(command(["gh", "repo", "view", "github.com/"+repository, "--json", "nameWithOwner,url,defaultBranchRef,mergeCommitAllowed"]))
    require(info["nameWithOwner"].lower() == repository.lower() and info["url"].lower() == "https://github.com/"+repository.lower(), "GitHub repository identity changed")
    return info


def repo_policy(receipt, *, allocating=False):
    info = repository_info(receipt["repository"])
    default = info["defaultBranchRef"]["name"]
    if allocating:
        if receipt["base"] is None:
            gref(receipt, "check-ref-format", "refs/heads/" + default)
            receipt["base"] = default
        require(receipt["branch"] != receipt["base"], "cannot own a base/default branch")
    require(default == receipt["base"] and receipt["branch"] != default,
            f"base {receipt['base']!r} differs from default branch {default!r}; the helper delivers only to the default branch; use a local allocation with --local-base for other bases"
            if allocating else "base/default branch changed; retain resources")
    return info


def remote_base(receipt):
    # Never write FETCH_HEAD: a concurrent `git pull` in the anchor would merge ours.
    tracking = "refs/remotes/" + receipt["remote"] + "/" + receipt["base"]
    for attempt in range(5):
        try:
            command(["git", "--git-dir", receipt["common_gitdir"], "fetch", "--no-tags", "--no-write-fetch-head", receipt["remote"],
                     "+refs/heads/" + receipt["base"] + ":" + tracking], env={**os.environ, "LC_ALL": "C"})
            break
        except CompletionError as error:
            # Of two processes fetching at once, Git fails the one that finds the ref moved or held by the other.
            if attempt == 4 or not re.search("incorrect old value|cannot lock ref", str(error)):
                raise
            time.sleep(attempt / 2)
    return gref(receipt, "rev-parse", "--verify", tracking)


def remote_head(receipt, branch):
    rows = gref(receipt, "ls-remote", "--heads", receipt["remote"], "refs/heads/"+branch).splitlines()
    require(len(rows) <= 1, "ambiguous remote ref")
    return rows[0].split()[0] if rows else None


def examine(receipt, base):
    """What the task's worker owes before the accepted commit and this base may be joined, if anything: Git cannot join
    them, or both changed a file and nobody checked that join. Only a directly accepted task has a worker for the latter."""
    sha, bring_in = receipt["publish_sha"], shared("bring-in")
    git = bring_in["Git"](receipt["common_gitdir"])
    try:
        both = bring_in["changed_on_both"](git, sha, base) if receipt["acceptance"]["kind"] == "direct" else set()
        able = bring_in["parse_git_version"](git.text("--version")) >= (2, 38)
        tree, paths = bring_in["joined_tree"](git, base, sha) if able else (None, [])
    except bring_in["Refused"] as error:
        raise CompletionError(f"cannot join {sha} to {base}: {error}") from error
    conflict = tree is None and (able or bool(both))  # A Git that cannot join them cannot rule a conflict out either.
    # Where one side has a file and the other a directory, Git names the file after the commit it came from.
    files = sorted(both | {name.removesuffix("~" + base).removesuffix("~" + sha) for name in paths})
    return {"base": base, "files": files, "conflict": conflict} if files or conflict else None


def validate_pr(receipt, pr, *, allow_closed=False):
    earlier = receipt.get("earlier") or {}
    if pr["state"] == "MERGED":
        receipt.pop("rejoin", None)  # Delivered: no other acceptance replaces this one.
    if pr["state"] == "MERGED" and pr["headRefOid"] == earlier.get("publish_sha"):
        # Merged as it was before its rejoin: that binding is the delivered one.
        receipt["not_accepted"] = receipt["publish_sha"] + ": the PR was merged without it; deliver it as a new change"
        receipt.update(receipt.pop("earlier"))
    owner, name = receipt["repository"].split("/")
    require(pr["url"].lower() == f"https://github.com/{receipt['repository']}/pull/{pr['number']}".lower(), "PR repository mismatch")
    require(pr["headRefName"] == receipt["branch"] and pr["baseRefName"] == receipt["base"]
            and pr["headRefOid"] in {receipt["publish_sha"], earlier.get("publish_sha")}, "PR head/base/commit changed")
    require(not pr["isCrossRepository"] and pr["headRepository"]["name"].lower() == name.lower() and pr["headRepositoryOwner"]["login"].lower() == owner.lower(), "PR head repository differs")
    require(pr["state"] in ({"OPEN", "MERGED", "CLOSED"} if allow_closed else {"OPEN", "MERGED"}),
            "PR is closed without merge; retain task")


def workspace_identity(work, gitdir):
    return [[info.st_dev, info.st_ino] for info in (work.stat(), gitdir.stat())]


def same_workspace_identity(current, recorded):
    # Device numbers change across restarts: compare inodes and whether the pair shares a filesystem.
    def shape(identity):
        (first_dev, first_ino), (second_dev, second_ino) = identity
        return first_ino, second_ino, first_dev == second_dev
    return shape(current) == shape(recorded)


def inspect_workspace(receipt, *, clean=True):
    work = Path(receipt["worktree"])
    row = registrations(receipt).get(str(work))
    require(row and "locked" not in row and "prunable" not in row and "detached" not in row, "worktree missing, detached or locked; retain and inspect registration")
    expected = "refs/heads/" + receipt["branch"]
    require(row.get("branch") == expected, "foreign worktree branch; retain workspace")
    require(git(work, "rev-parse", "--absolute-git-dir") == receipt["worktree_gitdir"] and str(Path(git(work, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()) == receipt["common_gitdir"], "worktree Gitdir ownership changed")
    require(same_workspace_identity(workspace_identity(work, Path(receipt["worktree_gitdir"])), receipt["worktree_identity"]), "worktree/registration was replaced; receipt no longer owns it")
    require(git(work, "rev-parse", "HEAD") == receipt.get("publish_sha", receipt["baseline"]), "task HEAD changed")
    if clean:
        require(not git(work, "status", "--porcelain", "--untracked-files=all"), "dirty/untracked workspace; retain files and commit only accepted scope")


def normalize_failed_checkout(receipt):
    """The drain attaches its terminal commit without checking it out on FAILED."""
    work = Path(receipt['worktree'])
    if (receipt.get('delivery') != 'FAILED' or not receipt.get('queue') or not path_present(work)
            or receipt.get('storage', {}).get('tree_removal_digest')
            or not git(work, 'status', '--porcelain', '--untracked-files=all')):
        return
    inspect_workspace(receipt, clean=False)
    source, publish = receipt['source_sha'], receipt['publish_sha']
    require(receipt['queue']['commit'] == publish
            and not git(work, 'diff', '--cached', '--name-only', source, '--')
            and not git(work, 'diff', '--name-only', '--')
            and not git(work, 'ls-files', '--others', '--exclude-standard'),
            'dirty FAILED checkout differs from the exact drain source; retain')
    git(work, 'read-tree', '-m', '-u', source, publish)


def manual_removal(receipt, path, reason):
    return (str(reason) + '; stop all writers and remove the task checkout by hand: ' + receipt['worktree']
            + '; keep the task branch and receipt, then resume '
            + receipt_resume('recover-storage', path, receipt, flags=['--for-removal']))


def outside(work):
    require(not Path.cwd().resolve().is_relative_to(work), "caller cwd is inside removable worktree; yield it and resume from outside")
    require(not Path(__file__).resolve().is_relative_to(work), "invoke the installed helper outside the removable worktree so resume remains available")


def removable(receipt, work):
    inspect_workspace(receipt)
    verify_files(work, receipt["files"])
    # Git lists a nested repository or worktree under an ignored path as `dir/`;
    # native removal would delete it with its uncommitted work.
    nested = [p for p in git(work, "ls-files", "--others", "--ignored", "--exclude-standard", "-z").split("\0") if p.endswith("/")]
    require(not nested, "nested repository or worktree inside the task tree: " + ", ".join(nested) + "; retain")
    if storage_call('managed_receipt', receipt):
        return
    if sys.platform == "win32":
        outside(work)  # The move that starts the removal is the writer check there (move_aside).
    else:
        stopped_writers(work)


def linux_process_status(process):
    # One opened status file is bound to that process, not a reused PID.
    # A zombie leader can still have living sibling threads.
    try:
        return dict(line.split(":", 1) for line in (process / "status").read_text(encoding="utf-8").splitlines() if ":" in line)
    except (FileNotFoundError, ProcessLookupError):
        raise
    except (OSError, UnicodeError) as exc:
        raise WritersUnobservable("unknown process status; retain tree until writer cessation can be established") from exc


def darwin_executable(pid):
    # The real executable (ps prints argv[0]); only names a retention reason.
    with contextlib.suppress(OSError):
        proc_pidpath = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath
        proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        proc_pidpath.restype = ctypes.c_int
        buffer = ctypes.create_string_buffer(4096)  # PROC_PIDPATHINFO_MAXSIZE
        if proc_pidpath(pid, buffer, ctypes.sizeof(buffer)) > 0:
            return os.fsdecode(buffer.value)
    return None


def stopped_writers(work):
    outside(work)
    # The owner assertion covers its actual children; an OS observation catches
    # other currently open files/cwds, not future writers or a universal lease.
    if sys.platform == "darwin":
        result = subprocess.run(["lsof", "-Fpn", "+D", str(work)], capture_output=True, text=True, encoding="utf-8")
        if result.returncode not in {0, 1} or result.stderr.strip():
            raise WritersUnobservable("writer observation unavailable; retain tree and inspect writers")
        pid = None
        for line in result.stdout.split("\n"):
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n") and pid != os.getpid():
                executable = darwin_executable(pid)
                if (executable is not None
                        and executable.startswith("/System/Library/Frameworks/Virtualization.framework/")
                        and executable.endswith("/com.apple.Virtualization.VirtualMachine")):
                    raise WriterActive(
                        f"active process {pid} is a virtual machine (Docker Desktop or another Virtualization.framework VM) "
                        "and holds task files, as it can after a bind mount until restarted; "
                        "stop containers using them and restart the VM's app before resume")
                raise WriterActive(f"active process {pid} uses task files; stop/yield actual writers before resume")
    elif sys.platform.startswith("linux"):
        for process in Path("/proc").iterdir():
            if not process.name.isdigit() or int(process.name) == os.getpid():
                continue
            try:
                links = [process / "cwd", *(process / "fd").iterdir()]
                for link in links:
                    try:
                        target = Path(os.readlink(link))
                    except FileNotFoundError:
                        if link == process / "cwd" and linux_process_status(process).get("Threads", "").strip() != "1":
                            raise WritersUnobservable("unknown process thread access; retain tree until writer cessation can be established")
                        continue
                    if target.is_absolute() and target.is_relative_to(work):
                        raise WriterActive(f"active process {process.name} uses task files; stop/yield it before resume")
            except (FileNotFoundError, ProcessLookupError):
                continue  # Process exited during observation.
            except PermissionError as exc:
                reason = "unknown process access; retain tree until writer cessation can be established"
                try:
                    status = linux_process_status(process)
                except (FileNotFoundError, ProcessLookupError) as error:
                    raise WritersUnobservable(reason) from error
                if status.get("State", "").strip() == "Z (zombie)" and status.get("Threads", "").strip() == "1":
                    continue
                raise WritersUnobservable(reason) from exc
    else:
        raise WritersUnobservable("writer observation unsupported on this platform; retain workspace")


def scratch_mounts():
    if sys.platform.startswith("linux"):
        rows = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
        paths = []
        for line in rows:
            fields = line.split()
            require(len(fields) >= 6, "cannot parse mount table; retain scratch")
            paths.append(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4]))
    elif sys.platform == "darwin":
        paths = []
        for line in command(["mount"]).splitlines():
            description, separator, options = line.rpartition(" (")
            candidates = [description[match.end():] for match in re.finditer(" on ", description)]
            require(separator and options.endswith(")") and candidates, "cannot parse mount table; retain scratch")
            # Darwin prints literal paths. Consider every possible separator so
            # ' on ' in a device or directory name can only cause retention.
            paths.extend(candidates)
    else:
        raise CompletionError("mount observation unsupported; retain scratch")
    return [Path(value).resolve() for value in paths]


def raise_walk_error(error):
    raise error


def records_manifest(root):
    require(root == root.resolve() and root.is_dir(), f"records root must be a nonsymlink directory; repair and resume: {root}")
    devlyn = safe_path(root, ".devlyn")
    if not devlyn.exists():
        return {}
    require(devlyn.is_dir(), f".devlyn records must be a directory; repair and resume: {devlyn}")
    paths = [str((Path(directory) / name).relative_to(root))
             for directory, dirs, files in os.walk(devlyn, onerror=raise_walk_error)
             for name in files + [name for name in dirs if (Path(directory) / name).is_symlink()]]
    return snapshot_files(root, paths) if paths else {}


def clean_scratch(receipt, path, writers_stopped):
    """Empty the owned build directory; keep its identity across resume/reuse."""
    if path.parent.parent.name == 'retired' and receipt.get('scratch_cleanup', {}).get('status') == 'CLEAN':
        return receipt['scratch_cleanup']
    scratch = path.parent / "scratch"
    if "scratch_identity" not in receipt:
        return {"status": "NOT_OWNED"}
    require(writers_stopped, "stop/yield scratch writers, then use --writers-stopped")
    require(scratch == scratch.resolve() and scratch.is_dir(), "owned scratch missing or redirected; retain and inspect")
    identity = workspace_identity(scratch, path.parent)
    require(same_workspace_identity(identity, receipt["scratch_identity"]), "scratch directory was replaced; retain")
    if sys.platform == "win32" and not any(scratch.iterdir()):  # Nothing to delete, so nothing the refusals below guard.
        receipt["scratch_cleanup"] = {"status": "CLEAN", "logical_bytes_removed": 0}
        atomic_json(path, receipt)
        return receipt["scratch_cleanup"]
    require(shutil.rmtree.avoids_symlink_attacks, "safe scratch removal unsupported on this platform; retain")
    require(not any(mount.is_relative_to(scratch) for mount in scratch_mounts()), "scratch contains a mounted filesystem; retain")
    stopped_writers(scratch)
    if storage_call("managed_receipt", receipt):
        closure = receipt.get("storage", {}).get("result", {}).get("closure_result")
        storage_call("validate_closure", closure, adapter=True)
        require(closure["established_by"] != "legacy_unreserved", "scratch cleanup lacks positive closure")
    size = 0
    for directory, dirs, files in os.walk(scratch, followlinks=False, onerror=raise_walk_error):
        require(not any(name.casefold() == ".git" for name in dirs + files), "scratch contains Git recovery data; move it to retained custody before cleanup")
        for name in dirs + files:
            item = Path(directory) / name
            info = item.lstat()
            # During this cleanup, device numbers must stay exact, including every child's device.
            require(info.st_dev == identity[0][0], "scratch contains a mounted filesystem; retain")
            size += info.st_size if stat.S_ISREG(info.st_mode) else 0
    stopped_writers(scratch)
    require(workspace_identity(scratch, path.parent) == identity, "scratch changed before removal; retain")
    require(not any(mount.is_relative_to(scratch) for mount in scratch_mounts()), "scratch mount appeared before removal; retain")
    for item in scratch.iterdir():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()
    require(workspace_identity(scratch, path.parent) == identity and not any(scratch.iterdir()), "scratch changed during cleanup; retain and inspect")
    result = {"status": "CLEAN", "logical_bytes_removed": size}
    receipt["scratch_cleanup"] = result
    atomic_json(path, receipt)
    return result


def clean_scratch_command(args):
    path = resolve_receipt(Path(args.receipt).absolute(), operation_id=getattr(args, 'operation_id', None))
    with locked_receipt(path, operation_id=getattr(args, 'operation_id', None), resume=True) as receipt:
        args.operation_id = receipt.get('storage', {}).get('request', {}).get('operation_id')
        result = clean_scratch(receipt, path, args.writers_stopped)
        path = retire_terminal(receipt, path)
        return {"status": "SCRATCH_CLEAN" if result["status"] == "CLEAN" else "SCRATCH_NOT_OWNED",
                "receipt": str(path), "scratch_cleanup": result, "product_verdict_unchanged": True}


def verify_custody(receipt, path):
    require(ref_sha(receipt, receipt['recovery_ref']) == receipt['publish_sha'],
            'recovery reachability changed; retain resources')
    root = binding_root(receipt, path)
    verify_files(root / 'custody', receipt['files'])
    require(read_json(root / 'manifest.json') == receipt['files'], 'custody manifest changed')


def preserve_records(receipt, path, work):
    records = records_manifest(work)
    if records:
        destination = path.parent / "records"
        if os.path.lexists(destination) and records_manifest(destination) != records:
            digest = hashlib.sha256(json.dumps(records, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]
            destination = path.parent / ("records." + digest)
        if not os.path.lexists(destination):
            with tempfile.TemporaryDirectory(prefix=".records-", dir=path.parent) as temporary:
                shutil.copytree(safe_path(work, ".devlyn"), Path(temporary) / ".devlyn", symlinks=True)
                require(records_manifest(Path(temporary)) == records, ".devlyn changed while it was copied; stop its writer and resume")
                Path(temporary).rename(destination)
        require(records_manifest(destination) == records, f"records copy mismatch; repair and resume: {destination}")
        if storage_call("managed_receipt", receipt):
            receipt["storage"]["records_custody"] = {"path": str(destination), "files": records}
            atomic_json(path, receipt)
    return records


def aside(work):
    return work.with_name(work.name + ".devlyn-removing")


@contextlib.contextmanager
def long_paths():
    # The move lengthens every path in the tree; Git for Windows reads and deletes past MAX_PATH only with long paths.
    # Every Git child started in the span inherits it, after the entries the environment already has (Git 2.31).
    count = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
    names = ("GIT_CONFIG_COUNT", f"GIT_CONFIG_KEY_{count}", f"GIT_CONFIG_VALUE_{count}")
    saved = {name: os.environ.get(name) for name in names}
    os.environ.update(zip(names, (str(count + 1), "core.longpaths", "true")))
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def move_aside(work):
    # Windows refuses to rename a folder while a process holds a handle in it or below it. The Windows error stays in
    # the message: a refusal can also be an access denied for another reason.
    try:
        os.rename(work, aside(work))
    except PermissionError as exc:
        raise WriterActive(f"a program still uses {work} ({exc}); close it, then resume") from exc
    except OSError as exc:
        raise WritersUnobservable(f"cannot move {work} aside to remove it ({exc}); retain") from exc


def remove_by_moving(receipt, work):
    """The Windows removal of a merged or on-base tree: its move is the writer check and is never undone."""
    moved = aside(work)
    # Git's unforced removal would refuse these after the move, so they are refused while the tree is in place.
    refuse_submodules(receipt, work, [item.split("\t", 1)[1] for item in
                                      gref(receipt, "ls-tree", "-r", "-z", receipt["publish_sha"]).split("\0")
                                      if item.startswith("160000 ")])
    require(not path_present(moved) and all(not moved.is_relative_to(p) and not p.is_relative_to(moved)
                                             for p in map(Path, registrations(receipt))),
            f"{moved} exists or overlaps a registered worktree; leave it, keep {work}, inspect both, then resume")
    version = re.match(r"git version (\d+)\.(\d+)", command(["git", "--version"]))
    if not version or (int(version[1]), int(version[2])) < (2, 31):
        raise WritersUnobservable("removing a task checkout on Windows needs Git 2.31 or later; update Git, then resume")
    move_aside(work)
    with long_paths():
        gref(receipt, "worktree", "repair", str(moved))
        gref(receipt, "worktree", "remove", str(moved))


@long_paths()
def remove_moved(receipt, path, work, anchor):
    """Finish a Windows removal interrupted after its move, forward only, rechecking the moved tree."""
    require(receipt.get("writers_released"), "wait actual children, stop/yield known writers, then resume with --writers-stopped")
    moved = aside(work)
    foreign = f"{moved} cannot be verified as the task checkout moved from {work}; leave both, inspect them, then resume"
    pointer = moved / ".git"
    require(path_present(pointer) and stat.S_ISREG(pointer.lstat().st_mode), foreign)
    kind, _, value = pointer.read_text(encoding="utf-8").partition(":")
    gitdir = Path(os.path.normpath(moved / value.strip()))
    require(kind == "gitdir" and gitdir == Path(receipt["worktree_gitdir"]), foreign)
    # A prune, or a Git removal that failed part way, deletes the registration that Git needs to remove the tree. Only
    # the folder's own inode, which a rename keeps, then tells the checkout from another folder naming that Gitdir.
    if not path_present(gitdir):
        require(moved.stat().st_ino == receipt["worktree_identity"][0][1], foreign)
        raise CompletionError(f"{moved} is the task checkout moved from {work}, but its Git registration is gone; "
                              "inspect it and remove it by hand, then resume")
    require(gitdir.is_dir() and same_workspace_identity(workspace_identity(moved, gitdir), receipt["worktree_identity"]), foreign)
    # Until the repair, Git may list the tree at its original path only, never another registration at the moved one.
    row = registrations(receipt).get(str(moved.resolve()))
    require(row is None or row.get("branch") == "refs/heads/" + receipt["branch"], foreign)
    verify_files(moved, receipt["files"])
    records = preserve_records(receipt, path, moved)
    outside(moved)
    require(anchor is None or not (os.path.samefile(moved, anchor) if os.path.exists(anchor) else moved == anchor),
            "cannot clean the current allocation's anchor checkout: " + str(anchor))
    gref(receipt, "worktree", "repair", str(moved))
    removable(dict(receipt, worktree=str(moved)), moved)
    require(records_manifest(moved) == records, ".devlyn changed after it was copied; stop its writer and resume")
    gref(receipt, "worktree", "remove", str(moved))


def cleanup_workspace(receipt, path, *, warnings, anchor=None):
    sha = receipt["publish_sha"]
    branch_ref = "refs/heads/" + receipt["branch"]
    work = Path(receipt["worktree"])
    local = ref_sha(receipt, branch_ref)
    require(local in {None, sha}, "local task ref changed; retain")
    removal_finished = receipt.get('storage', {}).get('removal_finished', False)
    if removal_finished:
        require(not path_present(work), 'finished managed removal path reappeared; retain')
    if receipt["linked"] and not removal_finished:
        present = path_present(work) if storage_call("managed_receipt", receipt) else work.exists()
        if present:
            require(receipt.get("writers_released"), "wait actual children, stop/yield known writers, then resume with --writers-stopped")
            require(work != Path(receipt["anchor"]) and work != Path(receipt["common_gitdir"]).parent, "cannot remove retained/main checkout")
            partial = storage_call("managed_receipt", receipt) and "tree_removal_digest" in receipt["storage"]
            if not partial:
                removable(receipt, work)
            records = {} if partial else preserve_records(receipt, path, work)
            if not partial:
                removable(receipt, work)
                require(records_manifest(work) == records, ".devlyn changed after it was copied; stop its writer and resume")
            if storage_call("managed_receipt", receipt):
                remove_managed_tree(receipt, path, registration=managed_registration(receipt, recovery=True))
                if str(work) in registrations(receipt):
                    remove_managed_registration(receipt)
                sync_surviving_directory(Path(receipt["common_gitdir"]) / "worktrees")
            elif sys.platform == "win32":
                remove_by_moving(receipt, work)
            else:
                gref(receipt, "worktree", "remove", str(work))
        else:
            if storage_call("managed_receipt", receipt):
                managed_removal_gate(receipt, path, registration=managed_registration(receipt, recovery=True))
                if str(work) in registrations(receipt):
                    remove_managed_registration(receipt)
                sync_surviving_directory(work.parent)
                sync_surviving_directory(Path(receipt["common_gitdir"]) / "worktrees")
            else:
                if sys.platform == "win32" and path_present(aside(work)):
                    remove_moved(receipt, path, work, anchor)
                require(str(work) not in registrations(receipt), "missing worktree is still registered; retain")
        if storage_call("managed_receipt", receipt):
            finish_managed_removal(receipt, path, managed_registration(receipt, recovery=True))
        try:
            prune_named_parents(receipt)
        except (CompletionError, OSError) as exc:
            emit_warning(warnings, f"parent cleanup retained: {work.parent}: {exc}; continuing")
    if storage_call('managed_receipt', receipt) and receipt.get('storage', {}).get('removal_finished'):
        if str(work) in registrations(receipt):
            remove_managed_registration(receipt)
            sync_surviving_directory(Path(receipt['common_gitdir']) / 'worktrees')


def verify_delivery(receipt, path, pr):
    """Evidence that the accepted source is delivered, checked before anything is removed."""
    if pr is not None:
        require(pr["state"] == "MERGED" and pr.get("mergedAt") and pr.get("mergeCommit", {}).get("oid"), "actual matching merge evidence is required")
    sha = receipt["publish_sha"]
    # The recovery ref keeps the accepted commit reachable, so squash and
    # rebase merges need only the merge commit on base.
    verify_custody(receipt, path)
    gref(receipt, "merge-base", "--is-ancestor", pr["mergeCommit"]["oid"] if pr else sha, remote_base(receipt))
    gref(receipt, "merge-base", "--is-ancestor", receipt["source_sha"], sha)
    # The base was fetched through the remote's name, so that name must still bind the receipt's repository.
    require(remote_url(receipt) == receipt["remote_url"], "remote changed during the delivery checks; retain resources")
    if pr and (receipt.get("acceptance") or {}).get("kind") == "direct" and policy(receipt, receipt.get("mode_override")) == "auto":
        # GitHub joined the task to the base as it was by then, which can be another one than complete examined.
        unchecked = examine(receipt, gref(receipt, "rev-parse", pr["mergeCommit"]["oid"] + "^1"))
        if unchecked:
            receipt["landed_on"] = {"base": unchecked["base"], "files": unchecked["files"]}
            atomic_json(path, receipt)


def remove_delivered(receipt, path, *, warnings=None, anchor=None):
    warnings = [] if warnings is None else warnings
    sha = receipt["publish_sha"]
    branch_ref = "refs/heads/" + receipt["branch"]
    cleanup_workspace(receipt, path, warnings=warnings, anchor=anchor)
    checked_out = [p for p, row in registrations(receipt).items() if row.get("branch") == branch_ref]
    require(not checked_out, "task branch is still checked out at " + ", ".join(checked_out) + "; switch it off the task branch before cleanup")
    # Check ownership/ref identity once more immediately before each deletion.
    repo_policy(receipt)
    require(remote_url(receipt) == receipt["remote_url"], "remote changed before deletion")
    remote = remote_head(receipt, receipt["branch"])
    require(remote in {None, sha}, "remote branch changed after merge; retain ref")
    if remote == sha:
        # Deletion with an exact lease is the remote compare-and-delete primitive;
        # product publication above never uses force or a lease.
        gref(receipt, "push", f"--force-with-lease={branch_ref}:{sha}", receipt["remote"], ":"+branch_ref)
    if ref_sha(receipt, branch_ref) is not None:
        require(all(row.get("branch") != branch_ref for row in registrations(receipt).values()), "task branch became checked out; retain ref")
        gref(receipt, "update-ref", "-d", branch_ref, sha)
    receipt.pop("workspace_cleanup", None)
    receipt["status"] = "COMPLETE"
    atomic_json(path, receipt)


def cleanup(receipt, path, pr, *, warnings=None, anchor=None):
    verify_delivery(receipt, path, pr)
    remove_delivered(receipt, path, warnings=warnings, anchor=anchor)


def resolve_receipt(path, *, operation_id=None):
    """Resolve a lost retirement reply without guessing between operations."""
    require(path.name == 'receipt.json' and path == path.resolve(), 'receipt locator must be nonsymlink and absolute')
    if path_present(path):
        if operation_id is None or read_json(path).get('storage', {}).get('request', {}).get('operation_id') == operation_id:
            return path
        require(path.parent.parent.name == 'devlyn-completion', 'receipt operation ID differs from saved resume')
    kinds = ('retired', 'moved')
    if path.parent.parent.name == 'retired' and path.parent.parent.parent.name == 'devlyn-completion':
        key, separator, archived_operation = path.parent.name.partition('.')
        require(separator and (operation_id is None or operation_id == archived_operation),
                'receipt operation ID differs from saved resume')
        operation_id = archived_operation
        path = path.parent.parent.parent / key / 'receipt.json'
        kinds = ('moved',)
    require(path.parent.parent.name == 'devlyn-completion', 'receipt locator is missing')
    candidates = []
    for kind in kinds:
        retired = path.parent.parent / kind
        if path_present(retired):
            require(retired == retired.resolve() and retired.is_dir(), f'{kind} receipt directory redirected')
            for candidate in retired.glob(path.parent.name + '.*/receipt.json'):
                if operation_id is not None and candidate.parent.name != path.parent.name + '.' + operation_id:
                    continue
                saved = read_json(candidate)
                operation = saved.get('storage', {}).get('request', {}).get('operation_id')
                require(candidate == candidate.resolve() and saved.get('id') == path.parent.name
                        and Path(saved['common_gitdir']) / 'devlyn-completion' / saved['id'] / 'receipt.json' == path
                        and saved.get('storage', {}).get('request', {}).get('external_receipt') == str(path)
                        and candidate.parent.name == saved['id'] + '.' + str(operation)
                        and (managed_terminal(saved) if kind == 'retired' else bool(saved.get('storage', {}).get('moved'))),
                        f'{kind} receipt locator/operation binding changed; retain')
                if operation_id is None or operation == operation_id:
                    candidates.append(candidate)
    require(len(candidates) == 1, 'receipt operation/locator missing or ambiguous; use the operation-specific archived receipt: '
            + ', '.join(map(str, candidates)))
    return candidates[0]


@contextlib.contextmanager
def locked_receipt(path, *, blocking=True, operation_id=None, resume=False, allow_moved=False):
    require(path.name == "receipt.json" and (path.parent.parent.name == "devlyn-completion" or path.parent.parent.name in {"retired", "moved"} and path.parent.parent.parent.name == "devlyn-completion") and path == path.resolve(), "receipt must be its original external nonsymlink path")
    preview = read_json(path)
    if storage_call('managed_receipt', preview):
        root = path.parent.parent if path.parent.parent.name == 'devlyn-completion' else path.parent.parent.parent
        key = path.parent.name.split('.', 1)[0]
        lock = root / (key + '.lock')
    else:
        lock = path.parent / 'lock'
    require(not lock.is_symlink(), "receipt lock must not be a symlink")
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(shared("platform-support")["file_lock"](lock, blocking=blocking))
        except (ImportError, OSError, AttributeError) as exc:
            raise CompletionError(f"receipt lock unavailable: {path}: {exc}") from exc
        receipt = read_json(path)
        require(receipt.get('id') == preview.get('id') and receipt.get('storage', {}).get('request', {}).get('operation_id')
                == preview.get('storage', {}).get('request', {}).get('operation_id'), 'receipt operation changed while locking')
        if resume:
            actual = receipt.get('storage', {}).get('request', {}).get('operation_id')
            require(operation_id is None or actual == operation_id, 'receipt operation ID differs from saved resume; retain both operations')
        original = Path(receipt['common_gitdir']) / 'devlyn-completion' / receipt['id'] / 'receipt.json'
        archived = original.parent.parent / 'retired' / (receipt['id'] + '.' + receipt.get('storage', {}).get('request', {}).get('operation_id', '')) / 'receipt.json'
        moved = archived.parent.parent.parent / 'moved' / archived.parent.name / 'receipt.json'
        require(path in (original, archived, moved), 'receipt/common Gitdir binding mismatch')
        require(receipt["id"] == hashlib.sha256(receipt["branch"].encode()).hexdigest()[:24] and receipt["branch"] not in {receipt["base"], "main", "master"}, "receipt branch ownership changed")
        if storage_call("managed_receipt", receipt):
            require(receipt.get("storage", {}).get("decision", {}).get("registration") and receipt.get("storage", {}).get("request"), "Open Devlyn and repair this managed receipt binding before resuming")
            require(receipt["allocation"] in ("managed_pending", "managed_owned"), "Update Devlyn and devlyn-cli, then resume using this receipt.")
        else:
            require(receipt["allocation"] == "owned", "allocation was interrupted; no historical adoption is permitted")
        if path == archived:
            require(managed_terminal(receipt), 'retired receipt is not terminal')
        if path == moved:
            require(receipt.get('storage', {}).get('moved'), 'moved receipt lacks disposition')
        if storage_call('managed_receipt', receipt) and not allow_moved:
            refuse_moved(receipt, path)
        yield receipt


def completion_result(receipt, path, status, *, warnings=None):
    if receipt.get("delivery") != status:
        receipt["delivery"] = status  # Phase-independent checkpoint: the latest delivery outcome.
        atomic_json(path, receipt)
    released = receipt.get("writers_released", False)
    scratch = {"status": "NOT_OWNED"}
    if path.parent.parent.name == "retired" and receipt.get("scratch_cleanup", {}).get("status") == "CLEAN":
        scratch = receipt["scratch_cleanup"]
    elif "scratch_identity" in receipt:
        try:
            scratch = clean_scratch(receipt, path, released)
        except (CompletionError, OSError, ValueError, KeyError, TypeError, IndexError) as error:
            scratch = {"status": "RETAINED", "reason": str(error), "resume": receipt_resume(
                'clean-scratch', path, receipt, flags=['--writers-stopped'])}
            receipt["scratch_cleanup"] = scratch
            try:
                atomic_json(path, receipt)
            except OSError as record_error:
                scratch["record_error"] = str(record_error)
    retained = scratch['status'] == 'RETAINED' or 'workspace_cleanup' in receipt
    path = retire_terminal(receipt, path)
    if scratch.get('status') == 'RETAINED':
        scratch_resume = receipt_resume('clean-scratch', path, receipt, flags=['--writers-stopped'])
        if scratch.get('resume') != scratch_resume:
            scratch['resume'] = scratch_resume
            atomic_json(path, receipt)
    resume = receipt_resume('complete', path, receipt, flags=['--writers-stopped'] if released else [])
    if 'workspace_cleanup' in receipt and receipt['workspace_cleanup']['resume'] != resume:
        receipt['workspace_cleanup']['resume'] = resume
        atomic_json(path, receipt)
    return {"status": "CLEANUP_PENDING" if status == "COMPLETE" and retained else status,
            "warnings": [] if warnings is None else warnings,
            "delivery_status": status, "receipt": str(path), "pr": receipt.get("pr_url"), "resume": resume,
            "acceptance": (receipt.get("acceptance") or {}).get("kind"), "product_verdict_unchanged": True,
            "scratch_path": str(path.parent / "scratch") if "scratch_identity" in receipt else None,
            "scratch_cleanup": scratch, "workspace_cleanup": receipt.get("workspace_cleanup"),
            **{key: receipt[key] for key in ("landed_on", "not_accepted") if receipt.get(key)}}


def cleanup_delivered(receipt, path, pr, *, warnings=None):
    # Missing evidence leaves delivery unrecorded; once it holds, a refused removal retains what it guards.
    verify_delivery(receipt, path, pr)
    try:
        remove_delivered(receipt, path, warnings=warnings)
    except (CompletionError, OSError) as error:
        if receipt.get('status') == 'COMPLETE':
            # Every workspace and ref removal finished and only the final record write failed: the resume ends COMPLETE,
            # or CLEANUP_PENDING while a scratch cleanup retained on its own remains.
            raise
        managed = storage_call('managed_receipt', receipt)
        reason = manual_removal(receipt, path, error) if managed and isinstance(error, WritersUnobservable) else str(error)
        receipt['workspace_cleanup'] = {'status': 'RETAINED', 'reason': reason, 'resume': receipt_resume('complete', path, receipt)}
        atomic_json(path, receipt)


def reconcile(common, allocated, anchor, *, exclude_receipts=(), warnings=None):
    warnings = [] if warnings is None else warnings
    results = []
    directory = common / "devlyn-completion"
    for path in sorted([*directory.glob("*/receipt.json"), *directory.glob("retired/*/receipt.json")]):
        if path == allocated or path in exclude_receipts:
            continue
        try:
            receipt = read_json(path)
            retired = path.parent.parent.name == 'retired'
            if retired and receipt.get('delivery') != 'COMPLETE':
                continue
            # A failed result is never a delivery, even one an earlier helper published.
            if receipt.get("allocation") not in ("owned", "managed_owned") or not receipt.get("acceptance") or receipt["acceptance"].get("verdict") == "FAILED" or receipt.get("local_only") or not (receipt.get("pr_number") or receipt.get("delivery") == "COMPLETE"):
                continue
            if (retired or receipt.get("status") == "COMPLETE") and (not receipt.get("writers_released") or "scratch_identity" not in receipt or receipt.get("scratch_cleanup", {}).get("status") == "CLEAN"):
                continue
            with locked_receipt(path, blocking=False) as receipt:
                if retired and receipt.get('delivery') != 'COMPLETE':
                    continue
                if not receipt.get("acceptance") or receipt["acceptance"].get("verdict") == "FAILED" or receipt.get("local_only") or not (receipt.get("pr_number") or receipt.get("delivery") == "COMPLETE"):
                    continue
                if retired or receipt.get("status") == "COMPLETE":
                    if receipt.get("writers_released") and "scratch_identity" in receipt and receipt.get("scratch_cleanup", {}).get("status") != "CLEAN":
                        results.append(completion_result(receipt, path, "COMPLETE"))
                    continue
                pr = None
                if receipt.get("pr_number"):
                    pr = json.loads(gh(receipt, "pr", "view", str(receipt["pr_number"]), "--json", PR_FIELDS))
                    if pr["state"] != "MERGED":
                        continue
                    validate_pr(receipt, pr)
                require(not receipt["linked"] or Path(receipt["worktree"]) != anchor, "cannot clean the current allocation's anchor checkout: " + str(anchor))
                require(remote_url(receipt) == receipt["remote_url"], "remote URL changed since allocation")
                repo_policy(receipt)
                if pr:
                    receipt["merge"] = pr
                    atomic_json(path, receipt)
                if storage_call("managed_receipt", receipt):
                    cleanup_delivered(receipt, path, pr, warnings=warnings)
                else:
                    try:
                        cleanup(receipt, path, pr, warnings=warnings, anchor=anchor)
                    except (CompletionError, OSError) as error:
                        if "workspace_cleanup" in receipt:
                            # A retained cleanup names its latest refusal, which may guard less than the first.
                            receipt["workspace_cleanup"]["reason"] = str(error)
                            atomic_json(path, receipt)
                        raise
                results.append(completion_result(receipt, path, "COMPLETE", warnings=warnings))
        except (Exception, SystemExit) as error:
            results.append({"receipt": str(path), "status": "RETAINED", "reason": str(error)})
    return results


def complete(args, *, warnings=None):
    warnings = [] if warnings is None else warnings
    path = resolve_receipt(Path(args.receipt).absolute(), operation_id=getattr(args, "operation_id", None))
    with locked_receipt(path, operation_id=getattr(args, "operation_id", None), resume=True) as receipt:
        args.operation_id = receipt.get("storage", {}).get("request", {}).get("operation_id")
        retired = path.parent.parent.name == 'retired' and 'workspace_cleanup' not in receipt
        if not retired:
            local = args.local_only or receipt.get("local_only")
            refuse_retired_pipeline(receipt, path, args.acceptance, local, [*(["--mode", args.mode] if args.mode and not local else []),
                                                                           *(["--writers-stopped"] if args.writers_stopped else [])])
        if args.writers_stopped:
            if receipt["linked"]:
                outside(Path(receipt["worktree"]))
            receipt["writers_released"] = True
            atomic_json(path, receipt)
        if retired:
            require(receipt.get('delivery') in {'COMPLETE', 'LOCAL_ONLY', 'FAILED', 'CLOSED'}, 'abandoned receipt has no delivery; allocate anew')
            return completion_result(receipt, path, receipt['delivery'], warnings=warnings)
        def result(status):
            return completion_result(receipt, path, status, warnings=warnings)
        if receipt.get('delivery') == 'CLOSED':
            return result('CLOSED')
        if (receipt.get("acceptance") or {}).get("verdict") == "FAILED":
            return result("FAILED")
        if args.local_only or receipt.get("local_only"):
            require(receipt.get("delivery") != "COMPLETE" and receipt.get("status") != "COMPLETE" and "workspace_cleanup" not in receipt,
                    f"{receipt['task']} delivery is already COMPLETE; "
                    "--local-only cannot rewrite its delivery, resume it without --local-only")
            require(not receipt.get("pushed"), f"{receipt['task']} already has a pushed PR {receipt.get('pr_url') or receipt['branch']}; "
                    "--local-only cannot rewrite its delivery, resume it without --local-only")
            receipt["local_only"] = True
            atomic_json(path, receipt)
            if args.acceptance or receipt.get("acceptance"):
                # Persist acceptance custody before the local-only return.
                if not receipt.get("acceptance"):
                    inspect_workspace(dict(receipt, publish_sha=ref_sha(receipt, "refs/heads/"+receipt["branch"])))
                bind_acceptance(receipt, path, args.acceptance)
            return result("FAILED" if (receipt.get("acceptance") or {}).get("verdict") == "FAILED" else "LOCAL_ONLY")
        mode = policy(receipt, args.mode or receipt.get("mode_override"))
        if args.mode:
            receipt["mode_override"] = args.mode
            atomic_json(path, receipt)
        require(remote_url(receipt) == receipt["remote_url"], "remote URL changed since allocation")
        if receipt.get("status") == "COMPLETE":
            verify_files(binding_root(receipt, path) / "custody", receipt["files"])
            if receipt["linked"]:
                try:
                    prune_named_parents(receipt)
                except (CompletionError, OSError) as exc:
                    emit_warning(warnings, f"parent cleanup retained: {Path(receipt['worktree']).parent}: {exc}; continuing")
            return result("COMPLETE")
        if not receipt.get("acceptance"):
            # Before first binding the owner has committed the product; inspect
            # uses the actual branch head until acceptance pins its exact SHA.
            current = dict(receipt, publish_sha=ref_sha(receipt, "refs/heads/"+receipt["branch"]))
            inspect_workspace(current)
        bind_acceptance(receipt, path, args.acceptance)
        if receipt["acceptance"].get("verdict") == "FAILED":
            return result("FAILED")
        info = repo_policy(receipt)
        if receipt.get("pr_number"):
            pr = json.loads(gh(receipt, "pr", "view", str(receipt["pr_number"]), "--json", PR_FIELDS))
        else:
            prs = json.loads(gh(receipt, "pr", "list", "--head", receipt["branch"], "--base", receipt["base"], "--state", "all", "--json", PR_FIELDS))
            require(len(prs) <= 1, "multiple PRs for task head/base; retain and resolve ambiguity")
            pr = prs[0] if prs else None
        if pr:
            validate_pr(receipt, pr)
        on_base = pr is None and receipt.get("delivery") == "COMPLETE"
        if pr is None and not on_base:
            ancestry = subprocess.run(["git", "--git-dir", receipt["common_gitdir"], "merge-base", "--is-ancestor",
                                       receipt["publish_sha"], remote_base(receipt)], capture_output=True, text=True, encoding="utf-8")
            require(ancestry.returncode in {0, 1}, "cannot check accepted commit on base: " + ancestry.stderr.strip())
            on_base = ancestry.returncode == 0
            if on_base:
                require(remote_head(receipt, receipt["branch"]) in {None, receipt["publish_sha"]},
                        "remote task head changed; refusing to overwrite or merge")
        if not on_base and (not pr or pr["state"] != "MERGED"):
            actual = remote_head(receipt, receipt["branch"])
            inspect_workspace(receipt)
            verify_files(Path(receipt["worktree"]), receipt["files"])
            require(actual in {None, receipt["publish_sha"], receipt.get("earlier", {}).get("publish_sha")}, "remote task head changed; refusing to overwrite or merge")
            require(actual is not None or (not pr and not receipt.get("pushed")), "published task ref disappeared; retain and inspect")
            if actual != receipt["publish_sha"]:
                gref(receipt, "push", receipt["remote"], receipt["publish_sha"]+":refs/heads/"+receipt["branch"])
            receipt["pushed"] = True
            atomic_json(path, receipt)
            if pr is None:
                gh(receipt, "pr", "create", "--head", receipt["branch"], "--base", receipt["base"], "--title", receipt["task"], "--body", "Accepted task commit: " + receipt["publish_sha"])
                prs = json.loads(gh(receipt, "pr", "list", "--head", receipt["branch"], "--base", receipt["base"], "--state", "all", "--json", PR_FIELDS))
                require(len(prs) == 1, "created PR could not be reconciled; resume from receipt")
                pr = prs[0]
                validate_pr(receipt, pr)
            elif receipt.get("earlier"):
                # GitHub shows a pushed head some seconds later; until then the PR's merge state is the earlier head's.
                for attempt in range(10):
                    pr = json.loads(gh(receipt, "pr", "view", str(pr["number"]), "--json", PR_FIELDS))
                    validate_pr(receipt, pr)
                    if pr["headRefOid"] == receipt["publish_sha"]:
                        break
                    time.sleep(2)
                require(pr["headRefOid"] == receipt["publish_sha"], "GitHub still shows the PR's earlier head")
                receipt.pop("earlier", None)
        if pr:
            receipt.update(pr_number=pr["number"], pr_url=pr["url"])
            atomic_json(path, receipt)
        if pr and mode == "pr" and pr["state"] == "OPEN":
            if pr.get("autoMergeRequest"):
                gh(receipt, "pr", "merge", str(pr["number"]), "--disable-auto")
                pr = json.loads(gh(receipt, "pr", "view", str(pr["number"]), "--json", PR_FIELDS))
                validate_pr(receipt, pr)
                require(not pr.get("autoMergeRequest"), "auto-merge request remains on owned PR; retain and inspect")
            if pr["state"] == "OPEN":
                return result("PR")
        if pr and pr["state"] != "MERGED":
            inspect_workspace(receipt)
            verify_files(Path(receipt["worktree"]), receipt["files"])
            require(remote_head(receipt, receipt["branch"]) == receipt["publish_sha"], "remote head race before merge")
            refused = waits = None
            if not pr.get("autoMergeRequest"):
                if not info["mergeCommitAllowed"]:
                    refused = "repository disallows merge commits"
                else:
                    rejoin = examine(receipt, remote_base(receipt))
                    if rejoin:
                        receipt["rejoin"] = rejoin
                        atomic_json(path, receipt)
                        return dict(result("PR"), rejoin=rejoin)
                    receipt.pop("rejoin", None)
                    owner, name = receipt["repository"].split("/")
                    auto_allowed = json.loads(command([
                        "gh", "api", "graphql", "--hostname", "github.com", "-f",
                        "query=query($owner:String!,$name:String!){repository(owner:$owner,name:$name){autoMergeAllowed}}",
                        "-f", "owner="+owner, "-f", "name="+name,
                        "--jq", ".data.repository.autoMergeAllowed | tojson",
                    ]))
                    require(isinstance(auto_allowed, bool), "repository autoMergeAllowed must be a JSON boolean")
                    auto = ["--auto"] if auto_allowed else []
                    if not auto:
                        # UNKNOWN can reach gh's direct merge mutation; wait for a
                        # resolved state and permit only gh's immediate-merge set.
                        for attempt in range(10):
                            state = json.loads(gh(receipt, "pr", "view", str(pr["number"]), "--json", "mergeStateStatus"))["mergeStateStatus"]
                            require(isinstance(state, str) and state, "invalid mergeStateStatus")
                            if state != "UNKNOWN":
                                break
                            if attempt < 9:
                                time.sleep(2)
                        if state in {"BLOCKED", "UNKNOWN"}:
                            waits = state
                        elif state not in {"CLEAN", "HAS_HOOKS", "UNSTABLE"}:
                            refused = "pull request is not mergeable: " + state
                    if not refused and not waits:
                        try:
                            gh(receipt, "pr", "merge", str(pr["number"]), *auto, "--merge", "--match-head-commit", receipt["publish_sha"])
                        except CompletionError as error:
                            refused = str(error)
            pr = json.loads(gh(receipt, "pr", "view", str(pr["number"]), "--json", PR_FIELDS))
            validate_pr(receipt, pr)
            if pr["state"] != "MERGED":
                # Only a refusal leaves the PR for a person; merge_waits: the resume merges once the PR is mergeable.
                if refused and not pr.get("autoMergeRequest"):
                    return dict(result("PR"), merge_refused=refused)
                return dict(result("PENDING"), **({"merge_waits": waits} if waits else {}))
        if pr:
            receipt["merge"] = pr
            atomic_json(path, receipt)
        cleanup_delivered(receipt, path, pr, warnings=warnings)
        return result("COMPLETE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    actions = parser.add_subparsers(dest="action")
    allocation = actions.add_parser("allocate")
    allocation.add_argument("--repo", default=".")
    for name in ("task", "branch"):
        allocation.add_argument("--"+name, required=True)
    allocation.add_argument("--base")
    allocation.add_argument("--repository")
    allocation.add_argument("--remote", default="origin")
    allocation.add_argument("--worktree", required=True)
    allocation.add_argument("--local-base")
    allocation.add_argument("--from-receipt")
    allocation.add_argument("--start")
    binding = actions.add_parser("accept")
    binding.add_argument("--receipt", required=True)
    binding.add_argument("--acceptance", required=True)
    attachment = actions.add_parser("attach")
    attachment.add_argument("--receipt", required=True)
    attachment.add_argument("--commit", required=True)
    attachment.add_argument("--file", required=True)
    completion = actions.add_parser("complete")
    completion.add_argument("--receipt", required=True)
    completion.add_argument("--operation-id")
    completion.add_argument("--acceptance")
    completion.add_argument("--mode", choices=("auto", "pr"))
    completion.add_argument("--local-only", "--no-push", action="store_true")
    completion.add_argument("--writers-stopped", action="store_true")
    scratch_cleanup = actions.add_parser("clean-scratch")
    scratch_cleanup.add_argument("--receipt", required=True)
    scratch_cleanup.add_argument("--operation-id")
    scratch_cleanup.add_argument("--writers-stopped", action="store_true")
    recovery = actions.add_parser("recover-storage")
    recovery.add_argument("--receipt", required=True)
    recovery.add_argument("--operation-id")
    recovery.add_argument("--for-removal", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.action is None:
        parser.error("allocate, accept, attach, complete or clean-scratch is required")
    try:
        result = {"allocate": allocate, "accept": accept, "attach": attach,
                  "recover-storage": recover_storage,
                  "clean-scratch": clean_scratch_command, "complete": complete}[args.action](args)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (CompletionError, OSError, ValueError, KeyError, TypeError, IndexError, SystemExit) as exc:
        result = {"status": "BLOCKED", "reason": str(exc)}
        if hasattr(exc, "storage_error"):
            result["storage_error"] = exc.storage_error
            if exc.storage_error.get("receipt"):
                result.update(receipt=exc.storage_error["receipt"], resume=exc.storage_error["resume"])
        if args.action != "allocate" and not result.get("receipt"):
            result["receipt"] = str(Path(args.receipt).absolute())
        if args.action == "recover-storage" and not result.get('resume'):
            result["resume"] = shlex.join([sys.executable, str(Path(__file__).resolve()), args.action,
                '--receipt', result['receipt'], *(['--operation-id', args.operation_id] if args.operation_id else []),
                *(['--for-removal'] if args.for_removal else [])])
        if args.action in {"complete", "clean-scratch"} and not result.get("resume"):
            try:
                answer = rejoin_flags(read_json(Path(result["receipt"]))) if args.action == "complete" else []
            except (CompletionError, OSError, ValueError, KeyError):
                answer = []
            result["resume"] = shlex.join([sys.executable, str(Path(__file__).resolve()), args.action, "--receipt", result["receipt"], *(["--operation-id", args.operation_id] if getattr(args, "operation_id", None) else []), *answer, *(["--writers-stopped"] if args.writers_stopped else [])])
        print(json.dumps(result, sort_keys=True))
        return 1


def self_test(names=None):
    suite = (unittest.TestSuite(CompletionTests(name) for name in names) if names
             else unittest.defaultTestLoader.loadTestsFromTestCase(CompletionTests))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if result.wasSuccessful():
        print(f"task-complete self-test: PASS ({result.testsRun} isolated tests)")
    return 0 if result.wasSuccessful() else 1


# Fixtures use real Git and isolated config. Wrappers translate only transport
# to the local bare remote and inject interruption AFTER real effects; gh is fake.
# GitHub's state is one file: who changes it while others may holds its lock from the read to the write, a test too.
STAND_IN = f'''#!/usr/bin/env python3
import atexit, json, os, pathlib, runpy, subprocess, sys
p = pathlib.Path(os.environ['FIXTURE_GH'])
def locked(): return runpy.run_path({str(Path(__file__).resolve().with_name("platform-support.py"))!r})['file_lock'](str(p) + '.lock', blocking=True)
'''


FAKE_GH = STAND_IN + r'''lock = locked(); lock.__enter__(); atexit.register(lock.__exit__, None, None, None)  # For as long as this command runs.
d = json.loads(p.read_text(encoding="utf-8")); a = sys.argv[1:]
prs = d.setdefault('prs', [])  # PR number n is prs[n-1]; several may be open at once.
def save(): p.write_text(json.dumps(d), encoding="utf-8")
def remote(ref):
    r = subprocess.run([os.environ['REAL_GIT'], '--git-dir', d['bare'], 'rev-parse', '--verify', ref], capture_output=True, text=True, encoding="utf-8")
    return r.stdout.strip() if r.returncode == 0 else None
if a[:2] == ['repo', 'view']:
    assert a[2:] == ['github.com/test/project', '--json', 'nameWithOwner,url,defaultBranchRef,mergeCommitAllowed'], 'unsupported gh repo view arguments: '+str(a)
    print(json.dumps({'nameWithOwner':'test/project', 'url':'https://github.com/test/project', 'defaultBranchRef':{'name':d.get('default_branch','main')}, 'mergeCommitAllowed':d.get('merge_allowed',True)}))
elif a[:1] == ['api']:
    assert a == ['api', 'graphql', '--hostname', 'github.com', '-f',
                 'query=query($owner:String!,$name:String!){repository(owner:$owner,name:$name){autoMergeAllowed}}',
                 '-f', 'owner=test', '-f', 'name=project',
                 '--jq', '.data.repository.autoMergeAllowed | tojson'], 'unsupported gh api arguments: '+str(a)
    d['auto_setting_reads'] = d.get('auto_setting_reads',0)+1
    save()
    if d.get('auto_setting_error'):
        print('auto-merge setting read failed',file=sys.stderr); sys.exit(1)
    print(d.get('auto_setting_output', json.dumps(d.get('auto_allowed',True))))
elif a[:2] == ['pr', 'list']:
    assert '--repo' in a and a[a.index('--repo')+1] == 'github.com/test/project'
    print(json.dumps([pr for pr in prs if pr['headRefName'] == a[a.index('--head')+1]]))
elif a[:2] == ['pr', 'create']:
    d['creates'] = d.get('creates',0)+1
    head = a[a.index('--head')+1]; base = a[a.index('--base')+1]
    assert not [pr for pr in prs if pr['headRefName'] == head], 'duplicate PR'
    url = 'https://github.com/test/project/pull/%d' % (len(prs)+1)
    prs.append({'number':len(prs)+1,'url':url,'headRefName':head,'baseRefName':base,'headRefOid':remote('refs/heads/'+head),'headRepository':{'name':'project','owner':{'login':'test'}}, 'headRepositoryOwner':{'login':'test'},'isCrossRepository':False,'state':'OPEN','mergedAt':None,'mergeCommit':None,'autoMergeRequest':None})
    save()
    print(url)
    if d.pop('interrupt_create',False): save(); sys.exit(1)
elif a[:2] == ['pr', 'view']:
    pr = prs[int(a[2])-1]
    fields = a[4]
    assert a[3:] == ['--json', fields, '--repo', 'github.com/test/project']
    assert fields in ('mergeStateStatus', 'number,url,headRefName,baseRefName,headRefOid,headRepository,headRepositoryOwner,isCrossRepository,state,mergedAt,mergeCommit,autoMergeRequest')
    if fields != 'mergeStateStatus' and pr['state'] == 'OPEN':  # GitHub shows a pushed head only some views later.
        if d.get('head_lag'): d['head_lag'] -= 1
        else: pr['headRefOid'] = remote('refs/heads/'+pr['headRefName']) or pr['headRefOid']
        save()
    if fields == 'mergeStateStatus':
        if d.get('merge_state_error'):
            print('merge state read failed',file=sys.stderr); sys.exit(1)
        if d.get('merge_states'):
            d['merge_state'] = d['merge_states'].pop(0)
        state = d.get('merge_state', 'BLOCKED' if d.get('pending') else 'CLEAN')
        d.setdefault('merge_state_views', []).append(state)
        save()
        print(json.dumps({'mergeStateStatus': state}))
    else:
        print(json.dumps(pr))
elif a[:2] == ['pr', 'merge'] and '--disable-auto' in a:
    d['disables'] = d.get('disables',0)+1
    prs[int(a[2])-1]['autoMergeRequest'] = None
    save()
elif a[:2] == ['pr', 'merge']:
    pr = prs[int(a[2])-1]
    sha = a[a.index('--match-head-commit')+1]
    auto = ['--auto'] if '--auto' in a else []
    assert a[3:] == auto + ['--merge', '--match-head-commit', sha, '--repo', 'github.com/test/project']
    assert sha == remote('refs/heads/'+pr['headRefName'])
    d['merges'] = d.get('merges',0)+1
    d.setdefault('merge_calls', []).append(a)
    if d.get('base_races'):  # Somebody else lands between the look at the base and GitHub's merge.
        subprocess.check_call([os.environ['REAL_GIT'],'--git-dir',d['bare'],'update-ref','refs/heads/main',d['base_races'].pop(0)])
    state = d.get('merge_state', 'BLOCKED' if d.get('pending') else 'CLEAN')
    immediately_mergeable = state in {'CLEAN', 'HAS_HOOKS', 'UNSTABLE'}
    if auto and not immediately_mergeable and not d.get('auto_allowed',True):
        save(); print('repository disallows auto merge',file=sys.stderr); sys.exit(1)
    if d.get('merge_error'):
        save(); print('merge attempt refused',file=sys.stderr); sys.exit(1)
    if not auto and not immediately_mergeable and state != 'UNKNOWN':
        save(); print('pull request is not mergeable: '+state,file=sys.stderr); sys.exit(1)
    if auto and not immediately_mergeable:
        pr['autoMergeRequest'] = {'enabledAt':'now'}
    else:
        g = [os.environ['REAL_GIT'],'--git-dir',d['bare']]
        base = remote('refs/heads/main')
        # A three-way merge into the current base, as GitHub makes it; a conflicting PR does not merge.
        merged = subprocess.run(g+['merge-tree','--write-tree',base,sha],capture_output=True,text=True,encoding="utf-8")
        if merged.returncode:
            save(); print('pull request is not mergeable: '+merged.stdout,file=sys.stderr); sys.exit(1)
        parents = ['-p',base] if d.get('squash') else ['-p',base,'-p',sha]
        merge = subprocess.check_output(g+['commit-tree',merged.stdout.split()[0],*parents,'-m','merge fixture'],text=True, encoding="utf-8").strip()
        subprocess.check_call(g+['update-ref','refs/heads/main',merge,base])
        pr.update(state='MERGED',mergedAt='now',mergeCommit={'oid':merge})
    save()
    if d.pop('interrupt_merge',False): save(); sys.exit(1)
else:
    raise SystemExit('unexpected gh arguments: '+str(a))
'''

GIT_DISPATCH = r'''#!/bin/sh
for arg do
    case "$arg" in push|fetch|ls-remote|remove) exec python3 "$0.py" "$@";; esac
done
exec "$REAL_GIT" "$@"
'''


GIT_WRAPPER = STAND_IN + r'''a = sys.argv[1:]
with locked():
    d = json.loads(p.read_text(encoding="utf-8"))
    if 'push' in a and any(x.startswith('--force-with-lease=') for x in a) and d.pop('remote_delete_race',False):
        subprocess.check_call([os.environ['REAL_GIT'],'--git-dir',d['bare'],'update-ref','refs/heads/'+d['prs'][0]['headRefName'],d['race_sha']])
        p.write_text(json.dumps(d), encoding="utf-8")
for operation in ('push', 'fetch', 'ls-remote'):
    if operation in a and 'origin' in a:
        prefix = a[:a.index(operation)]
        url = subprocess.check_output([os.environ['REAL_GIT'], *prefix, 'remote', 'get-url', *(['--push'] if operation == 'push' else []), '--all', 'origin'], text=True, encoding="utf-8").strip()
        if url in {'https://github.com/test/project.git', 'git@github.com:test/project.git', 'ssh://git@github.com/test/project.git'}:
            a[a.index('origin')] = d['bare']
        break
r = subprocess.run([os.environ['REAL_GIT'],*a])
event = 'delete' if 'push' in a and any(x.startswith(':refs/') for x in a) else 'push' if 'push' in a else 'remove' if 'worktree' in a and 'remove' in a else None
if r.returncode == 0 and event:
    with locked():
        d = json.loads(p.read_text(encoding="utf-8")); d[event+'s'] = d.get(event+'s',0)+1
        fail = d.pop('interrupt_'+event,False); p.write_text(json.dumps(d), encoding="utf-8")
    if fail: sys.exit(1)
sys.exit(r.returncode)
'''


class CompletionTests(unittest.TestCase):
    def test_standalone_without_devlyn_keeps_existing_allocation_and_warm_behavior(self):
        result = self.allocate()
        receipt = read_json(self.receipt)
        self.assertEqual((result["status"], receipt["allocation"], result["build_dirs"]), ("ALLOCATED", "owned", []))
        self.assertNotIn("storage", receipt)
        self.assertFalse((Path(self.env["HOME"]) / ".devlyn").exists())
        self.assertEqual(self.g("rev-parse", "HEAD", work=self.task), receipt["baseline"])

    def test_managed_receipt_states_refuse_before_any_cleanup(self):
        from unittest.mock import patch
        common = self.root / "common"
        branch = "task/managed"
        identity = hashlib.sha256(branch.encode()).hexdigest()[:24]
        path = common / "devlyn-completion" / identity / "receipt.json"
        path.parent.mkdir(parents=True)
        for state in ("managed_pending", "managed_owned"):
            with self.subTest(state=state):
                atomic_json(path, {"id": identity, "branch": branch, "base": "main",
                                   "common_gitdir": str(common), "allocation": state})
                before = path.read_bytes()
                with patch.dict(globals(), cleanup=lambda *args: self.fail("managed cleanup ran")):
                    with self.assertRaisesRegex(CompletionError, "Open Devlyn"):
                        with locked_receipt(path):
                            self.fail("managed receipt reached legacy operations")
                self.assertEqual(path.read_bytes(), before)

    def setUp(self):
        from unittest.mock import Mock, patch
        self.temp = tempfile.TemporaryDirectory(prefix="devlyn-completion-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        test_home = self.root / "home"
        test_home.mkdir()
        home_env = patch.dict(os.environ, {"HOME": str(test_home), "USERPROFILE": str(test_home)})
        home_env.start()
        self.addCleanup(home_env.stop)
        (self.root / "sitecustomize.py").write_text(
            "import importlib.machinery, importlib.util, pathlib, sys\n"
            "spec = importlib.machinery.PathFinder.find_spec('sitecustomize', [p for p in sys.path if pathlib.Path(p or '.').resolve() != pathlib.Path(__file__).resolve().parent])\n"
            "if spec is not None and spec.loader is not None:\n"
            "    spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
            "import shutil\nfrom types import SimpleNamespace\n"
            "shutil.disk_usage = lambda path: SimpleNamespace(total=100 * 1024**3, free=100 * 1024**3)\n",
            encoding="utf-8")
        disk_usage = patch.object(shutil, "disk_usage", return_value=Mock(total=100 * 1024**3, free=100 * 1024**3))
        disk_usage.start()
        self.addCleanup(disk_usage.stop)
        self.work = self.root / "work"
        self.bare = self.root / "remote.git"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.data = self.root / "gh.json"
        self.data.write_text(json.dumps({"bare": str(self.bare)}), encoding="utf-8")
        # A commit's detached automatic maintenance would still write into .git while a test reads the tree. A file, not
        # GIT_CONFIG_COUNT: the storage suite reuses this fixture with a native helper that refuses that variable.
        (self.root / "gitconfig").write_text("[maintenance]\n\tauto = false\n", encoding="utf-8")
        self.env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"),
                    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                    "FIXTURE_GH": str(self.data), "REAL_GIT": shutil.which("git"),
                    "GIT_CONFIG_COUNT": "0", "GIT_ALLOW_PROTOCOL": "file"}
        self.env["PYTHONPATH"] = str(self.root) + os.pathsep + self.env.get("PYTHONPATH", "")
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        for key in list(self.env):
            if key in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}:
                del self.env[key]
        for name, body in (("gh", FAKE_GH), ("git.py", GIT_WRAPPER), ("git", GIT_DISPATCH)):
            path = self.bin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)
        self.env["PATH"] = str(self.bin) + os.pathsep + os.environ["PATH"]
        self.run_cmd(["git", "init", "--bare", "--initial-branch=main", str(self.bare)])
        self.run_cmd(["git", "init", "--initial-branch=main", str(self.work)])
        (self.work / ".gitignore").write_text(".devlyn/\nignored/\nnode_modules/\n.env\n", encoding="utf-8")
        (self.work / "product").write_text("baseline\n", encoding="utf-8")
        self.g("add", ".")
        self.g("commit", "-m", "baseline")
        self.g("remote", "add", "origin", "https://github.com/test/project.git")
        self.g("push", "origin", "main")
        self.configure(pushs=0)

    def run_cmd(self, args, *, cwd=None, success=True):
        r = subprocess.run(args, cwd=cwd or self.root, env=self.env, capture_output=True, text=True, encoding="utf-8")
        if success:
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def g(self, *args, work=None):
        return self.run_cmd(["git", "-C", str(work or self.work), *args]).stdout.strip()

    def configure(self, **values):
        d = json.loads(self.data.read_text(encoding="utf-8")); d.update(values)
        self.data.write_text(json.dumps(d), encoding="utf-8")

    def cli(self, *args, success=True, cwd=None):
        r = self.run_cmd([sys.executable, str(Path(__file__).resolve()), *map(str, args)], success=success, cwd=cwd)
        return json.loads(r.stdout), r

    def allocate(self, name="fixture", base="main"):
        args = ["allocate", "--repo", self.work, "--task", name, "--branch", "task/"+name, "--repository", "test/project", "--base", base,
                "--worktree", self.root / ("linked" if name == "fixture" else name)]
        result, _ = self.cli(*args)
        self.receipt = Path(result["receipt"])
        self.task = Path(result["worktree"])
        return result

    def allocation_args(self, name, worktree):
        return argparse.Namespace(repo=str(self.work), task=name, branch="task/" + name,
                                  repository="test/project", base="main", remote="origin", worktree=str(worktree),
                                  local_base=None, from_receipt=None, start=None)

    def test_fixture_commit_starts_no_automatic_maintenance(self):
        # Its detached child would still write into .git while a test reads the tree or cleanup removes it.
        trace = self.root / "trace.json"
        self.env["GIT_TRACE2_EVENT"] = str(trace)
        self.g("commit", "-q", "--allow-empty", "-m", "traced")
        children = [line for line in trace.read_text(encoding="utf-8").splitlines() if '"event":"child_start"' in line]
        self.assertEqual(children, [])

    def test_allocation_marks_exclusively_created_empty_target_before_checkout(self):
        # Prediction: persisted intent precedes exclusive creation and marking; real Git then populates that directory.
        from unittest.mock import patch
        target = self.root / "new-parent" / "new"
        events = []
        save, mkdir = atomic_json, Path.mkdir

        def persist(path, receipt):
            save(path, receipt)
            if receipt["allocation"] == "allocating":
                self.assertFalse(target.exists())
                self.assertEqual(read_json(path)["worktree"], str(target))
                events.append("intent")

        def create(path, *args, **kwargs):
            if path == target:
                self.assertEqual(events, ["intent"])
                self.assertEqual(kwargs, {})
                events.append("mkdir")
            return mkdir(path, *args, **kwargs)

        def mark(path):
            self.assertEqual(path, target)
            self.assertEqual(events, ["intent", "mkdir"])
            self.assertTrue(path.is_dir())
            self.assertEqual(list(path.iterdir()), [])
            events.append("mark")

        target.parent.mkdir()
        with patch.dict(os.environ, self.env), patch.dict(allocate.__globals__, atomic_json=persist), \
                patch.object(Path, "mkdir", create), patch.dict(shared("platform-support"), mark_not_content_indexed=mark):
            result = allocate(self.allocation_args("new", target))
        self.assertEqual(events, ["intent", "mkdir", "mark"])
        self.assertEqual(result["warnings"], [])
        self.assertEqual((target / "product").read_text(), "baseline\n")
        self.assertTrue((target / ".git").is_file())
        receipt = read_json(Path(result["receipt"]))
        gitdir = Path(self.g("rev-parse", "--absolute-git-dir", work=target))
        self.assertEqual((receipt["allocation"], receipt["worktree_gitdir"]), ("owned", str(gitdir)))
        self.assertEqual(receipt["worktree_identity"], workspace_identity(target, gitdir))
        self.assertEqual(receipt["scratch_identity"], workspace_identity(Path(result["scratch"]), Path(result["receipt"]).parent))
        self.assertEqual(self.g("symbolic-ref", "--short", "HEAD", work=target), receipt["branch"])
        self.assertEqual(self.g("rev-parse", "HEAD", work=target), receipt["baseline"])

    def test_allocation_marking_failure_warns_and_remains_owned(self):
        # Prediction: an attribute error is printed immediately and returned, while checkout and ownership succeed.
        from io import StringIO
        from unittest.mock import Mock, patch
        target = self.root / "new"
        stderr = StringIO()
        with patch.dict(os.environ, self.env), contextlib.redirect_stderr(stderr), \
                patch.dict(shared("platform-support"), mark_not_content_indexed=Mock(side_effect=OSError("fixture attribute denied"))):
            result = allocate(self.allocation_args("new", target))
        warning = f"content indexing unchanged: {target}: could not set FILE_ATTRIBUTE_NOT_CONTENT_INDEXED: fixture attribute denied; continuing"
        self.assertEqual(result["warnings"], [warning])
        self.assertEqual(stderr.getvalue(), warning + "\n")
        self.assertEqual(read_json(Path(result["receipt"]))["allocation"], "owned")
        self.assertEqual((target / "product").read_text(), "baseline\n")

    def test_allocation_refuses_raced_target_without_marking(self):
        # Prediction: a creator arriving after the absent check is never adopted, marked or removed.
        from unittest.mock import Mock, patch
        target = self.root / "new"
        save = atomic_json
        receipts = []

        def race(path, receipt):
            save(path, receipt)
            receipts.append(path)
            target.mkdir()
            (target / "foreign").write_text("retain", encoding="utf-8")

        mark = Mock()
        with patch.dict(os.environ, self.env), patch.dict(allocate.__globals__, atomic_json=race), \
                patch.dict(shared("platform-support"), mark_not_content_indexed=mark):
            with self.assertRaises(CompletionError) as raised:
                allocate(self.allocation_args("new", target))
        self.assertIn(f"already exists and is not devlyn's; leave it; choose another --worktree path, delete receipt directory {receipts[0].parent}, then allocate again", str(raised.exception))
        mark.assert_not_called()
        self.assertEqual((target / "foreign").read_text(), "retain")
        self.assertEqual(read_json(receipts[0])["allocation"], "allocating")
        self.assertEqual(self.g("branch", "--list", "task/new"), "")

    def test_allocation_git_failure_retains_intent_and_names_recovery(self):
        # Prediction: a competing branch survives Git's refusal; recovery requires inspecting its ownership.
        from io import StringIO
        from unittest.mock import Mock, patch
        target = self.root / "new"
        stderr = StringIO()
        run = gref

        def fail_checkout(receipt, *args):
            if args[:2] == ("worktree", "add"):
                self.assertIn("fixture attribute denied; continuing", stderr.getvalue())
                run(receipt, "branch", "task/new", receipt["baseline"])
            return run(receipt, *args)

        with patch.dict(os.environ, self.env), contextlib.redirect_stderr(stderr), \
                patch.dict(allocate.__globals__, gref=fail_checkout), \
                patch.dict(shared("platform-support"), mark_not_content_indexed=Mock(side_effect=OSError("fixture attribute denied"))):
            with self.assertRaises(CompletionError) as raised:
                allocate(self.allocation_args("new", target))
        path, = (self.work / ".git/devlyn-completion").glob("*/receipt.json")
        self.assertEqual(read_json(path)["allocation"], "allocating")
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(self.g("rev-parse", "task/new"), read_json(path)["baseline"])
        self.assertIn(f"remove the empty directory {target} this allocation created; if branch task/new exists, inspect it and delete it only if nothing else owns it; delete receipt directory {path.parent}, then allocate again", str(raised.exception))

    def test_disk_gate_refuses_without_allocation_artifacts(self):
        # Prediction: below 10 GiB on a 100 GiB filesystem, no receipt, branch or worktree is created.
        from unittest.mock import Mock, patch
        target = self.root / "absent" / "new"
        before = self.g("worktree", "list", "--porcelain")
        with patch.dict(os.environ, self.env), patch.object(shutil, "disk_usage", return_value=Mock(total=100 * 1024**3, free=9 * 1024**3)) as usage:
            with self.assertRaisesRegex(CompletionError, r"^BLOCKED:disk") as raised:
                allocate(self.allocation_args("new", target))
        usage.assert_called_once_with(self.root)
        self.assertIn(str(9 * 1024**3), str(raised.exception))
        self.assertIn(str(10 * 1024**3), str(raised.exception))
        self.assertIn(str(self.root), str(raised.exception))
        self.assertIn("allocate again", str(raised.exception))
        self.assertFalse((self.work / ".git/devlyn-completion").exists())
        self.assertFalse(target.exists())
        self.assertFalse(target.parent.exists())
        self.assertEqual(self.g("branch", "--list", "task/new"), "")
        self.assertEqual(self.g("worktree", "list", "--porcelain"), before)

    def test_disk_gate_refuses_when_no_ancestor_exists(self):
        # Prediction: even if the filesystem root is absent, the walk stops before disk usage or artifact creation.
        from unittest.mock import patch
        target = self.root / "absent" / "new"
        exists = Path.exists
        with patch.dict(os.environ, self.env), \
                patch.object(Path, "exists", lambda path: False if path == target or path in target.parents else exists(path)), \
                patch.object(shutil, "disk_usage") as usage:
            with self.assertRaisesRegex(CompletionError, f"no existing ancestor of {re.escape(str(target))} to measure free space"):
                allocate(self.allocation_args("new", target))
        usage.assert_not_called()
        self.assertFalse(target.parent.exists())
        self.assertFalse(target.exists())
        self.assertFalse((self.work / ".git/devlyn-completion").exists())
        self.assertEqual(self.g("branch", "--list", "task/new"), "")

    def test_disk_gate_uses_larger_floor_and_admits_boundary(self):
        # Prediction: 100 GiB uses a 10 GiB floor; 2 TiB uses the ceiling of 2%, and exactly-at-floor allocates.
        from unittest.mock import Mock, patch
        for name, total in (("small", 100 * 1024**3), ("large", 2 * 1024**4)):
            floor = max(10 * 1024**3, (total + 49) // 50)
            with self.subTest(name=name):
                target = self.root / name
                with patch.dict(os.environ, self.env), patch.object(shutil, "disk_usage", return_value=Mock(total=total, free=floor - 1)):
                    with self.assertRaisesRegex(CompletionError, r"^BLOCKED:disk"):
                        allocate(self.allocation_args(name, target))
                self.assertFalse(target.exists())
                with patch.dict(os.environ, self.env), patch.object(shutil, "disk_usage", return_value=Mock(total=total, free=floor)):
                    result = allocate(self.allocation_args(name, target))
                self.assertEqual((result["status"], result["reconciled"]), ("ALLOCATED", []))
                self.assertTrue(Path(result["receipt"]).exists())
                self.assertEqual(Path(result["worktree"]), target)

    def test_reconcile_precedes_refused_disk_gate(self):
        # Prediction: an earlier MERGED remote delivery is cleaned before the new allocation fails its disk gate.
        from unittest.mock import Mock, patch
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        previous_receipt, previous_tree = self.receipt, self.task
        target = self.root / "next"
        with patch.dict(os.environ, self.env), patch.object(shutil, "disk_usage", return_value=Mock(total=100 * 1024**3, free=9 * 1024**3)):
            with self.assertRaisesRegex(CompletionError, r"^BLOCKED:disk"):
                allocate(self.allocation_args("next", target))
        self.assertEqual(json.loads(previous_receipt.read_text(encoding="utf-8"))["status"], "COMPLETE")
        self.assertFalse(previous_tree.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertFalse(target.exists())
        self.assertFalse((self.work / ".git/devlyn-completion" / hashlib.sha256(b"task/next").hexdigest()[:24]).exists())
        self.assertEqual(self.g("branch", "--list", "task/next"), "")

    def allocate_legacy(self):
        common = Path(self.g("rev-parse", "--absolute-git-dir"))
        key = hashlib.sha256(b"task/fixture").hexdigest()[:24]
        receipt = {"task": "fixture", "repository": "test/project", "remote": "origin", "base": "main", "branch": "task/fixture",
                   "common_gitdir": str(common), "anchor": str(self.work), "linked": False, "allocation": "owned",
                   "baseline": self.g("rev-parse", "HEAD"), "worktree": str(self.work), "id": key,
                   "recovery_ref": "refs/devlyn/completed/"+key, "worktree_gitdir": str(common),
                   "remote_url": dict.fromkeys(("literal", "fetch", "push"), "https://github.com/test/project.git")}
        self.receipt = common / "devlyn-completion" / key / "receipt.json"
        self.receipt.parent.mkdir(parents=True)
        scratch = self.receipt.parent / "scratch"
        scratch.mkdir()
        receipt["scratch_identity"] = workspace_identity(scratch, self.receipt.parent)
        self.g("switch", "-c", "task/fixture")
        receipt["worktree_identity"] = workspace_identity(self.work, common)
        self.receipt.write_text(json.dumps(receipt), encoding="utf-8")
        self.task = self.work

    def merge_pr(self, number=1):
        self.configure(pending=False)
        self.run_cmd(["gh", "pr", "merge", str(number), "--auto", "--merge", "--match-head-commit", self.sha, "--repo", "github.com/test/project"])

    def anchor_state(self, work=None):
        work = work or self.work
        return (self.g("symbolic-ref", "HEAD", work=work), self.g("rev-parse", "HEAD", work=work),
                self.g("status", "--porcelain", "--untracked-files=all", work=work), (work / "product").read_bytes(),
                (Path(self.g("rev-parse", "--absolute-git-dir", work=work)) / "index").read_bytes())

    def test_unignored_base_delivers_only_product_and_preserves_records(self):
        # Prediction: with the ignore rule only in the anchor's dirty .gitignore, remote, --start, --local-base
        # and --from-receipt allocations complete in their requested modes; only product is delivered, evidence
        # survives custody/cleanup, and the anchor's .gitignore, info/exclude and HEAD remain byte-identical.
        ignore = self.work / ".gitignore"
        ignore.write_text("ignored/\nnode_modules/\n.env\n", encoding="utf-8")
        self.g("commit", "-am", "base without .devlyn ignore")
        self.g("push", "origin", "main")
        base = self.g("rev-parse", "HEAD")
        ignore.write_text(ignore.read_text(encoding="utf-8") + ".devlyn/\n", encoding="utf-8")
        exclude = self.work / ".git/info/exclude"
        anchor = (ignore.read_bytes(), exclude.read_bytes(), self.anchor_state())
        predecessor = None
        for route, status in (("remote", "COMPLETE"), ("start", "PR"), ("local_base", "LOCAL_ONLY"),
                              ("from_receipt", "LOCAL_ONLY")):
            with self.subTest(route=route):
                source = {} if route == "remote" else {route: predecessor if route == "from_receipt" else base}
                self.allocate_local(route, **source)
                baseline = json.loads(self.receipt.read_text(encoding="utf-8"))["baseline"]
                (self.task / "product").write_text(route + "\n", encoding="utf-8")
                self.g("add", "product", work=self.task)
                self.g("commit", "-m", "scoped product", work=self.task)
                self.sha = self.g("rev-parse", "HEAD", work=self.task)
                evidence = self.task / ".devlyn/loop/evidence/check.txt"
                evidence.parent.mkdir(parents=True, exist_ok=True)
                evidence.write_text("actual fixture check: " + route + "\n", encoding="utf-8")
                self.assertEqual((self.task / "product").read_text(encoding="utf-8"), route + "\n")
                self.acceptance = self.task / ".devlyn/acceptance.json"
                self.acceptance.write_text(json.dumps({"kind": "direct", "task": route, "source_sha": self.sha,
                    "checks": [{"command": "fixture byte assertion", "evidence": ".devlyn/loop/evidence/check.txt"}]}), encoding="utf-8")
                records = snapshot_files(self.task, [".devlyn"])
                flags = ["--mode", "auto" if route == "remote" else "pr"] if route in {"remote", "start"} else ["--local-only"]
                result, _ = self.complete("--writers-stopped", *flags)
                self.assertEqual(result["status"], status)
                self.assertEqual(self.g("diff", "--name-only", baseline, self.sha), "product")
                self.assertEqual(self.g("ls-tree", "-r", "--name-only", self.sha, "--", ".devlyn"), "")
                verify_files(self.receipt.parent / "custody", {p: v for p, v in records.items() if Path(p) != Path(".devlyn/.gitignore")})
                if route == "remote":
                    self.assertFalse(self.task.exists())
                    verify_files(self.receipt.parent / "records", records)
                    self.assertEqual(self.run_cmd(["git", "--git-dir", str(self.bare), "diff", "--name-only", base, "main"]).stdout.strip(), "product")
                elif route == "start":
                    self.assertEqual(self.run_cmd(["git", "--git-dir", str(self.bare), "rev-parse", "refs/heads/task/start"]).stdout.strip(), self.sha)
                self.assertEqual((ignore.read_bytes(), exclude.read_bytes(), self.anchor_state()), anchor)
                predecessor = self.receipt

    def test_ignored_base_needs_no_task_ignore_file(self):
        # Prediction: a base that already ignores both record paths creates no .devlyn directory or ignore file.
        self.allocate()
        self.assertFalse((self.task / ".devlyn").exists())
        self.assertEqual(self.g("status", "--porcelain", "--untracked-files=all", work=self.task), "")

    @unittest.skipIf(os.name == "nt", "the dirty checkout uses a POSIX shell hook")
    def test_ignored_base_with_unrelated_checkout_dirt_is_owned(self):
        # Prediction: an already-ignoring base reaches owned despite unrelated checkout-hook dirt,
        # without creating .devlyn/.gitignore; round 0 refuses it because it checks the whole tree.
        hook = self.work / ".git/hooks/post-checkout"
        hook.write_text("#!/bin/sh\nprintf 'checkout dirt\\n' > unrelated\n", encoding="utf-8")
        hook.chmod(0o755)
        result = self.allocate()
        self.assertEqual(result["status"], "ALLOCATED")
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["allocation"], "owned")
        self.assertFalse((self.task / ".devlyn/.gitignore").exists())
        self.assertEqual(self.g("status", "--porcelain", "--untracked-files=all", work=self.task), "?? unrelated")

    def test_allocation_refuses_existing_devlyn_paths(self):
        # Prediction: a tracked .devlyn file, symlink, submodule or non-covering .gitignore is refused with a named
        # repair, remains untouched, and never becomes an owned allocation.
        base = self.g("rev-parse", "HEAD")
        for kind in ("file", "symlink", "ignore", "submodule"):
            with self.subTest(kind=kind):
                self.g("reset", "--hard", base)
                (self.work / ".gitignore").write_text("ignored/\n", encoding="utf-8")
                path = self.work / ".devlyn"
                if kind == "submodule":
                    self.g("update-index", "--add", "--cacheinfo", f"160000,{base},.devlyn")
                    path.mkdir()
                else:
                    if kind == "file":
                        path.write_text("owned file\n", encoding="utf-8")
                    elif kind == "symlink":
                        path.symlink_to("product")
                    else:
                        path.mkdir()
                        (path / ".gitignore").write_text("unrelated\n", encoding="utf-8")
                    self.g("add", ".devlyn")
                self.g("commit", "-am", "existing .devlyn " + kind)
                start = self.g("rev-parse", "HEAD")
                tree = self.root / kind
                result, run = self.cli("allocate", "--repo", self.work, "--task", kind, "--branch", "task/" + kind,
                                       "--worktree", tree, "--local-base", start, success=False)
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn(str(tree / ".devlyn"), result["reason"])
                self.assertIn("starting commit", result["reason"])
                self.assertEqual(self.g("status", "--porcelain", "--untracked-files=all", work=tree), "")
                if kind == "ignore":
                    self.assertEqual((tree / ".devlyn/.gitignore").read_text(encoding="utf-8"), "unrelated\n")
                receipt = self.work / ".git/devlyn-completion" / hashlib.sha256(("task/" + kind).encode()).hexdigest()[:24] / "receipt.json"
                self.assertEqual(json.loads(receipt.read_text(encoding="utf-8"))["allocation"], "allocating")
                self.assertIn(f"remove worktree {tree} and branch task/{kind}, delete receipt directory {receipt.parent}, then allocate again", result["reason"])

    def test_sparse_allocation_refuses_hidden_tracked_devlyn_paths(self):
        # Prediction: sparse checkout hiding a tracked .devlyn file/symlink or .devlyn/.gitignore (including a case
        # alias with core.ignorecase=true) refuses allocation before creating either path; contents/index stay unchanged.
        base = self.g("rev-parse", "HEAD")
        ignorecase = self.run_cmd(["git", "-C", str(self.work), "config", "--local", "--get", "core.ignorecase"], success=False)
        self.assertIn(ignorecase.returncode, (0, 1))
        for kind in ("file", "symlink", "ignore", "ignore_alias"):
            with self.subTest(kind=kind):
                self.g("reset", "--hard", base)
                (self.work / ".gitignore").write_text("ignored/\n", encoding="utf-8")
                path = self.work / ".devlyn"
                if kind == "file":
                    path.write_text("owned file\n", encoding="utf-8")
                elif kind == "symlink":
                    path.symlink_to("product")
                else:
                    path.mkdir()
                    (path / (".GITIGNORE" if kind == "ignore_alias" else ".gitignore")).write_text("unrelated\n", encoding="utf-8")
                self.g("add", "-f", ".devlyn")
                self.g("commit", "-am", "tracked .devlyn " + kind)
                start = self.g("rev-parse", "HEAD")
                self.g("sparse-checkout", "init", "--no-cone")
                try:
                    if kind == "ignore_alias":
                        self.g("config", "core.ignorecase", "true")
                    self.g("sparse-checkout", "set", "/product")
                    self.assertFalse(os.path.lexists(path))
                    tree = self.root / kind
                    result, run = self.cli("allocate", "--repo", self.work, "--task", kind, "--branch", "task/" + kind,
                                           "--worktree", tree, "--local-base", start, success=False)
                    self.assertNotEqual(run.returncode, 0)
                    self.assertEqual(result["status"], "BLOCKED")
                    self.assertIn(str(tree / ".devlyn"), result["reason"])
                    receipt_dir = self.work / ".git/devlyn-completion" / hashlib.sha256(("task/" + kind).encode()).hexdigest()[:24]
                    self.assertIn(f"remove worktree {tree} and branch task/{kind}, delete receipt directory {receipt_dir}, then allocate again", result["reason"])
                    self.assertFalse(os.path.lexists(tree / ".devlyn"))
                    self.assertEqual(self.g("status", "--porcelain", "--untracked-files=all", work=tree), "")
                    self.assertEqual(self.g("write-tree", work=tree), self.g("rev-parse", start + "^{tree}"))
                finally:
                    self.g("sparse-checkout", "disable")
                    if kind == "ignore_alias":
                        if ignorecase.returncode == 0:
                            self.g("config", "core.ignorecase", ignorecase.stdout.strip())
                        else:
                            self.g("config", "--unset", "core.ignorecase")

    def test_case_sensitive_allocation_allows_distinct_devlyn_paths(self):
        # Prediction: with core.ignorecase=false, tracked .DEVLYN and .devlyn/.GITIGNORE are distinct from the
        # record paths: both allocate as owned, preserve the tracked file, and gain an ignored .devlyn/.gitignore.
        # Round 1 refuses both because its index guards always ignore case.
        with tempfile.TemporaryDirectory(dir=self.root) as scratch:
            probe = Path(scratch)
            (probe / ".DEVLYN").write_text("probe\n", encoding="utf-8")
            if (probe / ".devlyn").exists():
                self.skipTest("distinct .DEVLYN/.devlyn paths require a case-sensitive filesystem")
            (probe / ".GITIGNORE").write_text("probe\n", encoding="utf-8")
            if (probe / ".gitignore").exists():
                self.skipTest("distinct .GITIGNORE/.gitignore paths require a case-sensitive filesystem")
        self.g("config", "core.ignorecase", "false")
        base = self.g("rev-parse", "HEAD")
        for kind, relative in (("file_alias", ".DEVLYN"), ("ignore_alias", ".devlyn/.GITIGNORE")):
            with self.subTest(kind=kind):
                self.g("reset", "--hard", base)
                (self.work / ".gitignore").write_text("ignored/\n", encoding="utf-8")
                path = self.work / relative
                path.parent.mkdir(exist_ok=True)
                path.write_text("tracked alias\n", encoding="utf-8")
                self.g("add", "-f", relative)
                self.g("commit", "-am", "distinct .devlyn " + kind)
                result = self.allocate_local(kind, local_base=self.g("rev-parse", "HEAD"))
                self.assertEqual(result["status"], "ALLOCATED")
                self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["allocation"], "owned")
                self.assertEqual((self.task / relative).read_text(encoding="utf-8"), "tracked alias\n")
                self.assertEqual((self.task / ".devlyn/.gitignore").read_text(encoding="utf-8"), "*\n")
                for record in (".devlyn/acceptance.json", ".devlyn/loop/evidence"):
                    self.g("check-ignore", "-q", "--", record, work=self.task)
                self.assertEqual(self.g("status", "--porcelain", "--untracked-files=all", work=self.task), "")

    def test_allocation_with_literal_pathspecs_ignores_records(self):
        # Prediction: GIT_LITERAL_PATHSPECS=1 still allows an unignored base to allocate as owned and ignore records,
        # including with core.ignorecase=true; round 1 fails at check-ignore with exit 128.
        (self.work / ".gitignore").write_text("ignored/\n", encoding="utf-8")
        self.g("commit", "-am", "base without .devlyn ignore")
        self.g("config", "core.ignorecase", "true")
        self.env["GIT_LITERAL_PATHSPECS"] = "1"
        result = self.allocate_local("literal", local_base=self.g("rev-parse", "HEAD"))
        self.assertEqual(result["status"], "ALLOCATED")
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["allocation"], "owned")
        self.assertEqual((self.task / ".devlyn/.gitignore").read_text(encoding="utf-8"), "*\n")
        for record in (".devlyn/acceptance.json", ".devlyn/loop/evidence"):
            self.g("--no-literal-pathspecs", "check-ignore", "-q", "--", record, work=self.task)
        self.assertEqual(self.g("status", "--porcelain", "--untracked-files=all", work=self.task), "")

    def test_allocate_derives_repository(self):
        result, _ = self.cli("allocate", "--repo", self.work, "--task", "fixture",
            "--branch", "task/fixture", "--base", "main", "--worktree", self.root / "linked")
        self.assertEqual(result["status"], "ALLOCATED")
        self.assertEqual(read_json(Path(result["receipt"]))["repository"], "test/project")

    def test_allocate_derives_default_base(self):
        self.g("push", "origin", "main:refs/heads/release")
        self.configure(default_branch="release")
        for name, flags in (("explicit", ["--repository", "test/project"]), ("derived", [])):
            with self.subTest(name=name):
                result, _ = self.cli("allocate", "--repo", self.work, "--task", name,
                    "--branch", "task/" + name, "--worktree", self.root / name, *flags)
                self.assertEqual(result["status"], "ALLOCATED")
                receipt = read_json(Path(result["receipt"]))
                self.assertEqual((receipt["repository"], receipt["base"]), ("test/project", "release"))
                self.assertEqual(self.g("rev-parse", "HEAD", work=Path(result["worktree"])), receipt["baseline"])

    def test_allocate_rejects_nondefault_base_before_resources(self):
        self.configure(default_branch="release")
        self.g("update-ref", "-d", "refs/remotes/origin/main")
        refs, worktrees = self.g("show-ref"), self.g("worktree", "list", "--porcelain")
        result, process = self.cli("allocate", "--repo", self.work, "--task", "fixture",
            "--branch", "task/fixture", "--repository", "test/project", "--base", "main",
            "--worktree", self.root / "linked", success=False)
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(result["status"], "BLOCKED")
        for text in ("main", "release", "only to the default branch", "--local-base"):
            self.assertIn(text, result["reason"])
        self.assertEqual(self.g("show-ref"), refs)
        self.assertEqual(self.g("worktree", "list", "--porcelain"), worktrees)
        self.assertFalse((self.work / ".git/devlyn-completion").exists())
        self.assertFalse((self.root / "linked").exists())

    def test_allocate_rejects_derived_base_as_task_branch(self):
        self.configure(default_branch="release")
        refs = self.g("show-ref")
        result, process = self.cli("allocate", "--repo", self.work, "--task", "fixture",
            "--branch", "release", "--worktree", self.root / "linked", success=False)
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("cannot own a base/default branch", result["reason"])
        self.assertEqual(self.g("show-ref"), refs)
        self.assertEqual(self.g("branch", "--list", "release"), "")
        self.assertFalse((self.work / ".git/devlyn-completion").exists())
        self.assertFalse((self.root / "linked").exists())

    def test_allocate_rejects_explicit_repository_mismatch(self):
        result, process = self.cli("allocate", "--repo", self.work, "--task", "fixture",
            "--branch", "task/fixture", "--repository", "test/other", "--base", "main",
            "--worktree", self.root / "linked", success=False)
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(result, {"status": "BLOCKED", "reason": "repository differs from remote"})
        self.assertFalse((self.work / ".git/devlyn-completion").exists())
        self.assertFalse((self.root / "linked").exists())

    def test_allocate_base_with_same_named_tag(self):
        self.g("tag", "main")
        result = self.allocate()
        self.assertEqual(result["status"], "ALLOCATED")
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["base"], "main")

    def test_allocate_base_preserves_unicode_whitespace(self):
        base = "main\u00a0"
        self.g("switch", "-c", base)
        self.g("push", "origin", "HEAD:refs/heads/"+base)
        self.configure(default_branch=base)
        result = self.allocate(base=base)
        self.assertEqual(result["status"], "ALLOCATED")
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["base"], base)

    def assert_base_identity_rejected(self, actual, base):
        result, process = self.cli("allocate", "--repo", self.work, "--task", "fixture",
            "--branch", "task/fixture", "--repository", "test/project", "--base", base, "--worktree", self.root / "linked", success=False)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("refs/heads/"+base, result["reason"])
        head = self.run_cmd(["git", "-C", str(self.work), "symbolic-ref", "HEAD"]).stdout
        self.assertEqual(head, "refs/heads/" + actual + "\n")
        self.assertFalse((self.work / ".git/devlyn-completion").exists())
        self.assertNotEqual(self.run_cmd(["git", "-C", str(self.work), "show-ref", "--verify",
            "refs/heads/task/fixture"], success=False).returncode, 0)

    def test_allocate_rejects_trimmed_base_alias(self):
        self.g("switch", "-c", "main\u00a0")
        self.g("push", "origin", "HEAD:refs/heads/main\u00a0")
        self.run_cmd(["git", "--git-dir", str(self.bare), "update-ref", "-d", "refs/heads/main"])
        self.assert_base_identity_rejected("main\u00a0", "main")

    def test_allocate_rejects_short_base_alias(self):
        self.g("branch", "heads/main")
        self.g("tag", "main")
        self.configure(default_branch="heads/main")
        self.assert_base_identity_rejected("main", "heads/main")

    def test_allocate_uses_remote_base_with_dirty_foreign_anchor(self):
        baseline = self.g("rev-parse", "main")
        (self.work / "product").write_text("remote advance\n", encoding="utf-8")
        self.g("commit", "-am", "remote advance")
        self.g("push", "origin", "main")
        remote = self.g("rev-parse", "main")
        self.g("switch", "-c", "busy")
        (self.work / "product").write_text("local advance\n", encoding="utf-8")
        self.g("commit", "-am", "local advance")
        ahead = self.g("rev-parse", "HEAD")
        (self.work / "product").write_text("busy edits\n", encoding="utf-8")
        (self.work / "untracked").write_bytes(b"owner data")
        for name, local in (("behind", baseline), ("ahead", ahead)):
            self.g("update-ref", "refs/heads/main", local)
            before = self.anchor_state()
            result = self.allocate(name)
            self.assertEqual(result["status"], "ALLOCATED")
            self.assertEqual(json.loads(self.receipt.read_text())["baseline"], remote)
            self.assertEqual(self.g("rev-parse", "HEAD", work=self.task), remote)
            self.assertEqual(self.anchor_state(), before)
            self.assertEqual((self.work / "untracked").read_bytes(), b"owner data")
            self.assertFalse((self.work / ".git" / "FETCH_HEAD").exists())

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_disposable_scratch_cleans_for_local_only_and_preserves_source(self):
        result = self.allocate()
        scratch = Path(result["scratch"])
        (scratch / "target").mkdir()
        (scratch / "target" / "object").write_bytes(b"rebuildable")
        (self.task / "uncommitted-work").write_text("preserve")
        result, _ = self.cli("complete", "--receipt", self.receipt, "--local-only", "--writers-stopped")
        self.assertEqual(result["status"], "LOCAL_ONLY")
        self.assertFalse(any(scratch.iterdir()))
        self.assertEqual((self.task / "uncommitted-work").read_text(), "preserve")
        self.assertEqual(result["scratch_cleanup"]["logical_bytes_removed"], 11)
        result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped")
        self.assertEqual(result["status"], "SCRATCH_CLEAN")

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_scratch_rejects_active_writer_and_requires_owner_assertion(self):
        scratch = Path(self.allocate()["scratch"])
        result, _ = self.cli("clean-scratch", "--receipt", self.receipt, success=False)
        self.assertIn("--writers-stopped", result["reason"])
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=scratch)
        try:
            result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped", success=False)
            self.assertIn("active process", result["reason"])
            self.assertTrue(scratch.is_dir())
        finally:
            child.terminate()
            child.wait(timeout=5)
        self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped")

    def test_darwin_writer_scan_retains_all_holders_and_names_virtual_machines(self):
        from unittest.mock import Mock, call, patch
        pid = os.getpid() + 1
        vm = "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine"
        ordinary = f"active process {pid} uses task files; stop/yield actual writers before resume"
        vm_reason = (f"active process {pid} is a virtual machine (Docker Desktop or another Virtualization.framework VM) "
                     "and holds task files, as it can after a bind mount until restarted; "
                     "stop containers using them and restart the VM's app before resume")
        own = f"p{os.getpid()}\nn{self.work}\nn{self.work / 'product'}\n"
        lsof = call(["lsof", "-Fpn", "+D", str(self.work)], capture_output=True, text=True, encoding="utf-8")
        executable = Mock()
        with patch.object(sys, "platform", "darwin"), patch.object(subprocess, "run") as run, patch.dict(globals(), darwin_executable=executable):
            for path, reason in ((vm, vm_reason), (vm.replace("VirtualMachine", "EventTap"), ordinary),
                                 ("/bin/bash", ordinary), (None, ordinary)):
                for name in ("product", "product\u2028p", "product\u2029p"):
                    with self.subTest(executable=path, name=name):
                        run.reset_mock()
                        executable.reset_mock()
                        executable.return_value = path
                        records = (f"p{os.getpid()}\nn{self.work / name}\np{pid}\n"
                                   f"n{self.work / ('product' if name == 'product' else 'held')}\n")
                        run.return_value = subprocess.CompletedProcess([], 0, records, "")
                        with self.assertRaises(WriterActive) as raised:
                            stopped_writers(self.work)
                        self.assertEqual(str(raised.exception), reason)
                        self.assertEqual(run.call_args_list, [lsof])
                        executable.assert_called_once_with(pid)
            run.reset_mock()
            executable.reset_mock()
            run.return_value = subprocess.CompletedProcess([], 0, own, "")
            stopped_writers(self.work)
            self.assertEqual(run.call_args_list, [lsof])
            executable.assert_not_called()
            for code, stderr in ((0, "warning"), (1, "warning"), (2, ""), (-1, "")):
                with self.subTest(code=code, stderr=stderr):
                    run.return_value = subprocess.CompletedProcess([], code, f"p{pid}\nn{self.work}\n", stderr)
                    with self.assertRaises(WritersUnobservable):
                        stopped_writers(self.work)
                    executable.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 1, "", "")
            stopped_writers(self.work)
            executable.assert_not_called()

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS proc_pidpath")
    def test_darwin_executable(self):
        from unittest.mock import patch
        with self.subTest(process="self"):
            executable = darwin_executable(os.getpid())
            self.assertEqual(executable, os.path.realpath(executable))
            self.assertTrue(os.path.isfile(executable))
            self.assertTrue(os.access(executable, os.X_OK))
        with self.subTest(process="reaped"):
            with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
                child.wait(timeout=5)
            self.assertIsNone(darwin_executable(child.pid))
        with self.subTest(error="lookup failed"), patch.object(ctypes, "CDLL") as library:
            library.return_value.proc_pidpath.return_value = 0
            self.assertIsNone(darwin_executable(os.getpid()))
        with self.subTest(error="library unavailable"), patch.object(ctypes, "CDLL", side_effect=OSError("libproc unavailable")):
            self.assertIsNone(darwin_executable(os.getpid()))

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS lsof descriptor access")
    def test_darwin_real_read_only_descriptors_and_scripts_block(self):
        script = self.work / "loop.sh"
        script.write_text("printf 'ready\\n'\nwhile :; do sleep 1; done\n", encoding="utf-8")
        for command in ([sys.executable, "-c",
                         "import os, sys, time; f = open(sys.argv[1], 'rb'); "
                         "d = os.open(sys.argv[2], os.O_RDONLY); print('ready', flush=True); time.sleep(30)",
                         str(self.work / "product"), str(self.work)], ["/bin/bash", str(script)]):
            with self.subTest(command=command[0]):
                child = subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE, text=True)
                try:
                    self.assertEqual(child.stdout.readline(), "ready\n")
                    with self.assertRaisesRegex(WriterActive, f"active process {child.pid} uses task files"):
                        stopped_writers(self.work)
                finally:
                    child.kill()
                    child.wait(timeout=5)
                    child.stdout.close()

    def test_linux_writer_scan_continues_after_vanished_fd(self):
        from unittest.mock import patch
        process = Path("/proc") / str(os.getpid() + 1)
        vanished, active = process / "fd/0", process / "fd/1"
        iterdir, readlink = Path.iterdir, os.readlink
        def entries(path):
            if path == Path("/proc"):
                return iter([process])
            if path == process / "fd":
                return iter([vanished, active])
            return iterdir(path)
        def target(path, *args, **kwargs):
            if path == process / "cwd":
                return str(self.root)
            if path == vanished:
                raise FileNotFoundError(path)
            if path == active:
                return str(self.work / "product")
            return readlink(path, *args, **kwargs)
        with patch.object(sys, "platform", "linux"), patch.object(Path, "iterdir", entries), patch.object(os, "readlink", target):
            with self.assertRaisesRegex(WriterActive, "active process " + process.name):
                stopped_writers(self.work)

    def linux_unobservable_process(self, status, *, missing_cwd=False, active_fd=False):
        from unittest.mock import patch
        process = Path("/proc") / str(os.getpid() + 1)
        original_entries, original_text, original_link = Path.iterdir, Path.read_text, os.readlink
        def entries(path):
            if path == Path("/proc"):
                return iter([process])
            if path == process / "fd":
                if missing_cwd:
                    return iter([process / "fd/3"] if active_fd else [])
                raise PermissionError(path)
            return original_entries(path)
        def text(path, *args, **kwargs):
            if path == process / "status":
                if isinstance(status, Exception):
                    raise status
                return status
            return original_text(path, *args, **kwargs)
        def link(path, *args, **kwargs):
            if path == process / "cwd":
                raise FileNotFoundError(path)
            if path == process / "fd/3":
                return str(self.work / "product")
            return original_link(path, *args, **kwargs)
        with patch.object(sys, "platform", "linux"), patch.object(Path, "iterdir", entries), patch.object(Path, "read_text", text), patch.object(os, "readlink", link):
            stopped_writers(self.work)

    def test_linux_writer_scan_accepts_confirmed_single_thread_zombie(self):
        self.linux_unobservable_process("Name:\tgit\nState:\tZ (zombie)\nThreads:\t1\n")

    def test_linux_writer_scan_retains_denied_live_or_threaded_process(self):
        # The leader may be Z after pthread_exit while sibling threads write.
        for state, threads in (("Z (zombie)", "2"), ("R (running)", "1"), ("S (sleeping)", "1"), ("T (stopped)", "1")):
            with self.subTest(state=state, threads=threads):
                with self.assertRaises(WritersUnobservable):
                    self.linux_unobservable_process(f"State:\t{state}\nThreads:\t{threads}\n")

    def test_linux_writer_scan_retains_unknown_zombie_status(self):
        for status in ("", "State:\tZ (zombie)\n", "Threads:\t1\n", "State:\tZ (zombie)\nThreads:\tunknown\n",
                       PermissionError("status denied"), FileNotFoundError("exited before terminal evidence")):
            with self.subTest(status=str(status)):
                with self.assertRaises(WritersUnobservable):
                    self.linux_unobservable_process(status)

    def test_linux_missing_cwd_checks_threads_and_remaining_fds(self):
        self.linux_unobservable_process("State:\tZ (zombie)\nThreads:\t1\n", missing_cwd=True)
        self.linux_unobservable_process(FileNotFoundError("process exited"), missing_cwd=True)
        self.linux_unobservable_process("State:\tS (sleeping)\nThreads:\t1\n", missing_cwd=True)
        with self.assertRaises(WriterActive):
            self.linux_unobservable_process("State:\tS (sleeping)\nThreads:\t1\n", missing_cwd=True, active_fd=True)
        for status in ("State:\tZ (zombie)\nThreads:\t2\n", "State:\tS (sleeping)\nThreads:\t2\n", ""):
            with self.subTest(status=status):
                with self.assertRaises(WritersUnobservable):
                    self.linux_unobservable_process(status, missing_cwd=True)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux proc and unreaped child")
    def test_linux_real_zombie_allows_only_attested_scratch_cleanup(self):
        scratch = Path(self.allocate()["scratch"])
        (scratch / "artifact").write_text("rebuildable")
        child = os.fork()
        if child == 0:
            os._exit(0)
        try:
            os.waitid(os.P_PID, child, os.WEXITED | os.WNOWAIT)
            state = (Path("/proc") / str(child) / "status").read_text()
            self.assertRegex(state, r"State:\s+Z \(zombie\)")
            self.assertRegex(state, r"Threads:\s+1\n")
            result, _ = self.cli("clean-scratch", "--receipt", self.receipt, success=False)
            self.assertIn("--writers-stopped", result["reason"])
            self.assertTrue((scratch / "artifact").exists())
            result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped")
            self.assertEqual(result["status"], "SCRATCH_CLEAN")
            self.assertFalse(any(scratch.iterdir()))
        finally:
            os.waitpid(child, 0)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux pthread leader state")
    def test_linux_real_zombie_leader_retains_live_sibling_writer(self):
        import time
        scratch = Path(self.allocate()["scratch"])
        heartbeat = scratch / "heartbeat"
        code = """import ctypes, pathlib, sys, threading, time
path = pathlib.Path(sys.argv[1])
def worker():
    with path.open('w') as stream:
        while True:
            stream.write('x'); stream.flush(); time.sleep(.01)
threading.Thread(target=worker).start()
ctypes.CDLL(None).pthread_exit(None)
"""
        child = subprocess.Popen([sys.executable, "-c", code, str(heartbeat)], cwd=self.root)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = (Path("/proc") / str(child.pid) / "status").read_text()
                if re.search(r"State:\s+Z \(zombie\)", status) and heartbeat.exists():
                    break
                time.sleep(.01)
            else:
                self.fail("threaded zombie fixture did not become ready")
            self.assertRegex(status, r"Threads:\s+2\n")
            before = heartbeat.stat().st_size
            result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped", success=False)
            self.assertIn("unknown process", result["reason"])
            self.assertTrue(heartbeat.exists())
            deadline = time.monotonic() + 5
            while heartbeat.stat().st_size <= before and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertGreater(heartbeat.stat().st_size, before)
        finally:
            child.kill()
            child.wait(timeout=5)

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_scratch_rejects_redirect_and_git_data_but_does_not_follow_child_links(self):
        scratch = Path(self.allocate()["scratch"])
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep").write_text("source")
        retained = scratch.with_name("retained")
        scratch.rename(retained)
        scratch.symlink_to(outside, target_is_directory=True)
        result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped", success=False)
        self.assertIn("redirected", result["reason"])
        scratch.unlink()
        retained.rename(scratch)
        (scratch / ".GiT").write_text("gitdir: elsewhere")
        result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped", success=False)
        self.assertIn("Git recovery data", result["reason"])
        (scratch / ".GiT").unlink()
        (scratch / "external-link").symlink_to(outside, target_is_directory=True)
        self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped")
        self.assertEqual((outside / "keep").read_text(), "source")

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_scratch_reuse_and_partial_cleanup_keep_original_identity(self):
        scratch = Path(self.allocate()["scratch"])
        (scratch / "first-build").write_bytes(b"first")
        self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped")
        (scratch / "resumed-build").write_bytes(b"next")
        result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped")
        self.assertEqual(result["scratch_cleanup"]["logical_bytes_removed"], 4)
        self.assertFalse(any(scratch.iterdir()))
        scratch.rename(scratch.with_name("original"))
        scratch.mkdir()
        (scratch / "foreign").write_text("preserve")
        result, _ = self.cli("clean-scratch", "--receipt", self.receipt, "--writers-stopped", success=False)
        self.assertIn("replaced", result["reason"])
        self.assertIn("--writers-stopped", result["resume"])
        self.assertEqual((scratch / "foreign").read_text(), "preserve")

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_scratch_refusal_does_not_block_local_only_delivery(self):
        scratch = Path(self.allocate()["scratch"])
        (scratch / ".git").mkdir()
        result, _ = self.cli("complete", "--receipt", self.receipt, "--local-only", "--writers-stopped")
        self.assertEqual(result["status"], "LOCAL_ONLY")
        self.assertEqual(result["scratch_cleanup"]["status"], "RETAINED")
        self.assertIn("Git recovery data", result["scratch_cleanup"]["reason"])
        self.assertEqual(json.loads(self.receipt.read_text())["scratch_cleanup"]["status"], "RETAINED")
        self.assertTrue((scratch / ".git").is_dir())

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_scratch_refusal_reports_delivery_separately(self):
        scratch = Path(self.allocate()["scratch"])
        self.accept()
        (scratch / ".git").mkdir()
        result, _ = self.cli("complete", "--receipt", self.receipt, "--acceptance", self.acceptance, "--writers-stopped", "--mode", "auto")
        self.assertEqual(result["status"], "CLEANUP_PENDING")
        self.assertEqual(result["delivery_status"], "COMPLETE")
        self.assertEqual(result["scratch_cleanup"]["status"], "RETAINED")
        self.assertIn("--writers-stopped", result["scratch_cleanup"]["resume"])
        self.assertIn("--writers-stopped", result["resume"])
        (scratch / ".git").rmdir()
        result, _ = self.cli("complete", "--receipt", self.receipt, "--writers-stopped")
        self.assertEqual(result["status"], "COMPLETE")

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_scratch_mount_and_scan_failure_preserve_contents(self):
        from unittest.mock import patch
        scratch = Path(self.allocate()["scratch"])
        (scratch / "keep").write_text("retained")
        receipt = json.loads(self.receipt.read_text())
        with patch.dict(clean_scratch.__globals__, {"scratch_mounts": lambda: [scratch / "same-device-bind"]}):
            with self.assertRaisesRegex(CompletionError, "mounted filesystem"):
                clean_scratch(receipt, self.receipt, True)
        def failed_walk(*args, **kwargs):
            kwargs["onerror"](PermissionError("unreadable subtree"))
        with patch.object(os, "walk", failed_walk):
            with self.assertRaisesRegex(PermissionError, "unreadable subtree"):
                clean_scratch(receipt, self.receipt, True)
        self.assertEqual((scratch / "keep").read_text(), "retained")

    def test_windows_empty_scratch_is_clean_and_scratch_with_files_is_retained(self):
        # Prediction: on win32, where safe scratch removal is unsupported, an empty scratch records CLEAN with 0 bytes and
        # one that holds a file stays with it. Before: both refused.
        from unittest.mock import patch
        scratch = Path(self.allocate()["scratch"])
        receipt = read_json(self.receipt)
        clean = {"status": "CLEAN", "logical_bytes_removed": 0}
        with patch.object(sys, "platform", "win32"), patch.object(shutil.rmtree, "avoids_symlink_attacks", False):
            self.assertEqual((clean_scratch(receipt, self.receipt, True), read_json(self.receipt)["scratch_cleanup"]), (clean, clean))
            (scratch / "build").write_bytes(b"output")
            with self.assertRaisesRegex(CompletionError, "safe scratch removal unsupported"):
                clean_scratch(receipt, self.receipt, True)
        self.assertEqual((scratch / "build").read_bytes(), b"output")

    def test_scratch_mount_table_parsing_preserves_ambiguous_literal_paths(self):
        from unittest.mock import patch
        target = "/task/scratch/name on inside\\040literal"
        with patch.object(sys, "platform", "darwin"), patch.dict(scratch_mounts.__globals__, {
            "command": lambda args: "device on source on " + target + " (local, journaled)",
        }):
            self.assertIn(Path(target).resolve(), scratch_mounts())
        alias = self.root / "scratch-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with patch.object(sys, "platform", "darwin"), patch.dict(scratch_mounts.__globals__, {
            "command": lambda args: "device on " + str(alias / "mounted") + " (local)",
        }):
            self.assertEqual(scratch_mounts(), [(self.root / "mounted").resolve()])
        with patch.object(sys, "platform", "linux"), patch.object(Path, "read_text", return_value="truncated row"):
            with self.assertRaisesRegex(CompletionError, "cannot parse mount table"):
                scratch_mounts()

    def accept(self, *, unchanged=False, task="fixture"):
        if not unchanged:
            (self.task / "product").write_text("accepted\n", encoding="utf-8")
            self.g("add", "product", work=self.task)
            self.g("commit", "-m", "scoped task", work=self.task)
        self.sha = self.g("rev-parse", "HEAD", work=self.task)
        evidence = self.task / ".devlyn"
        evidence.mkdir(exist_ok=True)
        (evidence / "checks.txt").write_text("actual fixture check: accepted bytes\n", encoding="utf-8")
        a = {"kind": "direct", "task": task, "source_sha": self.sha,
             "checks": [{"command": "fixture byte assertion", "evidence": ".devlyn/checks.txt"}]}
        self.assertEqual((self.task / "product").read_text(encoding="utf-8"), "baseline\n" if unchanged else "accepted\n")
        self.acceptance = evidence / "acceptance.json"
        self.acceptance.write_text(json.dumps(a), encoding="utf-8")

    def complete(self, *args, success=True, cwd=None, acceptance=True):
        command_args = ["complete", "--receipt", self.receipt]
        if acceptance:
            command_args += ["--acceptance", self.acceptance]
        return self.cli(*command_args, *args, success=success, cwd=cwd)

    def test_unchanged_at_base_cleans_without_publication(self):
        # Prediction: equality with base settles without push/PR, preserving custody and removing the tree, ref and scratch output.
        self.allocate(); self.accept(unchanged=True)
        records = records_manifest(self.task)
        scratch = self.receipt.parent / "scratch"
        (scratch / "build").write_bytes(b"temporary output")
        result, _ = self.complete("--writers-stopped")
        self.assertEqual((result["status"], result["pr"]), ("COMPLETE", None))
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        self.assertEqual((result["scratch_cleanup"]["status"], list(scratch.iterdir())), ("CLEAN", []))
        self.assertEqual(records_manifest(self.receipt.parent / "records"), records)
        receipt = read_json(self.receipt)
        verify_files(self.receipt.parent / "custody", receipt["files"])
        self.assertEqual(self.g("rev-parse", receipt["recovery_ref"]), self.sha)
        d = read_json(self.data)
        self.assertEqual((d["pushs"], d.get("creates", 0), d.get("deletes", 0)), (0, 0, 0))

    def test_unchanged_ancestor_cleans_in_pr_mode(self):
        # Prediction: only the freshly fetched base contains the accepted ancestor; PR mode cleans without publication.
        self.allocate(); self.accept()
        stale = self.g("rev-parse", "refs/remotes/origin/main")
        advanced = self.g("commit-tree", self.sha + "^{tree}", "-p", self.sha, "-m", "advance remote base")
        self.g("push", "origin", advanced + ":refs/heads/main")
        self.configure(pushs=0)
        self.g("update-ref", "refs/remotes/origin/main", stale)
        for ref in ("main", "refs/remotes/origin/main"):
            self.assertEqual(self.run_cmd(["git", "-C", str(self.work), "merge-base", "--is-ancestor",
                                          self.sha, ref], success=False).returncode, 1)
        result, _ = self.complete("--mode", "pr", "--writers-stopped")
        self.assertEqual((result["status"], result["pr"]), ("COMPLETE", None))
        self.assertEqual(self.g("rev-parse", "refs/remotes/origin/main"), advanced)
        self.assertEqual(self.g("rev-parse", "main"), stale)
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        d = read_json(self.data)
        self.assertEqual((d["pushs"], d.get("creates", 0)), (0, 0))

    def test_unchanged_old_pushed_receipt_resumes_with_exact_delete(self):
        # Prediction: a pushed receipt without a PR resumes with only the exact-lease deletion and settles COMPLETE.
        from unittest.mock import Mock, patch
        self.allocate(); self.accept(unchanged=True)
        self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance)
        self.g("push", "origin", self.sha + ":refs/heads/task/fixture")
        receipt = read_json(self.receipt)
        receipt["pushed"] = True
        atomic_json(self.receipt, receipt)
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=False, writers_stopped=True)
        run = Mock(wraps=gref)
        with patch.dict(os.environ, self.env), patch.dict(complete.__globals__, gref=run):
            result = complete(args)
        pushes = [call.args[1:] for call in run.call_args_list if call.args[1] == "push"]
        self.assertEqual(pushes, [("push", "--force-with-lease=refs/heads/task/fixture:" + self.sha, "origin", ":refs/heads/task/fixture")])
        self.assertEqual((result["status"], result["pr"]), ("COMPLETE", None))
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        d = read_json(self.data)
        self.assertEqual((d["pushs"], d.get("creates", 0), d["deletes"]), (1, 0, 1))

    def test_managed_local_only_scratch_cleanup_requires_closure_without_removal(self):
        from unittest.mock import patch
        self.allocate(); self.accept(unchanged=True)
        self.cli('accept', '--receipt', self.receipt, '--acceptance', self.acceptance)
        receipt = read_json(self.receipt)
        receipt.update(mode='managed', allocation='managed_owned', storage={'decision': {'registration': {'fixture': True}}, 'request': {'operation_id': 'saved'}, 'result': {
            'closure_result': {'established_by': 'never_admitted', 'operation_id': 'saved'}}})
        atomic_json(self.receipt, receipt)
        (self.receipt.parent / 'scratch/cache').write_text('scratch')
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=True, writers_stopped=True)
        with patch.dict(os.environ, self.env), patch.dict(complete.__globals__, managed_registration=lambda receipt, **kwargs: {},
                managed_removal_gate=lambda *args: self.fail('scratch began checkout removal'),
                stopped_writers=lambda work: None, scratch_mounts=lambda: []):
            result = complete(args)
        self.assertEqual((result['status'], result['scratch_cleanup']['status']), ('LOCAL_ONLY', 'CLEAN'))
        self.assertNotIn('removal_request', read_json(self.receipt)['storage'])
        self.assertTrue(self.task.exists())

    def test_managed_storage_outage_after_delivery_is_cleanup_pending(self):
        from unittest.mock import patch
        self.allocate(); self.accept(unchanged=True)
        self.cli('accept', '--receipt', self.receipt, '--acceptance', self.acceptance)
        receipt = read_json(self.receipt)
        receipt.update(mode='managed', allocation='managed_owned', storage={'decision': {'registration': {'fixture': True}}, 'request': {'operation_id': 'saved'}, 'result': {
            'closure_result': {'established_by': 'never_admitted', 'operation_id': 'saved'}}})
        atomic_json(self.receipt, receipt)
        def outage(*args, **kwargs):
            error = CompletionError('authority offline')
            error.storage_error = {'code': 'storage_unavailable'}
            raise error
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=False, writers_stopped=True)
        with patch.dict(os.environ, self.env), patch.dict(complete.__globals__, managed_registration=lambda receipt, **kwargs: {}, remove_delivered=outage):
            result = complete(args)
        self.assertEqual((result['status'], result['delivery_status']), ('CLEANUP_PENDING', 'COMPLETE'))
        self.assertIn('complete --receipt', result['resume'])
        self.assertIn('authority offline', result['workspace_cleanup']['reason'])
        self.assertTrue(self.task.exists())

    def test_reconcile_managed_storage_outage_preserves_complete_delivery(self):
        from unittest.mock import patch
        self.allocate(); self.accept(unchanged=True)
        self.cli('accept', '--receipt', self.receipt, '--acceptance', self.acceptance)
        receipt = read_json(self.receipt)
        receipt.update(mode='managed', allocation='managed_owned', delivery='COMPLETE', writers_released=True,
                       storage={'decision': {'registration': {'fixture': True}}, 'request': {'operation_id': 'saved'}, 'result': {'closure_result': {'established_by': 'never_admitted', 'operation_id': 'saved'}}})
        atomic_json(self.receipt, receipt)
        calls = []
        def outage(*args, **kwargs):
            calls.append(args)
            error = CompletionError('authority offline during reconciliation')
            error.storage_error = {'code': 'storage_unavailable'}
            raise error
        with patch.dict(os.environ, self.env), patch.dict(reconcile.__globals__, managed_registration=lambda receipt, **kwargs: {}, remove_delivered=outage):
            [result] = reconcile(Path(receipt['common_gitdir']), self.receipt.with_name('other.json'), self.work)
        self.assertEqual(len(calls), 1)
        self.assertEqual((result['status'], result['delivery_status']), ('CLEANUP_PENDING', 'COMPLETE'))
        self.assertEqual(result['workspace_cleanup']['reason'], 'authority offline during reconciliation')
        self.assertIn('complete --receipt', result['resume'])
        self.assertTrue(self.task.exists())

    def test_unchanged_writer_retention_resumes_to_complete(self):
        # Prediction: either writer refusal settles delivery but retains the tree/ref; resume cleans without push/PR.
        from unittest.mock import Mock, patch
        self.allocate(); self.accept(unchanged=True)
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=str(self.acceptance), mode=None, local_only=False, writers_stopped=True)
        for error in (WriterActive, WritersUnobservable):
            with self.subTest(error=error.__name__), patch.dict(os.environ, self.env), \
                    patch.dict(complete.__globals__, stopped_writers=Mock(side_effect=error("fixture writer retention"))):
                result = complete(args)
            self.assertEqual((result["status"], result["delivery_status"], result["pr"]), ("CLEANUP_PENDING", "COMPLETE", None))
            self.assertEqual(result["workspace_cleanup"]["status"], "RETAINED")
            self.assertIn(str(self.receipt), result["workspace_cleanup"]["resume"])
            self.assertTrue(self.task.exists())
            self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
        result, _ = self.complete(acceptance=False)
        self.assertEqual((result["status"], result["pr"], result["workspace_cleanup"]), ("COMPLETE", None, None))
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        d = read_json(self.data)
        self.assertEqual((d["pushs"], d.get("creates", 0)), (0, 0))

    def test_unchanged_failed_final_receipt_write_raises_and_resumes_to_complete(self):
        # Prediction: every removal finished and only the final status-COMPLETE record write fails, so complete raises
        # that error and the printed resume ends COMPLETE. Before: retained as CLEANUP_PENDING on a COMPLETE receipt,
        # which every resume reported again.
        from unittest.mock import patch
        self.allocate(); self.accept(unchanged=True)
        self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance)
        real, failed = atomic_json, []
        def final_write_fails(path, value):
            real(path, value)
            if value.get("status") == "COMPLETE" and "workspace_cleanup" not in value and not failed:
                failed.append(path)
                raise OSError(5, "fixture final receipt write failure")
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=False, writers_stopped=True)
        with patch.dict(os.environ, self.env), patch.dict(complete.__globals__, atomic_json=final_write_fails):
            with self.assertRaises(OSError):
                complete(args)
        self.assertFalse(self.task.exists())
        result, _ = self.complete("--writers-stopped", acceptance=False)
        self.assertEqual((result["status"], result["workspace_cleanup"]), ("COMPLETE", None))

    def test_unchanged_removal_os_error_is_retained_with_delivery_complete(self):
        # Prediction: an OSError raised while the workspace is removed (the records copy) is retained like a refusal:
        # delivery COMPLETE, CLEANUP_PENDING naming the error, tree and task ref kept. Fails if only CompletionError is retained.
        from unittest.mock import patch
        self.allocate(); self.accept(unchanged=True)
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=str(self.acceptance), mode=None, local_only=False, writers_stopped=True)
        with patch.dict(os.environ, self.env), \
                patch.object(shutil, "copytree", side_effect=OSError(errno.ENOSPC, "fixture records copy failure")):
            result = complete(args)
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("fixture records copy failure", result["workspace_cleanup"]["reason"])
        self.assertEqual(read_json(self.receipt)["delivery"], "COMPLETE")
        self.assertTrue(self.task.exists())
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)

    def test_unchanged_writer_retention_reconciles_on_allocate(self):
        # Prediction: the next allocation retries on-base delivery once writer observation succeeds.
        from unittest.mock import Mock, patch
        self.allocate(); self.accept(unchanged=True)
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=str(self.acceptance), mode=None, local_only=False, writers_stopped=True)
        with patch.dict(os.environ, self.env), \
                patch.dict(complete.__globals__, stopped_writers=Mock(side_effect=WriterActive("fixture writer retention"))):
            result = complete(args)
        self.assertEqual((result["status"], result["delivery_status"], result["pr"]), ("CLEANUP_PENDING", "COMPLETE", None))
        self.assertEqual(result["workspace_cleanup"]["status"], "RETAINED")
        receipt, task = self.receipt, self.task
        result = self.allocate("next")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertFalse(task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")

    def test_unchanged_settled_resume_blocks_after_base_rewind(self):
        # Prediction: settled delivery never republishes after base rewind; cleanup blocks with the tree and refs kept.
        from unittest.mock import Mock, patch
        self.allocate(); self.accept()
        base = self.g("rev-parse", "main")
        self.g("push", "origin", self.sha + ":refs/heads/main")
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=str(self.acceptance), mode=None, local_only=False, writers_stopped=True)
        with patch.dict(os.environ, self.env), \
                patch.dict(complete.__globals__, stopped_writers=Mock(side_effect=WriterActive("fixture writer retention"))):
            result = complete(args)
        self.assertEqual((result["status"], result["delivery_status"], result["pr"]), ("CLEANUP_PENDING", "COMPLETE", None))
        self.assertIsNone(read_json(self.receipt).get("status"))
        self.g("push", "origin", "+" + base + ":refs/heads/main")
        self.configure(pushs=0)
        for mode in ("auto", "pr"):
            with self.subTest(mode=mode):
                result, _ = self.complete("--mode", mode, acceptance=False, success=False)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn("merge-base:", result["reason"])
                self.assertTrue(self.task.exists())
                receipt = read_json(self.receipt)
                self.assertEqual(receipt["delivery"], "COMPLETE")
                self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
                self.assertEqual(self.g("rev-parse", receipt["recovery_ref"]), self.sha)
                self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
                d = read_json(self.data)
                self.assertEqual((d["pushs"], d.get("creates", 0), d.get("merges", 0)), (0, 0, 0))

    def test_unchanged_interrupted_cleanup_refuses_local_only(self):
        # Prediction: both cleanup checkpoints prevent local-only relabeling before delivery is persisted.
        from unittest.mock import Mock, patch
        self.allocate(); self.accept(unchanged=True)
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=str(self.acceptance), mode=None, local_only=False, writers_stopped=True)
        for retained in (True, False):
            with self.subTest(retained=retained), patch.dict(os.environ, self.env), \
                    patch.dict(complete.__globals__,
                               stopped_writers=Mock(side_effect=WriterActive("fixture writer retention") if retained else None),
                               completion_result=Mock(side_effect=RuntimeError("fixture interruption"))):
                with self.assertRaisesRegex(RuntimeError, "fixture interruption"):
                    complete(args)
                receipt = read_json(self.receipt)
                self.assertIsNone(receipt.get("delivery"))
                self.assertFalse(receipt.get("pushed"))
                self.assertEqual("workspace_cleanup" in receipt, retained)
                self.assertEqual(receipt.get("status"), None if retained else "COMPLETE")
                result, _ = self.complete("--local-only", acceptance=False, success=False)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn("already COMPLETE", result["reason"])
                self.assertFalse(read_json(self.receipt).get("local_only"))
        self.assertEqual(self.complete(acceptance=False)[0]["status"], "COMPLETE")

    def test_merged_foreign_remote_head_records_merge_and_retains_ref(self):
        # Prediction: merged PRs record merge evidence and reach cleanup's remote-ref retention guard, which keeps both
        # task refs and leaves the merged delivery COMPLETE (CLEANUP_PENDING). Before: BLOCKED, delivery unrecorded.
        self.allocate(); self.accept()
        self.complete("--mode", "pr")
        self.run_cmd(["gh", "pr", "merge", "1", "--merge", "--match-head-commit", self.sha,
                      "--repo", "github.com/test/project"])
        self.g("commit", "--allow-empty", "-m", "foreign commit")
        foreign = self.g("rev-parse", "HEAD")
        self.g("push", "origin", "+" + foreign + ":refs/heads/task/fixture")
        result, _ = self.complete("--writers-stopped")
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("remote branch changed after merge; retain ref", result["workspace_cleanup"]["reason"])
        self.assertEqual(read_json(self.receipt)["merge"], read_json(self.data)["prs"][0])
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], foreign)
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)

    def test_merged_task_branch_checked_out_elsewhere_keeps_both_task_refs(self):
        # Prediction: with the task branch also checked out in another worktree, the merged delivery is COMPLETE and
        # reports CLEANUP_PENDING naming that worktree; neither task ref is deleted. Once that worktree leaves the branch,
        # the printed resume deletes both. Before: BLOCKED, delivery unrecorded.
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        other = self.root / "other"
        self.g("worktree", "add", "--force", str(other), "task/fixture")
        result, _ = self.complete()
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("task branch is still checked out at " + str(other), result["workspace_cleanup"]["reason"])
        self.assertEqual(read_json(self.receipt)["delivery"], "COMPLETE")
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
        self.g("switch", "--detach", work=other)
        result, _ = self.cli(*shlex.split(result["resume"])[2:])
        self.assertEqual((result["status"], result["workspace_cleanup"]), ("COMPLETE", None))
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")

    def test_delivery_evidence_failure_blocks_with_delivery_unrecorded(self):
        # Prediction: evidence is checked before any removal, so a PR view that is not merge evidence, or a changed
        # custody manifest, stops completion BLOCKED with delivery left at PR and nothing removed. Unchanged on origin/main;
        # fails if the evidence checks move inside the retention boundary.
        self.allocate(); self.accept()
        self.assertEqual(self.complete("--mode", "pr", "--writers-stopped")[0]["status"], "PR")
        pr = read_json(self.data)["prs"][0]
        manifest = self.receipt.parent / "manifest.json"
        for case, reason in (("merge evidence", "actual matching merge evidence is required"),
                             ("custody manifest", "custody manifest changed")):
            with self.subTest(case=case):
                if case == "merge evidence":
                    self.configure(prs=[dict(pr, state="MERGED", mergedAt=None, mergeCommit=None)])
                else:
                    self.configure(prs=[pr])
                    self.merge_pr()
                    manifest.write_text("{}\n", encoding="utf-8")
                result, r = self.complete(success=False)
                self.assertEqual((r.returncode, result["status"]), (1, "BLOCKED"))
                self.assertIn(reason, result["reason"])
                receipt = read_json(self.receipt)
                self.assertEqual((receipt["delivery"], receipt.get("status")), ("PR", None))
                self.assertNotIn("workspace_cleanup", receipt)
                self.assertTrue(self.task.exists())
                self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
                self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)

    def test_managed_delivery_evidence_failure_raises_with_delivery_unrecorded(self):
        # Prediction: a managed receipt's changed custody manifest also raises before any removal, delivery unrecorded.
        # Before: retained as CLEANUP_PENDING with delivery COMPLETE.
        from unittest.mock import patch
        self.allocate(); self.accept(unchanged=True)
        self.cli('accept', '--receipt', self.receipt, '--acceptance', self.acceptance)
        receipt = read_json(self.receipt)
        receipt.update(mode='managed', allocation='managed_owned', storage={'decision': {'registration': {'fixture': True}}, 'request': {'operation_id': 'saved'}, 'result': {
            'closure_result': {'established_by': 'never_admitted', 'operation_id': 'saved'}}})
        atomic_json(self.receipt, receipt)
        (self.receipt.parent / 'manifest.json').write_text('{}\n', encoding='utf-8')
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=False, writers_stopped=True)
        with patch.dict(os.environ, self.env), patch.dict(complete.__globals__, managed_registration=lambda receipt, **kwargs: {}):
            with self.assertRaisesRegex(CompletionError, 'custody manifest changed'):
                complete(args)
        receipt = read_json(self.receipt)
        self.assertEqual((receipt.get('delivery'), receipt.get('status')), (None, None))
        self.assertNotIn('workspace_cleanup', receipt)
        self.assertTrue(self.task.exists())

    def test_remote_retargeted_during_delivery_checks_blocks_with_delivery_unrecorded(self):
        # Prediction: origin is retargeted, after the first URL check, to another repository whose base holds the accepted
        # commit, so both ancestry checks pass against it; the URL recheck after them stops completion BLOCKED with delivery
        # unrecorded and nothing removed. Before: the tree was removed, the deletion-time URL refusal was retained and
        # delivery was recorded COMPLETE for the receipt's repository, whose base lacks the commit.
        from unittest.mock import patch
        self.allocate(); self.accept()
        fork = self.root / "fork.git"
        self.run_cmd(["git", "clone", "--bare", "--quiet", str(self.bare), str(fork)])
        self.g("push", str(fork), self.sha + ":refs/heads/main", work=self.task)
        bare = ["git", "--git-dir", str(self.bare)]
        base = self.run_cmd([*bare, "rev-parse", "refs/heads/main"]).stdout.strip()
        real, retargeted = repo_policy, []
        def retarget(receipt, **kwargs):
            if not retargeted:
                self.g("remote", "set-url", "origin", str(fork))
                retargeted.append(str(fork))
            return real(receipt, **kwargs)
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=str(self.acceptance), mode=None, local_only=False, writers_stopped=True)
        with patch.dict(os.environ, self.env), patch.dict(complete.__globals__, repo_policy=retarget):
            with self.assertRaisesRegex(CompletionError, "remote must unambiguously identify one GitHub repository"):
                complete(args)
        self.assertEqual(retargeted, [str(fork)])
        receipt = read_json(self.receipt)
        self.assertEqual((receipt.get("delivery"), receipt.get("status")), (None, None))
        self.assertNotIn("workspace_cleanup", receipt)
        self.assertTrue(self.task.exists())
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
        self.assertEqual(self.g("rev-parse", receipt["recovery_ref"]), self.sha)
        self.assertEqual(self.run_cmd([*bare, "rev-parse", "refs/heads/main"]).stdout.strip(), base)
        self.assertEqual(self.run_cmd([*bare, "for-each-ref", "refs/heads/task/"]).stdout, "")

    def test_first_failed_loop_result_is_never_published(self):
        # Prediction: a first `complete --acceptance <loop result, verdict FAILED>` on a clean commit ahead of base returns
        # FAILED in modes pr and auto and with --local-only; nothing reaches the bound repository, the fake GitHub holds no
        # PR, and the receipt records product and delivery FAILED and nothing pushed. Before: pr opened a PR, auto merged it
        # (COMPLETE) and --local-only recorded LOCAL_ONLY.
        for name, flags in (("pr", ["--mode", "pr"]), ("auto", ["--mode", "auto"]), ("local", ["--local-only"])):
            with self.subTest(name=name):
                self.allocate(name)
                (self.task / "product").write_text(name + "\n", encoding="utf-8")
                self.g("add", "product", work=self.task)
                self.g("commit", "-m", "failed product", work=self.task)
                sha = self.g("rev-parse", "HEAD", work=self.task)
                (self.task / ".devlyn").mkdir(exist_ok=True)
                (self.task / ".devlyn/checks.txt").write_text("fixture check did not pass\n", encoding="utf-8")
                self.acceptance = self.task / ".devlyn/acceptance.json"
                self.acceptance.write_text(json.dumps({"kind": "loop", "task": name, "source_sha": sha, "verdict": "FAILED",
                    "reasons": ["failed: fixture check did not pass"], "evidence": [".devlyn/checks.txt"]}), encoding="utf-8")
                result, _ = self.complete("--writers-stopped", *flags)
                receipt = read_json(Path(result["receipt"]))
                self.assertEqual((result["status"], receipt["product"], receipt["delivery"], receipt.get("pushed")),
                                 ("FAILED", "FAILED", "FAILED", None))
                self.assertEqual(self.run_cmd(["git", "--git-dir", str(self.bare), "for-each-ref", "refs/heads/task/"]).stdout, "")
                self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("prs", []), [])

    def test_unchanged_foreign_remote_head_retains_worktree(self):
        # Prediction: a foreign remote task head refuses completion before worktree removal.
        self.allocate(); self.accept(unchanged=True)
        self.g("commit", "--allow-empty", "-m", "foreign commit")
        self.g("push", "origin", "HEAD:refs/heads/task/fixture")
        result, _ = self.complete("--writers-stopped", success=False)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("remote task head changed", result["reason"])
        self.assertTrue(self.task.exists())

    def test_unchanged_scratch_retention_reconciles_on_allocate(self):
        # Prediction: status COMPLETE without a PR still retries retained scratch on the next allocation.
        scratch = Path(self.allocate()["scratch"])
        self.accept(unchanged=True)
        (scratch / ".git").mkdir()
        result, _ = self.complete("--writers-stopped")
        self.assertEqual((result["status"], result["scratch_cleanup"]["status"]), ("CLEANUP_PENDING", "RETAINED"))
        receipt = self.receipt
        self.assertEqual(read_json(receipt)["status"], "COMPLETE")
        (scratch / ".git").rmdir()
        result = self.allocate("next")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertFalse(any(scratch.iterdir()))

    def test_unchanged_complete_refuses_local_only(self):
        # Prediction: a delivered on-base receipt cannot be rewritten as local-only.
        self.allocate(); self.accept(unchanged=True)
        self.assertEqual(self.complete("--writers-stopped")[0]["status"], "COMPLETE")
        result, _ = self.complete("--local-only", acceptance=False, success=False)
        self.assertIn("already COMPLETE", result["reason"])
        self.assertEqual(read_json(self.receipt)["delivery"], "COMPLETE")

    def test_reject_repository_rewrite_before_allocation(self):
        intended = "https://github.com/test/project.git"
        destination = "https://github.com/test/other.git"
        self.g("config", "url." + destination + ".insteadOf", intended)
        self.assertEqual(self.g("config", "--get", "remote.origin.url"), intended)
        self.assertEqual(self.g("remote", "get-url", "--all", "origin"), destination)
        self.assertEqual(self.g("remote", "get-url", "--push", "--all", "origin"), destination)
        local_refs = self.g("show-ref")
        remote_refs = self.run_cmd(["git", "--git-dir", str(self.bare), "show-ref"]).stdout
        server = self.data.read_bytes()
        result, r = self.cli("allocate", "--repo", self.work, "--task", "fixture", "--branch", "task/fixture", "--repository", "test/project", "--base", "main", "--worktree", self.root / "linked", success=False)
        self.assertEqual(self.g("show-ref"), local_refs, r.stdout)
        self.assertEqual(self.run_cmd(["git", "--git-dir", str(self.bare), "show-ref"]).stdout, remote_refs)
        self.assertEqual(self.data.read_bytes(), server)
        self.assertEqual(self.g("branch", "--show-current"), "main")
        self.assertFalse((self.root / "linked").exists())
        self.assertFalse((self.work / ".git/devlyn-completion").exists())
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("repository differs from remote", result["reason"])

    def test_same_repository_transport_alias(self):
        intended = "https://github.com/test/project.git"
        alias = "git@github.com:test/project.git"
        self.g("config", "url." + alias + ".insteadOf", intended)
        self.allocate(); self.accept()
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["remote_url"], {"literal": intended, "fetch": alias, "push": alias})
        result, _ = self.complete("--mode", "pr")
        self.assertEqual(result["status"], "PR")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d["pushs"], d.get("merges", 0), d["prs"][0]["autoMergeRequest"]), (1, 0, None))

    def test_pr_mode_disables_only_owned_auto_merge(self):
        self.allocate(); self.accept()
        self.configure(pending=True)
        result, _ = self.complete("--mode", "auto")
        self.assertEqual(result["status"], "PENDING")
        result, _ = self.complete("--mode", "pr")
        self.assertEqual(result["status"], "PR")
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d["disables"], d["prs"][0]["autoMergeRequest"]), (1, None))
        self.configure(prs=[dict(d["prs"][0], isCrossRepository=True, autoMergeRequest={"enabledAt": "now"})])
        _, r = self.complete("--mode", "pr", success=False)
        self.assertIn("PR head repository differs", json.loads(r.stdout)["reason"])
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d["disables"], d["prs"][0]["autoMergeRequest"]), (1, {"enabledAt": "now"}))

    def test_remote_rewrite_after_allocation_is_rejected(self):
        self.allocate(); self.accept()
        self.g("config", "url.git@github.com:test/project.git.insteadOf", "https://github.com/test/project.git")
        local_refs = self.g("show-ref")
        remote_refs = self.run_cmd(["git", "--git-dir", str(self.bare), "show-ref"]).stdout
        server = self.data.read_bytes()
        result, r = self.complete(success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("remote URL changed since allocation", result["reason"])
        self.assertEqual(self.g("show-ref"), local_refs)
        self.assertEqual(self.run_cmd(["git", "--git-dir", str(self.bare), "show-ref"]).stdout, remote_refs)
        self.assertEqual(self.data.read_bytes(), server)
        self.assertTrue(self.task.exists())

    def test_reject_previously_bound_repository_rewrite(self):
        self.allocate(); self.accept()
        destination = "https://github.com/test/other.git"
        self.g("config", "url." + destination + ".insteadOf", "https://github.com/test/project.git")
        # Reproduce a receipt the old literal-only allocation check accepted.
        receipt = json.loads(self.receipt.read_text(encoding="utf-8"))
        receipt["remote_url"].update(fetch=destination, push=destination)
        self.receipt.write_text(json.dumps(receipt), encoding="utf-8")
        local_refs = self.g("show-ref")
        remote_refs = self.run_cmd(["git", "--git-dir", str(self.bare), "show-ref"]).stdout
        server = self.data.read_bytes()
        result, r = self.complete(success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("repository differs from remote", result["reason"])
        self.assertEqual(self.g("show-ref"), local_refs)
        self.assertEqual(self.run_cmd(["git", "--git-dir", str(self.bare), "show-ref"]).stdout, remote_refs)
        self.assertEqual(self.data.read_bytes(), server)
        self.assertTrue(self.task.exists())

    def test_pr_pending_and_retry(self):
        self.allocate(); self.accept()
        result, _ = self.complete("--mode", "pr")
        self.assertEqual(result["status"], "PR")
        self.assertTrue(self.task.exists())
        self.configure(pending=True)
        for _ in range(2):
            result, _ = self.complete("--mode", "auto")
            self.assertEqual(result["status"], "PENDING")
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d["creates"], d["merges"], d["pushs"]), (1, 1, 1))

    def test_legacy_in_place_retains_checked_out_branch_then_retires_refs(self):
        self.allocate_legacy(); self.accept()
        (self.task / "ignored").mkdir()
        (self.task / "ignored" / "user.txt").write_text("retain me", encoding="utf-8")
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        before = self.anchor_state()
        receipt, task = self.receipt, self.task
        result = self.allocate("next")
        self.assertEqual(result["reconciled"][0]["status"], "RETAINED")
        self.assertIn(str(task), result["reconciled"][0]["reason"])
        self.assertIn("switch", result["reconciled"][0]["reason"])
        self.assertEqual(self.anchor_state(), before)
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
        self.g("switch", "main")
        (self.work / "product").write_text("owner edits\n", encoding="utf-8")
        (self.work / "untracked").write_bytes(b"owner data")
        before = self.anchor_state()
        result = self.allocate("retired")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertEqual(self.anchor_state(), before)
        self.assertEqual((self.work / "untracked").read_bytes(), b"owner data")
        self.assertEqual((task / "ignored/user.txt").read_text(encoding="utf-8"), "retain me")
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        self.receipt, self.task = receipt, task
        again, _ = self.complete(acceptance=False)
        self.assertEqual(again["status"], "COMPLETE")

    def test_pr_mode_cleans_after_human_merge(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr")
        self.merge_pr()
        before = self.data.read_bytes()
        result, _ = self.complete("--mode", "pr", "--writers-stopped")
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        saved, current = json.loads(before), json.loads(self.data.read_bytes())
        self.assertEqual((current["merges"], current.get("disables", 0)), (saved["merges"], saved.get("disables", 0)))

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_nested_repository_or_worktree_retains_tree(self):
        # Prediction: the first call merges; a nested worktree, then a nested repository, under an ignored path leaves the
        # merged delivery COMPLETE (CLEANUP_PENDING) naming each, with the tree, the nested work and both task refs kept;
        # once both are gone the printed resume removes everything. Before: BLOCKED, delivery unrecorded.
        self.allocate(); self.accept()
        _, r = self.cli("allocate", "--repo", self.work, "--task", "inner", "--branch", "task/inner", "--repository", "test/project",
                        "--base", "main", "--worktree", self.task / "ignored" / "inner", success=False)
        self.assertIn("disjoint from every registered worktree", json.loads(r.stdout)["reason"])
        nested = self.task / "ignored" / "nested"
        self.g("worktree", "add", "-b", "nested/work", str(nested), "main")
        (nested / "product").write_text("unsaved nested work\n", encoding="utf-8")
        clone = self.task / "ignored" / "clone"
        self.run_cmd(["git", "init", "--initial-branch=main", str(clone)])
        for name, remove in (("ignored/nested/", lambda: self.g("worktree", "remove", "--force", str(nested))),
                             ("ignored/clone/", lambda: shutil.rmtree(clone))):
            result, _ = self.complete("--mode", "auto", "--writers-stopped")
            self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
            self.assertIn("nested repository or worktree inside the task tree: ", result["workspace_cleanup"]["reason"])
            self.assertIn(name, result["workspace_cleanup"]["reason"])
            self.assertEqual(read_json(self.receipt)["delivery"], "COMPLETE")
            self.assertTrue(self.task.exists())
            self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
            self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
            if nested.exists():
                self.assertEqual((nested / "product").read_text(encoding="utf-8"), "unsaved nested work\n")
            remove()
        result, _ = self.cli(*shlex.split(result["resume"])[2:])
        self.assertEqual((result["status"], result["workspace_cleanup"]), ("COMPLETE", None))
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        self.assertEqual(read_json(self.data)["merges"], 1)

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_default_mode_merges_when_possible_and_cleans(self):
        self.allocate(); self.accept()
        result, _ = self.complete("--writers-stopped")
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("merges"), 1)
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")

    def merged(self, *, released=True):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", *(["--writers-stopped"] if released else []))
        self.merge_pr()
        return self.task.with_name(self.task.name + ".devlyn-removing")

    def complete_on_windows(self, rename=None, *, writers_stopped=False, **names):
        # As native Windows reports itself; `rename` replaces os.rename for the task tree only.
        from unittest.mock import patch
        real = os.rename
        def tree_rename(source, target, *args, **kwargs):
            if rename and Path(source) == self.task:
                return rename(source, target)
            return real(source, target, *args, **kwargs)
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=False,
                                  writers_stopped=writers_stopped)
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, self.env), \
                patch.object(os, "rename", tree_rename), patch.dict(complete.__globals__, names):
            return complete(args)

    def kill_after_the_move(self):
        move = os.rename
        def killed(source, target):
            move(source, target)
            raise RuntimeError("fixture kill after the move")
        with self.assertRaisesRegex(RuntimeError, "fixture kill"):
            self.complete_on_windows(killed)

    def assert_windows_removal_completed(self, result, moved):
        self.assertEqual((result["status"], result["delivery_status"], result["workspace_cleanup"]), ("COMPLETE", "COMPLETE", None))
        self.assertFalse(os.path.lexists(self.task) or os.path.lexists(moved))
        self.assertFalse({str(self.task), str(moved)} & set(registrations(read_json(self.receipt))))
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")

    def assert_windows_removal_retained(self, result, reason):
        # A refused removal of a merged delivery: delivery COMPLETE, the refusal and its resume recorded, both task refs kept.
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn(reason, result["workspace_cleanup"]["reason"])
        self.assertIn("complete --receipt", result["resume"])
        self.assertEqual(read_json(self.receipt)["delivery"], "COMPLETE")
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)

    def test_windows_removal_waits_while_the_move_is_refused_and_completes_once_it_succeeds(self):
        # Prediction: on win32 a merged delivery's tree is moved aside, then removed. A refused move keeps delivery
        # COMPLETE and the tree, its registration and both task branches, with the in-use reason and the Windows error;
        # the resume then moves and removes it. A Git without `worktree repair` or GIT_CONFIG_COUNT (2.30) keeps the tree
        # without a move, naming the version needed. stopped_writers itself stays unsupported there.
        # Before: every win32 removal was retained as "writer observation unsupported", without a move.
        from unittest.mock import patch
        moved = self.merged()
        attempts = []
        run = command
        def older(argv, **kwargs):
            return "git version 2.30.0" if argv == ["git", "--version"] else run(argv, **kwargs)
        result = self.complete_on_windows(lambda source, target: attempts.append(target), command=older)
        self.assertEqual((result["status"], attempts), ("CLEANUP_PENDING", []))
        self.assertEqual(result["workspace_cleanup"]["reason"],
                         "removing a task checkout on Windows needs Git 2.31 or later; update Git, then resume")
        def held(source, target):
            attempts.append(target)
            raise PermissionError(13, "fixture: the process cannot access the file because it is being used by another process")
        result = self.complete_on_windows(held)
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn(f"a program still uses {self.task}", result["workspace_cleanup"]["reason"])
        self.assertIn("being used by another process", result["workspace_cleanup"]["reason"])
        self.assertEqual(attempts, [moved])
        self.assertTrue(self.task.is_dir() and not os.path.lexists(moved))
        self.assertIn(str(self.task), registrations(read_json(self.receipt)))
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)
        with patch.object(sys, "platform", "win32"), self.assertRaisesRegex(WritersUnobservable, "unsupported on this platform"):
            stopped_writers(self.root)

    def test_windows_removal_refuses_populated_submodules_before_any_move(self):
        # Prediction: Git's unforced removal would refuse a populated submodule after the move, so it is refused while the
        # tree is in place: CLEANUP_PENDING with delivery COMPLETE naming the retained module repositories, never moved,
        # nothing deleted. Before (this branch on the old base): BLOCKED with delivery unrecorded.
        module = self.root / "module"
        self.run_cmd(["git", "init", "--initial-branch=main", str(module)])
        self.g("commit", "--allow-empty", "-m", "module", work=module)
        self.g("submodule", "add", str(module), "module")
        self.g("commit", "-m", "add module")
        self.g("push", "origin", "main")
        moved = self.merged()
        self.g("submodule", "update", "--init", work=self.task)
        attempts = []
        self.assert_windows_removal_retained(self.complete_on_windows(lambda source, target: attempts.append(target)),
                                             "retained populated submodules repositories block removal")
        self.assertEqual(attempts, [])
        self.assertTrue((self.task / "module/.git").exists() and not os.path.lexists(moved))

    def test_windows_removal_refuses_a_destination_that_overlaps_a_registration_before_any_move(self):
        # Prediction: a registration at the moved name, its folder absent, is refused as allocation refuses an overlap:
        # CLEANUP_PENDING with delivery COMPLETE naming that path, never moved; once it is pruned the resume removes the
        # tree. Before (this branch on the old base): BLOCKED with delivery unrecorded.
        moved = self.merged()
        self.g("worktree", "add", "-b", "other", str(moved), "main")
        shutil.rmtree(moved)
        attempts = []
        self.assert_windows_removal_retained(self.complete_on_windows(lambda source, target: attempts.append(target)),
                                             f"{moved} exists or overlaps a registered worktree")
        self.assertEqual(attempts, [])
        self.assertTrue(self.task.is_dir() and not os.path.lexists(moved))
        self.g("worktree", "prune")
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)

    def test_windows_removal_finishes_after_a_kill_following_the_move(self):
        # Prediction: a kill after the move leaves the tree moved and still registered at its original path; the next
        # completion repairs, checks and removes it. Before: no move happened, so no kill.
        moved = self.merged()
        self.kill_after_the_move()
        self.assertTrue(moved.is_dir() and not os.path.lexists(self.task))
        self.assertIn(str(self.task), registrations(read_json(self.receipt)))
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)

    def test_windows_removal_finishes_after_a_kill_following_the_repair(self):
        # Prediction: a kill after the repair leaves the moved tree registered at its new path only; the next completion
        # removes it. Before: no repair ran, so no kill.
        moved = self.merged()
        run = gref
        def killed(receipt, *args):
            output = run(receipt, *args)
            if args[:2] == ("worktree", "repair"):
                raise RuntimeError("fixture kill after the repair")
            return output
        with self.assertRaisesRegex(RuntimeError, "fixture kill"):
            self.complete_on_windows(gref=killed)
        rows = registrations(read_json(self.receipt))
        self.assertTrue(moved.is_dir() and str(moved) in rows and str(self.task) not in rows)
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)

    def test_windows_removal_refuses_a_foreign_folder_of_the_moved_name(self):
        # Prediction: a folder of the moved name that is not this checkout is refused with both paths named and is
        # never touched, whether the checkout is still in place or was moved elsewhere by a person: each time
        # CLEANUP_PENDING with delivery COMPLETE. Once the checkout is back and that folder gone, the resume removes it.
        # Before (this branch on the old base): BLOCKED with delivery unrecorded.
        moved = self.merged()
        moved.mkdir()
        (moved / "foreign").write_text("keep", encoding="utf-8")
        attempts = []
        self.assert_windows_removal_retained(self.complete_on_windows(lambda source, target: attempts.append(target)),
                                             f"{moved} exists or overlaps a registered worktree; leave it, keep {self.task}")
        self.assertEqual(attempts, [])
        self.assertTrue(self.task.is_dir())
        elsewhere = self.task.with_name("elsewhere")
        self.task.rename(elsewhere)
        (moved / ".git").write_text(f"gitdir: {self.root / 'foreign.git'}\n", encoding="utf-8")
        self.assert_windows_removal_retained(self.complete_on_windows(),
                                             f"{moved} cannot be verified as the task checkout moved from {self.task}")
        self.assertEqual(sorted(path.name for path in moved.iterdir()), [".git", "foreign"])
        self.assertTrue((elsewhere / "product").is_file())
        shutil.rmtree(moved)
        elsewhere.rename(self.task)
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)

    def test_windows_removal_after_a_kill_never_deletes_a_record_saved_unseen(self):
        # Prediction: a record saved into the moved tree after a kill is copied beside the receipt before removal; a
        # symlink there refuses the removal with the tree kept (CLEANUP_PENDING, delivery COMPLETE). Before: no move
        # happened, so no kill.
        moved = self.merged()
        self.kill_after_the_move()
        link = moved / ".devlyn/link"
        link.symlink_to("checks.txt")
        self.assert_windows_removal_retained(self.complete_on_windows(), "symlink")
        self.assertTrue((moved / ".devlyn/checks.txt").is_file() and link.is_symlink())
        link.unlink()
        (moved / ".devlyn/late.txt").write_text("saved after the kill\n", encoding="utf-8")
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)
        self.assertEqual([path.read_text(encoding="utf-8") for path in self.receipt.parent.glob("records*/.devlyn/late.txt")],
                         ["saved after the kill\n"])

    def test_windows_recovery_needs_the_owners_recorded_release(self):
        # Prediction: a checkout published without --writers-stopped and renamed by hand to the moved name after the merge
        # is refused by a completion without that flag, naming it, with its ignored output kept (CLEANUP_PENDING, delivery
        # COMPLETE); with the flag it is removed. Before: the recovery removed it and its ignored output without the release.
        moved = self.merged(released=False)
        (self.task / "ignored").mkdir()
        (self.task / "ignored/output").write_text("kept", encoding="utf-8")
        self.task.rename(moved)
        self.assert_windows_removal_retained(self.complete_on_windows(), "resume with --writers-stopped")
        self.assertEqual(((moved / "ignored/output").read_text(encoding="utf-8"), (moved / "product").read_text(encoding="utf-8")),
                         ("kept", "accepted\n"))
        self.assert_windows_removal_completed(self.complete_on_windows(writers_stopped=True), moved)

    def test_windows_removal_gives_every_git_call_on_the_moved_tree_long_paths(self):
        # Prediction: after the move, every Git call on the moved tree, in the removal (repair, remove) and in its recovery
        # (repair, status, ls-files, remove), has core.longpaths=true in its environment after the entries already there;
        # calls on the tree before the move and after the removal see those entries only. The removal's own `worktree
        # remove` is recorded, then refused as Git would refuse it, so the recovery runs next. Before: only `worktree
        # remove` had it, as an argument; the recovery's status and ls-files ran without it.
        moved = self.merged()
        self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="fixture.kept", GIT_CONFIG_VALUE_0="yes")
        calls, refused = [], []
        run = command
        def recorded(argv, **kwargs):
            env = kwargs.get("env") or os.environ
            calls.append((argv, {name: value for name, value in env.items() if re.fullmatch(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)", name)}))
            if "remove" in argv and str(moved) in argv and not refused:
                refused.append(len(calls))
                raise CompletionError("fixture: Git refused the first removal")
            return run(argv, **kwargs)
        result = self.complete_on_windows(command=recorded)
        self.assertEqual((result["status"], refused), ("CLEANUP_PENDING", [len(calls)]))
        self.assertIn("fixture: Git refused the first removal", result["workspace_cleanup"]["reason"])
        self.assertEqual([word for argv, seen in calls if str(moved) in argv for word in argv if word in {"repair", "remove"}],
                         ["repair", "remove"])
        self.assert_windows_removal_completed(self.complete_on_windows(command=recorded), moved)
        kept = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "fixture.kept", "GIT_CONFIG_VALUE_0": "yes"}
        longpaths = dict(kept, GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="core.longpaths", GIT_CONFIG_VALUE_1="true")
        on_moved = [(argv, seen) for argv, seen in calls if str(moved) in argv]
        self.assertLessEqual({"repair", "status", "ls-files", "remove"}, {word for argv, seen in on_moved for word in argv})
        self.assertEqual([argv for argv, seen in on_moved if seen != longpaths], [])
        self.assertEqual([argv for argv, seen in calls if (str(self.task) in argv or "push" in argv or "update-ref" in argv)
                          and seen != kept], [])

    def test_windows_recovery_of_a_moved_checkout_whose_registration_is_gone_is_left_to_a_person(self):
        # Prediction: after a kill following the move and `git worktree prune`, every completion retains the tree with the
        # sentence that the registration is gone (CLEANUP_PENDING, delivery COMPLETE) and deletes nothing; once the folder
        # is removed by hand the completion finishes.
        # Before: refused as "cannot be verified as the task checkout", which is not true of it.
        moved = self.merged()
        self.kill_after_the_move()
        self.g("worktree", "prune")
        gone = (f"{moved} is the task checkout moved from {self.task}, but its Git registration is gone; "
                "inspect it and remove it by hand, then resume")
        files = sorted(moved.rglob("*"))
        for attempt in range(2):
            self.assert_windows_removal_retained(self.complete_on_windows(), gone)
            self.assertEqual(sorted(moved.rglob("*")), files)
        shutil.rmtree(moved)
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)

    def test_windows_recovery_never_calls_a_folder_naming_the_pruned_registration_the_task_checkout(self):
        # Prediction: the checkout moved elsewhere by a person and `git worktree prune`, then a folder at the moved name
        # whose .git names the recorded Gitdir: refused as not verifiable as the task checkout, both folders untouched
        # (CLEANUP_PENDING, delivery COMPLETE).
        # Before: called the task checkout whose registration is gone, and the reader was told to remove it by hand.
        moved = self.merged()
        gitdir = read_json(self.receipt)["worktree_gitdir"]
        elsewhere = self.task.with_name("elsewhere")
        self.task.rename(elsewhere)
        self.g("worktree", "prune")
        moved.mkdir()
        (moved / "foreign").write_text("keep", encoding="utf-8")
        (moved / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        files = sorted(elsewhere.rglob("*"))
        foreign = f"{moved} cannot be verified as the task checkout moved from {self.task}; leave both, inspect them, then resume"
        self.assert_windows_removal_retained(self.complete_on_windows(), foreign)
        self.assertEqual(sorted(path.name for path in moved.iterdir()), [".git", "foreign"])
        self.assertEqual((sorted(elsewhere.rglob("*")), (elsewhere / "product").read_text(encoding="utf-8")), (files, "accepted\n"))

    def test_windows_recovery_never_removes_a_moved_checkout_its_anchor_names_by_another_path(self):
        # Prediction: an anchor naming the moved checkout through a symlink is the same folder: the recovery refuses with
        # the anchor reason and keeps it. Before: the paths were compared as strings and the checkout was removed.
        from unittest.mock import patch
        moved = self.merged()
        self.kill_after_the_move()
        link = self.root / "anchor"
        link.symlink_to(moved, target_is_directory=True)
        receipt = read_json(self.receipt)
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, self.env), \
                self.assertRaisesRegex(CompletionError, re.escape("anchor checkout: " + str(link))):
            cleanup(receipt, self.receipt, receipt["merge"], anchor=link)
        self.assertEqual((moved / "product").read_text(encoding="utf-8"), "accepted\n")

    def test_windows_recovery_refuses_a_nested_repository_under_an_ignored_path_of_the_moved_tree(self):
        # Prediction: a repository with uncommitted work that appears under an ignored path of the moved tree after a kill
        # refuses the recovery ("nested repository"; CLEANUP_PENDING, delivery COMPLETE) and its file stays; once it is
        # gone the resume removes the tree. Without the moved tree's removal checks, Git's removal deletes it.
        moved = self.merged()
        self.kill_after_the_move()
        nested = moved / "ignored/nested"
        self.run_cmd(["git", "init", "--initial-branch=main", str(nested)])
        (nested / "work.txt").write_text("uncommitted\n", encoding="utf-8")
        self.assert_windows_removal_retained(self.complete_on_windows(),
                                             "nested repository or worktree inside the task tree: ignored/nested/")
        self.assertEqual((nested / "work.txt").read_text(encoding="utf-8"), "uncommitted\n")
        shutil.rmtree(nested)
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)

    def test_windows_removal_refuses_a_gitlink_populated_by_a_plain_clone_before_any_move(self):
        # Prediction: a gitlink whose path holds a repository cloned there, with nothing under the tree's Gitdir, is
        # refused by the populated-gitlink check before any move, the tree in place (CLEANUP_PENDING, delivery COMPLETE).
        # Without that check the tree is moved and Git's unforced removal refuses it at the moved name.
        module = self.root / "module"
        self.run_cmd(["git", "init", "--initial-branch=main", str(module)])
        self.g("commit", "--allow-empty", "-m", "module", work=module)
        self.g("submodule", "add", str(module), "module")
        self.g("commit", "-m", "add module")
        self.g("push", "origin", "main")
        moved = self.merged()
        self.run_cmd(["git", "clone", "--quiet", str(module), str(self.task / "module")])
        attempts = []
        self.assert_windows_removal_retained(self.complete_on_windows(lambda source, target: attempts.append(target)),
                                             "working tree contains populated submodules")
        self.assertEqual(attempts, [])
        self.assertFalse(path_present(Path(read_json(self.receipt)["worktree_gitdir"]) / "modules"))
        self.assertTrue((self.task / "module/.git").is_dir() and not os.path.lexists(moved))

    def test_windows_removal_keeps_the_tree_when_its_move_fails_for_another_reason(self):
        # Prediction: a move that fails with an OSError other than PermissionError keeps delivery COMPLETE and the tree,
        # with "cannot move ... aside" and the error; the resume then removes it. Without that branch the raw error blocks.
        moved = self.merged()
        def failed(source, target):
            raise OSError(errno.EXDEV, "fixture: not the same device")
        result = self.complete_on_windows(failed)
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn(f"cannot move {self.task} aside to remove it", result["workspace_cleanup"]["reason"])
        self.assertIn("not the same device", result["workspace_cleanup"]["reason"])
        self.assertTrue(self.task.is_dir() and not os.path.lexists(moved))
        self.assertIn(str(self.task), registrations(read_json(self.receipt)))
        self.assert_windows_removal_completed(self.complete_on_windows(), moved)

    def test_standalone_cleanup_checks_writers_before_reading_records(self):
        from unittest.mock import patch
        self.allocate(); self.accept()
        receipt = read_json(self.receipt)
        with patch.dict(os.environ, self.env):
            bind_acceptance(receipt, self.receipt, str(self.acceptance))
        receipt['writers_released'] = True
        with patch.dict(os.environ, self.env), patch.dict(cleanup_workspace.__globals__,
                stopped_writers=unittest.mock.Mock(side_effect=WritersUnobservable('retain workspace')),
                records_manifest=unittest.mock.Mock(side_effect=AssertionError('records read before writer check'))), \
                self.assertRaisesRegex(WritersUnobservable, 'retain workspace'):
            cleanup_workspace(receipt, self.receipt, warnings=[])
        self.assertTrue(self.task.exists())
        self.assertFalse((self.receipt.parent / 'records').exists())

    def test_release_is_refused_from_inside_the_task_tree(self):
        self.allocate(); self.accept()
        _, r = self.complete("--mode", "pr", "--writers-stopped", cwd=self.task, success=False)
        self.assertIn("caller cwd is inside", json.loads(r.stdout)["reason"])
        self.assertNotIn("writers_released", json.loads(self.receipt.read_text(encoding="utf-8")))

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "writer observation requires POSIX")
    def test_squash_merge_cleans_and_recovery_ref_keeps_commit(self):
        self.allocate(); self.accept()
        result, _ = self.complete("--mode", "pr", "--writers-stopped")
        self.assertEqual(result["status"], "PR")
        bare = ["git", "--git-dir", str(self.bare)]
        base = self.run_cmd(bare + ["rev-parse", "refs/heads/main"]).stdout.strip()
        tree = self.run_cmd(bare + ["rev-parse", self.sha + "^{tree}"]).stdout.strip()
        squash = self.run_cmd(bare + ["commit-tree", tree, "-p", base, "-m", "squash fixture"]).stdout.strip()
        self.run_cmd(bare + ["update-ref", "refs/heads/main", squash, base])
        pr = json.loads(self.data.read_text(encoding="utf-8"))["prs"][0]
        self.configure(prs=[dict(pr, state="MERGED", mergedAt="now", mergeCommit={"oid": squash})])
        result, _ = self.complete()
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        self.assertEqual(self.g("rev-parse", json.loads(self.receipt.read_text(encoding="utf-8"))["recovery_ref"]), self.sha)
        self.assertFalse((self.work / ".git" / "FETCH_HEAD").exists())

    def test_linked_ignored_output_disposed_and_records_preserved(self):
        self.allocate(); self.accept()
        for relative, raw in (("node_modules/x", b"build"), (".env", b"SECRET=value\n"), (".devlyn/runs/extra/log", b"extra\x00bytes\n")):
            path = self.task / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            path.chmod(0o640)
        records = snapshot_files(self.task, [".devlyn"])
        (self.task / "untracked").write_bytes(b"owner data")
        _, process = self.complete("--mode", "auto", "--writers-stopped", success=False)
        self.assertNotEqual(process.returncode, 0)
        self.assertTrue(self.task.exists())
        self.assertEqual((self.task / "untracked").read_bytes(), b"owner data")
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
        (self.task / "untracked").unlink()
        result, _ = self.complete("--mode", "auto", "--writers-stopped")
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        verify_files(self.receipt.parent / "records", records)
        self.assertEqual(snapshot_files(self.receipt.parent / "records", [".devlyn"]), records)
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")

    def test_reconcile_released_merge_and_retains_without_release(self):
        self.allocate(); self.accept()
        result, _ = self.complete("--mode", "pr")
        self.assertEqual(result["status"], "PR")
        receipt, task = self.receipt, self.task
        self.merge_pr()
        result = self.allocate("unreleased")
        self.assertEqual(len(result["reconciled"]), 1)
        self.assertEqual(result["reconciled"][0]["status"], "RETAINED")
        self.assertIn("writers", result["reconciled"][0]["reason"])
        self.assertTrue(task.exists())
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
        # Reopen only the fixture PR to exercise the owner's pre-merge release.
        d = json.loads(self.data.read_text())
        self.configure(prs=[dict(d["prs"][0], state="OPEN", mergedAt=None, mergeCommit=None)])
        self.receipt, self.task = receipt, task
        result, _ = self.complete("--mode", "pr", "--writers-stopped")
        self.assertEqual(result["status"], "PR")
        self.assertTrue(json.loads(receipt.read_text())["writers_released"])
        self.merge_pr()
        original = records_manifest(task)
        shutil.copytree(task / ".devlyn", receipt.parent / "records/.devlyn")
        (task / ".devlyn/storage-cleanup.json").write_bytes(b"{}\n")
        final = records_manifest(task)
        server = json.loads(self.data.read_text())
        result = self.allocate("released")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertFalse(task.exists())
        self.assertEqual(records_manifest(receipt.parent / "records"), original)
        self.assertEqual(records_manifest(next(receipt.parent.glob("records.*"))), final)
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        current = json.loads(self.data.read_text())
        self.assertEqual((current["pushs"], current["creates"], current["merges"], current.get("disables", 0)),
                         (server["pushs"], server["creates"], server["merges"], server.get("disables", 0)))

    def test_reconcile_skips_a_published_failed_result(self):
        # Prediction: a receipt shaped as an earlier helper left a published FAILED loop result (verdict FAILED bound,
        # product FAILED, pushed, a pr_number whose PR has merged) is skipped when another task's remote allocation
        # reconciles: its delivery is not COMPLETE, its tree and branch still exist, and the new allocation succeeds.
        # Before: reconcile removed the tree and branch and recorded delivery COMPLETE beside product FAILED.
        self.allocate(); self.accept()
        result, _ = self.complete("--mode", "pr", "--writers-stopped")
        self.assertEqual(result["status"], "PR")
        path, task = self.receipt, self.task
        receipt = read_json(path)
        receipt.update(acceptance={"kind": "loop", "task": "fixture", "source_sha": self.sha, "verdict": "FAILED",
                                   "evidence": [".devlyn/checks.txt"]}, product="FAILED")
        atomic_json(path, receipt)
        self.merge_pr()
        result = self.allocate("next")
        self.assertEqual((result["status"], result["reconciled"]), ("ALLOCATED", []))
        self.assertNotEqual(read_json(path).get("delivery"), "COMPLETE")
        self.assertTrue(task.exists())
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)

    def test_reconcile_checks_repo_policy_before_cleanup(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        receipt, task = self.receipt, self.task
        self.configure(default_branch="changed")
        self.g("push", "origin", "main:refs/heads/changed")
        result = self.allocate("next", base="changed")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "RETAINED")])
        self.assertIn("base/default branch changed", result["reconciled"][0]["reason"])
        self.assertTrue(task.exists())
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)

    def test_reconcile_checks_delivery_evidence_before_cleanup(self):
        # Prediction: a merged standalone receipt whose recovery ref moved gives a RETAINED reconcile row naming it, with
        # the tree and both task refs kept. Fails if reconcile's standalone cleanup skips verify_delivery.
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        receipt, task = self.receipt, self.task
        saved = read_json(receipt)
        self.g("update-ref", saved["recovery_ref"], saved["baseline"])
        result = self.allocate("next")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "RETAINED")])
        self.assertIn("recovery reachability changed", result["reconciled"][0]["reason"])
        self.assertTrue(task.exists())
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)

    def test_reconcile_replaces_a_retained_reason_with_its_latest_refusal(self):
        # Prediction: complete retains a merged delivery for a nested repository; once that is gone and the remote task
        # branch has moved, the next allocation's reconcile removes the tree, keeps the task ref and replaces the receipt's
        # reason with the remote-branch refusal. Before: the receipt still named the nested repository.
        self.allocate(); self.accept()
        clone = self.task / "ignored" / "clone"
        self.run_cmd(["git", "init", "--initial-branch=main", str(clone)])
        result, _ = self.complete("--mode", "auto", "--writers-stopped")
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("ignored/clone/", result["workspace_cleanup"]["reason"])
        shutil.rmtree(clone)
        self.g("commit", "--allow-empty", "-m", "foreign commit")
        self.g("push", "origin", "+" + self.g("rev-parse", "HEAD") + ":refs/heads/task/fixture")
        receipt, task = self.receipt, self.task
        [row] = self.allocate("next")["reconciled"]
        self.assertEqual((row["receipt"], row["status"]), (str(receipt), "RETAINED"))
        self.assertIn("remote branch changed after merge; retain ref", row["reason"])
        self.assertFalse(task.exists())
        saved = read_json(receipt)["workspace_cleanup"]
        self.assertEqual((saved["status"], saved["reason"]), ("RETAINED", row["reason"]))
        self.assertEqual(self.g("rev-parse", "task/fixture"), self.sha)

    def test_reconcile_skips_open_and_unaccepted_and_retains_in_use_tree(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        receipt, task = self.receipt, self.task
        before = receipt.read_bytes()
        result = self.allocate("unaccepted")
        self.assertEqual(result["reconciled"], [])
        self.assertEqual(receipt.read_bytes(), before)
        unaccepted, unaccepted_tree = self.receipt, self.task
        saved = json.loads(unaccepted.read_text())
        saved.update(pr_number=1, writers_released=True)
        unaccepted.write_text(json.dumps(saved))
        unaccepted_before = unaccepted.read_bytes()
        pr = json.loads(self.data.read_text())["prs"][0]
        self.configure(prs=[dict(pr, state="CLOSED")])
        result = self.allocate("closed")
        self.assertEqual(result["reconciled"], [])
        self.assertEqual(receipt.read_bytes(), before)
        self.assertTrue(task.exists())
        self.configure(prs=[pr])
        self.merge_pr()
        self.g("worktree", "lock", str(task))
        result = self.allocate("locked")
        self.assertEqual(len(result["reconciled"]), 1)
        self.assertEqual(result["reconciled"][0]["status"], "RETAINED")
        self.assertIn("locked", result["reconciled"][0]["reason"])
        self.assertTrue(task.exists())
        self.g("worktree", "unlock", str(task))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=task)
        try:
            result = self.allocate("active")
            self.assertEqual(len(result["reconciled"]), 1)
            self.assertEqual(result["reconciled"][0]["status"], "RETAINED")
            self.assertIn("active process", result["reconciled"][0]["reason"])
            self.assertTrue(task.exists())
            self.assertIsNone(child.poll())
        finally:
            child.terminate(); child.wait(timeout=5)
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
        self.assertEqual(unaccepted.read_bytes(), unaccepted_before)
        self.assertTrue(unaccepted_tree.exists())

    def test_reconcile_already_retired_tree_and_branch(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        receipt, task = self.receipt, self.task
        self.g("worktree", "remove", str(task))
        self.g("update-ref", "-d", "refs/heads/task/fixture", self.sha)
        before = self.anchor_state()
        result = self.allocate("next")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertFalse(task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        self.assertEqual(self.anchor_state(), before)

    def test_reconcile_never_removes_allocation_anchor(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        before = self.anchor_state(self.task)
        result, _ = self.cli("allocate", "--repo", self.task, "--task", "next", "--branch", "task/next",
            "--repository", "test/project", "--base", "main", "--worktree", self.root / "next")
        self.assertEqual(result["status"], "ALLOCATED")
        self.assertEqual(len(result["reconciled"]), 1)
        self.assertEqual(result["reconciled"][0]["status"], "RETAINED")
        self.assertIn("anchor", result["reconciled"][0]["reason"])
        self.assertEqual(self.anchor_state(self.task), before)
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)

    def test_reconcile_never_removes_a_moved_checkout_an_allocation_is_anchored_in(self):
        # Prediction: on win32, after a kill following the move, an allocation anchored in the moved checkout retains it
        # with the anchor reason. Before: no move happened, so no kill.
        from unittest.mock import patch
        moved = self.merged()
        self.kill_after_the_move()
        before = self.anchor_state(moved)
        args = self.allocation_args("next", self.root / "next")
        args.repo = str(moved)
        with patch.object(sys, "platform", "win32"), patch.dict(os.environ, self.env):
            result = allocate(args)
        self.assertEqual(result["status"], "ALLOCATED")
        self.assertEqual([row["status"] for row in result["reconciled"]], ["RETAINED"])
        self.assertIn("anchor checkout: " + str(moved), result["reconciled"][0]["reason"])
        self.assertEqual(self.anchor_state(moved), before)
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)

    def test_reconcile_reports_scratch_cleanup_pending(self):
        scratch = Path(self.allocate()["scratch"])
        self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        receipt, task = self.receipt, self.task
        (scratch / "object").write_bytes(b"rebuildable")
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=scratch)
        try:
            result = self.allocate("next")
            self.assertEqual(len(result["reconciled"]), 1)
            row = result["reconciled"][0]
            self.assertEqual((row["status"], row["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
            self.assertEqual(row["scratch_cleanup"]["status"], "RETAINED")
            self.assertIn("active process", row["scratch_cleanup"]["reason"])
            self.assertEqual((scratch / "object").read_bytes(), b"rebuildable")
            self.assertIsNone(child.poll())
        finally:
            child.terminate(); child.wait(timeout=5)
        self.assertFalse(task.exists())
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        self.configure(default_branch="changed")
        self.g("push", "origin", "main:refs/heads/changed")
        server = json.loads(self.data.read_text())
        result = self.allocate("retry", base="changed")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertFalse(any(scratch.iterdir()))
        self.assertEqual(json.loads(self.data.read_text()), server)
        self.assertEqual(self.allocate("later", base="changed")["reconciled"], [])

    def test_reconcile_retries_unattempted_scratch_cleanup(self):
        scratch = Path(self.allocate()["scratch"])
        self.accept()
        self.complete("--mode", "auto", "--writers-stopped")
        receipt = self.receipt
        saved = json.loads(receipt.read_text())
        del saved["scratch_cleanup"]
        receipt.write_text(json.dumps(saved))
        (scratch / "object").write_bytes(b"rebuildable")
        result = self.allocate("next")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertFalse(any(scratch.iterdir()))

    def test_reconcile_retains_busy_receipt_without_waiting(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        code = "import pathlib, runpy, sys, time\nwith runpy.run_path(sys.argv[1])['file_lock'](pathlib.Path(sys.argv[2]), blocking=True):\n print('locked', flush=True)\n time.sleep(30)\n"
        child = subprocess.Popen([sys.executable, "-c", code, str(Path(__file__).resolve().with_name("platform-support.py")),
                                  str(self.receipt.parent / "lock")], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "locked")
            process = subprocess.run([sys.executable, str(Path(__file__).resolve()), "allocate", "--repo", str(self.work),
                "--task", "next", "--branch", "task/next", "--repository", "test/project", "--base", "main",
                "--worktree", str(self.root / "next")], cwd=self.root, env=self.env, capture_output=True, text=True, timeout=10)
            self.assertEqual(process.returncode, 0, process.stdout+process.stderr)
            result = json.loads(process.stdout)
            self.assertEqual(result["status"], "ALLOCATED")
            self.assertEqual(len(result["reconciled"]), 1)
            self.assertEqual(result["reconciled"][0]["status"], "RETAINED")
            self.assertIn("lock", result["reconciled"][0]["reason"])
            self.assertTrue(self.task.exists())
            self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
            self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], self.sha)
            self.assertIsNone(child.poll())
        finally:
            child.terminate(); child.wait(timeout=5)
            child.stdout.close()

    def test_invalid_receipt_evidence_blocks_new_allocation(self):
        self.allocate()
        (Path(self.env["HOME"]) / ".devlyn/storage-client-recovery").mkdir(parents=True)
        receipt, task = self.receipt, self.task
        receipt.write_text("[]", encoding="utf-8")
        result, _ = self.cli("allocate", "--repo", self.work, "--task", "next", "--branch", "task/next",
                             "--worktree", self.root / "next", success=False)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse((self.root / "next").exists())
        self.assertEqual(receipt.read_text(), "[]")
        self.assertTrue(task.exists())
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")

    def test_records_refuse_symlink_nonregular_and_tampered_resume(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        other = self.root / "owner-file"
        other.write_bytes(b"owner data")
        link = self.task / ".devlyn/link"
        link.symlink_to(other)
        result, _ = self.complete()
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("path escapes custody", result["workspace_cleanup"]["reason"])
        self.assertTrue(self.task.exists())
        self.assertTrue(link.is_symlink())
        self.assertEqual(other.read_bytes(), b"owner data")
        link.unlink()
        if hasattr(os, "mkfifo"):
            os.mkfifo(link)
            result, _ = self.complete()
            self.assertIn("regular file", result["workspace_cleanup"]["reason"])
            self.assertTrue(self.task.exists())
            link.unlink()
        saved = self.receipt.parent / "records/.devlyn"
        shutil.copytree(self.task / ".devlyn", saved)
        (saved / "checks.txt").write_bytes(b"tampered copy")
        final = records_manifest(self.task)
        result, _ = self.complete()
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        self.assertEqual((saved / "checks.txt").read_bytes(), b"tampered copy")
        self.assertEqual(records_manifest(next(self.receipt.parent.glob("records.*"))), final)

    def test_records_resume_preserves_added_and_changed_files(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        extra = self.task / ".devlyn/extra.log"
        extra.write_bytes(b"before\n")
        saved = self.receipt.parent / "records"
        shutil.copytree(self.task / ".devlyn", saved / ".devlyn")
        original = records_manifest(saved)
        extra.write_bytes(b"after\n")
        extra.chmod(0o640)
        (self.task / ".devlyn/storage-cleanup.json").write_bytes(b'{"status":"retained"}\n')
        final = records_manifest(self.task)
        digest = hashlib.sha256(json.dumps(final, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]
        result, _ = self.complete()
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        self.assertEqual(records_manifest(saved), original)
        self.assertEqual(records_manifest(self.receipt.parent / ("records." + digest)), final)

    def test_records_resume_preserves_deleted_file_only_in_earlier_copy(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        extra = self.task / ".devlyn/extra.log"
        extra.write_bytes(b"before\n")
        saved = self.receipt.parent / "records"
        shutil.copytree(self.task / ".devlyn", saved / ".devlyn")
        original = records_manifest(saved)
        extra.unlink()
        final = records_manifest(self.task)
        result, _ = self.complete()
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        self.assertEqual(records_manifest(saved), original)
        generation = next(self.receipt.parent.glob("records.*"))
        self.assertEqual(records_manifest(generation), final)
        self.assertFalse((generation / ".devlyn/extra.log").exists())

    def test_records_generation_reuse_and_mismatch(self):
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        saved = self.receipt.parent / "records"
        shutil.copytree(self.task / ".devlyn", saved / ".devlyn")
        original = records_manifest(saved)
        (self.task / ".devlyn/storage-cleanup.json").write_bytes(b"{}\n")
        final = records_manifest(self.task)
        digest = hashlib.sha256(json.dumps(final, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]
        generation = self.receipt.parent / ("records." + digest)
        shutil.copytree(self.task / ".devlyn", generation / ".devlyn")
        extra = generation / ".devlyn/unexpected"
        extra.write_bytes(b"keep this copy\n")
        mismatch = records_manifest(generation)
        result, _ = self.complete()
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn(generation.name, result["workspace_cleanup"]["reason"])
        self.assertTrue(self.task.exists())
        self.assertEqual(records_manifest(generation), mismatch)
        self.assertEqual(records_manifest(saved), original)
        extra.unlink()  # Owner repairs the mismatched copy before resuming.
        identity = generation.stat()
        result, _ = self.complete()
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        self.assertEqual(records_manifest(saved), original)
        self.assertEqual(records_manifest(generation), final)
        self.assertEqual(generation.stat(), identity)

    def test_records_change_after_copy_retains_until_resume(self):
        from unittest.mock import patch
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        original = records_manifest(self.task)
        saved = self.receipt.parent / "records"
        check = removable
        def changed(receipt, work):
            check(receipt, work)
            if saved.exists():
                (work / ".devlyn/storage-cleanup.json").write_bytes(b"{}\n")
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=False, writers_stopped=False)
        with patch.dict(os.environ, self.env), patch.dict(cleanup.__globals__, {"removable": changed}):
            result = complete(args)
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("changed after it was copied; stop its writer and resume", result["workspace_cleanup"]["reason"])
        self.assertTrue(self.task.exists())
        self.assertEqual(records_manifest(saved), original)
        final = records_manifest(self.task)
        result, _ = self.complete()
        self.assertEqual(result["status"], "COMPLETE")
        self.assertFalse(self.task.exists())
        self.assertEqual(records_manifest(saved), original)
        self.assertEqual(records_manifest(next(self.receipt.parent.glob("records.*"))), final)

    def test_records_staged_extra_file_retains_without_publishing(self):
        from unittest.mock import patch
        self.allocate(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        copy = shutil.copytree
        def changed(source, destination, **kwargs):
            result = copy(source, destination, **kwargs)
            (destination / "unexpected").write_bytes(b"late write\n")
            return result
        args = argparse.Namespace(receipt=str(self.receipt), acceptance=None, mode=None, local_only=False, writers_stopped=False)
        with patch.dict(os.environ, self.env), patch.object(shutil, "copytree", changed):
            result = complete(args)
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("changed while it was copied; stop its writer and resume", result["workspace_cleanup"]["reason"])
        self.assertTrue(self.task.exists())
        self.assertFalse((self.receipt.parent / "records").exists())
        self.assertEqual(list(self.receipt.parent.glob(".records-*")), [])

    def test_linked_custody_and_interrupted_removal(self):
        self.allocate(); self.accept()
        self.configure(interrupt_remove=True)
        result, _ = self.complete("--writers-stopped", "--mode", "auto")
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertFalse(self.task.exists())
        saved = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertNotIn("cleanup_started", saved)
        recovered = self.receipt.parent / "custody" / ".devlyn/checks.txt"
        self.assertEqual(hashlib.sha256(recovered.read_bytes()).hexdigest(), saved["files"][".devlyn/checks.txt"]["sha256"])
        result, _ = self.complete("--writers-stopped", acceptance=False)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(self.g("show", saved["recovery_ref"]+":product"), "accepted")

    def test_reject_invalid_policy_before_push(self):
        self.allocate(); self.accept()
        for value in ("typo", "", " auto"):
            self.g("config", "--local", "devlyn.completionMode", value)
            _, r = self.complete("--mode", "pr", success=False)
            self.assertNotEqual(r.returncode, 0)
        result, _ = self.complete("--local-only")
        self.assertEqual(result["status"], "LOCAL_ONLY")
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("creates", 0), 0)

    def test_unverified_descendant_is_never_merged(self):
        self.allocate(); self.accept()
        result, _ = self.complete("--mode", "pr")
        self.assertEqual(result["status"], "PR")
        (self.task / "product").write_text("unverified", encoding="utf-8")
        self.g("add", "product", work=self.task)
        self.g("commit", "-m", "unverified", work=self.task)
        _, r = self.complete(success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("merges", 0), 0)

    def test_interrupted_external_effects(self):
        self.allocate(); self.accept()
        for effect in ("push", "create"):
            self.configure(**{"interrupt_"+effect: True})
            _, r = self.complete("--writers-stopped", "--mode", "auto", success=False)
            self.assertNotEqual(r.returncode, 0)
        # A merge command that fails after merging is judged by the PR state, not its exit code.
        self.configure(interrupt_merge=True)
        result, _ = self.complete("--writers-stopped")
        self.assertEqual(result["status"], "COMPLETE")
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d["pushs"], d["creates"], d["merges"]), (1, 1, 1))

    def test_retains_dirty_locked_and_active_tree(self):
        # Prediction: the first call merges; each refused removal keeps the tree and task ref and reports CLEANUP_PENDING
        # with delivery COMPLETE, while a caller inside the tree is refused (BLOCKED) before anything. Before: all BLOCKED.
        self.allocate(); self.accept()
        reasons = {"no-yield": "resume with --writers-stopped", "dirty": "dirty/untracked workspace",
                   "untracked": "dirty/untracked workspace", "locked": "detached or locked"}
        for case in ("no-yield", "dirty", "untracked", "locked", "cwd"):
            path = self.task / ("product" if case == "dirty" else "unknown")
            if case in {"dirty", "untracked"}:
                path.parent.mkdir(exist_ok=True); path.write_text("do not delete", encoding="utf-8")
            if case == "locked": self.g("worktree", "lock", str(self.task))
            with self.subTest(case=case):
                result, r = self.complete("--mode", "auto", *([] if case == "no-yield" else ["--writers-stopped"]), cwd=self.task if case == "cwd" else None, success=False)
                if case == "cwd":
                    self.assertEqual((r.returncode, result["status"]), (1, "BLOCKED"))
                    self.assertIn("caller cwd is inside", result["reason"])
                else:
                    self.assertEqual((r.returncode, result["status"], result["delivery_status"]), (0, "CLEANUP_PENDING", "COMPLETE"))
                    self.assertIn(reasons[case], result["workspace_cleanup"]["reason"])
                self.assertTrue(self.task.exists())
                self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")
            if case == "untracked": path.unlink()
            if case == "dirty": path.write_text("accepted\n", encoding="utf-8")
            if case == "locked": self.g("worktree", "unlock", str(self.task))

    def test_no_adoption_and_remote_head_race(self):
        _, r = self.cli("allocate", "--repo", self.work, "--task", "foreign", "--branch", "main", "--repository", "test/project", "--base", "main", "--worktree", self.root / "foreign", success=False)
        self.assertNotEqual(r.returncode, 0)
        self.allocate(); self.accept()
        self.complete("--mode", "pr")
        self.run_cmd(["git", "--git-dir", str(self.bare), "update-ref", "refs/heads/task/fixture", self.g("rev-parse", "main")])
        _, r = self.complete(success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("merges",0), 0)

    def test_concurrent_completions(self):
        self.allocate(); self.accept(); self.configure(pending=True)
        args = [sys.executable, str(Path(__file__).resolve()), "complete", "--receipt", str(self.receipt), "--acceptance", str(self.acceptance), "--mode", "auto"]
        procs = [subprocess.Popen(args, cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8") for _ in range(2)]
        for proc in procs:
            out, err = proc.communicate(timeout=300)  # Only against a hang: a loaded machine takes its time.
            self.assertEqual(proc.returncode, 0, out+err)
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d["pushs"], d["creates"], d["merges"]), (1,1,1))

    def test_the_stand_in_keeps_what_commands_at_once_wrote(self):
        # Prediction: every request opened and every push made at the same time is in GitHub's state, each request under a number of its own.
        heads, before = [f"task/at-once-{number}" for number in range(8)], self.server().get("pushs", 0)
        command = ["gh", "pr", "create", "--base", "main", "--title", "t", "--body", "b", "--repo", "github.com/test/project", "--head"]
        procs = [subprocess.Popen(args, cwd=self.work, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
                 for head in heads for args in ([*command, head], ["git", "push", "-q", "origin", f"main:refs/heads/{head}"])]
        for proc in procs:
            out, _ = proc.communicate(timeout=300)
            self.assertEqual(proc.returncode, 0, out)
        d = self.server()
        self.assertEqual((d["creates"], d["pushs"] - before), (len(heads), len(heads)))
        self.assertEqual(sorted((pr["number"], pr["url"].rsplit("/", 1)[-1]) for pr in d["prs"]), [(number, str(number)) for number in range(1, len(heads) + 1)])
        self.assertEqual(sorted(pr["headRefName"] for pr in d["prs"]), heads)

    def test_custody_failure_and_evidence_tamper(self):
        self.allocate(); self.accept()
        self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance)
        bad = self.receipt.parent / "custody/.devlyn/checks.txt"
        bad.write_text("corrupted bound copy", encoding="utf-8")
        _, r = self.complete("--writers-stopped", success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(self.task.exists())
        self.assertEqual((self.task / ".devlyn/checks.txt").read_text(encoding="utf-8"), "actual fixture check: accepted bytes\n")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")
        shutil.copy2(self.task / ".devlyn/checks.txt", bad)  # Repair only the identified corrupt fixture copy.
        self.complete("--mode", "pr")
        (self.task / ".devlyn/checks.txt").write_text("altered after acceptance", encoding="utf-8")
        _, r = self.complete("--mode", "auto", success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("merges",0), 0)

    def test_unbound_partial_custody_is_retained_through_cleanup(self):
        self.allocate(); self.accept()
        partial = self.receipt.parent / "custody/.devlyn/checks.txt"
        partial.parent.mkdir(parents=True)
        partial.write_text("partial interrupted copy", encoding="utf-8")
        original = file_record(partial)
        result, _ = self.complete("--writers-stopped", "--mode", "auto")
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["scratch_cleanup"]["status"], "CLEAN")
        self.assertFalse(self.task.exists())
        retained = list(self.receipt.parent.glob(".custody-*"))
        self.assertEqual(len(retained), 1)
        self.assertEqual(file_record(retained[0] / ".devlyn/checks.txt"), original)
        self.assertEqual(self.complete(acceptance=False)[0]["status"], "COMPLETE")
        self.assertEqual(file_record(retained[0] / ".devlyn/checks.txt"), original)

    def test_actual_foreign_writer_and_registration(self):
        # H4. Prediction: a process still using the merged task's tree settles the delivery COMPLETE with the workspace
        # retained (CLEANUP_PENDING) and the process named, as unobservable writers do. Before: complete ended BLOCKED
        # "active process <pid> uses task files", so the merged delivery never settled and a drain stopped there.
        self.allocate(); self.accept()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.task)
        try:
            result, _ = self.complete("--writers-stopped", "--mode", "auto")
            self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
            self.assertIn("active process", result["workspace_cleanup"]["reason"])
            self.assertTrue(self.task.exists())
        finally:
            child.terminate(); child.wait(timeout=5)
        # A foreign branch in the same registered tree never inherits ownership; the merged delivery stays COMPLETE.
        self.g("switch", "-c", "foreign", work=self.task)
        result, _ = self.complete("--writers-stopped")
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertIn("foreign worktree branch", result["workspace_cleanup"]["reason"])
        self.assertTrue(self.task.exists())
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")

    def test_remote_compare_delete_race(self):
        self.allocate(); self.accept()
        race = self.g("rev-parse", "main")
        self.configure(remote_delete_race=True, race_sha=race)
        result, _ = self.complete("--writers-stopped", "--mode", "auto")
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture").split()[0], race)
        self.assertNotEqual(self.g("branch", "--list", "task/fixture"), "")

    def test_auto_disallowed_unknown_then_clean_merges_directly(self):
        self.allocate(); self.accept()
        self.configure(auto_allowed=False, merge_states=["UNKNOWN", "UNKNOWN", "CLEAN"])
        result, _ = self.complete("--mode", "auto", "--writers-stopped")
        self.assertEqual(result["status"], "COMPLETE")
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual(d["merge_state_views"], ["UNKNOWN", "UNKNOWN", "CLEAN"])
        self.assertEqual(d["merge_calls"], [["pr", "merge", "1", "--merge", "--match-head-commit", self.sha,
                                            "--repo", "github.com/test/project"]])
        self.assertEqual(d["prs"][0]["state"], "MERGED")
        self.assertIsNone(d["prs"][0]["autoMergeRequest"])

    def test_auto_disallowed_blocked_waits_and_its_resume_merges(self):
        # Prediction (B3): with auto-merge off, required checks or reviews not passing yet (BLOCKED) make no merge call
        # and report PENDING with merge_waits; once the PR is CLEAN the printed resume merges it directly and cleans.
        # Before: PR with merge_refused "not mergeable: BLOCKED", a refusal left for a person.
        self.allocate(); self.accept()
        self.configure(auto_allowed=False, merge_state="BLOCKED")
        result, _ = self.complete("--mode", "auto", "--writers-stopped")
        self.assertEqual((result["status"], result.get("merge_waits")), ("PENDING", "BLOCKED"))
        self.assertNotIn("merge_refused", result)
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d.get("merge_calls", []), d["prs"][0]["state"]), ([], "OPEN"))
        self.assertEqual(read_json(self.receipt)["delivery"], "PENDING")
        self.configure(merge_state="CLEAN")
        result, _ = self.cli(*shlex.split(result["resume"])[2:])
        self.assertEqual(result["status"], "COMPLETE")
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual(d["merge_calls"], [["pr", "merge", "1", "--merge", "--match-head-commit", self.sha,
                                            "--repo", "github.com/test/project"]])
        self.assertEqual(d["prs"][0]["state"], "MERGED")
        self.assertFalse(self.task.exists())

    def test_auto_disallowed_unmergeable_states_refuse_without_merge(self):
        self.allocate(); self.accept()
        for state in ("BEHIND", "DIRTY", "DRAFT", "NEW_STATE"):
            with self.subTest(state=state):
                self.configure(auto_allowed=False, merge_state=state)
                result, _ = self.complete("--mode", "auto")
                self.assertEqual(result["status"], "PR")
                self.assertIn("not mergeable: " + state, result["merge_refused"])
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual(d["merge_state_views"], ["BEHIND", "DIRTY", "DRAFT", "NEW_STATE"])
        self.assertEqual(d.get("merge_calls", []), [])
        self.assertEqual(d["prs"][0]["state"], "OPEN")
        self.assertIsNone(d["prs"][0]["autoMergeRequest"])
        self.assertTrue(self.task.exists())

    def test_auto_allowed_unknown_keeps_auto_pending(self):
        self.allocate(); self.accept()
        self.configure(auto_allowed=True, merge_state="UNKNOWN")
        result, _ = self.complete("--mode", "auto")
        self.assertEqual(result["status"], "PENDING")
        self.assertNotIn("merge_refused", result)
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual(d.get("merge_state_views", []), [])
        self.assertEqual(d["merge_calls"], [["pr", "merge", "1", "--auto", "--merge", "--match-head-commit", self.sha,
                                            "--repo", "github.com/test/project"]])
        self.assertEqual(d["prs"][0]["state"], "OPEN")
        self.assertTrue(d["prs"][0]["autoMergeRequest"])
        self.assertTrue(self.task.exists())
        self.configure(auto_setting_error=True)
        result, _ = self.complete()
        self.assertEqual(result["status"], "PENDING")
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8"))["auto_setting_reads"], 1)

    def test_auto_disallowed_unknown_bound_waits_without_merge(self):
        self.allocate(); self.accept()
        self.configure(auto_allowed=False, merge_state="UNKNOWN")
        result, _ = self.complete("--mode", "auto")
        self.assertEqual((result["status"], result.get("merge_waits")), ("PENDING", "UNKNOWN"))
        self.assertNotIn("merge_refused", result)
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual(d["merge_state_views"], ["UNKNOWN"] * 10)
        self.assertEqual(d.get("merge_calls", []), [])
        self.assertEqual(d["prs"][0]["state"], "OPEN")
        self.assertIsNone(d["prs"][0]["autoMergeRequest"])
        self.assertTrue(self.task.exists())

    def test_auto_disallowed_other_immediate_states_attempt_direct_merge(self):
        self.allocate(); self.accept()
        for state in ("HAS_HOOKS", "UNSTABLE"):
            with self.subTest(state=state):
                self.configure(auto_allowed=False, merge_state=state, merge_error=True, merge_calls=[])
                result, _ = self.complete("--mode", "auto")
                self.assertEqual(result["status"], "PR")
                self.assertIn("merge attempt refused", result["merge_refused"])
                d = json.loads(self.data.read_text(encoding="utf-8"))
                self.assertEqual(d["merge_calls"], [["pr", "merge", "1", "--merge",
                                                    "--match-head-commit", self.sha, "--repo", "github.com/test/project"]])

    def test_auto_setting_read_failure_or_invalid_value_blocks_with_resume(self):
        self.allocate(); self.accept()
        for values in ({"auto_setting_error": True}, *({"auto_setting_error": False, "auto_setting_output": output}
                        for output in ('null', '"true"', '"false"', '0', '1', '{}', '[]', '', 'invalid'))):
            with self.subTest(values=values):
                self.configure(**values)
                result, process = self.complete("--mode", "auto", "--writers-stopped", success=False)
                self.assertNotEqual(process.returncode, 0)
                self.assertEqual(result["status"], "BLOCKED")
                if values.get("auto_setting_output") == 'null':
                    self.assertEqual(result["reason"], "repository autoMergeAllowed must be a JSON boolean")
                self.assertIn(str(self.receipt), result["resume"])
                self.assertNotIn("merge_refused", result)
                d = json.loads(self.data.read_text(encoding="utf-8"))
                self.assertEqual(d.get("merge_calls", []), [])
                self.assertEqual(d["prs"][0]["state"], "OPEN")
        self.configure(auto_setting_output='false')
        result, _ = self.cli(*shlex.split(result["resume"])[2:])
        self.assertEqual(result["status"], "COMPLETE")

    def test_auto_disallowed_status_poll_failure_blocks_with_resume(self):
        self.allocate(); self.accept()
        self.configure(auto_allowed=False, merge_state_error=True)
        result, process = self.complete("--mode", "auto", "--writers-stopped", success=False)
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("merge state read failed", result["reason"])
        self.assertIn(str(self.receipt), result["resume"])
        self.assertNotIn("merge_refused", result)
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual(d.get("merge_calls", []), [])
        self.assertEqual(d["prs"][0]["state"], "OPEN")
        self.configure(merge_state_error=False)
        result, _ = self.cli(*shlex.split(result["resume"])[2:])
        self.assertEqual(result["status"], "COMPLETE")

    def test_merge_attempt_refusal_keeps_pr(self):
        self.allocate(); self.accept()
        self.configure(auto_allowed=False, merge_error=True)
        result, _ = self.complete("--mode", "auto")
        self.assertEqual(result["status"], "PR")
        self.assertIn("merge attempt refused", result["merge_refused"])
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8"))["merges"], 1)

    def base_git(self, *args):
        return self.run_cmd([self.env["REAL_GIT"], "--git-dir", str(self.bare), *args]).stdout.strip()

    def side(self, parent, changes, *, work=None):
        """A commit on parent made without a checkout: path -> text, (mode, text or gitlink), or None to delete."""
        git = [self.env["REAL_GIT"], "-C", str(work or self.work)]
        env = {**self.env, "GIT_INDEX_FILE": str(self.root / "side-index")}
        def run(*args, data=None):
            return subprocess.run([*git, *args], env=env, input=data, capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
        run("read-tree", parent)
        run("config", "core.ignorecase", "false")
        for path, entry in changes.items():
            mode, text = entry if isinstance(entry, tuple) else ("100644", entry)
            if text is None:
                run("update-index", "--force-remove", "--", path)
            else:
                blob = text if mode == "160000" else run("hash-object", "-w", "--stdin", data=text)
                run("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")
        return run("commit-tree", run("write-tree"), "-p", parent, "-m", "somebody else: " + ", ".join(changes))

    def others(self, *changes):
        """Commits somebody else makes one after another on the base as it is now, in the remote but not on the base yet."""
        commits, parent = [], self.base_git("rev-parse", "refs/heads/main")
        for change in changes:
            parent = self.side(parent, change, work=self.bare)
            commits.append(parent)
        return commits

    def move_base(self, change):
        self.base_git("update-ref", "refs/heads/main", self.others(change)[0])
        return self.base_git("rev-parse", "refs/heads/main")

    def server(self):
        return json.loads(self.data.read_text(encoding="utf-8"))

    def test_a_join_is_owed_to_the_worker_when_both_sides_changed_a_file_or_conflict(self):
        # Prediction: apart and unmoved bases owe nothing; a file both sides changed, in any way and under any spelling, or a
        # conflict Git finds elsewhere, even without naming a path, is owed with its files and whether it conflicts.
        from unittest.mock import patch
        lines = [f"line {number}\n" for number in range(12)]
        first, last, both = ("".join([*lines[:at], "changed by " + who + "\n", *lines[at + 1:]]) for at, who in ((0, "ours"), (11, "theirs"), (0, "theirs")))
        link, other, third = ("160000", "1" * 40), ("160000", "2" * 40), ("160000", "3" * 40)
        root = self.side(self.g("rev-parse", "main"), {"a": "".join(lines), "b": "b\n", "dir/x": "".join(lines) + "x\n", "dir/y": "".join(lines) + "y\n",
                                                       "sub": link, "한글": "".join(lines)})
        split = {"dir/x": None, "dir/y": None, "one/x": "".join(lines) + "x\n", "two/y": "".join(lines) + "y\n"}
        moved = {"dir/x": None, "dir/y": None, "new/x": "".join(lines) + "x\n", "new/y": "".join(lines) + "y\n"}
        for name, ours, theirs, files, conflict in (
                ("base unmoved", {"a": first}, None, None, None),
                ("apart", {"a": first}, {"b": "theirs\n"}, None, None),
                ("apart, one side renames", {"a": None, "c": first}, {"b": "theirs\n"}, None, None),
                ("apart, one side moves the submodule", {"sub": other}, {"b": "theirs\n"}, None, None),
                ("touching", {"a": first}, {"a": last}, ["a"], False),
                ("touching, the same change", {"a": first}, {"a": first, "b": "theirs\n"}, ["a"], False),
                ("touching, a name outside ASCII", {"한글": first}, {"한글": last}, ["한글"], False),
                ("conflict", {"a": first}, {"a": both}, ["a"], True),
                ("renamed here, changed there", {"a": None, "c": "".join(lines)}, {"a": last}, ["a"], False),
                ("changed here, renamed there", {"a": first}, {"a": None, "c": "".join(lines)}, ["a"], False),
                ("deleted here, changed there", {"a": None}, {"a": last}, ["a"], True),
                ("changed here, deleted there", {"a": first}, {"a": None}, ["a"], True),
                ("case-only rename", {"a": None, "A": "".join(lines)}, {"a": last}, ["A", "a"], False),
                ("two names one disk cannot hold", {"Read": "ours\n"}, {"READ": "theirs\n"}, ["READ", "Read"], False),
                ("submodule moved on both sides", {"sub": other}, {"sub": third}, ["sub"], True),
                ("mode here, text there", {"a": ("100755", "".join(lines))}, {"a": last}, ["a"], False),
                ("a file here, a directory there", {"d": "ours\n"}, {"d/x": "theirs\n"}, ["d"], True),
                ("a directory renamed here, a file added to it there", moved, {"dir/z": "theirs\n"}, ["new/z"], True),
                ("a directory split here, a file added to it there", split, {"dir/z": "theirs\n"}, [], True)):
            with self.subTest(name=name):
                sha, base = self.side(root, ours), self.side(root, theirs) if theirs else root
                receipt = {"common_gitdir": self.g("rev-parse", "--absolute-git-dir"), "publish_sha": sha, "acceptance": {"kind": "direct"}}
                drained = dict(receipt, acceptance={"kind": "loop"})
                with patch.dict(os.environ, self.env):
                    rejoin, drain = examine(receipt, base), examine(drained, base)
                    with patch.dict(shared("bring-in"), parse_git_version=lambda version: (2, 34)):
                        old_git, old_drained = examine(receipt, base), examine(drained, base)
                # A task without a worker lands whatever Git joins; a Git that cannot join reports a shared file as in conflict.
                self.assertEqual((bool(drain), old_drained), (bool(conflict), None))
                shares = bool(files) and not name.startswith(("a file here", "a directory"))
                self.assertEqual(old_git and old_git["conflict"], shares or None)
                if files is None:
                    self.assertIsNone(rejoin)
                else:
                    self.assertEqual({key: value for key, value in rejoin.items() if key != "files"}, {"base": base, "conflict": conflict})
                    self.assertLessEqual(set(files), set(rejoin["files"]))
                    if not conflict:
                        self.assertEqual(rejoin["files"], files)
        # Two common ancestors: each side holds what the other brought earlier, so neither changed a file of the other.
        ours, theirs = self.side(root, {"a": first}), self.side(root, {"b": "theirs\n"})
        join = self.g("merge-tree", "--write-tree", ours, theirs)
        sha, base = (self.side(self.g("commit-tree", join, "-p", one, "-p", two, "-m", "join"), change)
                     for one, two, change in ((ours, theirs, {"c": "ours\n"}), (theirs, ours, {"d": "theirs\n"})))
        with patch.dict(os.environ, self.env):
            self.assertIsNone(examine(dict(receipt, publish_sha=sha), base))

    def test_a_base_that_changed_the_same_file_asks_for_a_rejoin_and_its_new_acceptance_lands(self):
        # Prediction: no merge is asked for; the result is PR with the base, files and conflict, also on a resume, whose command
        # names the next acceptance. The same receipt takes the acceptance of a commit that holds both, moves the branch and its
        # PR forward by a plain push and lands it. Before: GitHub joined the two unchecked.
        for case, conflict in (("touching", False), ("conflict", True)):
            with self.subTest(case=case):
                self.allocate(case); self.accept(task=case)
                named, first = self.acceptance.read_text(encoding="utf-8"), self.sha
                base = self.move_base({"product": "theirs\n"} if conflict else {"product": "accepted\n", "elsewhere": case})
                merges = self.server().get("merges", 0)
                result, _ = self.complete("--writers-stopped")
                for _ in range(1 if conflict else 2):
                    self.assertEqual((result["status"], result["rejoin"]), ("PR", {"base": base, "files": ["product"], "conflict": conflict}))
                    self.assertIn(shlex.join(["--acceptance", str(self.acceptance)]), result["resume"])
                    result, _ = self.cli(*shlex.split(result["resume"])[2:])
                self.assertEqual(self.server().get("merges", 0), merges)
                def accept():
                    self.sha = self.g("rev-parse", "HEAD", work=self.task)
                    self.acceptance.write_text(named.replace(first, self.sha), encoding="utf-8")
                if not conflict:
                    bound = self.receipt.read_bytes()
                    def refused(reason):
                        answer, _ = self.cli(*shlex.split(result["resume"])[2:], success=False)
                        self.assertEqual((answer["status"], answer["resume"]), ("BLOCKED", result["resume"]))
                        self.assertIn(reason, answer["reason"])
                        self.assertEqual(self.receipt.read_bytes(), bound)
                        self.g("reset", "-q", "--hard", first, work=self.task)
                    # A commit that does not hold the base, or the accepted commit, is no answer to the rejoin.
                    self.g("commit", "-q", "--allow-empty", "-m", "more", work=self.task); accept(); refused(base)
                    self.g("reset", "-q", "--hard", base, work=self.task); accept(); refused(first)
                    # Nothing weaker than the first acceptance passes: not another kind, without checks or in another name.
                    for weaker in ({"kind": "loop", "verdict": "ACCEPTED", "evidence": []}, {"checks": []}, {"task": "another"}):
                        self.run_cmd(["git", "-C", str(self.task), "merge", "-q", "-m", "join main", base]); accept()
                        self.acceptance.write_text(json.dumps({**json.loads(self.acceptance.read_text(encoding="utf-8")), **weaker}), encoding="utf-8")
                        refused("acceptance")
                merged = self.run_cmd(["git", "-C", str(self.task), "merge", "-q", "-m", "join main", base], success=False)
                self.assertEqual(merged.returncode, int(conflict))
                (self.task / "product").write_text("both\n", encoding="utf-8")
                self.g("add", "product", work=self.task); self.g("commit", "-qm", "join main", *([] if conflict else ["--amend"]), work=self.task)
                accept()
                self.configure(head_lag=2)
                result, _ = self.cli(*shlex.split(result["resume"])[2:])
                self.assertEqual((result["status"], "landed_on" in result), ("COMPLETE", False), result)
                self.assertEqual(self.base_git("log", "-1", "--format=%P", "refs/heads/main").split(), [base, self.sha])
                receipt = read_json(self.receipt)
                self.assertEqual((receipt["publish_sha"], self.g("rev-parse", receipt["recovery_ref"])), (self.sha, self.sha))
                self.assertEqual((self.server()["creates"], {"rejoin", "earlier"} & receipt.keys()), (len(self.server()["prs"]), set()))
                self.assertFalse(self.task.exists())
                self.move_base({"product": "baseline\n"})

    def test_a_base_that_moved_again_before_github_merged_is_named(self):
        # Prediction: GitHub joins whatever the base is by then. Moved apart after the look, the task is COMPLETE as always; moved
        # on the same file, by a race or while an auto-merge waited for its checks, COMPLETE names that base and the file.
        for case, change, files in (("apart", {"elsewhere": "theirs\n"}, None), ("raced", {"product": "accepted\n", "elsewhere": "raced\n"}, ["product"]),
                                    ("waited", {"product": "accepted\n", "elsewhere": "waited\n"}, ["product"])):
            with self.subTest(case=case):
                self.allocate(case); self.accept(task=case)
                moved = self.others(change)[0]
                if case == "waited":
                    self.configure(pending=True)
                    self.assertEqual(self.complete("--writers-stopped")[0]["status"], "PENDING")
                    self.base_git("update-ref", "refs/heads/main", moved)
                    self.merge_pr(len(self.server()["prs"]))
                else:
                    self.configure(base_races=[moved])
                result, _ = self.complete("--writers-stopped")
                self.assertEqual((result["status"], result.get("landed_on")), ("COMPLETE", files and {"base": moved, "files": files}))
                self.move_base({"product": "baseline\n"})

    def test_a_pr_merged_as_it_was_while_its_rejoin_was_prepared_completes_as_merged(self):
        # Prediction: whenever the earlier head is merged, before the new acceptance is handed in, after a crash between its
        # custody and the receipt, or after it is bound, where the next allocation settles it too, the delivery is the earlier
        # one, on its own custody and recovery ref; the answer says the later commit is not in it, and its tree is kept.
        from unittest.mock import patch
        for case in ("before", "crashed", "reconciled"):
            with self.subTest(case=case):
                self.allocate(case); self.accept(task=case)
                first, base = self.sha, self.move_base({"product": "accepted\n", "elsewhere": case})
                self.assertIn("rejoin", self.complete("--writers-stopped")[0])
                self.run_cmd(["git", "-C", str(self.task), "merge", "-q", "-m", "join main", base])
                joined, before = self.g("rev-parse", "HEAD", work=self.task), self.receipt.read_bytes()
                self.acceptance.write_text(self.acceptance.read_text(encoding="utf-8").replace(first, joined), encoding="utf-8")
                if case != "before":
                    accepted, _ = self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance)
                    self.assertEqual((accepted["status"], accepted["source_sha"]), ("ACCEPTED", joined))
                if case == "crashed":
                    self.receipt.write_bytes(before)
                self.sha = first
                self.merge_pr(len(self.server()["prs"]))
                receipt, task = self.receipt, self.task
                if case == "reconciled":
                    self.assertIn("local task ref changed", self.allocate("next")["reconciled"][0]["reason"])
                    self.receipt, self.task = receipt, task
                    self.assertEqual(read_json(receipt).get("landed_on", {}).get("files"), ["product"])  # Kept though its cleanup failed.
                result, _ = self.complete("--writers-stopped", acceptance=case == "before")
                self.assertEqual((result["status"], result["delivery_status"], result["landed_on"]["files"]), ("CLEANUP_PENDING", "COMPLETE", ["product"]), result)
                self.assertNotIn("--acceptance", result["resume"])
                # Delivered, the receipt takes no other acceptance any more.
                self.assertIn("acceptance changed", self.cli("accept", "--receipt", receipt, "--acceptance", self.acceptance, success=False)[0]["reason"])
                self.assertIn("local task ref changed", result["workspace_cleanup"]["reason"])
                self.assertEqual(result.get("not_accepted", "").partition(":")[0], "" if case == "crashed" else joined)
                saved = read_json(receipt)
                self.assertEqual((saved["publish_sha"], self.g("rev-parse", saved["recovery_ref"]), self.g("rev-parse", "task/" + case)), (first, first, joined))
                with patch.dict(os.environ, self.env):
                    verify_custody(saved, receipt)
                self.move_base({"product": "baseline\n"})

    def test_an_interrupted_rejoin_is_bound_and_landed_by_the_same_command(self):
        # Prediction: killed between the new custody and the receipt, or between the receipt and the branch push, nothing of
        # either binding is lost and the same acceptance lands. A second rejoin names its recovery ref as the first one did.
        self.allocate(); self.accept()
        name = read_json(self.receipt)["recovery_ref"]
        def rejoin(text):
            base, held = self.move_base({"product": "theirs, " + text}), self.sha
            self.assertEqual(self.complete("--writers-stopped")[0]["rejoin"], {"base": base, "files": ["product"], "conflict": True})
            self.run_cmd(["git", "-C", str(self.task), "merge", "-q", base], success=False)
            (self.task / "product").write_text("both, " + text, encoding="utf-8")
            self.g("commit", "-qam", "join main", work=self.task)
            self.sha = self.g("rev-parse", "HEAD", work=self.task)
            self.acceptance.write_text(self.acceptance.read_text(encoding="utf-8").replace(held, self.sha), encoding="utf-8")
            return base
        rejoin("once\n")
        before = self.receipt.read_bytes()
        for _ in range(2):
            self.receipt.write_bytes(before)
            self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance)
        base = rejoin("twice\n")
        self.assertEqual(self.complete("--writers-stopped")[0]["status"], "COMPLETE")
        self.assertEqual(self.base_git("log", "-1", "--format=%P", "refs/heads/main").split(), [base, self.sha])
        self.assertEqual(read_json(self.receipt)["recovery_ref"], name + "." + self.sha)

    def test_a_bind_that_failed_before_its_receipt_is_made_again_by_a_commit_that_holds_it(self):
        # Prediction: the disk is full once the recovery ref is set, and nothing is bound. A commit that does not hold the kept one
        # is refused and the ref stays; the next one, made on it, is bound and the ref names it.
        from unittest.mock import patch
        self.allocate(); self.accept()
        save, kept, ref = atomic_json, self.sha, read_json(self.receipt)["recovery_ref"]
        def full(path, value):
            if path == self.receipt:
                raise OSError(errno.ENOSPC, "No space left on device")
            save(path, value)
        with patch.dict(os.environ, self.env), patch.dict(accept.__globals__, atomic_json=full), self.assertRaisesRegex(OSError, "No space left"):
            accept(argparse.Namespace(receipt=str(self.receipt), acceptance=str(self.acceptance)))
        self.assertEqual((self.g("rev-parse", ref), read_json(self.receipt).get("acceptance")), (kept, None))
        for holds, parent in ((False, kept + "^"), (True, kept)):
            with self.subTest(holds=holds):
                sha = self.g("commit-tree", kept + "^{tree}", "-p", parent, "-m", "again")
                self.g("reset", "-q", "--hard", sha, work=self.task)
                self.acceptance.write_text(self.acceptance.read_text(encoding="utf-8").replace(self.sha, sha), encoding="utf-8")
                self.sha = sha
                result, _ = self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance, success=holds)
                self.assertIn("" if holds else f"recovery ref changed: it keeps {kept}, which {sha} does not hold", result.get("reason", ""))
                self.assertEqual((self.g("rev-parse", ref), read_json(self.receipt).get("source_sha")), (sha, sha) if holds else (kept, None))
        self.assertEqual(self.complete("--writers-stopped")[0]["status"], "COMPLETE")

    def test_a_base_another_process_fetches_at_the_same_time_never_goes_back(self):
        # Prediction: with C landed and fetched by another process while this one is fetching, the answer and the tracking ref
        # are C; the fetch Git fails because the ref moved is made again, and any other failure is reported at once.
        from unittest.mock import patch
        receipt = {"common_gitdir": self.g("rev-parse", "--absolute-git-dir"), "remote": "origin", "base": "main"}
        run, calls = command, []
        def racing(argv, **kwargs):
            if "fetch" not in argv:
                return run(argv, **kwargs)
            calls.append(argv)
            if len(calls) == 1:
                newest.append(self.move_base({"elsewhere": "newest\n"}))
                self.g("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
            if len(calls) <= failures:
                raise CompletionError(said)
            return run(argv, **kwargs)
        for said, failures in (("", 0), ("error: fetching ref refs/remotes/origin/main failed: incorrect old value provided", 1),
                               ("error: cannot lock ref 'refs/remotes/origin/main': Unable to create 'main.lock': File exists.", 2),
                               ("fatal: unable to access the remote", 9)):
            with self.subTest(said=said), patch.dict(os.environ, self.env), patch.dict(remote_base.__globals__, command=racing):
                newest, calls[:] = [], []
                self.move_base({"elsewhere": "older\n"})
                if failures == 9:
                    with self.assertRaisesRegex(CompletionError, "unable to access"):
                        remote_base(receipt)
                    self.assertEqual(len(calls), 1)
                    continue
                self.assertEqual(remote_base(receipt), newest[0])
                self.assertEqual(self.g("rev-parse", "refs/remotes/origin/main"), newest[0])

    def test_pr_mode_does_not_read_auto_setting(self):
        self.allocate(); self.accept()
        self.configure(auto_setting_error=True)
        result, _ = self.complete("--mode", "pr")
        self.assertEqual(result["status"], "PR")
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("auto_setting_reads", 0), 0)

    def test_policy_and_local_only_persist(self):
        self.allocate(); self.accept()
        self.configure(merge_allowed=False)
        result, _ = self.complete()
        self.assertEqual((result["status"], result["merge_refused"]), ("PR", "repository disallows merge commits"))
        d = json.loads(self.data.read_text(encoding="utf-8"))
        self.assertEqual((d.get("pushs", 0), d.get("merges", 0)), (1, 0))
        self.complete("--mode", "pr")
        result, _ = self.complete()
        self.assertEqual(result["status"], "PR")
        self.assertNotIn("merge_refused", result)
        self.configure(merge_allowed=True, auto_allowed=False, pending=True)
        result, _ = self.complete("--mode", "auto")
        self.assertEqual((result["status"], result.get("merge_waits")), ("PENDING", "BLOCKED"))
        self.assertNotIn("merge_refused", result)
        self.assertTrue(self.task.exists())
        # Local-only cannot rewrite the delivery of a pushed PR; a local allocation keeps it (test_local_chain_*).
        result, _ = self.complete("--no-push", success=False)
        self.assertIn("fixture already has a pushed PR https://github.com/test/project/pull/1", result["reason"])
        self.assertNotIn("local_only", json.loads(self.receipt.read_text(encoding="utf-8")))

    def test_pipeline_acceptance_is_refused_with_recovery_instruction(self):
        # Binding an archived resolve run needed the retired helpers. Whatever completion flags come with it,
        # it is refused before the receipt, a ref or the worktree changes, with the 4.1.0 command that finishes
        # it in the requested delivery mode; it never becomes direct acceptance.
        self.allocate(); self.accept()
        self.acceptance.write_text(json.dumps({"kind": "pipeline", "task": "fixture", "source_sha": self.sha,
                                               "run_id": "fixture-run"}), encoding="utf-8")
        def state():
            return (self.receipt.read_bytes(), self.g("show-ref"), self.g("rev-parse", "HEAD", work=self.task),
                    self.g("status", "--porcelain", "--untracked-files=all", work=self.task),
                    sorted(p.name for p in self.receipt.parent.iterdir() if p.name != "lock"))
        before = state()
        publish, local = "binds the pipeline acceptance before publishing", "ends as LOCAL_ONLY without binding"
        for flags, outcome in (((), publish), (("--mode", "pr"), publish), (("--mode", "auto", "--writers-stopped"), publish),
                               (("--local-only",), local), (("--local-only", "--writers-stopped"), local)):
            with self.subTest(flags=flags):
                result, r = self.complete(*flags, success=False)
                self.assertEqual((r.returncode, result["status"]), (1, "BLOCKED"))
                self.assertEqual(state(), before)
                self.assertIn("`npm pack devlyn-cli@4.1.0`", result["reason"])
                self.assertIn(shlex.join(["complete", "--receipt", str(self.receipt), "--acceptance", str(self.acceptance), *flags]) + "`",
                              result["reason"])
                self.assertIn(outcome, result["reason"])
        result, r = self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance, success=False)
        self.assertEqual((r.returncode, result["status"]), (1, "BLOCKED"))
        self.assertEqual(state(), before)
        self.assertIn(publish, result["reason"])
        self.assertNotIn(json.loads(before[0])["recovery_ref"], before[1])
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("pushs", 0), 0)

    def test_bound_pipeline_receipt_resumes_delivery(self):
        # A receipt an earlier release bound to a resolve run keeps its custody; delivery resumes here.
        self.allocate(); self.accept()
        self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance)
        receipt = json.loads(self.receipt.read_text(encoding="utf-8"))
        receipt["acceptance"] = {"kind": "pipeline", "task": "fixture", "source_sha": self.sha, "run_id": "fixture-run"}
        self.receipt.write_text(json.dumps(receipt), encoding="utf-8")
        result, _ = self.complete("--writers-stopped", "--mode", "auto", acceptance=False)
        self.assertEqual((result["status"], result["acceptance"]), ("COMPLETE", "pipeline"))
        self.assertFalse(self.task.exists())
        self.assertEqual(self.g("show", receipt["recovery_ref"] + ":product"), "accepted")

    def test_legacy_in_place_resume_does_not_overwrite_ignored_collision(self):
        self.allocate_legacy(); self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        self.g("switch", "main")
        user_file = self.task / "ignored/user.txt"
        user_file.parent.mkdir()
        user_file.write_text("retained user data", encoding="utf-8")
        before = self.anchor_state()
        self.configure(interrupt_delete=True)
        result, _ = self.complete(acceptance=False)
        self.assertEqual((result["status"], result["delivery_status"]), ("CLEANUP_PENDING", "COMPLETE"))
        self.assertEqual(self.anchor_state(), before)
        other = self.root / "advance"
        self.run_cmd(["git", "clone", str(self.bare), str(other)])
        (other / "ignored").mkdir()
        (other / "ignored/user.txt").write_text("new upstream tracked file", encoding="utf-8")
        self.g("add", "-f", "ignored/user.txt", work=other)
        self.g("commit", "-m", "upstream collision", work=other)
        self.g("push", "origin", "main", work=other)
        result, _ = self.complete(acceptance=False)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(self.anchor_state(), before)
        self.assertEqual(user_file.read_text(encoding="utf-8"), "retained user data")
        self.assertEqual(self.g("branch", "--list", "task/fixture"), "")
        self.assertEqual(self.g("ls-remote", "origin", "refs/heads/task/fixture"), "")

    def renumber_receipt_devices(self):
        receipt = read_json(self.receipt)
        for key in ("worktree_identity", "scratch_identity"):
            for entry in receipt[key]:
                entry[0] += 10000
        atomic_json(self.receipt, receipt)
        return receipt

    def test_device_renumbering_allows_completion(self):
        # Prediction: old device numbers do not invalidate unchanged inodes or require receipt migration.
        scratch = Path(self.allocate()["scratch"])
        self.accept()
        receipt = self.renumber_receipt_devices()
        (scratch / "target").mkdir()
        (scratch / "target/object").write_bytes(b"rebuildable")
        result, _ = self.complete("--mode", "auto", "--writers-stopped")
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["scratch_cleanup"], {"status": "CLEAN", "logical_bytes_removed": 11})
        self.assertFalse(self.task.exists())
        self.assertFalse(any(scratch.iterdir()))
        saved = read_json(self.receipt)
        for key in ("worktree_identity", "scratch_identity"):
            self.assertEqual(saved[key], receipt[key])

    def test_device_renumbering_allows_reconcile(self):
        # Prediction: allocation reconciles an earlier merged receipt after the same renumbering.
        scratch = Path(self.allocate()["scratch"])
        self.accept()
        self.complete("--mode", "pr", "--writers-stopped")
        self.merge_pr()
        self.renumber_receipt_devices()
        (scratch / "object").write_bytes(b"rebuildable")
        receipt, task = self.receipt, self.task
        result = self.allocate("next")
        self.assertEqual([(row["receipt"], row["status"]) for row in result["reconciled"]], [(str(receipt), "COMPLETE")])
        self.assertFalse(task.exists())
        self.assertFalse(any(scratch.iterdir()))

    def test_device_renumbering_rejects_replaced_directories(self):
        # Keep each original alive so the replacement cannot accidentally reuse its inode.
        from unittest.mock import patch
        scratch = Path(self.allocate()["scratch"])
        receipt = self.renumber_receipt_devices()
        for directory in (self.task, Path(receipt["worktree_gitdir"]), scratch, self.receipt.parent):
            with self.subTest(directory=directory):
                original = self.root / "original"
                directory.rename(original)
                if directory == self.receipt.parent:
                    directory.mkdir()
                    (original / "scratch").rename(scratch)
                else:
                    shutil.copytree(original, directory)
                try:
                    self.assertNotEqual(directory.stat().st_ino, original.stat().st_ino)
                    if directory == self.receipt.parent:
                        self.assertEqual(scratch.stat().st_ino, receipt["scratch_identity"][0][1])
                    with patch.dict(os.environ, self.env), self.assertRaisesRegex(CompletionError, "replaced"):
                        if directory in (scratch, self.receipt.parent):
                            clean_scratch(receipt, self.receipt, True)
                        else:
                            inspect_workspace(receipt)
                    self.assertTrue(directory.is_dir())
                finally:
                    if directory == self.receipt.parent:
                        scratch.rename(original / "scratch")
                    shutil.rmtree(directory)
                    original.rename(directory)

    def test_device_renumbering_rejects_changed_filesystem_relation(self):
        # Matching inodes alone must not accept a peer that moved to another filesystem.
        from unittest.mock import patch
        scratch = Path(self.allocate()["scratch"])
        receipt = self.renumber_receipt_devices()
        original_stat = Path.stat
        for directory in (self.task, Path(receipt["worktree_gitdir"]), scratch, self.receipt.parent):
            def moved_stat(path, *args, **kwargs):
                info = original_stat(path, *args, **kwargs)
                if path == directory:
                    fields = list(info)
                    fields[2] += 1
                    return os.stat_result(fields)
                return info
            with self.subTest(directory=directory), patch.dict(os.environ, self.env), patch.object(Path, "stat", moved_stat):
                with self.assertRaisesRegex(CompletionError, "replaced"):
                    if directory in (scratch, self.receipt.parent):
                        clean_scratch(receipt, self.receipt, True)
                    else:
                        inspect_workspace(receipt)
        # Preserve distinct-device relationships too: they must not collapse into one device.
        for key in ("worktree_identity", "scratch_identity"):
            receipt[key][0][0] += 1
            with self.subTest(identity=key), patch.dict(os.environ, self.env), self.assertRaisesRegex(CompletionError, "replaced"):
                if key == "scratch_identity":
                    clean_scratch(receipt, self.receipt, True)
                else:
                    inspect_workspace(receipt)
            receipt[key][0][0] -= 1

    def test_device_renumbering_preserves_different_filesystems(self):
        self.assertTrue(same_workspace_identity([[10, 101], [20, 202]], [[-1, 101], [-2, 202]]))

    def test_device_renumbering_during_scratch_cleanup_is_refused(self):
        # Reboot tolerance is only for persisted receipts, never a change during this operation.
        from unittest.mock import Mock, patch
        scratch = Path(self.allocate()["scratch"])
        receipt = self.renumber_receipt_devices()
        identity = workspace_identity(scratch, self.receipt.parent)
        changed = [[dev + 1, ino] for dev, ino in identity]
        with patch.dict(clean_scratch.__globals__, {"workspace_identity": Mock(side_effect=[identity, changed])}):
            with self.assertRaisesRegex(CompletionError, "changed before removal"):
                clean_scratch(receipt, self.receipt, True)

    def test_replaced_tree_and_unsafe_custody(self):
        self.allocate(); self.accept()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.receipt.parent / "custody").symlink_to(elsewhere, target_is_directory=True)
        _, r = self.complete(success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(list(elsewhere.iterdir()), [])
        (self.receipt.parent / "custody").unlink()
        old = self.root / "old-tree"
        self.task.rename(old)
        shutil.copytree(old, self.task)
        _, r = self.complete(success=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("replaced", json.loads(r.stdout)["reason"])
        self.assertTrue(self.task.exists())
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("pushs",0), 0)

    def allocate_local(self, name, **source):
        args = ["allocate", "--repo", self.work, "--task", name, "--branch", "task/"+name, "--repository", "test/project",
                "--base", "main", "--worktree", self.root / name]
        for key, value in source.items():
            args += ["--" + key.replace("_", "-"), value]
        result, _ = self.cli(*args)
        self.receipt, self.task = Path(result["receipt"]), Path(result["worktree"])
        return result

    def loop_result(self, verdict="ACCEPTED"):
        (self.task / "product").write_text(verdict.lower() + "\n", encoding="utf-8")
        self.g("add", "product", work=self.task)
        self.g("commit", "-m", "loop source", work=self.task)
        self.sha = self.g("rev-parse", "HEAD", work=self.task)
        stream = self.task / ".devlyn/loop/runs/1/cmd-0.stdout"
        stream.parent.mkdir(parents=True, exist_ok=True)
        stream.write_text("check output\n", encoding="utf-8")
        self.acceptance = self.task / ".devlyn/loop/acceptance.json"
        self.acceptance.write_text(json.dumps({"kind": "loop", "task": json.loads(self.receipt.read_text())["task"], "source_sha": self.sha,
                                               "verdict": verdict, "evidence": [".devlyn/loop/runs/1/cmd-0.stdout"]}), encoding="utf-8")
        return self.cli("accept", "--receipt", self.receipt, "--acceptance", self.acceptance)[0]

    def terminal(self):
        (self.task / "queue.md").write_text("- [x] fixture\n", encoding="utf-8")
        self.g("add", "queue.md", work=self.task)
        self.g("commit", "-m", "terminal", work=self.task)
        commit = self.g("rev-parse", "HEAD", work=self.task)
        return commit, self.cli("attach", "--receipt", self.receipt, "--commit", commit, "--file", "queue.md")[0]

    def test_local_chain_starts_from_accepted_source_not_terminal_commit(self):
        base = self.g("rev-parse", "main")
        other = self.root / "advance"  # The remote advances; a local allocation never fetches it.
        self.run_cmd(["git", "clone", str(self.bare), str(other)])
        (other / "product").write_text("remote advance\n", encoding="utf-8")
        self.g("commit", "-am", "remote advance", work=other)
        self.g("push", "origin", "main", work=other)
        self.configure(pushs=0)
        result = self.allocate_local("first", local_base=base)
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual((result["reconciled"], receipt["baseline"], receipt["local_only"]), ([], base, True))
        self.assertNotEqual(self.run_cmd(["git", "-C", str(self.work), "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"], success=False).returncode, 0)
        self.assertEqual(self.loop_result()["status"], "ACCEPTED")
        source = self.sha
        terminal, _ = self.terminal()
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual((receipt["source_sha"], receipt["publish_sha"], self.g("rev-parse", receipt["recovery_ref"])), (source, terminal, terminal))
        first = self.receipt
        self.allocate_local("second", from_receipt=first)
        second = json.loads(self.receipt.read_text())
        self.assertEqual((second["baseline"], second["allocated_from"]["source_sha"], self.g("rev-parse", "HEAD", work=self.task)), (source, source, source))
        self.receipt = first
        result, _ = self.complete("--mode", "auto", acceptance=False)
        self.assertEqual(result["status"], "LOCAL_ONLY")
        self.assertEqual(json.loads(self.data.read_text()).get("pushs", 0), 0)

    def test_local_allocation_refuses_unaccepted_failed_or_inexact_sources(self):
        self.allocate_local("pending", local_base=self.g("rev-parse", "main"))
        predecessor = self.receipt
        args = ["allocate", "--repo", self.work, "--task", "next", "--branch", "task/next", "--repository", "test/project",
                "--base", "main", "--worktree", self.root / "next"]
        for state in ("pending", "failed"):
            if state == "failed":
                self.assertEqual(self.loop_result("FAILED")["status"], "FAILED")
            result, _ = self.cli(*args, "--from-receipt", predecessor, success=False)
            self.assertIn("predecessor has no accepted result", result["reason"])
        result, _ = self.cli(*args, "--local-base", "main", success=False)
        self.assertIn("exact local commit", result["reason"])
        self.assertEqual(self.g("branch", "--list", "task/next"), "")
        self.assertFalse((self.root / "next").exists())

    def test_local_allocation_needs_no_repository(self):
        """A local allocation beside a non-GitHub origin needs no repository and completes without publication."""
        args = ["allocate", "--repo", self.work, "--base", "main"]
        self.g("remote", "set-url", "origin", "https://gitlab.com/team/project.git")
        (self.bin / "gh").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        result, _ = self.cli(*args, "--task", "fixture", "--branch", "task/fixture", "--worktree", self.root / "linked",
                             "--local-base", self.g("rev-parse", "HEAD"))
        self.assertEqual(result["status"], "ALLOCATED")
        self.receipt, self.task = Path(result["receipt"]), Path(result["worktree"])
        self.accept()
        self.assertEqual(self.complete("--local-only")[0]["status"], "LOCAL_ONLY")
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")).get("pushs", 0), 0)

    def test_local_allocation_needs_no_base(self):
        """A local allocation with --local-base and no --base is ALLOCATED and completes LOCAL_ONLY."""
        args = ["allocate", "--repo", self.work, "--task", "fixture", "--branch", "task/fixture", "--worktree", self.root / "linked"]
        result, _ = self.cli(*args, "--local-base", self.g("rev-parse", "HEAD"))
        self.assertEqual(result["status"], "ALLOCATED")
        self.receipt, self.task = Path(result["receipt"]), Path(result["worktree"])
        self.accept()
        self.assertEqual(self.complete("--local-only")[0]["status"], "LOCAL_ONLY")

    def test_allocation_canonicalizes_symlinked_and_dotted_worktree_paths(self):
        """P4-2. Prediction: an absent worktree path reached through a symlinked directory (macOS /tmp) or written with
        `..` (`../work-x`, `$(pwd -P)/../work-x`) is ALLOCATED at its canonical path, and that path, now present, is
        refused through the link as not absent."""
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        args = ["allocate", "--repo", self.work, "--base", "main", "--local-base", self.g("rev-parse", "HEAD")]
        for name, given in (("linked", alias / "linked"), ("dotted", Path("..") / "dotted")):
            result, _ = self.cli(*args, "--task", name, "--branch", "task/" + name, "--worktree", given, cwd=self.work)
            self.assertEqual((result["status"], result["worktree"]), ("ALLOCATED", str(self.root / name)))
            self.assertEqual(self.g("rev-parse", "--show-toplevel", work=self.root / name), str(self.root / name))
        refused, _ = self.cli(*args, "--task", "again", "--branch", "task/again", "--worktree", alias / "dotted", success=False)
        self.assertIn("linked worktree must be an absent path", refused["reason"])

    def test_completion_accepts_the_path_form_the_worktree_was_allocated_with(self):
        """Prediction: an acceptance named through the symlinked or `..` form the worktree was allocated with completes
        LOCAL_ONLY; before, allocate canonicalized the worktree but complete refused that form as outside it."""
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        for name, given in (("linked", alias / "linked"), ("dotted", Path("..") / "dotted")):
            result, _ = self.cli("allocate", "--repo", self.work, "--task", "fixture", "--branch", "task/" + name,
                                 "--worktree", given, "--local-base", self.g("rev-parse", "HEAD"), cwd=self.work)
            self.receipt, self.task = Path(result["receipt"]), Path(result["worktree"])
            self.accept()
            self.acceptance = given / ".devlyn" / "acceptance.json"
            self.assertEqual(self.complete("--local-only", cwd=self.work)[0]["status"], "LOCAL_ONLY")

    def test_remote_allocation_starts_from_an_exact_commit(self):
        # An ideate auto/pr task starts from the exact refreshed remote base the drain checked, never a second fetch.
        (self.work / "product").write_text("added locally\n", encoding="utf-8")
        self.g("commit", "-qam", "devlyn loop: add fixture")
        start = self.g("rev-parse", "HEAD")
        args = ["allocate", "--repo", self.work, "--task", "first", "--branch", "task/first", "--repository", "test/project",
                "--base", "main", "--worktree", self.root / "first"]
        for extra, reason in ((["--start", "main"], "--start must name an exact local commit"),
                              (["--start", start, "--local-base", start], "use one of --local-base, --from-receipt or --start")):
            self.assertIn(reason, self.cli(*args, *extra, success=False)[0]["reason"])
        result, _ = self.cli(*args, "--start", start)
        receipt = json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))
        self.assertEqual((receipt["baseline"], receipt.get("local_only"), self.g("rev-parse", "HEAD", work=Path(result["worktree"]))),
                         (start, None, start))

    def test_failed_loop_result_keeps_custody_and_recovery_but_never_publishes(self):
        self.allocate()
        self.assertEqual(self.loop_result("FAILED")["status"], "FAILED")
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual((receipt["product"], self.g("rev-parse", receipt["recovery_ref"])), ("FAILED", self.sha))
        self.assertTrue((self.receipt.parent / "custody/.devlyn/loop/runs/1/cmd-0.stdout").is_file())
        terminal, _ = self.terminal()
        self.assertEqual(self.g("rev-parse", receipt["recovery_ref"]), terminal)
        result, _ = self.complete("--mode", "auto", acceptance=False)
        self.assertEqual(result["status"], "FAILED")
        d = json.loads(self.data.read_text())
        self.assertEqual((d.get("pushs", 0), d.get("creates", 0)), (0, 0))

    def test_bind_requires_the_source_checkout_only_for_a_publishable_result(self):
        for verdict in ("ACCEPTED", "FAILED"):
            with self.subTest(verdict=verdict):
                self.allocate(verdict.lower() + "-detached")
                (self.task / "product").write_text("source\n", encoding="utf-8")
                self.g("add", "product", work=self.task)
                self.g("commit", "-m", "loop source", work=self.task)
                sha = self.g("rev-parse", "HEAD", work=self.task)
                self.g("checkout", "-q", "--detach", "HEAD~1", work=self.task)  # The executor left HEAD at another commit.
                acceptance = self.task / ".devlyn/loop/acceptance.json"
                acceptance.parent.mkdir(parents=True, exist_ok=True)
                (self.task / ".devlyn/loop/out.txt").write_text("check output\n", encoding="utf-8")
                acceptance.write_text(json.dumps({"kind": "loop", "task": json.loads(self.receipt.read_text())["task"], "source_sha": sha,
                                                  "verdict": verdict, "evidence": [".devlyn/loop/out.txt"]}), encoding="utf-8")
                result, _ = self.cli("accept", "--receipt", self.receipt, "--acceptance", acceptance, success=False)
                self.assertEqual(result["status"], "FAILED" if verdict == "FAILED" else "BLOCKED", result)

    def test_attach_requires_an_explicit_queue_file(self):
        result = self.run_cmd([sys.executable, str(Path(__file__).resolve()), 'attach',
                               '--receipt', str(self.root / 'absent.json'), '--commit', 'HEAD'], success=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('the following arguments are required: --file', result.stderr)

    def test_attach_requires_the_terminal_checkout_only_for_a_publishable_result(self):
        for verdict in ("ACCEPTED", "FAILED"):
            with self.subTest(verdict=verdict):
                self.allocate(verdict.lower())
                self.loop_result(verdict)
                (self.task / "queue.md").write_text("- [x] fixture\n", encoding="utf-8")
                self.g("add", "queue.md", work=self.task)
                self.g("commit", "-m", "terminal", work=self.task)
                terminal = self.g("rev-parse", "HEAD", work=self.task)
                self.g("checkout", "-q", "--detach", self.sha, work=self.task)  # The task ref is terminal; HEAD stays at the source.
                result, _ = self.cli("attach", "--receipt", self.receipt, "--commit", terminal, "--file", "queue.md", success=False)
                self.assertEqual(result["status"], "ATTACHED" if verdict == "FAILED" else "BLOCKED", result)

    def test_local_only_completion_binds_acceptance_custody(self):
        self.allocate(); self.accept()
        result, _ = self.complete("--local-only")
        self.assertEqual(result["status"], "LOCAL_ONLY")
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual((receipt["source_sha"], self.g("rev-parse", receipt["recovery_ref"])), (self.sha, self.sha))
        verify_files(self.receipt.parent / "custody", receipt["files"])

    def test_attach_binds_only_a_queue_only_commit_and_publishes_it_with_the_source(self):
        self.allocate(); self.loop_result()
        source = self.sha
        (self.task / "product").write_text("unaccepted\n", encoding="utf-8")
        (self.task / "queue.md").write_text("- [x] fixture\n", encoding="utf-8")
        self.g("add", "product", "queue.md", work=self.task)
        self.g("commit", "-m", "mixed", work=self.task)
        result, _ = self.cli("attach", "--receipt", self.receipt, "--commit", self.g("rev-parse", "HEAD", work=self.task),
                             "--file", "queue.md", success=False)
        self.assertIn("exactly the declared queue file", result["reason"])
        self.g("reset", "--hard", source, work=self.task)
        terminal, attached = self.terminal()
        self.assertEqual(attached["status"], "ATTACHED")
        self.assertEqual(self.cli("attach", "--receipt", self.receipt, "--commit", terminal, "--file", "queue.md")[0]["status"], "ATTACHED")
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual((receipt["source_sha"], receipt["publish_sha"]), (source, terminal))
        result, _ = self.complete("--mode", "pr", acceptance=False)
        self.assertEqual(result["status"], "PR")
        self.assertEqual(json.loads(self.data.read_text())["prs"][0]["headRefOid"], terminal)


if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).with_name("platform-support.py")))["configure_utf8"]()
    sys.exit(main())
