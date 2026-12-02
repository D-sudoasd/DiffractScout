"""High-level local-analysis, discovery, and end-to-end workflows."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from .composition import parse_composition_text
from .diffraction import (
    correlate_candidate_phases,
    simulate_powder_pattern,
    validate_analysis_settings,
)
from .elasticity import load_elastic_tensor_for_cif
from .exporters import export_result_bundle
from .gpu import default_cpu_workers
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
from .storage.safety import (
    is_reparse_point as _is_reparse_point,  # noqa: F401
    validate_input_output_separation as _validate_input_output_separation,
)
from .storage.staging import (
    _copy_local_input,
    _copy_provider_artifact,  # noqa: F401
    _lookup_elastic_override,
    _normalize_download_artifacts,
    _reconcile_download_coverage,
)
from .storage.transactions import (
    _TargetState,
    _acquire_transaction_lock,  # noqa: F401
    _attempt_restore_backup,  # noqa: F401
    _capture_target_state,
    _commit_staging_output,
    _create_staging_output,
    _lock_path_for,  # noqa: F401
    _release_transaction_lock,  # noqa: F401
    _validate_output_target,
)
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
    items = list(paths_and_tensors)
    analyses: list[PhaseAnalysis] = []
    diagnostics: list[DiagnosticRecord] = []

    def _safe_load(path: Path) -> tuple[Any, Exception | None]:
        try:
            return load_structure(path), None
        except Exception as exc:
            return None, exc

    if len(items) >= 2:
        workers = default_cpu_workers(len(items))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            loaded = list(pool.map(lambda pair: _safe_load(pair[0]), items))
    else:
        loaded = [_safe_load(path) for path, _ in items]

    for (path, tensor), (structure, load_err) in zip(items, loaded, strict=True):
        if load_err is not None:
            diagnostics.append(
                DiagnosticRecord("analysis", path.name, "error", str(load_err))
            )
            continue
        try:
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


def rank_candidate_cifs(
    inputs: Sequence[str | Path],
    reference_two_theta_deg: Sequence[float] | np.ndarray | None = None,
    reference_intensity: Sequence[float] | np.ndarray | None = None,
    *,
    settings: AnalysisSettings | None = None,
    recursive: bool = True,
) -> dict[str, Any]:
    """Simulate multiple local CIF candidates and compute GPU-accelerated phase correlation."""
    effective_settings = settings or AnalysisSettings(include_elasticity=False)
    if not effective_settings.compute_profile:
        effective_settings = replace(effective_settings, compute_profile=True)
    validate_analysis_settings(effective_settings)
    paths = collect_cif_paths(inputs, recursive=recursive)
    if not paths:
        raise FileNotFoundError("No CIF files were found in the supplied inputs.")
    analyses, diagnostics = _analyze_paths([(path, None) for path in paths], effective_settings)
    if not analyses:
        messages = "; ".join(item.message for item in diagnostics) or "no valid CIF structures"
        raise ValueError(f"Could not simulate any candidate CIFs: {messages}")
    report = correlate_candidate_phases(
        analyses,
        reference_two_theta_deg=reference_two_theta_deg,
        reference_intensity=reference_intensity,
        device=effective_settings.device,
    )
    report["analyses"] = analyses
    report["diagnostics"] = diagnostics
    return report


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
