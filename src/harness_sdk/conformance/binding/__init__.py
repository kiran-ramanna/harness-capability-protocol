"""Binding-level conformance: probes that run real harness adapters against an oracle.

``python -m harness_sdk.conformance.binding <adapter> --root <scratch>`` (also ``hcp
conform``) runs each probe in :mod:`~harness_sdk.conformance.binding.probes` against a
harness with its shipped adapter, a scripted model behind the wire shim, and a decision
service over a ``Binding``, and writes a property x harness matrix. Whether a call ran is
read from the disk (:mod:`~harness_sdk.conformance.binding.oracle`), not from the
harness's or the binding's own report. See ``README.md`` ("Binding conformance").
"""

from harness_sdk.conformance.binding.cli import hcp, main
from harness_sdk.conformance.binding.probes import PROBE_NAMES, PROBES

__all__ = ["PROBES", "PROBE_NAMES", "hcp", "main"]
