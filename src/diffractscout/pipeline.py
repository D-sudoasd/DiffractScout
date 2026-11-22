"""High-level local-analysis, discovery, and end-to-end workflows."""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .composition import parse_composition_text
from .diffraction import simulate_powder_pattern, validate_analysis_settings
from .elasticity import load_elastic_tensor_for_cif
from .exporters import export_result_bundle
from .models import (
    AnalysisSettings,
    DiagnosticRecord,
    DiscoveryResult,
    DiscoverySettings,
    DownloadArtifact,
    ElasticTensor,
    PhaseAnalysis,
    PipelineResult,
)
from .providers.base import PhaseProvider
from .selection import search_candidates
from .structure import load_structure
from .utils import sha256_file
from .validation import verify_bundle


def collect_cif_paths(inputs: Sequence[str | Path], *, recursive: bool = True) -> list[Path]:
    """Collect readable CIF files with case-insensitive suffix handling.

    ``Path.glob('*.cif')`` is case-sensitive on common Linux filesystems. A
    directory walk followed by a suffix check keeps command-line and GUI
    behavior consistent for ``.cif``, ``.CIF``, and mixed-case variants.
    """

    output: list[Path] = []
    seen: set[Path] = set()
    for item in inputs:
        path = Path(item).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f"Input path does not exist: {path}")
        if path.is_dir():
            iterator = path.rglob("*") if recursive else path.iterdir()
            candidates = sorted(
                (
                    value
                    for value in iterator
                    if value.is_file() and value.suffix.lower() == ".cif"
                ),
                key=lambda value: str(value).lower(),
            )
        else:
            if path.suffix.lower() != ".cif":
                raise ValueError(f"Explicit input file is not a CIF: {path}")
            candidates = [path]
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved.suffix.lower() == ".cif" and resolved.is_file() and resolved not in seen:
                output.append(resolved)
                seen.add(resolved)
    return output


from .storage.safety import (  # noqa: E402, F401
    FILE_ATTRIBUTE_REPARSE_POINT as _FILE_ATTRIBUTE_REPARSE_POINT,
    HARDLINK_UNSUPPORTED_ERRNOS as _HARDLINK_UNSUPPORTED_ERRNOS,
    add_exception_note as _add_exception_note,
    hardlink_unsupported as _hardlink_unsupported,
    is_reparse_point as _is_reparse_point,
    path_exists as _path_exists,
    process_is_alive as _process_is_alive,
    record_transaction_warning as _record_transaction_warning,
    reject_reparse_components as _reject_reparse_components,
    safe_rmtree as _safe_rmtree,
    safe_unlink as _safe_unlink,
    validate_input_output_separation as _validate_input_output_separation,
)
from .storage.staging import (  # noqa: E402, F401
    _bind_override_to_staged_sidecar as _bind_override_to_staged_sidecar,
    _canonical_material_id as _canonical_material_id,
    _copy_local_input as _copy_local_input,
    _copy_local_snapshot as _copy_local_snapshot,
    _copy_provider_artifact as _copy_provider_artifact,
    _copy_verified_local_elasticity as _copy_verified_local_elasticity,
    _failed_download_artifact as _failed_download_artifact,
    _local_elasticity_sources as _local_elasticity_sources,
    _lookup_elastic_override as _lookup_elastic_override,
    _normalize_download_artifacts as _normalize_download_artifacts,
    _publish_private_snapshot as _publish_private_snapshot,
    _reconcile_download_coverage as _reconcile_download_coverage,
    _remove_owned_snapshot as _remove_owned_snapshot,
    _revalidate_user_tensor as _revalidate_user_tensor,
    _safe_staged_filename as _safe_staged_filename,
    _scrub_transaction_path as _scrub_transaction_path,
    _stable_provider_artifact_error as _stable_provider_artifact_error,
    _stage_local_elasticity as _stage_local_elasticity,
    _unique_input_target as _unique_input_target,
)
from .storage.transactions import (  # noqa: E402, F401
    _TargetState as _TargetState,
    _acquire_transaction_lock as _acquire_transaction_lock,
    _attempt_restore_backup as _attempt_restore_backup,
    _bundle_member_fingerprint as _bundle_member_fingerprint,
    _capture_target_state as _capture_target_state,
    _commit_staging_output as _commit_staging_output,
    _create_staging_output as _create_staging_output,
    _lock_host as _lock_host,
    _lock_path_for as _lock_path_for,
    _lock_snapshot as _lock_snapshot,
    _raise_publication_error as _raise_publication_error,
    _read_lock_metadata as _read_lock_metadata,
    _recover_stale_transaction_lock as _recover_stale_transaction_lock,
    _release_transaction_lock as _release_transaction_lock,
    _rename_directory_noreplace as _rename_directory_noreplace,
    _rename_directory_noreplace_linux as _rename_directory_noreplace_linux,
    _rename_directory_noreplace_macos as _rename_directory_noreplace_macos,
    _rename_directory_noreplace_windows as _rename_directory_noreplace_windows,
    _restore_isolated_transaction_lock as _restore_isolated_transaction_lock,
    _target_identity as _target_identity,
    _validate_output_target as _validate_output_target,
)


def _rebind_committed_path(path: Path | None, staging: Path, target: Path) -> Path | None:
    if path is None:
        return None
    path_abs = Path(os.path.abspath(os.fspath(path)))
    staging_abs = Path(os.path.abspath(os.fspath(staging)))
    try:
        relative = path_abs.relative_to(staging_abs)
    except ValueError:
        return path
    return target / relative


def _rebind_metadata_paths(value: Any, staging: Path, target: Path) -> Any:
    """Rebind Path values recursively without rewriting arbitrary strings."""

    if isinstance(value, Path):
        return _rebind_committed_path(value, staging, target) or value
    if isinstance(value, dict):
        return {
            _rebind_metadata_paths(key, staging, target): _rebind_metadata_paths(
                item, staging, target
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_rebind_metadata_paths(item, staging, target) for item in value]
    if isinstance(value, tuple):
        return tuple(_rebind_metadata_paths(item, staging, target) for item in value)
    if isinstance(value, set):
        return {_rebind_metadata_paths(item, staging, target) for item in value}
    if isinstance(value, frozenset):
        return frozenset(_rebind_metadata_paths(item, staging, target) for item in value)
    return value


def _rebind_committed_results(
    analyses: Sequence[PhaseAnalysis],
    downloads: Sequence[DownloadArtifact],
    staging: Path,
    target: Path,
    *,
    discovery: DiscoveryResult | None = None,
) -> list[DownloadArtifact]:
    """Rebind returned artifact paths after the staging directory is renamed."""

    for analysis in analyses:
        analysis.structure.cif_path = _rebind_committed_path(
            analysis.structure.cif_path, staging, target
        ) or analysis.structure.cif_path
        if analysis.elastic_tensor is not None:
            analysis.elastic_tensor.raw_payload_path = _rebind_committed_path(
                analysis.elastic_tensor.raw_payload_path, staging, target
            )
        analysis.metadata = _rebind_metadata_paths(analysis.metadata, staging, target)
        analysis.structure.source_metadata = _rebind_metadata_paths(
            analysis.structure.source_metadata, staging, target
        )
    if discovery is not None:
        discovery.provider_metadata = _rebind_metadata_paths(
            discovery.provider_metadata, staging, target
        )
    return [
        replace(
            item,
            cif_path=_rebind_committed_path(item.cif_path, staging, target),
            elasticity_path=_rebind_committed_path(
                item.elasticity_path, staging, target
            ),
            provider_metadata=_rebind_metadata_paths(
                item.provider_metadata, staging, target
            ),
        )
        for item in downloads
    ]


def _analyze_paths(
    paths_and_tensors: Iterable[tuple[Path, ElasticTensor | None]],
    settings: AnalysisSettings,
) -> tuple[list[PhaseAnalysis], list[DiagnosticRecord]]:
    analyses: list[PhaseAnalysis] = []
    diagnostics: list[DiagnosticRecord] = []
    for path, tensor in paths_and_tensors:
        try:
            structure = load_structure(path)
            analysis = simulate_powder_pattern(
                structure,
                settings,
                elastic_tensor=tensor,
            )
            analyses.append(analysis)
            for warning in analysis.warnings:
                diagnostics.append(
                    DiagnosticRecord("analysis", path.name, "warning", warning)
                )
        except Exception as exc:
            diagnostics.append(
                DiagnosticRecord("analysis", path.name, "error", str(exc))
            )
    return analyses, diagnostics


def _diagnostic_warnings(diagnostics: list[DiagnosticRecord]) -> list[str]:
    return list(
        dict.fromkeys(
            f"{item.item}: {item.message}" if item.item else item.message
            for item in diagnostics
            if item.level in {"warning", "error"}
        )
    )


def _verify_staged_analysis_inputs(
    analyses: Sequence[PhaseAnalysis], staging: Path
) -> None:
    """Ensure exported analysis tables still describe the staged CIF bytes."""

    staging_abs = Path(os.path.abspath(os.fspath(staging)))
    for analysis in analyses:
        cif_path = Path(analysis.structure.cif_path)
        cif_abs = Path(os.path.abspath(os.fspath(cif_path)))
        try:
            cif_abs.relative_to(staging_abs)
        except ValueError as exc:
            raise RuntimeError(
                f"Analysis CIF is outside the staging directory: {cif_path}"
            ) from exc
        try:
            actual_hash = sha256_file(cif_abs)
        except OSError as exc:
            raise RuntimeError(
                f"Could not re-read analysis CIF before commit: {cif_path}"
            ) from exc
        if actual_hash != analysis.structure.cif_sha256:
            raise RuntimeError(
                f"Analysis CIF hash changed before commit: {cif_path.name}."
            )


def _verify_and_commit(
    target: Path,
    staging: Path,
    *,
    overwrite: bool,
    analyses: Sequence[PhaseAnalysis] = (),
    expected_state: _TargetState | None = None,
    diagnostics: list[DiagnosticRecord] | None = None,
) -> Path:
    report = verify_bundle(staging)
    if not report["ok"]:
        raise RuntimeError(
            "Generated bundle failed its integrity check: " + "; ".join(report["errors"])
        )
    _verify_staged_analysis_inputs(analyses, staging)
    # Close the long-running transaction's time-of-check/time-of-use gap. A
    # target created or modified during analysis must satisfy the same overwrite
    # policy as it did before the run started.
    _validate_output_target(target, overwrite=overwrite)
    if expected_state is None:
        expected_state = _capture_target_state(target)
    transaction_warnings: list[str] = []
    try:
        _commit_staging_output(
            target,
            staging,
            expected_state=expected_state,
            warning_sink=transaction_warnings,
        )
    finally:
        if diagnostics is not None:
            diagnostics.extend(
                DiagnosticRecord("transaction", target.name, "warning", message)
                for message in transaction_warnings
            )
    return target / "manifest.json"


def analyze_cifs(
    inputs: Sequence[str | Path],
    output_dir: str | Path,
    *,
    settings: AnalysisSettings | None = None,
    recursive: bool = True,
    include_excel: bool = True,
    overwrite: bool = False,
    elastic_overrides: Mapping[str, ElasticTensor] | None = None,
    _execution: Any = None,
) -> PipelineResult:
    settings = settings or AnalysisSettings()
    validate_analysis_settings(settings)
    _validate_input_output_separation(inputs, output_dir)
    paths = collect_cif_paths(inputs, recursive=recursive)
    if not paths:
        raise FileNotFoundError("No CIF files were found in the supplied inputs.")
    target = _validate_output_target(output_dir, overwrite=overwrite)
    expected_target_state = _capture_target_state(target)
    staging = _create_staging_output(target)
    try:
        inputs_dir = staging / "inputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)
        copied = [
            _copy_local_input(
                path,
                inputs_dir,
                include_elasticity=settings.include_elasticity,
                elastic_override=(
                    _lookup_elastic_override(path, elastic_overrides)
                    if settings.include_elasticity
                    else None
                ),
            )
            for path in paths
        ]
        runner = _execution.analyze_paths if _execution is not None else _analyze_paths
        analyses, diagnostics = runner(copied, settings)
        if _execution is not None:
            _execution.before_export(diagnostics)
        export_result_bundle(
            staging,
            analyses=analyses,
            settings=settings,
            downloads=[],
            diagnostics=diagnostics,
            include_excel=include_excel,
        )
        if _execution is not None:
            _execution.before_verify(staging)
        manifest = _verify_and_commit(
            target,
            staging,
            overwrite=overwrite,
            analyses=analyses,
            expected_state=expected_target_state,
            diagnostics=diagnostics,
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    _rebind_committed_results(analyses, [], staging, target)
    return PipelineResult(
        output_dir=target,
        discovery=None,
        downloads=[],
        analyses=analyses,
        manifest_path=manifest,
        warnings=_diagnostic_warnings(diagnostics),
        diagnostics=diagnostics,
    )


def discover_candidates(
    composition: str,
    provider: PhaseProvider,
    *,
    settings: DiscoverySettings | None = None,
) -> DiscoveryResult:
    parsed = parse_composition_text(composition)
    return search_candidates(provider, parsed, settings or DiscoverySettings())


def export_discovery(
    composition: str,
    provider: PhaseProvider,
    output_dir: str | Path,
    *,
    discovery_settings: DiscoverySettings | None = None,
    include_excel: bool = True,
    overwrite: bool = False,
    _execution: Any = None,
) -> PipelineResult:
    target = _validate_output_target(output_dir, overwrite=overwrite)
    expected_target_state = _capture_target_state(target)
    discovery = discover_candidates(
        composition,
        provider,
        settings=discovery_settings,
    )
    staging = _create_staging_output(target)
    diagnostics = [
        DiagnosticRecord("discovery", "query", "warning", warning)
        for warning in discovery.warnings
    ]
    try:
        if _execution is not None:
            _execution.before_export(diagnostics)
        export_result_bundle(
            staging,
            analyses=[],
            settings=AnalysisSettings(),
            discovery=discovery,
            downloads=[],
            diagnostics=diagnostics,
            include_excel=include_excel,
        )
        if _execution is not None:
            _execution.before_verify(staging)
        manifest = _verify_and_commit(
            target,
            staging,
            overwrite=overwrite,
            expected_state=expected_target_state,
            diagnostics=diagnostics,
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    _rebind_committed_results([], [], staging, target, discovery=discovery)
    return PipelineResult(
        output_dir=target,
        discovery=discovery,
        downloads=[],
        analyses=[],
        manifest_path=manifest,
        warnings=_diagnostic_warnings(diagnostics),
        diagnostics=diagnostics,
    )


def run_pipeline(
    composition: str,
    provider: PhaseProvider,
    output_dir: str | Path,
    *,
    discovery_settings: DiscoverySettings | None = None,
    analysis_settings: AnalysisSettings | None = None,
    conventional_unit_cell: bool = True,
    include_elasticity: bool | None = None,
    include_excel: bool = True,
    overwrite: bool = False,
    confirm_above: int = 200,
    authorize_large_download: bool = False,
    _execution: Any = None,
) -> PipelineResult:
    if analysis_settings is None:
        requested_analysis_settings = AnalysisSettings(
            include_elasticity=True if include_elasticity is None else include_elasticity
        )
    else:
        requested_analysis_settings = analysis_settings
    if include_elasticity is not None and requested_analysis_settings.include_elasticity != include_elasticity:
        requested_analysis_settings = replace(
            requested_analysis_settings, include_elasticity=include_elasticity
        )
    validate_analysis_settings(requested_analysis_settings)
    include_elasticity = requested_analysis_settings.include_elasticity
    if include_elasticity and not conventional_unit_cell:
        raise ValueError(
            "Primitive-cell downloads cannot be paired automatically with Materials Project "
            "elastic tensors. Set include_elasticity=False or use the conventional cell."
        )
    if isinstance(confirm_above, bool) or not isinstance(confirm_above, int) or confirm_above < 1:
        raise ValueError("confirm_above must be a positive integer.")

    target = _validate_output_target(output_dir, overwrite=overwrite)
    expected_target_state = _capture_target_state(target)
    discovery = discover_candidates(
        composition,
        provider,
        settings=discovery_settings,
    )
    if len(discovery.candidates) > confirm_above and not authorize_large_download:
        raise PermissionError(
            f"Refusing to download {len(discovery.candidates)} candidates (> {confirm_above}) "
            "without explicit authorization. Set authorize_large_download=True or reduce the query."
        )

    staging = _create_staging_output(target)
    diagnostics = [
        DiagnosticRecord("discovery", "query", "warning", warning)
        for warning in discovery.warnings
    ]
    try:
        inputs_dir = staging / "inputs"
        provider_downloads = provider.download_candidates(
            discovery.candidates,
            inputs_dir,
            conventional_unit_cell=conventional_unit_cell,
            include_elasticity=include_elasticity,
        )
        reconciled_downloads, coverage_diagnostics = _reconcile_download_coverage(
            discovery.candidates,
            provider_downloads,
        )
        downloads, artifact_diagnostics = _normalize_download_artifacts(
            reconciled_downloads,
            inputs_dir,
            include_elasticity=include_elasticity,
        )
        diagnostics.extend(coverage_diagnostics)
        diagnostics.extend(artifact_diagnostics)
        seen_download_errors = {
            (record.stage, record.item, record.level, record.message)
            for record in diagnostics
        }
        settings = requested_analysis_settings

        path_pairs: list[tuple[Path, ElasticTensor | None]] = []
        for index, download in enumerate(downloads):
            if download.status != "ok":
                failure_message = download.error or "Structure download failed."
                key = (
                    "download",
                    download.candidate.material_id,
                    "error",
                    failure_message,
                )
                if key not in seen_download_errors:
                    seen_download_errors.add(key)
                    diagnostics.append(DiagnosticRecord(*key))
                continue
            if download.cif_path is None or not download.cif_path.is_file():
                diagnostics.append(
                    DiagnosticRecord(
                        "download",
                        download.candidate.material_id,
                        "error",
                        "Provider reported success without a readable CIF file.",
                    )
                )
                continue
            tensor = None
            if (
                include_elasticity
                and download.elasticity_path is not None
                and download.elasticity_status
                not in {
                    "invalid",
                    "no_elasticity_data",
                    "no_elastic_tensor",
                    "elasticity_query_failed",
                    "not_available",
                }
            ):
                tensor, sidecar_status, sidecar_error = load_elastic_tensor_for_cif(
                    download.elasticity_path,
                    download.cif_path,
                    expected_material_id=download.candidate.material_id,
                )
                sidecar_changed = (
                    sidecar_status != download.elasticity_status
                    or sidecar_error != download.elasticity_error
                )
                if sidecar_changed:
                    download = replace(
                        download,
                        elasticity_status=sidecar_status,
                        elasticity_error=sidecar_error,
                    )
                    downloads[index] = download
                    if sidecar_status in {"invalid", "elasticity_query_failed"}:
                        diagnostics.append(
                            DiagnosticRecord(
                                "elasticity",
                                download.candidate.material_id,
                                "error",
                                sidecar_error or sidecar_status,
                            )
                        )
                    elif sidecar_status not in {"", "ok"} and sidecar_error:
                        diagnostics.append(
                            DiagnosticRecord(
                                "elasticity",
                                download.candidate.material_id,
                                "warning",
                                sidecar_error,
                            )
                        )
            path_pairs.append((download.cif_path, tensor))

        runner = _execution.analyze_paths if _execution is not None else _analyze_paths
        analyses, analysis_diagnostics = runner(path_pairs, settings)
        diagnostics.extend(analysis_diagnostics)
        if _execution is not None:
            _execution.before_export(diagnostics)
        export_result_bundle(
            staging,
            analyses=analyses,
            settings=settings,
            discovery=discovery,
            downloads=downloads,
            diagnostics=diagnostics,
            include_excel=include_excel,
        )
        if _execution is not None:
            _execution.before_verify(staging)
        manifest = _verify_and_commit(
            target,
            staging,
            overwrite=overwrite,
            analyses=analyses,
            expected_state=expected_target_state,
            diagnostics=diagnostics,
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    downloads = _rebind_committed_results(
        analyses,
        downloads,
        staging,
        target,
        discovery=discovery,
    )
    return PipelineResult(
        output_dir=target,
        discovery=discovery,
        downloads=downloads,
        analyses=analyses,
        manifest_path=manifest,
        warnings=_diagnostic_warnings(diagnostics),
        diagnostics=diagnostics,
    )
