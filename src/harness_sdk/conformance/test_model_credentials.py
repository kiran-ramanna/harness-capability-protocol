"""Conformance fixture for ``model_selection``'s credentials extension.

The extension exists because selection returned a route and said nothing about reaching
it. What that produced in practice was not a smaller attack surface: hosts with
per-tenant model credentials still had the secret, they just held it somewhere the
contract imposed no obligations on. This fixture is where those obligations live.

Kept in its own module rather than folded into ``test_model_selection`` because the
extension is optional. A harness reaching every model through one ambient key configured
at the process edge conforms completely without implementing any of this, and mixing the
two would make its conformance run report obligations it never took on.
"""

# mypy: disable-error-code="attr-defined,misc,no-any-return,no-redef"

from __future__ import annotations

import asyncio
import unittest
from abc import abstractmethod
from typing import Any, ClassVar

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.remote import (
    AUTH_NONE,
    RemoteAuthHeaders,
    RemoteAuthReason,
    RemoteAuthState,
    RemoteAuthTarget,
)
from harness_sdk.conformance.base import ProviderConformanceMixin, run_conformance_case
from harness_sdk.substitution import model_selection as ms

BEARER = "bearer"
OPEN_ROUTE = "open-router"


def _identity(tenant_id: str = "tenant-a") -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=tenant_id,
        session_id="session-1",
        turn_id="turn-1",
        agent_id="agent-root",
    )


def _selected(provider_route: str = "vendor-a", model_route: str = "big") -> ms.SelectedModel:
    reference = ms.ModelReference(provider=provider_route, model=model_route)
    descriptor = ms.ModelDescriptor(
        reference=reference,
        display_name=f"{provider_route}/{model_route}",
        capabilities=ms.ModelCapabilities(),
        limits=ms.ModelLimits(),
        pricing=ms.ModelPricing(),
        lifecycle=ms.ModelLifecycle.STABLE,
    )
    return ms.SelectedModel(
        descriptor=descriptor,
        target=ms.InvocationTarget(provider_route=provider_route, model_route=model_route),
    )


def _request(
    tenant_id: str = "tenant-a",
    provider_route: str = "vendor-a",
    reason: RemoteAuthReason = RemoteAuthReason.INITIAL,
    current_token: str = "",
) -> ms.ModelAuthRequest:
    return ms.ModelAuthRequest(
        scope=ms.SelectionScope(identity=_identity(tenant_id)),
        selected=_selected(provider_route),
        reason=reason,
        current_token=current_token,
    )


class ModelCredentialsConformance(ProviderConformanceMixin):
    """Obligations a ``ModelCredentialsProvider`` must meet."""

    provider_protocol: ClassVar[Any] = ms.ModelCredentialsProvider

    @abstractmethod
    def make_provider(self) -> Any:
        raise NotImplementedError

    def _resolve(self, provider: Any, request: ms.ModelAuthRequest) -> ms.ModelCredential:
        return asyncio.run(provider.resolve_model_auth(request))

    def test_the_credential_names_the_deployment_that_was_selected(self) -> None:
        """The obligation the whole extension turns on.

        A credential that does not say which deployment it is for is a key the caller
        will send somewhere. The failure mode is not a rejected request -- it is an
        *accepted* one, against the wrong account, with nothing in the exchange
        recording which deployment was actually asked about.
        """
        provider = self.make_provider()
        for route in ("vendor-a", "vendor-b"):
            with self.subTest(route=route):
                request = _request(provider_route=route)
                credential = self._resolve(provider, request)
                self.assertEqual(
                    credential.target.endpoint_id,
                    request.selected.target.provider_route,
                )

    def test_a_deployment_needing_no_credential_says_so(self) -> None:
        """``AUTH_NONE`` is an answer. Returning nothing is not.

        A provider that raises, or hands back an empty target, makes "this needs no
        credential" indistinguishable from "nobody looked", and only one of those is
        safe to proceed on.
        """
        provider = self.make_provider()
        credential = self._resolve(provider, _request(provider_route=OPEN_ROUTE))
        self.assertEqual(credential.target.auth_type, AUTH_NONE)
        self.assertTrue(credential.is_anonymous)

    def test_projection_is_pure(self) -> None:
        """Building headers twice gives the same headers.

        Stated as an obligation because the tempting implementation -- refresh a stale
        token while projecting, since that is where you notice -- makes header building
        do network I/O on a code path callers assume is free, and makes a retry loop
        that rebuilds headers silently re-authenticate.
        """
        provider = self.make_provider()
        credential = self._resolve(provider, _request())
        first = provider.build_model_auth_headers(credential)
        second = provider.build_model_auth_headers(credential)
        self.assertEqual(dict(first.values), dict(second.values))

    def test_a_credential_awaiting_login_projects_no_headers(self) -> None:
        """Half a credential is worse than none.

        Projecting an empty token yields a request the server rejects for the wrong
        reason, and the caller then debugs an authentication error rather than the
        interactive login it actually needs.
        """
        provider = self.make_provider()
        credential = self._resolve(provider, _request(provider_route="vendor-login"))
        if not credential.state.requires_login:
            self.skipTest("this backend has no interactive deployment to exercise")
        headers = provider.build_model_auth_headers(credential)
        self.assertEqual(dict(headers.values), {})

    def test_an_anonymous_deployment_projects_no_headers(self) -> None:
        provider = self.make_provider()
        credential = self._resolve(provider, _request(provider_route=OPEN_ROUTE))
        headers = provider.build_model_auth_headers(credential)
        self.assertEqual(dict(headers.values), {})

    def test_a_refresh_reports_truthfully_whether_the_credential_changed(self) -> None:
        """``changed`` is what lets a caller invalidate a cached header set.

        A provider that always reports ``changed=False`` on refresh leaves every caller
        holding stale headers; one that always reports ``True`` makes the flag useless
        for the decision it exists to inform. Both directions are asserted, because
        either alone is satisfiable by a constant.
        """
        provider = self.make_provider()
        initial = self._resolve(provider, _request())
        if initial.is_anonymous:
            self.skipTest("anonymous deployment; refresh carries no token to change")

        unchanged = self._resolve(
            provider,
            _request(reason=RemoteAuthReason.REFRESH, current_token=initial.state.token),
        )
        self.assertFalse(unchanged.state.changed)

        rotated = self._resolve(
            provider,
            _request(reason=RemoteAuthReason.REFRESH, current_token="stale-token"),
        )
        self.assertTrue(rotated.state.changed)

    def test_two_tenants_do_not_share_a_credential(self) -> None:
        """The isolation boundary, restated where it can actually be broken.

        ``ExecutionIdentity.tenant_id`` is required because it *is* the boundary. A
        credential resolver that ignores it hands tenant B a token billed to tenant A,
        and every record either tenant emits stays internally consistent while it
        happens.
        """
        provider = self.make_provider()
        a = self._resolve(provider, _request(tenant_id="tenant-a"))
        b = self._resolve(provider, _request(tenant_id="tenant-b"))
        if a.is_anonymous:
            self.skipTest("anonymous deployment; there is no credential to separate")
        self.assertNotEqual(a.state.token, b.state.token)

    def test_the_same_tenant_gets_the_same_credential(self) -> None:
        """The other half, without which the separation above is trivially satisfiable.

        A provider returning a fresh random token per call passes tenant separation and
        is useless. Both directions or neither.
        """
        provider = self.make_provider()
        first = self._resolve(provider, _request(tenant_id="tenant-a"))
        second = self._resolve(provider, _request(tenant_id="tenant-a"))
        self.assertEqual(first.state.token, second.state.token)


class ReferenceModelCredentialsAdapter:
    """A compliant credentials provider, and the base every red case narrows.

    Implements the core selection operations as ``NotImplementedError`` stubs: the
    extension Protocol inherits from the core one, so an adapter that did not expose
    them would fail the structural check for a reason unrelated to credentials.
    """

    #: Deployments whose credential story differs, so the fixture has something to
    #: discriminate against rather than one uniform answer.
    _ANONYMOUS = frozenset({OPEN_ROUTE})
    _INTERACTIVE = frozenset({"vendor-login"})

    def configured_candidates(self, scope: Any) -> Any:
        raise NotImplementedError

    def catalog(self, query: Any) -> Any:
        raise NotImplementedError

    def resolve_model(self, selector: Any, scope: Any) -> Any:
        raise NotImplementedError

    def select_model(self, request: Any) -> Any:
        raise NotImplementedError

    def _route(self, request: ms.ModelAuthRequest) -> str:
        """The deployment actually selected. Classification reads this."""
        return request.selected.target.provider_route

    def _endpoint_id(self, request: ms.ModelAuthRequest) -> str:
        """What the returned target claims to be for.

        Separate from :meth:`_route` so a red case can misreport the binding without
        also changing which credential story applies -- otherwise "returns the wrong
        deployment" and "misclassifies the deployment" are one indivisible stub, and a
        failing obligation stops being evidence about either.
        """
        return self._route(request)

    def _token(self, request: ms.ModelAuthRequest) -> str:
        # Derived from the tenant, so it is stable per tenant and different across
        # tenants without the fixture needing a credential store.
        return f"token-{request.scope.tenant_id}-{self._route(request)}"

    async def resolve_model_auth(self, request: ms.ModelAuthRequest) -> ms.ModelCredential:
        route = self._route(request)
        endpoint_id = self._endpoint_id(request)

        if route in self._ANONYMOUS:
            return ms.ModelCredential(
                target=RemoteAuthTarget(endpoint_id=endpoint_id),
                state=RemoteAuthState(credential_checked=True),
            )

        if route in self._INTERACTIVE:
            return ms.ModelCredential(
                target=RemoteAuthTarget(endpoint_id=endpoint_id, auth_type=BEARER),
                state=RemoteAuthState(
                    requires_login=True,
                    login_url=f"https://login.example/{endpoint_id}",
                    credential_checked=True,
                ),
            )

        token = self._token(request)
        changed = (
            request.reason is RemoteAuthReason.REFRESH
            and request.current_token != token
        )
        return ms.ModelCredential(
            target=RemoteAuthTarget(endpoint_id=endpoint_id, auth_type=BEARER),
            state=RemoteAuthState(token=token, changed=changed, credential_checked=True),
        )

    def build_model_auth_headers(self, credential: ms.ModelCredential) -> RemoteAuthHeaders:
        if credential.is_anonymous or credential.state.requires_login:
            return RemoteAuthHeaders()
        return RemoteAuthHeaders(values={"Authorization": f"Bearer {credential.state.token}"})


class CompliantModelCredentialsCase(ModelCredentialsConformance, unittest.TestCase):
    def make_provider(self) -> Any:
        return ReferenceModelCredentialsAdapter()


class ModelCredentialsBindingTests(unittest.TestCase):
    """Structural claims the package makes about this extension."""

    def test_the_extension_is_not_satisfied_by_a_core_only_adapter(self) -> None:
        """Otherwise declaring the extension would carry no information."""

        class _CoreOnly:
            def configured_candidates(self, scope: Any) -> Any: ...
            def catalog(self, query: Any) -> Any: ...
            def resolve_model(self, selector: Any, scope: Any) -> Any: ...
            def select_model(self, request: Any) -> Any: ...

        self.assertIsInstance(_CoreOnly(), ms.ModelSelectionProvider)
        self.assertNotIsInstance(_CoreOnly(), ms.ModelCredentialsProvider)

    def test_the_extension_implies_the_core(self) -> None:
        self.assertIsInstance(
            ReferenceModelCredentialsAdapter(), ms.ModelSelectionProvider
        )

    def test_the_registry_and_the_protocol_agree(self) -> None:
        """A descriptor advertising the credential operations reports the extension."""
        from harness_sdk.common.dimensions import Dimension
        from harness_sdk.common.resolution import (
            HarnessReference,
            InterfaceVersion,
            PluginDescriptor,
        )

        descriptor = PluginDescriptor(
            plugin_id="core-and-credentials",
            harness=HarnessReference(name="reference", version="1"),
            dimension=Dimension.MODEL_SELECTION,
            interface_version=InterfaceVersion(1, 0),
            supported_operations=frozenset(
                {
                    "configured_candidates",
                    "catalog",
                    "resolve_model",
                    "select_model",
                    "resolve_model_auth",
                    "build_model_auth_headers",
                }
            ),
        )
        self.assertEqual(descriptor.extensions, frozenset({"credentials"}))

    def test_the_vocabulary_is_the_shared_one(self) -> None:
        """Not a style point. If this dimension defined its own auth records, a host
        wiring one credential store to both dimensions would need a converter, and the
        promotion that put these in ``common.remote`` would have achieved nothing."""
        from harness_sdk.common import remote
        from harness_sdk.federation import tool_ecosystem

        for name in (
            "RemoteAuthTarget",
            "RemoteAuthState",
            "RemoteAuthHeaders",
            "RemoteAuthReason",
        ):
            with self.subTest(name=name):
                self.assertIs(
                    getattr(tool_ecosystem, name),
                    getattr(remote, name),
                    f"{name} must be the shared record, not a per-dimension copy",
                )

    def test_a_credential_error_is_distinct_from_no_eligible_model(self) -> None:
        """Collapsing them tells a caller to pick another model when the right response
        is to fix a credential."""
        self.assertTrue(issubclass(ms.ModelCredentialError, ms.ModelSelectionError))
        self.assertFalse(issubclass(ms.ModelCredentialError, ms.NoEligibleModelError))


class ModelCredentialsDiscriminationTests(unittest.TestCase):
    """Convention 4: prove the fixture rejects each violation, one at a time."""

    def _failures(self, factory: Any) -> set[str]:
        class _Case(ModelCredentialsConformance, unittest.TestCase):
            def make_provider(self) -> Any:
                return factory()

        result = run_conformance_case(_Case)
        return {
            test.id().rsplit(".", 1)[-1].split(" ", 1)[0]
            for test, _ in (*result.failures, *result.errors)
        }

    def test_the_reference_adapter_passes_everything(self) -> None:
        self.assertEqual(self._failures(ReferenceModelCredentialsAdapter), set())

    def test_crossing_tenants_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_model_credentials import IgnoresTenant

        self.assertIn(
            "test_two_tenants_do_not_share_a_credential", self._failures(IgnoresTenant)
        )

    def test_a_credential_for_another_deployment_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_model_credentials import (
            CredentialsTheWrongDeployment,
        )

        self.assertIn(
            "test_the_credential_names_the_deployment_that_was_selected",
            self._failures(CredentialsTheWrongDeployment),
        )

    def test_a_leaked_header_on_a_pending_login_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_model_credentials import (
            ProjectsAnEmptyToken,
        )

        self.assertIn(
            "test_a_credential_awaiting_login_projects_no_headers",
            self._failures(ProjectsAnEmptyToken),
        )

    def test_an_impure_projection_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_model_credentials import (
            RefreshesWhileProjecting,
        )

        self.assertIn("test_projection_is_pure", self._failures(RefreshesWhileProjecting))

    def test_a_silent_anonymous_answer_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_model_credentials import (
            RaisesInsteadOfSayingNone,
        )

        self.assertIn(
            "test_a_deployment_needing_no_credential_says_so",
            self._failures(RaisesInsteadOfSayingNone),
        )

    def test_a_constant_changed_flag_is_caught(self) -> None:
        from harness_sdk.conformance.noncompliant_model_credentials import (
            NeverReportsAChange,
        )

        self.assertIn(
            "test_a_refresh_reports_truthfully_whether_the_credential_changed",
            self._failures(NeverReportsAChange),
        )

    def test_every_red_case_fails_exactly_what_it_declares(self) -> None:
        """Each red case pins its own blast radius, and must hit it exactly.

        Not a count. One violation can legitimately breach two obligations -- an
        adapter that hides an anonymous deployment breaks both "says so" and "projects
        no headers", because the second is only reachable through the first. Asserting
        ``== 1`` would have forced those to be merged into one coarser test, which is
        the wrong direction.

        Declaring the set instead means a change in what the fixture catches shows up
        here as a diff, rather than passing quietly because the count happened to hold.
        """
        from harness_sdk.conformance import noncompliant_model_credentials as red

        for name in red.__all__:
            with self.subTest(red_case=name):
                case = getattr(red, name)
                declared = case.violates
                self.assertTrue(declared, f"{name} declares no violated obligation")
                self.assertEqual(
                    self._failures(case),
                    set(declared),
                    f"{name}'s blast radius changed",
                )


if __name__ == "__main__":
    unittest.main()
