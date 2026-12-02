"""DiffractScout public package interface."""

from .diffraction import correlate_candidate_phases
from .gpu import resolve_compute_backend
from .models import AnalysisSettings, CandidateRecord, ParsedComposition, PhaseCorrelationRecord
from .pipeline import analyze_cifs, discover_candidates, rank_candidate_cifs, run_pipeline
from .phase_cif import adapt_cif, fetch_prototypes
from .initial_cifs import PrepareCifsResult, prepare_cifs

__all__ = [
    "AnalysisSettings",
    "CandidateRecord",
    "ParsedComposition",
    "PhaseCorrelationRecord",
    "analyze_cifs",
    "correlate_candidate_phases",
    "discover_candidates",
    "rank_candidate_cifs",
    "resolve_compute_backend",
    "run_pipeline",
    "adapt_cif",
    "fetch_prototypes",
    "prepare_cifs",
    "PrepareCifsResult",
    "__version__",
]

_WORKFLOW_EXPORTS = {
    "WorkflowRequest", "context", "schema", "plan_workflow", "run_job", "submit_job",
    "resume_job", "cancel_job", "status_job", "list_jobs", "read_events", "get_result",
    "run_batch",
}
__all__ += [
    "WorkflowRequest",
    "cancel_job",
    "context",
    "get_result",
    "list_jobs",
    "plan_workflow",
    "read_events",
    "resume_job",
    "run_batch",
    "run_job",
    "schema",
    "status_job",
    "submit_job",
]


def __getattr__(name: str):
    if name in _WORKFLOW_EXPORTS:
        from . import workflow

        value = getattr(workflow, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__version__ = "0.4.0"
