"""Atomic bundle publication, target verification, and lock recovery."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import json
import math
import os
import socket
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..utils import sha256_file
from .safety import (
    add_exception_note as _add_exception_note,
    file_identity as _target_identity,
    is_reparse_point as _is_reparse_point,
    path_exists as _path_exists,
    process_is_alive as _process_is_alive,
    record_transaction_warning as _record_transaction_warning,
    reject_reparse_components as _reject_reparse_components,
    safe_relative_manifest_parts,
    safe_rmtree as _safe_rmtree,
    safe_unlink as _safe_unlink,
)


@dataclass(frozen=True)
class TargetState:
    """Identity and observable contents captured for a commit precondition."""

    exists: bool
    is_dir: bool = False
    identity: tuple[int, int] | None = None
    manifest_sha256: str | None = None
    manifest_size: int | None = None
    members: tuple[tuple[str, int, str], ...] | None = None
    reparse: bool = False


_TargetState = TargetState


def _validate_output_target(output_dir: str | Path, *, overwrite: bool) -> Path:
    if not os.fspath(output_dir).strip():
        raise ValueError("Output directory path must not be empty.")
    raw = Path(output_dir).expanduser()
    _reject_reparse_components(raw, label="output directory")
    output = raw.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not output.is_dir():
        raise FileExistsError(f"Output path exists and is not a directory: {output}")
    if output.exists() and any(output.iterdir()):
        if not overwrite:
            raise FileExistsError(
                f"Output directory is not empty: {output}. Choose a new directory or pass overwrite=True."
            )
        manifest = output / "manifest.json"
        if not manifest.is_file():
            raise FileExistsError(
                f"Refusing to overwrite a non-empty directory without a DiffractScout manifest: {output}"
            )
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise FileExistsError(
                f"Refusing to overwrite output with an unreadable manifest: {exc}"
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema") != "diffractscout_bundle_manifest_v1"
        ):
            raise FileExistsError(
                "Refusing to overwrite output with an unknown manifest schema."
            )
        from ..validation import verify_bundle

        verification = verify_bundle(output)
        if not verification["ok"]:
            details = "; ".join(verification["errors"][:5])
            raise FileExistsError(
                "Refusing to overwrite an existing DiffractScout bundle that fails integrity "
                f"verification: {details}"
            )
    return output


def _create_staging_output(target: Path) -> Path:
    return Path(
        tempfile.mkdtemp(prefix=f".{target.name}.diffractscout-", dir=str(target.parent))
    ).resolve()


def _bundle_member_fingerprint(
    target: Path,
    *,
    manifest_name: str = "manifest.json",
) -> tuple[tuple[str, int, str], ...] | None:
    """Fingerprint every manifest-declared member of a verified bundle."""

    manifest = target / manifest_name
    if not _path_exists(manifest):
        if manifest_name != "manifest.json":
            try:
                has_entries = any(target.iterdir())
            except OSError as exc:
                raise FileExistsError(
                    f"Cannot inspect benchmark target without {manifest_name}: {target}."
                ) from exc
            if has_entries:
                raise FileExistsError(
                    f"Benchmark target has files but no {manifest_name}: {target}."
                )
        return None
    if manifest_name == "manifest.json":
        from ..validation import verify_bundle

        report = verify_bundle(target)
        if not report["ok"]:
            details = "; ".join(report["errors"][:5])
            raise FileExistsError(
                f"Cannot fingerprint an unverifiable output target {target}: {details}"
            )
        entries = report["files"]
    else:
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise FileExistsError(
                f"Cannot fingerprint an unreadable output target manifest {manifest}: {exc}"
            ) from exc
        entries = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise FileExistsError(
                f"Cannot fingerprint malformed output target manifest {manifest}."
            )
    members: list[tuple[str, int, str]] = []
    declared_paths: set[str] = set()
    for entry in entries:
        try:
            relative = str(entry["path"])
            if manifest_name == "manifest.json":
                size = int(entry["actual_size_bytes"])
                digest = str(entry["actual_sha256"])
            else:
                size = int(entry["size_bytes"])
                digest = str(entry["sha256"])
        except (KeyError, TypeError, ValueError) as exc:
            raise FileExistsError(
                f"Cannot fingerprint malformed output target {target}."
            ) from exc
        parts = safe_relative_manifest_parts(relative)
        if parts is None or "/".join(parts) == manifest_name:
            raise FileExistsError(
                f"Cannot fingerprint unsafe manifest path {relative!r} in {manifest}."
            )
        normalized = "/".join(parts)
        if manifest_name != "manifest.json" and normalized in declared_paths:
            raise FileExistsError(
                f"Duplicate benchmark manifest path: {normalized}."
            )
        declared_paths.add(normalized)
        member = target.joinpath(*parts)
        try:
            _reject_reparse_components(member, label="manifest member")
            resolved = member.resolve(strict=False)
            resolved.relative_to(target.resolve())
        except (OSError, ValueError) as exc:
            raise FileExistsError(
                f"Cannot fingerprint unsafe manifest member {relative!r} in {target}."
            ) from exc
        if not member.is_file():
            raise FileExistsError(
                f"Cannot fingerprint missing manifest member {relative!r} in {target}."
            )
        try:
            actual_size = member.stat().st_size
            actual_digest = sha256_file(member)
        except OSError as exc:
            raise FileExistsError(
                f"Cannot fingerprint unreadable manifest member {relative!r} in {target}."
            ) from exc
        if actual_size != size or actual_digest != digest:
            raise FileExistsError(
                f"Cannot fingerprint changed manifest member {relative!r} in {target}."
            )
        members.append((normalized, actual_size, actual_digest))
    if manifest_name != "manifest.json":
        actual: set[str] = set()
        try:
            for path in target.rglob("*"):
                if path == manifest:
                    continue
                _reject_reparse_components(path, label="manifest member")
                if path.is_file():
                    actual.add(path.relative_to(target).as_posix())
        except (OSError, ValueError) as exc:
            raise FileExistsError(
                f"Cannot enumerate actual files for benchmark target {target}."
            ) from exc
        declared = {item[0] for item in members}
        if actual != declared:
            extras = sorted(actual - declared)
            missing = sorted(declared - actual)
            details: list[str] = []
            if extras:
                details.append(f"unlisted files: {', '.join(extras[:5])}")
            if missing:
                details.append(f"missing files: {', '.join(missing[:5])}")
            raise FileExistsError(
                f"Benchmark target files differ from its manifest: {'; '.join(details)}."
            )
    return tuple(sorted(members))


def _capture_target_state(
    target: Path,
    *,
    manifest_name: str = "manifest.json",
) -> TargetState:
    """Capture a target state without following the target itself."""

    try:
        stat_result = target.stat(follow_symlinks=False)
    except FileNotFoundError:
        try:
            stat_result = target.lstat()
        except (FileNotFoundError, OSError, AttributeError):
            try:
                dangling = target.is_symlink()
            except OSError:
                dangling = True
            if dangling:
                return TargetState(exists=True, reparse=True)
            return TargetState(exists=False)
    except (OSError, TypeError):
        try:
            stat_result = target.lstat()
        except (FileNotFoundError, OSError, AttributeError) as exc:
            raise OSError(f"Could not inspect output target {target}.") from exc

    try:
        reparse = _is_reparse_point(target)
    except (OSError, TypeError, AttributeError):
        reparse = bool(getattr(target, "is_symlink", lambda: False)())
    identity = _target_identity(stat_result)
    if reparse:
        return TargetState(
            exists=True,
            identity=identity,
            reparse=True,
        )

    is_dir = stat.S_ISDIR(getattr(stat_result, "st_mode", 0))
    if not is_dir:
        return TargetState(
            exists=True,
            is_dir=False,
            identity=identity,
        )

    manifest = target / manifest_name
    manifest_sha256: str | None = None
    manifest_size: int | None = None
    if _path_exists(manifest):
        try:
            manifest_sha256 = sha256_file(manifest)
            manifest_size = manifest.stat().st_size
        except OSError as exc:
            raise FileExistsError(
                f"Cannot read output target manifest for {target}."
            ) from exc
    return TargetState(
        exists=True,
        is_dir=True,
        identity=identity,
        manifest_sha256=manifest_sha256,
        manifest_size=manifest_size,
        members=_bundle_member_fingerprint(target, manifest_name=manifest_name),
    )


def _lock_path_for(target: Path) -> Path:
    return target.parent / f".{target.name}.diffractscout-lock"


def _lock_host() -> str:
    return socket.gethostname()


def _lock_snapshot(lock_path: Path) -> tuple[bytes, tuple[int, int, int]]:
    raw = lock_path.read_bytes()
    stat_result = lock_path.stat(follow_symlinks=False)
    identity = (
        int(getattr(stat_result, "st_dev", 0)),
        int(getattr(stat_result, "st_ino", 0)),
        int(getattr(stat_result, "st_size", 0)),
    )
    return raw, identity


def _restore_isolated_transaction_lock(
    isolated_path: Path,
    lock_path: Path,
    raw: bytes | None,
    warning_sink: list[str] | None = None,
) -> None:
    """Restore an isolated lock without replacing a lock that won the race."""

    try:
        os.link(os.fspath(isolated_path), os.fspath(lock_path))
    except FileExistsError:
        _record_transaction_warning(
            f"Transaction lock {lock_path} appeared while restoring {isolated_path}; "
            "preserving both locks.",
            warning_sink,
        )
        return
    except FileNotFoundError:
        _record_transaction_warning(
            f"Isolated transaction lock {isolated_path} disappeared while restoring; "
            f"leaving {lock_path} untouched.",
            warning_sink,
        )
        return
    except OSError:
        if raw is None:
            _record_transaction_warning(
                f"Could not restore isolated transaction lock {isolated_path} to "
                f"{lock_path} without verifying its contents; isolated lock preserved.",
                warning_sink,
            )
            return
        descriptor: int | None = None
        try:
            descriptor = os.open(
                os.fspath(lock_path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                0o600,
            )
            with os.fdopen(descriptor, "wb") as output:
                descriptor = None
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
        except FileExistsError:
            if descriptor is not None:
                with contextlib.suppress(OSError):
                    os.close(descriptor)
            return
        except OSError as exc:
            if descriptor is not None:
                with contextlib.suppress(OSError):
                    os.close(descriptor)
            _record_transaction_warning(
                f"Could not restore changed transaction lock {lock_path}: "
                f"{type(exc).__name__}: {exc}; isolated lock preserved at {isolated_path}.",
                warning_sink,
            )
            return

    _safe_unlink(
        isolated_path,
        warning_sink=warning_sink,
        context="isolated transaction lock",
    )


def _read_lock_metadata(lock_path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FileExistsError(
            f"Active transaction lock {lock_path} has unreadable metadata; "
            "refusing unsafe recovery."
        ) from exc
    if not isinstance(payload, dict):
        raise FileExistsError(
            f"Active transaction lock {lock_path} has ambiguous metadata; "
            "refusing unsafe recovery."
        )
    host = payload.get("host")
    pid = payload.get("pid")
    created_at = payload.get("created_at")
    if (
        not isinstance(host, str)
        or not host.strip()
        or isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
        or isinstance(created_at, bool)
        or not isinstance(created_at, (int, float))
        or not math.isfinite(float(created_at))
        or float(created_at) > time.time() + 5.0
    ):
        raise FileExistsError(
            f"Active transaction lock {lock_path} has ambiguous metadata; "
            "refusing unsafe recovery."
        )
    return {"host": host, "pid": pid, "created_at": float(created_at)}


def _recover_stale_transaction_lock(
    lock_path: Path,
    warning_sink: list[str] | None = None,
) -> bool:
    """Recover a lock only after same-host owner death is proven."""

    try:
        raw, identity = _lock_snapshot(lock_path)
    except FileNotFoundError:
        return True
    metadata = _read_lock_metadata(lock_path)
    if metadata["host"].casefold() != _lock_host().casefold():
        raise FileExistsError(
            f"Transaction lock {lock_path} belongs to another host; "
            "refusing unsafe recovery."
        )
    if _process_is_alive(metadata["pid"]):
        raise FileExistsError(
            f"Output transaction is already active (pid={metadata['pid']}) for {lock_path}."
        )

    try:
        current_raw, current_identity = _lock_snapshot(lock_path)
    except FileNotFoundError:
        return True
    if current_raw != raw or current_identity != identity:
        raise FileExistsError(
            f"Transaction lock {lock_path} changed during stale recovery; "
            "retry after confirming the owner."
        )

    quarantine = lock_path.with_name(f"{lock_path.name}.stale-{uuid4().hex}")
    try:
        lock_path.replace(quarantine)
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise FileExistsError(
            f"Could not isolate stale transaction lock {lock_path}; "
            "refusing unsafe recovery."
        ) from exc

    try:
        moved_raw = quarantine.read_bytes()
        if moved_raw != raw:
            _restore_isolated_transaction_lock(
                quarantine,
                lock_path,
                moved_raw,
                warning_sink,
            )
            raise FileExistsError(
                f"Transaction lock {lock_path} changed while being isolated; "
                "the lock was preserved."
            )
        if _path_exists(lock_path):
            _safe_unlink(
                quarantine,
                warning_sink=warning_sink,
                context="stale lock quarantine",
            )
            raise FileExistsError(
                f"A new transaction acquired {lock_path} during stale recovery; "
                "the live lock was preserved."
            )
        _safe_unlink(
            quarantine,
            warning_sink=warning_sink,
            context="stale lock quarantine",
        )
        return True
    except FileNotFoundError as exc:
        raise FileExistsError(
            f"Stale transaction lock quarantine {quarantine} disappeared; "
            "refusing unsafe recovery."
        ) from exc


def _acquire_transaction_lock(
    target: Path,
    *,
    warning_sink: list[str] | None = None,
) -> Path:
    """Create an exclusive lock marker with conservative stale recovery."""

    lock_path = _lock_path_for(target)
    for _attempt in range(3):
        try:
            descriptor = os.open(
                os.fspath(lock_path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            )
        except FileExistsError as exc:
            if _recover_stale_transaction_lock(lock_path, warning_sink):
                continue
            raise FileExistsError(
                f"Output transaction lock is unavailable: {lock_path}."
            ) from exc

        descriptor_open = True
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor_open = False
                json.dump(
                    {
                        "version": 1,
                        "host": _lock_host(),
                        "pid": os.getpid(),
                        "created_at": time.time(),
                    },
                    handle,
                    sort_keys=True,
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            if descriptor_open:
                with contextlib.suppress(OSError):
                    os.close(descriptor)
            _safe_unlink(
                lock_path,
                warning_sink=warning_sink,
                context="partially written transaction lock",
            )
            raise
        return lock_path
    raise FileExistsError(f"Could not acquire output transaction lock {lock_path}.")


def _release_transaction_lock(
    lock_path: Path,
    *,
    warning_sink: list[str] | None = None,
) -> None:
    """Release a lock without masking a commit result or primary error."""

    try:
        raw, identity = _lock_snapshot(lock_path)
    except FileNotFoundError:
        return
    except OSError as exc:
        _record_transaction_warning(
            f"Could not inspect transaction lock {lock_path} before release: "
            f"{type(exc).__name__}: {exc}",
            warning_sink,
        )
        return

    try:
        metadata = _read_lock_metadata(lock_path)
    except FileNotFoundError:
        return
    except FileExistsError as exc:
        _record_transaction_warning(str(exc), warning_sink)
        return
    if (
        metadata["host"].casefold() != _lock_host().casefold()
        or metadata["pid"] != os.getpid()
    ):
        _record_transaction_warning(
            f"Transaction lock {lock_path} is owned by another process; "
            "leaving it in place.",
            warning_sink,
        )
        return

    try:
        current_raw, current_identity = _lock_snapshot(lock_path)
    except FileNotFoundError:
        _record_transaction_warning(
            f"Transaction lock {lock_path} disappeared during release; "
            "leaving the current lock untouched.",
            warning_sink,
        )
        return
    except OSError as exc:
        _record_transaction_warning(
            f"Could not verify transaction lock {lock_path} before release: "
            f"{type(exc).__name__}: {exc}; leaving it in place.",
            warning_sink,
        )
        return
    if current_raw != raw or current_identity != identity:
        _record_transaction_warning(
            f"Transaction lock {lock_path} changed during release; "
            "leaving the current lock in place.",
            warning_sink,
        )
        return

    quarantine = lock_path.with_name(f"{lock_path.name}.release-{uuid4().hex}")
    try:
        lock_path.replace(quarantine)
    except FileNotFoundError:
        _record_transaction_warning(
            f"Transaction lock {lock_path} disappeared during release; "
            "leaving the current lock untouched.",
            warning_sink,
        )
        return
    except OSError as exc:
        _record_transaction_warning(
            f"Could not isolate transaction lock {lock_path}: "
            f"{type(exc).__name__}: {exc}; leaving it in place.",
            warning_sink,
        )
        return

    try:
        isolated_raw, isolated_identity = _lock_snapshot(quarantine)
    except FileNotFoundError:
        _record_transaction_warning(
            f"Isolated transaction lock {quarantine} disappeared during release; "
            "refusing unsafe cleanup.",
            warning_sink,
        )
        return
    except OSError as exc:
        _record_transaction_warning(
            f"Could not verify isolated transaction lock {quarantine}: "
            f"{type(exc).__name__}: {exc}; preserving it.",
            warning_sink,
        )
        _restore_isolated_transaction_lock(quarantine, lock_path, None, warning_sink)
        return

    if isolated_raw != raw or isolated_identity != identity:
        _record_transaction_warning(
            f"Transaction lock {lock_path} changed while being isolated; "
            "preserving the current lock.",
            warning_sink,
        )
        _restore_isolated_transaction_lock(quarantine, lock_path, isolated_raw, warning_sink)
        return

    _safe_unlink(
        quarantine,
        warning_sink=warning_sink,
        context="transaction lock",
    )


def _attempt_restore_backup(
    backup: Path | None,
    target: Path,
    *,
    primary_error: BaseException | None = None,
    warning_sink: list[str] | None = None,
) -> None:
    """Restore an isolated target only while its path is still vacant."""

    if backup is None or not _path_exists(backup):
        return
    if _path_exists(target):
        message = (
            f"Rollback conflict for {target}: target reappeared; "
            f"isolated backup preserved at {backup}."
        )
        _record_transaction_warning(message, warning_sink)
        if primary_error is not None:
            _add_exception_note(primary_error, message)
        return
    try:
        _rename_directory_noreplace(backup, target)
    except Exception as exc:
        message = (
            f"Could not restore isolated backup {backup} to {target}: "
            f"{type(exc).__name__}: {exc}; backup was preserved."
        )
        _record_transaction_warning(message, warning_sink)
        if primary_error is not None:
            _add_exception_note(primary_error, message)


def _raise_publication_error(
    error_number: int,
    source: Path,
    target: Path,
    *,
    operation: str,
) -> None:
    message = f"Atomic no-replace directory publication failed ({operation}): {source} -> {target}"
    if error_number == errno.EEXIST:
        raise FileExistsError(errno.EEXIST, message, os.fspath(target))
    raise OSError(error_number or errno.EIO, message, os.fspath(target))


def _rename_directory_noreplace_windows(source: Path, target: Path) -> None:
    """Use Windows' documented no-replace behavior for ``os.rename``."""

    try:
        os.rename(os.fspath(source), os.fspath(target))
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno == errno.EEXIST or getattr(exc, "winerror", None) in {80, 183}:
            _raise_publication_error(
                errno.EEXIST,
                source,
                target,
                operation="Windows no-replace rename",
            )
        raise


def _rename_directory_noreplace_linux(source: Path, target: Path) -> None:
    """Call libc ``renameat2(..., RENAME_NOREPLACE)`` without raw syscalls."""

    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (AttributeError, OSError) as exc:
        raise OSError(
            errno.ENOTSUP,
            "Linux atomic directory no-replace primitive renameat2 is unavailable; "
            "refusing a racy publication.",
        ) from exc
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    at_fdcwd = getattr(os, "AT_FDCWD", -100)
    result = renameat2(
        at_fdcwd,
        os.fsencode(source),
        at_fdcwd,
        os.fsencode(target),
        1,
    )
    if result == 0:
        return
    error_number = ctypes.get_errno()
    _raise_publication_error(
        error_number or errno.EIO,
        source,
        target,
        operation="Linux renameat2 RENAME_NOREPLACE",
    )


def _rename_directory_noreplace_macos(source: Path, target: Path) -> None:
    """Call macOS ``renamex_np(..., RENAME_EXCL)`` through libc."""

    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError as exc:
        raise OSError(
            errno.ENOTSUP,
            "macOS atomic directory no-replace libc is unavailable; "
            "refusing a racy publication.",
        ) from exc

    source_bytes = os.fsencode(source)
    target_bytes = os.fsencode(target)
    try:
        renamex_np = libc.renamex_np
    except AttributeError:
        try:
            renameatx_np = libc.renameatx_np
        except AttributeError as exc:
            raise OSError(
                errno.ENOTSUP,
                "macOS atomic directory no-replace primitive renamex_np/renameatx_np "
                "is unavailable; refusing a racy publication.",
            ) from exc
        renameatx_np.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        renameatx_np.restype = ctypes.c_int
        result = renameatx_np(-2, source_bytes, -2, target_bytes, 0x00000004)
    else:
        renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        renamex_np.restype = ctypes.c_int
        result = renamex_np(source_bytes, target_bytes, 0x00000004)
    if result == 0:
        return
    error_number = ctypes.get_errno()
    _raise_publication_error(
        error_number or errno.EIO,
        source,
        target,
        operation="macOS renamex_np/renameatx_np RENAME_EXCL",
    )


def _rename_directory_noreplace(source: Path, target: Path) -> None:
    """Publish a directory with an atomic, no-replace primitive."""

    if os.name == "nt":
        _rename_directory_noreplace_windows(source, target)
        return
    if sys.platform.startswith("linux"):
        _rename_directory_noreplace_linux(source, target)
        return
    if sys.platform == "darwin":
        _rename_directory_noreplace_macos(source, target)
        return
    raise OSError(
        errno.ENOTSUP,
        f"Atomic directory no-replace publication is unsupported on {sys.platform!r}; "
        "refusing a racy rename.",
    )


def _commit_staging_output(
    target: Path,
    staging: Path,
    *,
    expected_state: TargetState | None = None,
    warning_sink: list[str] | None = None,
    manifest_name: str = "manifest.json",
) -> None:
    """Commit a verified staging tree without deleting a changed target."""

    def capture(path: Path) -> TargetState:
        if manifest_name == "manifest.json":
            return _capture_target_state(path)
        return _capture_target_state(path, manifest_name=manifest_name)

    if expected_state is None:
        expected_state = capture(target)
    lock_path = _acquire_transaction_lock(target, warning_sink=warning_sink)
    backup: Path | None = None
    committed = False
    primary_error: BaseException | None = None
    try:
        current = capture(target)
        if current.reparse:
            raise FileExistsError(
                f"Output target is a symbolic link or reparse point: {target}."
            )
        if current != expected_state:
            raise FileExistsError(
                f"Output target changed during analysis; refusing to replace {target}."
            )

        if _path_exists(target):
            backup = target.with_name(f".{target.name}.backup-{uuid4().hex}")
            target.replace(backup)
            isolated = capture(backup)
            if isolated.reparse:
                raise FileExistsError(
                    f"Isolated output target is a symbolic link or reparse point: {backup}."
                )
            if _path_exists(target):
                raise FileExistsError(
                    f"Rollback conflict for {target}: target reappeared; "
                    f"isolated backup preserved at {backup}."
                )
            if isolated != expected_state:
                raise FileExistsError(
                    f"Output target changed while being isolated; "
                    f"backup preserved at {backup}."
                )

        current = capture(target)
        if current.reparse:
            raise FileExistsError(
                f"Output target is a symbolic link or reparse point: {target}."
            )
        if current.exists:
            raise FileExistsError(
                f"Output target appeared during commit; refusing to replace {target}."
            )
        try:
            _rename_directory_noreplace(staging, target)
        except Exception as exc:
            primary_error = exc
            _attempt_restore_backup(
                backup,
                target,
                primary_error=exc,
                warning_sink=warning_sink,
            )
            backup = None
            raise
        committed = True
    except Exception as exc:
        primary_error = primary_error or exc
        raise
    finally:
        if committed:
            if backup is not None:
                _safe_rmtree(
                    backup,
                    warning_sink=warning_sink,
                    context="published transaction backup",
                )
        elif backup is not None:
            _attempt_restore_backup(
                backup,
                target,
                primary_error=primary_error,
                warning_sink=warning_sink,
            )
        try:
            _release_transaction_lock(lock_path, warning_sink=warning_sink)
        except Exception as exc:
            _record_transaction_warning(
                f"Transaction lock cleanup failed for {lock_path}: "
                f"{type(exc).__name__}: {exc}",
                warning_sink,
            )
