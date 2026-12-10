"""The proof package: pinned dataset fetchers, cassettes and table targets.

``hcp-repro`` (:mod:`harness_sdk.repro.cli`) downloads the pinned public datasets
(:mod:`~harness_sdk.repro.fetch`) and regenerates the paper's tables by tier
(:mod:`~harness_sdk.repro.targets`): tier 0 needs Python, Bash and the usual Unix
utilities, tier 1 rebuilds tables from sealed folders of recorded runs
(:mod:`~harness_sdk.repro.inputs`; cassettes in
:mod:`~harness_sdk.repro.cassette`, records in :mod:`~harness_sdk.repro.episodes`, the
experiments' targets in :mod:`harness_sdk.repro.experiments`), and tier 2 calls a live
OpenAI-compatible endpoint. The data manifest, the tables and the verification log live
in the repository folder ``repro/``. Standard library only.
"""

from harness_sdk.repro.cassette import Recorder, Replay, redact, request_key
from harness_sdk.repro.fetch import ChecksumMismatch, Dataset, FetchError, load_manifest
from harness_sdk.repro.inputs import InputError, InputSet, open_inputs, seal, stage
from harness_sdk.repro.targets import REGISTRY, Context, Table, load_targets, run_tier, target

__all__ = [
    "REGISTRY",
    "ChecksumMismatch",
    "Context",
    "Dataset",
    "FetchError",
    "InputError",
    "InputSet",
    "Recorder",
    "Replay",
    "Table",
    "load_manifest",
    "load_targets",
    "open_inputs",
    "redact",
    "request_key",
    "run_tier",
    "seal",
    "stage",
    "target",
]
