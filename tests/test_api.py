from typing import Any

from fastapi.testclient import TestClient

from hybrid_rag.api import create_app
from hybrid_rag.auth import authenticate_request
from hybrid_rag.config import Settings
from hybrid_rag.models import Principal


class FakeRepository:
    def __init__(self, row: dict[str, Any] | None = None):
        self.row = row
        self.denials: list[tuple[str, str]] = []

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        return self.row

    def record_access_denial(self, actor: Principal, action: str, target: str, reason: str) -> None:
        self.denials.append((action, reason))

    def scope_exists(self, scope_type: str, scope_id: str) -> bool:
        return scope_type == "facility" and scope_id == "facility-a"

    def create_grant(self, actor: Principal, body: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "grant-1", "tenant_id": body["tenant_id"], "user_oid": body["user_oid"],
            "scope_type": body["scope_type"], "scope_id": body["scope_id"],
            "data_classes": body["data_classes"], "active": True,
        }

    def revoke_grant(self, actor: Principal, grant_id: str) -> bool:
        return grant_id == "grant-1"


class FakeRuntime:
    pass


def test_query_endpoint_requires_authentication() -> None:
    settings = Settings(app_env="development", dev_auth_enabled=False)
    app = create_app(settings, repository=FakeRepository(), runtime=FakeRuntime())  # type: ignore[arg-type]
    with TestClient(app) as client:
        response = client.post("/queries", json={"question": "What is the facility maturity?"})
    assert response.status_code == 401


def test_requester_cannot_self_approve() -> None:
    principal = Principal(
        tenant_id="tenant", object_id="requester",
        roles=frozenset({"loan_officer", "answer_reviewer"}),
    )
    repository = FakeRepository({
        "id": "request-1", "tenant_id": "tenant", "requester_oid": "requester", "status": "pending_review"
    })
    app = create_app(Settings(), repository=repository, runtime=FakeRuntime())  # type: ignore[arg-type]
    app.dependency_overrides[authenticate_request] = lambda: principal
    with TestClient(app) as client:
        response = client.post("/reviews/request-1/decision", json={"decision": "approve"})
    assert response.status_code == 403
    assert repository.denials == [("review", "requester cannot self-approve")]


def test_access_admin_can_manage_scoped_grants_but_not_self_grant() -> None:
    admin = Principal(tenant_id="tenant", object_id="admin", roles=frozenset({"access_admin"}))
    repository = FakeRepository()
    app = create_app(Settings(), repository=repository, runtime=FakeRuntime())  # type: ignore[arg-type]
    app.dependency_overrides[authenticate_request] = lambda: admin
    body = {
        "tenant_id": "tenant", "user_oid": "loan-user", "scope_type": "facility",
        "scope_id": "facility-a", "data_classes": ["transaction", "credit"], "reason": "Deal assignment",
    }
    with TestClient(app) as client:
        created = client.post("/iam/grants", json=body)
        revoked = client.delete("/iam/grants/grant-1")
        self_grant = client.post("/iam/grants", json={**body, "user_oid": "admin"})
    assert created.status_code == 201
    assert created.json()["scope_id"] == "facility-a"
    assert revoked.status_code == 204
    assert self_grant.status_code == 403
