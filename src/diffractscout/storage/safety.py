"""Filesystem safety, secret redaction, strict JSON, and atomic file primitives."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import json
import os
import re
import shutil
import stat
import tempfile
import warnings
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from ..utils import sha256_file

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

HARDLINK_UNSUPPORTED_ERRNOS = frozenset(
    value
    for value in (
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EPERM", None),
        getattr(errno, "EXDEV", None),
        getattr(errno, "ENOSYS", None),
        getattr(errno, "EINVAL", None),
    )
    if value is not None
)

_SPREADSHEET_LEADING_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")
_SPREADSHEET_FORMULA_TRIGGERS = ("=", "+", "-", "@")
_CREDENTIAL_QUERY_RE = re.compile(
    r"(?i)(\b(?:x-api-key|api_key)\b\s*[:=]\s*)([^\s&;\"']+)"
)


def hardlink_unsupported(exc: OSError) -> bool:
    """Return whether an OSError indicates hardlinks are unsupported here."""

    return isinstance(exc, PermissionError) or exc.errno in HARDLINK_UNSUPPORTED_ERRNOS


def is_reparse_point(path: Path) -> bool:
    """Return whether *path* is a symlink or Windows reparse point.

    ``Path.is_junction`` was added after Python 3.10 and is not available in
    all supported runtimes.  ``st_file_attributes`` is exposed by Windows
    ``stat`` results on those runtimes, while remaining absent on POSIX.
    """

    try:
        stat_result = path.stat(follow_symlinks=False)
    except (OSError, TypeError):
        try:
            stat_result = path.lstat()
        except OSError:
            return path.is_symlink()
    return (
        path.is_symlink()
        or stat.S_ISLNK(getattr(stat_result, "st_mode", 0))
        or bool(
            getattr(stat_result, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
        )
    )


def reject_reparse_components(path: Path, *, label: str) -> None:
    """Reject symlink/junction/reparse components before resolving a path."""

    absolute = Path(os.path.abspath(os.fspath(path)))
    components: list[Path] = []
    current = absolute
    while True:
        components.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for component in reversed(components):
        if (component.exists() or component.is_symlink()) and is_reparse_point(component):
            raise FileExistsError(
                f"Refusing to use a symbolic-link or Windows reparse-point {label}: {component}"
            )


def validate_input_output_separation(
    inputs: Sequence[str | Path], output_dir: str | Path
) -> None:
    """Reject input/output overlap before an overwrite can remove source data."""

    if not os.fspath(output_dir).strip():
        raise ValueError("Output directory path must not be empty.")
    target = Path(output_dir).expanduser().resolve()
    for item in inputs:
        source = Path(item).expanduser().resolve()
        if source == target or source.is_relative_to(target) or target.is_relative_to(source):
            raise ValueError(
                "Input and output paths must be disjoint. "
                f"Unsafe overlap: input={source}, output={target}."
            )


def path_exists(path: Path) -> bool:
    """Return true for ordinary paths and dangling links alike."""

    try:
        return path.exists() or path.is_symlink()
    except OSError:
        # An inaccessible path must never be treated as vacant.
        return True


def file_identity(stat_result: os.stat_result) -> tuple[int, int]:
    """Return a rename-stable `(st_dev, st_ino)` pair from a stat result."""

    return (
        int(getattr(stat_result, "st_dev", 0)),
        int(getattr(stat_result, "st_ino", 0)),
    )


def safe_relative_manifest_parts(raw_path: object) -> tuple[str, ...] | None:
    """Validate and split a normalized POSIX-relative manifest member path."""

    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        return None
    if "\\" in raw_path or ":" in raw_path or raw_path.startswith("/"):
        return None
    raw_segments = raw_path.split("/")
    if any(segment in {"", ".", ".."} for segment in raw_segments):
        return None
    relative = PurePosixPath(raw_path)
    if relative.is_absolute():
        return None
    parts = relative.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return None
    return parts


def process_is_alive(pid: int) -> bool:
    """Return whether a same-host process ID appears alive (fail-closed)."""

    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True

    if os.name == "nt":
        # On Windows, os.kill(pid, 0) sends CTRL_C_EVENT instead of probing liveness.
        synchronize = 0x00100000
        error_invalid_parameter = 87
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            open_process = kernel32.OpenProcess
            open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            open_process.restype = ctypes.c_void_p
            wait_for_single_object = kernel32.WaitForSingleObject
            wait_for_single_object.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            wait_for_single_object.restype = ctypes.c_uint32
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [ctypes.c_void_p]
            close_handle.restype = ctypes.c_int

            handle = open_process(synchronize, 0, pid)
            if not handle:
                return ctypes.get_last_error() != error_invalid_parameter
            try:
                state = wait_for_single_object(handle, 0)
            finally:
                close_handle(handle)
            return state != 0
        except (AttributeError, OSError):
            return True

    if os.name == "posix":
        try:
            proc_stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except OSError:
            proc_stat = ""
        if ")" in proc_stat:
            tail = proc_stat.rsplit(")", 1)[1].split()
            if tail and tail[0] in {"Z", "X"}:
                return False

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        # Permission denied and platform-specific errors are ambiguous; never
        # remove a lock that might still belong to a live process.
        return getattr(exc, "winerror", None) != 87
    return True


def record_transaction_warning(
    message: str,
    warning_sink: list[str] | None = None,
) -> None:
    """Record a cleanup or lock diagnostic without raising."""

    if warning_sink is not None:
        warning_sink.append(message)
    with contextlib.suppress(Exception):
        # Diagnostics must never replace the active transaction exception.
        warnings.warn(message, RuntimeWarning, stacklevel=3)


def add_exception_note(error: BaseException, message: str) -> None:
    """Attach rollback context when the runtime supports ``add_note``."""

    add_note = getattr(error, "add_note", None)
    if not callable(add_note):
        return
    with contextlib.suppress(Exception):
        # A diagnostic must never replace the active transaction exception.
        add_note(message)


def safe_unlink(
    path: Path,
    *,
    warning_sink: list[str] | None = None,
    context: str = "temporary file",
) -> None:
    """Unlink *path*, turning unexpected OSErrors into warnings."""

    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        record_transaction_warning(
            f"Could not remove {context} {path}: {type(exc).__name__}: {exc}",
            warning_sink,
        )


def safe_rmtree(
    path: Path,
    *,
    warning_sink: list[str] | None = None,
    context: str = "directory",
) -> None:
    """Remove *path* recursively, recording any failure via ``warning_sink``."""

    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        record_transaction_warning(
            f"Could not remove {context} {path}: {type(exc).__name__}: {exc}",
            warning_sink,
        )


def safe_spreadsheet_text(value: object) -> str:
    """Prevent externally sourced text from acting as a spreadsheet formula."""

    if value is None:
        return ""
    text = str(value)
    stripped = text.lstrip()
    if text.startswith(_SPREADSHEET_LEADING_TRIGGERS) or (
        stripped and stripped.startswith(_SPREADSHEET_FORMULA_TRIGGERS)
    ):
        return f"'{text}"
    return text


def redact_secrets(text: object, *secrets: object) -> str:
    """Scrub API keys or credential tokens from diagnostic text."""

    cleaned = str(text or "")
    for secret in secrets:
        if isinstance(secret, str):
            token = secret.strip()
            if token:
                cleaned = cleaned.replace(token, "[redacted]")
    return _CREDENTIAL_QUERY_RE.sub(r"\1[redacted]", cleaned)


def _no_duplicate_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    for key, value in pairs:
        if key in mapping:
            raise ValueError(f"Duplicate JSON object key {key!r}.")
        mapping[key] = value
    return mapping


def _reject_nonfinite_json_constant(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant {token!r} is not allowed.")


def loads_strict_json(raw: str | bytes, *, source_name: str = "JSON input") -> Any:
    """Decode UTF-8/BOM JSON strictly, rejecting duplicate keys and NaN/Infinity."""

    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8-sig")
    else:
        text = raw.lstrip("\ufeff")
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_json_pairs,
            parse_constant=_reject_nonfinite_json_constant,
        )
    except ValueError as exc:
        raise ValueError(f"Invalid strict {source_name}: {exc}") from exc


def write_bytes_atomic(path: str | Path, data: bytes) -> Path:
    """Atomically write *data* to *path* with flush, fsync, and temp cleanup."""

    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}-",
        suffix=".tmp",
        dir=str(output.parent),
    )
    temporary = Path(temporary_name)
    descriptor_open = True
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor_open = False
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(output)
        return output
    finally:
        if descriptor_open:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


def write_text_atomic(path: str | Path, text: str, *, encoding: str = "utf-8") -> Path:
    """Atomically write UTF-8 text to *path*."""

    return write_bytes_atomic(path, text.encode(encoding))


def publish_file_noreplace(
    temporary: Path,
    candidate: Path,
    *,
    expected_digest: str | None = None,
    expected_size: int | None = None,
    warning_sink: list[str] | None = None,
) -> bool:
    """Publish a staged file into *candidate* without replacing an existing path."""

    try:
        os.link(os.fspath(temporary), os.fspath(candidate))
        return True
    except FileExistsError:
        return False
    except OSError as exc:
        if not hardlink_unsupported(exc):
            raise

    descriptor: int | None = None
    fallback_identity: tuple[int, int] | None = None
    try:
        try:
            descriptor = os.open(
                os.fspath(candidate),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                0o600,
            )
        except FileExistsError:
            return False
        fallback_identity = file_identity(os.fstat(descriptor))
        with os.fdopen(descriptor, "wb") as output:
            descriptor = None
            with temporary.open("rb") as source:
                shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
        target_stat = candidate.stat(follow_symlinks=False)
        if (
            fallback_identity not in {None, (0, 0)}
            and file_identity(target_stat) != fallback_identity
        ):
            raise FileExistsError(
                f"Output changed during fallback publication: {candidate}"
            )
        if expected_size is not None and target_stat.st_size != expected_size:
            raise OSError("Published snapshot size failed integrity verification.")
        if expected_digest is not None and sha256_file(candidate) != expected_digest:
            raise OSError("Published snapshot SHA-256 failed integrity verification.")
        return True
    except Exception:
        if descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        if fallback_identity not in {None, (0, 0)}:
            try:
                current_stat = candidate.stat(follow_symlinks=False)
            except OSError:
                current_stat = None
            if current_stat is not None and file_identity(current_stat) == fallback_identity:
                safe_unlink(
                    candidate,
                    warning_sink=warning_sink,
                    context="partial snapshot fallback",
                )
        raise
