"""Content-verified JSON/NPZ checkpoints, without executable serialization."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import fields
from pathlib import Path
from typing import Any

import numpy as np

from ..models import ElasticTensor, PhaseAnalysis, ReflectionRecord, StructureRecord
from ..storage.safety import (
    reject_reparse_components as _reject_reparse_components,
    safe_relative_manifest_parts,
)
from ..storage.transactions import _rename_directory_noreplace
from ..structure import load_structure
from ..utils import package_versions, sha256_file, to_jsonable, write_json
from .store import read_json


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(to_jsonable(value), sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def environment() -> dict[str, Any]:
    # Version alone does not identify an editable checkout. Hash the relevant
    # Python sources, including this serializer, so changed code cannot silently
    # consume a prior numerical checkpoint under the same package version.
    package = Path(__file__).resolve().parents[1]
    # Include new native helpers automatically. Desktop presentation and the
    # independent compatibility applications do not participate in these jobs.
    native_sources = [
        path for path in package.rglob("*.py")
        if path.relative_to(package).parts[0] not in {"desktop", "compat"}
        and not path.name.startswith("gui")
    ]
    sources = {path.relative_to(package).as_posix(): sha256_file(path)
               for path in [*native_sources, *(package / "prototype_data").glob("*.cif")]}
    source_digest = sha256_file(os.sys.executable) if getattr(os.sys, "frozen", False) else fingerprint(sources)
    return {"versions": package_versions(), "source_sha256": source_digest,
            "python": os.sys.version.split()[0], "checkpoint_schema": 1}


def seal(directory: Path) -> None:
    members = []
    for path in sorted(directory.rglob("*")):
        _reject_reparse_components(path, label="checkpoint member")
        if path.is_file() and path.name != "checkpoint.json":
            members.append({"path": path.relative_to(directory).as_posix(),
                            "sha256": sha256_file(path), "size": path.stat().st_size})
    write_json(directory / "checkpoint.json", {"schema": "diffractscout_checkpoint_v1", "files": members})


def verify_checkpoint(directory: Path) -> None:
    _reject_reparse_components(directory, label="checkpoint")
    manifest = read_json(directory / "checkpoint.json")
    if manifest.get("schema") != "diffractscout_checkpoint_v1":
        raise ValueError(f"Unknown checkpoint schema: {directory}")
    seen = set()
    for entry in manifest["files"]:
        name = entry["path"]
        parts = safe_relative_manifest_parts(name)
        if not parts or name in seen or name == "checkpoint.json":
            raise ValueError(f"Unsafe checkpoint member: {name}")
        seen.add(name)
        path = directory.joinpath(*parts)
        _reject_reparse_components(path, label="checkpoint member")
        if not path.is_file() or path.stat().st_size != entry["size"] or sha256_file(path) != entry["sha256"]:
            raise ValueError(f"Checkpoint integrity failed: {path}")
    actual = set()
    for p in directory.rglob("*"):
        _reject_reparse_components(p, label="checkpoint member")
        if p.is_file() and p != directory / "checkpoint.json":
            actual.add(p.relative_to(directory).as_posix())
    if actual != seen:
        raise ValueError(f"Checkpoint members differ from manifest: {directory}")


def publish_checkpoint(destination: Path, writer) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".checkpoint-", dir=destination.parent))
    try:
        writer(staging)
        seal(staging)
        verify_checkpoint(staging)
        _rename_directory_noreplace(staging, destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return destination


def save_analysis(directory: Path, analysis: PhaseAnalysis) -> None:
    # The two arrays have an NPZ representation. Avoid expanding them into
    # millions of temporary Python floats just to discard the JSON values.
    payload = {f.name: getattr(analysis, f.name) for f in fields(analysis)
               if f.name not in {"two_theta_grid", "intensity_profile"}}
    write_json(directory / "analysis.json", payload)
    np.savez(directory / "arrays.npz", two_theta_grid=analysis.two_theta_grid,
             intensity_profile=analysis.intensity_profile)


def tensor_from_dict(payload: dict[str, Any] | None) -> ElasticTensor | None:
    if payload is None:
        return None
    values = dict(payload)
    values["stiffness_GPa"] = np.asarray(values["stiffness_GPa"], dtype=float)
    if values.get("raw_payload_path"):
        values["raw_payload_path"] = Path(values["raw_payload_path"])
    return ElasticTensor(**values)


def _restore_calculation_structure(saved: StructureRecord, cif_path: Path) -> str | None:
    """Attach native objects only for the same CIF and its recorded interpretation."""
    if sha256_file(cif_path) != saved.cif_sha256:
        raise ValueError(f"Checkpoint CIF content differs from the archived structure: {cif_path}")
    try:
        parsed = load_structure(cif_path)
    except ValueError as error:
        return f"Saved CIF could not be reconstructed for further calculations: {error}"
    if parsed.cif_sha256 != saved.cif_sha256:
        raise ValueError(f"Checkpoint CIF changed during reconstruction: {cif_path}")
    identity_fields = ("data_block", "cell_parameters", "space_group_symbol",
                       "site_count_asymmetric", "site_count_unit_cell")
    if any(getattr(saved, name) != getattr(parsed, name) for name in identity_fields):
        return (
            "Current CIF interpretation differs from the saved block, cell, space group or site counts. "
            "Historical results are available without a reconstructed calculation structure."
        )
    saved.small_structure = parsed.small_structure
    saved.structure_factor_structure = parsed.structure_factor_structure
    saved.space_group_object = parsed.space_group_object
    return None


def load_analysis(directory: Path, *, cif_path: Path | None = None) -> PhaseAnalysis:
    verify_checkpoint(directory)
    data = read_json(directory / "analysis.json")
    structure = data.pop("structure")
    old_path = Path(structure["cif_path"])
    structure["cif_path"] = cif_path or old_path
    structure["cell_parameters"] = tuple(structure["cell_parameters"])
    result = PhaseAnalysis(
        structure=StructureRecord(**structure),
        reflections=[ReflectionRecord(**row) for row in data.pop("reflections")],
        elastic_tensor=tensor_from_dict(data.pop("elastic_tensor")),
        two_theta_grid=np.array([]), intensity_profile=np.array([]), **data,
    )
    with np.load(directory / "arrays.npz", allow_pickle=False) as arrays:
        result.two_theta_grid = arrays["two_theta_grid"]
        result.intensity_profile = arrays["intensity_profile"]
    if cif_path is not None:
        from ..pipeline import _rebind_metadata_paths
        warning = _restore_calculation_structure(result.structure, cif_path)
        if warning:
            result.warnings.append(warning)
        result.structure.source_metadata = _rebind_metadata_paths(result.structure.source_metadata, old_path.parent, cif_path.parent)
        result.metadata = _rebind_metadata_paths(result.metadata, old_path.parent, cif_path.parent)
        if result.elastic_tensor and result.elastic_tensor.raw_payload_path:
            result.elastic_tensor.raw_payload_path = cif_path.parent / result.elastic_tensor.raw_payload_path.name
    return result
