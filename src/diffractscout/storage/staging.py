"""Private snapshot staging and reconciliation for CIF and elasticity artifacts."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from ..elasticity import (
    discover_elastic_tensor,
    normalize_elasticity_sidecar,
    validate_elastic_tensor,
)
from ..models import DiagnosticRecord, DownloadArtifact, ElasticTensor
from ..utils import sha256_file, slugify
from .safety import (
    path_exists as _path_exists,
    publish_file_noreplace,
    reject_reparse_components as _reject_reparse_components,
    safe_rmtree as _safe_rmtree,
    safe_unlink as _safe_unlink,
    write_text_atomic,
)


def _unique_input_target(cif_path: Path, inputs_dir: Path, digest: str) -> Path:
    """Choose a deterministic, collision-safe filename inside a result bundle."""

    suffix = ".cif"
    preferred = inputs_dir / f"{cif_path.stem}{suffix}"
    if not preferred.exists():
        return preferred

    candidate = inputs_dir / f"{cif_path.stem}_{digest[:8]}{suffix}"
    if not candidate.exists():
        return candidate

    counter = 2
    while True:
        candidate = inputs_dir / f"{cif_path.stem}_{digest[:8]}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _lookup_elastic_override(
    cif_path: Path,
    overrides: Mapping[str, ElasticTensor] | None,
) -> ElasticTensor | None:
    """Match an override by canonical path, then an unambiguous legacy key."""

    if not overrides:
        return None
    canonical = Path(cif_path).expanduser().resolve()
    canonical_text = str(canonical)
    if canonical_text in overrides:
        return overrides[canonical_text]
    absolute_matches: list[ElasticTensor] = []
    for key, tensor in overrides.items():
        try:
            key_path = Path(str(key)).expanduser()
        except (TypeError, ValueError):
            continue
        if not key_path.is_absolute():
            continue
        try:
            if key_path.resolve() == canonical:
                absolute_matches.append(tensor)
        except OSError:
            continue
    if len(absolute_matches) == 1:
        return absolute_matches[0]
    if len(absolute_matches) > 1:
        return None

    legacy_matches = [
        tensor
        for key, tensor in overrides.items()
        if str(key) in {cif_path.name, cif_path.stem}
    ]
    if len(legacy_matches) == 1:
        return legacy_matches[0]
    return None


def _revalidate_user_tensor(tensor: ElasticTensor) -> ElasticTensor:
    """Re-run validation so overrides cannot bypass stiffness checks."""

    return validate_elastic_tensor(
        tensor.stiffness_GPa,
        source_provider=tensor.source_provider or "user_input",
        source_record_id=tensor.source_record_id,
        source_url=tensor.source_url,
        methodology_url=tensor.methodology_url,
        nature_of_data=tensor.nature_of_data or "user_input",
        coordinate_frame=tensor.coordinate_frame,
        raw_payload_path=tensor.raw_payload_path,
    )


def _publish_private_snapshot(
    temporary: Path,
    candidate: Path,
    *,
    expected_digest: str,
    expected_size: int,
    warning_sink: list[str] | None = None,
) -> bool:
    """Publish a private snapshot without replacing a candidate path."""

    return publish_file_noreplace(
        temporary,
        candidate,
        expected_digest=expected_digest,
        expected_size=expected_size,
        warning_sink=warning_sink,
    )


def _copy_local_snapshot(
    source: Path,
    candidate: Path,
    *,
    expected_digest: str,
    expected_size: int,
) -> Path:
    """Copy one local file through a verified private snapshot."""

    candidate.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{candidate.name}-",
        suffix=".tmp",
        dir=str(candidate.parent),
    )
    temporary = Path(temporary_name)
    descriptor_open = True
    try:
        os.close(descriptor)
        descriptor_open = False
        shutil.copy2(source, temporary)
        source_after_digest = sha256_file(source)
        source_after_size = source.stat().st_size
        if (
            sha256_file(temporary) != expected_digest
            or temporary.stat().st_size != expected_size
            or source_after_digest != expected_digest
            or source_after_size != expected_size
        ):
            raise RuntimeError(
                f"Local CIF source changed while being copied: {source}."
            )
        if _path_exists(candidate):
            raise FileExistsError(
                f"Local CIF staging target appeared during copy: {candidate}."
            )
        if not _publish_private_snapshot(
            temporary,
            candidate,
            expected_digest=expected_digest,
            expected_size=expected_size,
        ):
            raise FileExistsError(
                f"Local CIF staging target appeared during publish: {candidate}."
            )
        return candidate
    finally:
        if descriptor_open:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        _safe_unlink(temporary, context="local CIF temporary snapshot")


def _remove_owned_snapshot(path: Path | None, *, digest: str, size: int) -> None:
    """Remove a snapshot only while it still has the bytes we published."""

    if path is None or not _path_exists(path):
        return
    try:
        if path.is_file() and path.stat().st_size == size and sha256_file(path) == digest:
            path.unlink()
    except OSError:
        return


def _local_elasticity_sources(cif_path: Path) -> list[Path]:
    """List local elasticity inputs without parsing any source bytes."""

    exact = cif_path.with_name(f"{cif_path.stem}_elasticity.json")
    if exact.is_file():
        return [exact]
    candidates = [
        item
        for item in sorted(cif_path.parent.glob("*_elasticity.json"))
        if item.is_file()
    ]
    for name in (
        "elasticity_index.csv",
        "diffractscout_elasticity.csv",
        "elasticity.csv",
    ):
        item = cif_path.parent / name
        if item.is_file():
            candidates.append(item)
    return candidates


def _copy_verified_local_elasticity(
    source: Path,
    destination: Path,
) -> tuple[str, int, bool]:
    """Snapshot a local sidecar with source-before/source-after checks."""

    digest = sha256_file(source)
    size = source.stat().st_size
    _reject_reparse_components(destination, label="local elasticity staging target")
    if _path_exists(destination):
        if not destination.is_file():
            raise FileExistsError(
                f"Local elasticity staging target is not a file: {destination}."
            )
        destination_digest = sha256_file(destination)
        destination_size = destination.stat().st_size
        source_after_digest = sha256_file(source)
        source_after_size = source.stat().st_size
        if (
            destination_digest == digest
            and destination_size == size
            and source_after_digest == digest
            and source_after_size == size
        ):
            return digest, size, False
        raise FileExistsError(
            f"Local elasticity staging target conflicts with source bytes: {destination}."
        )
    _copy_local_snapshot(
        source,
        destination,
        expected_digest=digest,
        expected_size=size,
    )
    return digest, size, True


def _materialize_csv_sidecar_for_renamed_cif(
    tensor: ElasticTensor,
    destination: Path,
    *,
    original_cif: Path,
    staged_cif: Path,
    source_csv: Path,
) -> None:
    """Materialize a paired JSON sidecar when a CSV-indexed CIF was collision-renamed."""

    payload: dict[str, Any] = {
        "schema": "diffractscout_elasticity_v1",
        "status": tensor.status,
        "cif_filename": staged_cif.name,
        "material_id": tensor.source_record_id or "",
        "coordinate_frame": tensor.coordinate_frame,
        "stiffness_GPa": (
            tensor.stiffness_GPa.tolist()
            if getattr(tensor.stiffness_GPa, "shape", None) == (6, 6)
            and bool(np.all(np.isfinite(tensor.stiffness_GPa)))
            else None
        ),
        "warnings": list(tensor.warnings),
        "provenance": {
            "provider": tensor.source_provider,
            "record_id": tensor.source_record_id,
            "source_url": tensor.source_url,
            "methodology_url": tensor.methodology_url,
            "nature_of_data": tensor.nature_of_data,
            "coordinate_frame": tensor.coordinate_frame,
            "paired_cif": staged_cif.name,
            "source_index_file": source_csv.name,
            "original_pairing": {
                "cif_filename": original_cif.name,
                "source_index_file": source_csv.name,
            },
            "numerical_cij": bool(
                getattr(tensor.stiffness_GPa, "shape", None) == (6, 6)
            ),
        },
    }
    write_text_atomic(
        destination,
        json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False)
        + "\n",
    )


def _bind_override_to_staged_sidecar(
    override: ElasticTensor,
    staged: ElasticTensor | None,
    staged_path: Path,
) -> ElasticTensor:
    """Keep explicit override values after checking a staged provenance sidecar."""

    if staged is None or staged.status == "invalid":
        raise ValueError(
            f"Elasticity override sidecar {staged_path.name} did not contain a valid tensor."
        )
    matrix_matches = (
        override.stiffness_GPa.shape == staged.stiffness_GPa.shape
        and override.stiffness_GPa.shape == (6, 6)
        and bool(
            np.allclose(
                override.stiffness_GPa,
                staged.stiffness_GPa,
                rtol=1e-10,
                atol=1e-12,
            )
        )
    )
    frame_matches = override.coordinate_frame == staged.coordinate_frame
    if not matrix_matches or not frame_matches:
        details: list[str] = []
        if not matrix_matches:
            details.append("stiffness matrix")
        if not frame_matches:
            details.append("coordinate frame")
        raise ValueError(
            f"Explicit elasticity override does not match staged sidecar "
            f"{staged_path.name} ({' and '.join(details)} mismatch)."
        )
    override.raw_payload_path = staged_path
    return override


def _stage_local_elasticity(
    cif_path: Path,
    staged_cif: Path,
    inputs_dir: Path,
) -> tuple[ElasticTensor | None, list[tuple[Path, str, int]]]:
    """Stage and parse local elasticity only from private snapshot bytes."""

    sources = _local_elasticity_sources(cif_path)
    if not sources:
        return None, []

    owned: list[tuple[Path, str, int]] = []
    exact = sources[0] if sources[0].name == f"{cif_path.stem}_elasticity.json" else None
    if exact is not None:
        destination = staged_cif.with_name(f"{staged_cif.stem}_elasticity.json")
        digest, size, created = _copy_verified_local_elasticity(exact, destination)
        if created:
            owned.append((destination, digest, size))
        if staged_cif.name != cif_path.name:
            normalize_elasticity_sidecar(
                destination,
                destination,
                cif_path=cif_path,
                committed_cif_name=staged_cif.name,
            )
            digest = sha256_file(destination)
            size = destination.stat().st_size
            if created:
                owned[-1] = (destination, digest, size)
        tensor = discover_elastic_tensor(staged_cif)
        if tensor is None:
            _remove_owned_snapshot(destination, digest=digest, size=size)
            return None, []
        return tensor, owned

    probe = Path(tempfile.mkdtemp(prefix=".elasticity-probe-", dir=str(inputs_dir)))
    try:
        for source in sources:
            probe_target = probe / source.name
            _copy_verified_local_elasticity(source, probe_target)
        probe_cif = probe / cif_path.name
        tensor = discover_elastic_tensor(probe_cif)
        raw = tensor.raw_payload_path if tensor is not None else None
        if raw is None or not raw.is_file():
            return None, []
        if raw.suffix.lower() != ".json" and staged_cif.name != cif_path.name:
            # Collision-renamed CIFs cannot match the original CSV key in inputs_dir;
            # materialize a paired JSON sidecar from the verified CSV row instead.
            destination = staged_cif.with_name(f"{staged_cif.stem}_elasticity.json")
            _materialize_csv_sidecar_for_renamed_cif(
                tensor,
                destination,
                original_cif=cif_path,
                staged_cif=staged_cif,
                source_csv=raw,
            )
            digest = sha256_file(destination)
            size = destination.stat().st_size
            owned.append((destination, digest, size))
        else:
            if raw.suffix.lower() == ".json":
                destination = staged_cif.with_name(f"{staged_cif.stem}_elasticity.json")
            else:
                destination = inputs_dir / raw.name
            digest, size, created = _copy_verified_local_elasticity(raw, destination)
            if created:
                owned.append((destination, digest, size))
            if destination.suffix.lower() == ".json" and staged_cif.name != cif_path.name:
                normalize_elasticity_sidecar(
                    destination,
                    destination,
                    cif_path=cif_path,
                    committed_cif_name=staged_cif.name,
                )
                digest = sha256_file(destination)
                size = destination.stat().st_size
                if created:
                    owned[-1] = (destination, digest, size)
        final_tensor = discover_elastic_tensor(staged_cif)
        if final_tensor is None:
            _remove_owned_snapshot(destination, digest=digest, size=size)
            return None, []
        return final_tensor, owned
    finally:
        _safe_rmtree(probe, context="local elasticity probe")


def _copy_local_input(
    cif_path: Path,
    inputs_dir: Path,
    *,
    include_elasticity: bool,
    elastic_override: ElasticTensor | None = None,
) -> tuple[Path, ElasticTensor | None]:
    digest = sha256_file(cif_path)
    size = cif_path.stat().st_size
    target = _unique_input_target(cif_path, inputs_dir, digest)
    owned_sidecars: list[tuple[Path, str, int]] = []
    try:
        _copy_local_snapshot(
            cif_path,
            target,
            expected_digest=digest,
            expected_size=size,
        )

        if not include_elasticity:
            return target, None

        if elastic_override is not None:
            tensor = _revalidate_user_tensor(elastic_override)
            raw = tensor.raw_payload_path
            if raw is not None and raw.is_file():
                sidecar_target = target.with_name(
                    f"{target.stem}_elasticity{raw.suffix}"
                )
                if raw.suffix.lower() != ".json":
                    if target.name != cif_path.name:
                        sidecar_target = target.with_name(f"{target.stem}_elasticity.json")
                        _materialize_csv_sidecar_for_renamed_cif(
                            tensor,
                            sidecar_target,
                            original_cif=cif_path,
                            staged_cif=target,
                            source_csv=raw,
                        )
                        sidecar_digest = sha256_file(sidecar_target)
                        sidecar_size = sidecar_target.stat().st_size
                        owned_sidecars.append((sidecar_target, sidecar_digest, sidecar_size))
                    else:
                        sidecar_target = inputs_dir / raw.name
                        sidecar_digest, sidecar_size, sidecar_created = (
                            _copy_verified_local_elasticity(raw, sidecar_target)
                        )
                        if sidecar_created:
                            owned_sidecars.append(
                                (sidecar_target, sidecar_digest, sidecar_size)
                            )
                else:
                    sidecar_digest, sidecar_size, sidecar_created = (
                        _copy_verified_local_elasticity(raw, sidecar_target)
                    )
                    if sidecar_created:
                        owned_sidecars.append(
                            (sidecar_target, sidecar_digest, sidecar_size)
                        )
                    if target.name != cif_path.name:
                        normalize_elasticity_sidecar(
                            sidecar_target,
                            sidecar_target,
                            cif_path=cif_path,
                            committed_cif_name=target.name,
                        )
                        sidecar_digest = sha256_file(sidecar_target)
                        sidecar_size = sidecar_target.stat().st_size
                        if sidecar_created:
                            owned_sidecars[-1] = (
                                sidecar_target,
                                sidecar_digest,
                                sidecar_size,
                            )
                staged_tensor = discover_elastic_tensor(target)
                tensor = _bind_override_to_staged_sidecar(
                    tensor,
                    staged_tensor,
                    sidecar_target,
                )
            return target, tensor

        tensor, owned_sidecars = _stage_local_elasticity(cif_path, target, inputs_dir)
        return target, tensor
    except Exception:
        for sidecar, sidecar_digest, sidecar_size in owned_sidecars:
            _remove_owned_snapshot(
                sidecar,
                digest=sidecar_digest,
                size=sidecar_size,
            )
        _remove_owned_snapshot(target, digest=digest, size=size)
        raise


def _safe_staged_filename(value: object, fallback: str, *, suffix: str) -> str:
    """Make an artifact basename that cannot encode a path traversal."""

    raw_name = Path(str(value or "")).name
    raw_stem = Path(raw_name).stem
    stem = slugify(raw_stem, Path(fallback).stem).replace(".", "_")
    stem = slugify(stem, Path(fallback).stem).replace(".", "_")
    return f"{stem}{suffix}"


def _copy_provider_artifact(
    source: str | Path,
    destination_dir: Path,
    *,
    preferred_name: str,
    suffix: str,
) -> Path:
    """Copy one provider artifact into ``inputs`` with a collision-safe name."""

    source_path = Path(source).expanduser()
    _reject_reparse_components(source_path, label="provider artifact")
    if not source_path.is_file():
        raise FileNotFoundError(f"Provider artifact does not exist: {source_path}")
    source_path = source_path.resolve()
    destination_dir.mkdir(parents=True, exist_ok=True)
    preferred = destination_dir / _safe_staged_filename(
        preferred_name,
        "provider_artifact",
        suffix=suffix,
    )
    _reject_reparse_components(preferred, label="staged provider artifact")
    digest = sha256_file(source_path)
    size = source_path.stat().st_size
    candidate = preferred
    if candidate.exists():
        if candidate.is_file() and sha256_file(candidate) == digest:
            return candidate
        candidate = destination_dir / (
            f"{preferred.stem}_{digest[:8]}{preferred.suffix}"
        )
        counter = 2
        while candidate.exists():
            if candidate.is_file() and sha256_file(candidate) == digest:
                return candidate
            candidate = destination_dir / (
                f"{preferred.stem}_{digest[:8]}_{counter}{preferred.suffix}"
            )
            counter += 1

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{candidate.name}-",
        suffix=".tmp",
        dir=str(destination_dir),
    )
    temporary = Path(temporary_name)
    descriptor_open = True
    try:
        os.close(descriptor)
        descriptor_open = False
        shutil.copy2(source_path, temporary)
        source_after_digest = sha256_file(source_path)
        source_after_size = source_path.stat().st_size
        if (
            sha256_file(temporary) != digest
            or temporary.stat().st_size != size
            or source_after_digest != digest
            or source_after_size != size
        ):
            raise OSError("Provider artifact changed while it was being copied.")

        while True:
            if _path_exists(candidate):
                if candidate.is_file() and sha256_file(candidate) == digest:
                    return candidate
                candidate = destination_dir / (
                    f"{preferred.stem}_{digest[:8]}_{uuid4().hex[:8]}{preferred.suffix}"
                )
                continue
            if _publish_private_snapshot(
                temporary,
                candidate,
                expected_digest=digest,
                expected_size=size,
            ):
                return candidate
    finally:
        if descriptor_open:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        _safe_unlink(temporary, context="provider artifact temporary snapshot")


def _stable_provider_artifact_error(prefix: str, source: object, exc: Exception) -> str:
    """Describe an artifact failure without exposing transaction-directory paths."""

    name = Path(str(source or "provider-artifact")).name or "provider-artifact"
    return f"{prefix} {name!r}: {type(exc).__name__}."


def _scrub_transaction_path(message: object, staging: Path) -> str:
    """Remove staging-root details from provider-facing error strings."""

    text = str(message or "")
    staging_text = str(staging)
    variants = {
        staging_text,
        staging_text.replace("\\", "/"),
        staging.name,
    }
    for variant in variants:
        if variant:
            text = text.replace(variant, "<staging>")
    return text


def _failed_download_artifact(item: DownloadArtifact, message: str) -> DownloadArtifact:
    """Reject an artifact while retaining a deterministic, exportable failure row."""

    return replace(
        item,
        cif_path=None,
        elasticity_path=None,
        status="failed",
        error=message,
    )


def _canonical_material_id(value: object) -> str:
    """Return an internal material key without changing the source record."""

    return str(value).strip().casefold()


def _reconcile_download_coverage(
    candidates: Sequence[Any],
    downloads: Sequence[DownloadArtifact] | None,
) -> tuple[list[DownloadArtifact], list[DiagnosticRecord]]:
    """Reconcile provider results with the requested candidate IDs."""

    requested: dict[str, Any] = {}
    requested_order: list[str] = []
    for candidate in candidates:
        material_id = _canonical_material_id(candidate.material_id)
        if material_id not in requested:
            requested[material_id] = candidate
            requested_order.append(material_id)

    returned: dict[str, list[DownloadArtifact]] = {}
    unrequested: list[DownloadArtifact] = []
    diagnostics: list[DiagnosticRecord] = []
    for item in list(downloads or []):
        material_id = _canonical_material_id(item.candidate.material_id)
        if material_id not in requested:
            message = (
                f"unrequested provider download artifact for candidate "
                f"{item.candidate.material_id!r}; "
                "artifact was rejected."
            )
            unrequested.append(_failed_download_artifact(item, message))
            diagnostics.append(
                DiagnosticRecord("download", item.candidate.material_id, "error", message)
            )
            continue
        returned.setdefault(material_id, []).append(item)

    reconciled: list[DownloadArtifact] = []
    for material_id in requested_order:
        matches = returned.get(material_id, [])
        if not matches:
            message = (
                "missing provider download artifact for requested candidate "
                f"{requested[material_id].material_id!r}."
            )
            reconciled.append(
                DownloadArtifact(
                    candidate=requested[material_id],
                    cif_path=None,
                    status="failed",
                    error=message,
                )
            )
            diagnostics.append(
                DiagnosticRecord(
                    "download", requested[material_id].material_id, "error", message
                )
            )
            continue
        if len(matches) > 1:
            message = (
                "duplicate provider download artifacts for requested candidate "
                f"{requested[material_id].material_id!r}; "
                "all duplicates were rejected."
            )
            reconciled.extend(_failed_download_artifact(item, message) for item in matches)
            diagnostics.append(
                DiagnosticRecord(
                    "download", requested[material_id].material_id, "error", message
                )
            )
            continue
        reconciled.append(matches[0])

    reconciled.extend(unrequested)
    return reconciled, diagnostics


def _normalize_download_artifacts(
    downloads: Sequence[DownloadArtifact],
    inputs_dir: Path,
    *,
    include_elasticity: bool,
) -> tuple[list[DownloadArtifact], list[DiagnosticRecord]]:
    """Normalize provider-returned files into the transaction staging root."""

    normalized: list[DownloadArtifact] = []
    diagnostics: list[DiagnosticRecord] = []
    for item in downloads:
        staged_cif: Path | None = None
        staged_elasticity: Path | None = None
        status = item.status
        error = _scrub_transaction_path(item.error, inputs_dir.parent)
        elasticity_status = item.elasticity_status
        elasticity_error = _scrub_transaction_path(item.elasticity_error, inputs_dir.parent)

        if item.status == "ok":
            if item.cif_path is None:
                status = "failed"
                error = error or "Provider reported success without a CIF artifact."
                diagnostics.append(
                    DiagnosticRecord(
                        "download",
                        item.candidate.material_id,
                        "error",
                        error,
                    )
                )
            else:
                try:
                    staged_cif = _copy_provider_artifact(
                        item.cif_path,
                        inputs_dir,
                        preferred_name=item.cif_path.name,
                        suffix=".cif",
                    )
                except (OSError, ValueError) as exc:
                    status = "failed"
                    error = _stable_provider_artifact_error(
                        "Could not stage provider CIF artifact",
                        item.cif_path,
                        exc,
                    )
                    diagnostics.append(
                        DiagnosticRecord(
                            "download",
                            item.candidate.material_id,
                            "error",
                            error,
                        )
                    )

        if not include_elasticity:
            elasticity_status = "not_requested"
            elasticity_error = ""
        elif item.elasticity_path is None:
            no_data_statuses = {
                "no_elasticity_data",
                "no_elastic_tensor",
                "not_available",
            }
            failure_statuses = {"invalid", "elasticity_query_failed"}
            if item.status == "ok" and elasticity_status not in no_data_statuses | failure_statuses:
                elasticity_status = "no_elasticity_data"
                elasticity_error = (
                    elasticity_error
                    or "Provider reported a successful candidate without an elasticity artifact."
                )
                diagnostics.append(
                    DiagnosticRecord(
                        "elasticity",
                        item.candidate.material_id,
                        "error",
                        elasticity_error,
                    )
                )
            elif item.status == "ok" and elasticity_status in failure_statuses:
                elasticity_error = (
                    elasticity_error
                    or "Provider returned no readable elasticity artifact."
                )
                diagnostics.append(
                    DiagnosticRecord(
                        "elasticity",
                        item.candidate.material_id,
                        "error",
                        elasticity_error,
                    )
                )
            elif elasticity_status not in no_data_statuses | failure_statuses:
                elasticity_status = "not_available"
                if not elasticity_error:
                    elasticity_error = "Elasticity artifact unavailable because candidate download failed."
            elif elasticity_status in failure_statuses and not elasticity_error:
                elasticity_error = "Provider returned no readable elasticity artifact."
        elif item.status == "ok" and staged_cif is None:
            if elasticity_status not in {"invalid", "elasticity_query_failed"}:
                elasticity_status = "elasticity_query_failed"
                elasticity_error = (
                    "Provider elasticity artifact was not consumed because CIF staging failed."
                )
                diagnostics.append(
                    DiagnosticRecord(
                        "elasticity",
                        item.candidate.material_id,
                        "error",
                        elasticity_error,
                    )
                )
        elif staged_cif is not None:
            try:
                staged_elasticity = _copy_provider_artifact(
                    item.elasticity_path,
                    inputs_dir,
                    preferred_name=f"{staged_cif.stem}_elasticity.json",
                    suffix=".json",
                )
                elasticity_status, elasticity_error = normalize_elasticity_sidecar(
                    staged_elasticity,
                    staged_elasticity,
                    cif_path=item.cif_path,
                    committed_cif_name=staged_cif.name,
                    expected_material_id=item.candidate.material_id,
                )
                elasticity_error = _scrub_transaction_path(
                    elasticity_error, inputs_dir.parent
                )
                if elasticity_status in {"invalid", "elasticity_query_failed"}:
                    diagnostics.append(
                        DiagnosticRecord(
                            "elasticity",
                            item.candidate.material_id,
                            "error",
                            elasticity_error or elasticity_status,
                        )
                    )
                elif elasticity_status not in {"", "ok"}:
                    diagnostics.append(
                        DiagnosticRecord(
                            "elasticity",
                            item.candidate.material_id,
                            "warning",
                            elasticity_error or elasticity_status,
                        )
                    )
            except (OSError, TypeError, ValueError) as exc:
                elasticity_status = "elasticity_query_failed"
                elasticity_error = _stable_provider_artifact_error(
                    "Could not stage or validate provider elasticity artifact",
                    item.elasticity_path,
                    exc,
                )
                diagnostics.append(
                    DiagnosticRecord(
                        "elasticity",
                        item.candidate.material_id,
                        "error",
                        elasticity_error,
                    )
                )

        normalized.append(
            replace(
                item,
                cif_path=staged_cif,
                elasticity_path=staged_elasticity if include_elasticity else None,
                status=status,
                error=error,
                elasticity_status=elasticity_status,
                elasticity_error=elasticity_error,
            )
        )
    return normalized, diagnostics
