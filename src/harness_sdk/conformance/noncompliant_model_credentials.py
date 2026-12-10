"""Deliberately non-compliant credentials providers, for proving the fixture discriminates.

Convention 4 of ``README.md``. Each subclasses the compliant
``ReferenceModelCredentialsAdapter`` and overrides **exactly one** hook, so a failing
obligation is evidence about that one rule rather than about a broken adapter.

Every one of these is a *plausible* implementation. That is the point, and it is why the
credentials extension needed a contract rather than a convention:

- ``IgnoresTenant`` is what a single configured API key looks like when it is lifted into
  a multi-tenant harness without anyone revisiting it.
- ``CredentialsTheWrongDeployment`` is what happens when the credential store is keyed by
  model family and two families share a name across vendors.
- ``ProjectsAnEmptyToken`` is the natural way to write header projection if you have not
  considered that ``requires_login`` is a successful resolution.
- ``RefreshesWhileProjecting`` is an optimisation, written by someone who noticed that
  projection is where staleness becomes visible.
- ``RaisesInsteadOfSayingNone`` treats "no credential needed" as an exceptional case.
- ``NeverReportsAChange`` is what you get from a ``changed`` flag nobody had a use for yet.

None of them looks like a bug in review, and every one of them is caught here.

The import from the test module matches ``noncompliant_resolution`` and
``noncompliant_subagent_delegation``; the cycle is broken by the test module importing
this one lazily, inside its discrimination methods.
"""

from __future__ import annotations

from harness_sdk.common.remote import (
    AUTH_NONE,
    RemoteAuthHeaders,
    RemoteAuthState,
    RemoteAuthTarget,
)
from harness_sdk.conformance.test_model_credentials import (
    BEARER,
    ReferenceModelCredentialsAdapter,
)
from harness_sdk.substitution import model_selection as ms


class IgnoresTenant(ReferenceModelCredentialsAdapter):
    """VIOLATES tenant isolation by resolving one credential for everyone."""

    violates = frozenset(
        {
            "test_two_tenants_do_not_share_a_credential",
        }
    )


    def _token(self, request: ms.ModelAuthRequest) -> str:
        return f"token-shared-{self._endpoint_id(request)}"


class CredentialsTheWrongDeployment(ReferenceModelCredentialsAdapter):
    """VIOLATES the binding between a credential and the deployment it is for.

    The caller receives a usable token and sends it somewhere it was not issued for.
    Nothing fails loudly; the request is *accepted* by the wrong account.
    """

    violates = frozenset(
        {
            "test_the_credential_names_the_deployment_that_was_selected",
        }
    )


    def _endpoint_id(self, request: ms.ModelAuthRequest) -> str:
        return "vendor-default"


class ProjectsAnEmptyToken(ReferenceModelCredentialsAdapter):
    """VIOLATES the rule that a pending login projects nothing.

    Yields ``Authorization: Bearer `` and turns "a human must log in" into an
    authentication error about the wrong thing.
    """

    violates = frozenset(
        {
            "test_a_credential_awaiting_login_projects_no_headers",
        }
    )


    def build_model_auth_headers(self, credential: ms.ModelCredential) -> RemoteAuthHeaders:
        if credential.is_anonymous:
            return RemoteAuthHeaders()
        return RemoteAuthHeaders(
            values={"Authorization": f"Bearer {credential.state.token}"}
        )


class RefreshesWhileProjecting(ReferenceModelCredentialsAdapter):
    """VIOLATES projection purity by rotating the token as it builds headers."""

    violates = frozenset(
        {
            "test_projection_is_pure",
        }
    )


    def __init__(self) -> None:
        self._calls = 0

    def build_model_auth_headers(self, credential: ms.ModelCredential) -> RemoteAuthHeaders:
        if credential.is_anonymous or credential.state.requires_login:
            return RemoteAuthHeaders()
        self._calls += 1
        return RemoteAuthHeaders(
            values={"Authorization": f"Bearer {credential.state.token}.{self._calls}"}
        )


class RaisesInsteadOfSayingNone(ReferenceModelCredentialsAdapter):
    """VIOLATES the rule that ``AUTH_NONE`` is stated.

    Returns a target whose ``auth_type`` is not :data:`AUTH_NONE` for a deployment that
    needs no credential, so a caller cannot tell an unauthenticated endpoint from one
    whose credential story nobody established.
    """

    violates = frozenset(
        {
            "test_a_deployment_needing_no_credential_says_so",
            "test_an_anonymous_deployment_projects_no_headers",
        }
    )


    async def resolve_model_auth(self, request: ms.ModelAuthRequest) -> ms.ModelCredential:
        endpoint_id = self._route(request)
        if endpoint_id in self._ANONYMOUS:
            return ms.ModelCredential(
                target=RemoteAuthTarget(endpoint_id=endpoint_id, auth_type=BEARER),
                state=RemoteAuthState(credential_checked=True),
            )
        return await super().resolve_model_auth(request)


class NeverReportsAChange(ReferenceModelCredentialsAdapter):
    """VIOLATES refresh reporting by hardcoding ``changed=False``.

    Every caller holding cached headers keeps using them after a rotation.
    """

    violates = frozenset(
        {
            "test_a_refresh_reports_truthfully_whether_the_credential_changed",
        }
    )


    async def resolve_model_auth(self, request: ms.ModelAuthRequest) -> ms.ModelCredential:
        credential = await super().resolve_model_auth(request)
        if credential.target.auth_type == AUTH_NONE:
            return credential
        return ms.ModelCredential(
            target=credential.target,
            state=RemoteAuthState(
                token=credential.state.token,
                requires_login=credential.state.requires_login,
                login_url=credential.state.login_url,
                api_key_header_name=credential.state.api_key_header_name,
                changed=False,
                credential_checked=credential.state.credential_checked,
            ),
        )


__all__: list[str] = [
    "CredentialsTheWrongDeployment",
    "IgnoresTenant",
    "NeverReportsAChange",
    "ProjectsAnEmptyToken",
    "RaisesInsteadOfSayingNone",
    "RefreshesWhileProjecting",
]

