from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

import hybrid_rag.auth as auth
from hybrid_rag.config import Settings
from hybrid_rag.iam import authorize_document_ingest, authorize_query, can_access_facilities
from hybrid_rag.models import Principal, ScopeGrant


def _grant(scope: str = "facility", scope_id: str = "facility-a", *classes: str) -> ScopeGrant:
    return ScopeGrant(id="grant-1", scope_type=scope, scope_id=scope_id, data_classes=frozenset(classes))


def test_loan_officer_needs_transaction_and_credit_scope_for_hybrid_query() -> None:
    officer = Principal(tenant_id="tenant", object_id="officer", roles=frozenset({"loan_officer"}))
    with pytest.raises(HTTPException) as missing_credit:
        authorize_query(officer, [_grant("facility", "facility-a", "transaction")], needs_credit=True)
    assert missing_credit.value.status_code == 403

    authorize_query(officer, [_grant("facility", "facility-a", "transaction", "credit")], needs_credit=True)


def test_operations_specialist_cannot_retrieve_credit_documents() -> None:
    operations = Principal(
        tenant_id="tenant", object_id="ops", roles=frozenset({"operations_specialist"})
    )
    grants = [_grant("facility", "facility-a", "transaction", "operational")]
    authorize_query(operations, grants)
    with pytest.raises(HTTPException) as denied:
        authorize_query(operations, grants, needs_credit=True)
    assert denied.value.status_code == 403
    assert "role" in str(denied.value.detail).lower()


def test_access_admin_has_no_deal_data_access_by_default() -> None:
    admin = Principal(tenant_id="tenant", object_id="admin", roles=frozenset({"access_admin"}))
    with pytest.raises(HTTPException) as denied:
        authorize_query(admin, [])
    assert denied.value.status_code == 403


def test_ingestor_needs_role_and_facility_or_portfolio_credit_scope() -> None:
    ingestor = Principal(tenant_id="tenant", object_id="ingestor", roles=frozenset({"knowledge_ingestor"}))
    authorize_document_ingest(
        ingestor,
        [_grant("portfolio", "portfolio-a", "transaction", "credit")],
        "facility-a",
        "portfolio-a",
    )
    with pytest.raises(HTTPException) as denied:
        authorize_document_ingest(ingestor, [], "facility-a", "portfolio-a")
    assert denied.value.status_code == 403


def test_access_filter_requires_a_grant_for_every_facility() -> None:
    officer = Principal(tenant_id="tenant", object_id="officer", roles=frozenset({"loan_officer"}))
    grants = [_grant("facility", "facility-a", "transaction", "credit")]
    assert can_access_facilities(officer, grants, ["facility-a"], {"facility-a": "p1"}, "credit")
    assert not can_access_facilities(
        officer, grants, ["facility-a", "facility-b"], {"facility-a": "p1", "facility-b": "p2"}, "credit"
    )


def test_development_identity_is_only_available_when_explicitly_enabled() -> None:
    scope = {"type": "http", "headers": [(b"x-dev-user", b"demo-loan-officer")], "method": "GET", "path": "/"}
    request = Request(scope)
    disabled = Settings(app_env="development", dev_auth_enabled=False)
    with pytest.raises(HTTPException) as denied:
        auth.authenticate_request(request, None, disabled)
    assert denied.value.status_code == 401
    enabled = Settings(app_env="development", dev_auth_enabled=True)
    user = auth.authenticate_request(request, None, enabled)
    assert user.object_id == enabled.dev_loan_officer_oid
    assert "loan_officer" in user.roles


def test_entra_token_uses_expected_audience_issuer_and_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class KeyClient:
        def __init__(self, url: str):
            seen["jwks"] = url

        def get_signing_key_from_jwt(self, token: str) -> SimpleNamespace:
            return SimpleNamespace(key="test-key")

    def decode(token: str, key: str, **kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {"tid": "tenant-1", "oid": "user-1", "roles": ["loan_officer"]}

    monkeypatch.setattr(auth, "PyJWKClient", KeyClient)
    monkeypatch.setattr(jwt, "decode", decode)
    settings = Settings(entra_tenant_id="tenant-1", entra_api_audience="api://loan-api")
    request = Request({"type": "http", "headers": [], "method": "GET", "path": "/"})
    user = auth.authenticate_request(
        request,
        HTTPAuthorizationCredentials(scheme="Bearer", credentials="signed-test-token"),
        settings,
    )
    assert user.object_id == "user-1"
    assert seen["audience"] == "api://loan-api"
    assert seen["issuer"] == "https://login.microsoftonline.com/tenant-1/v2.0"
    assert seen["algorithms"] == ["RS256"]


def test_entra_token_for_wrong_tenant_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    class KeyClient:
        def __init__(self, url: str):
            pass

        def get_signing_key_from_jwt(self, token: str) -> SimpleNamespace:
            return SimpleNamespace(key="test-key")

    monkeypatch.setattr(auth, "PyJWKClient", KeyClient)
    monkeypatch.setattr(jwt, "decode", lambda *args, **kwargs: {"tid": "other", "oid": "user-1"})
    settings = Settings(entra_tenant_id="tenant-1", entra_api_audience="api://loan-api")
    request = Request({"type": "http", "headers": [], "method": "GET", "path": "/"})
    with pytest.raises(HTTPException) as denied:
        auth.authenticate_request(
            request,
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="signed-test-token"),
            settings,
        )
    assert denied.value.status_code == 401
