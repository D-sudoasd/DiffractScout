from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path

import numpy as np

import diffractscout
from diffractscout.utils import package_versions, to_jsonable, write_json


def test_package_versions_uses_runtime_diffractscout_version(monkeypatch) -> None:
    def stale_metadata(name: str) -> str:
        if name == "diffractscout":
            return "0.0.0-stale"
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", stale_metadata)
    assert package_versions(("diffractscout",))["diffractscout"] == diffractscout.__version__


def test_package_versions_keeps_external_metadata_and_missing_behavior(monkeypatch) -> None:
    def metadata_version(name: str) -> str:
        if name == "gemmi":
            return "9.9.9-fixture"
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", metadata_version)
    assert package_versions(("gemmi", "package-that-is-not-installed")) == {
        "gemmi": "9.9.9-fixture",
        "package-that-is-not-installed": "not-installed",
    }


def test_to_jsonable_handles_zero_d_ndarray_and_nonfinite_values() -> None:
    payload = {
        "scalar_arr": np.array(3.5),
        "nan_val": float("nan"),
        "inf_val": float("inf"),
        "neg_inf_val": float("-inf"),
        "arr_with_nan": np.array([1.0, float("nan"), 2.0]),
        "set_val": {"b", "a"},
    }
    converted = to_jsonable(payload)
    assert converted["scalar_arr"] == 3.5
    assert converted["nan_val"] is None
    assert converted["inf_val"] is None
    assert converted["neg_inf_val"] is None
    assert converted["arr_with_nan"] == [1.0, None, 2.0]
    assert converted["set_val"] == ["a", "b"]


def test_write_json_sanitizes_nonfinite_ndarray_and_writes_strict_json(tmp_path: Path) -> None:
    out = tmp_path / "strict.json"
    write_json(out, {"scalar": np.array(1.25), "vals": np.array([1.0, float("nan"), float("inf")])})
    raw = out.read_text(encoding="utf-8")
    loaded = json.loads(raw)
    assert loaded == {"scalar": 1.25, "vals": [1.0, None, None]}
