"""Tier-1 experiment targets: each module registers the targets of one experiment.

A module here reads one sealed input folder of recorded episodes (records plus cassettes,
see :mod:`harness_sdk.repro.episodes`) and rebuilds that experiment's tables without
calling a model. Importing this package registers every experiment's targets.
"""

from harness_sdk.repro.experiments import e2

__all__ = ["e2"]
