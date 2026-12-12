import os
from typing import Any
from uuid import uuid4

import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from hybrid_rag.ai import AzureModel
from hybrid_rag.config import Settings
from hybrid_rag.database import PostgresRepository
from hybrid_rag.graph import create_workflow
from hybrid_rag.models import Principal, RoutePlan, ScopeGrant

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_PG_INTEGRATION") != "1", reason="PostgreSQL integration tests run in CI or with RUN_PG_INTEGRATION=1"
)


def test_transaction_queries_are_limited_to_granted_facility() -> None:
    repository = PostgresRepository(Settings())
    officer = Principal(tenant_id="local-demo", object_id="demo-loan-officer", roles=frozenset({"loan_officer"}))
    grants = repository.get_grants(officer)
    facts = repository.list_facility_facts(officer, grants, "Acme Industrial Holdings Term Loan B OR 1=1")
    assert len(facts) == 1
    assert facts[0]["facility"] == "Term Loan B"
    assert facts[0]["undrawn_amount"] == 37500000


def test_operations_view_excludes_credit_amounts_and_docs() -> None:
    repository = PostgresRepository(Settings())
    operations = Principal(
        tenant_id="local-demo", object_id="demo-operations-specialist",
        roles=frozenset({"operations_specialist"}),
    )
    grants = repository.get_grants(operations)
    facts = repository.list_facility_facts(operations, grants, "Acme Industrial Holdings Term Loan B")
    assert len(facts) == 1
    assert "servicing_status" in facts[0]
    assert "commitment_amount" not in facts[0]
    chunks = repository.search_document_chunks(grants, [facts[0]["facility_id"]], None, "Acme leverage")
    assert chunks == []


def test_langgraph_review_checkpoint_resumes_with_a_new_postgres_saver() -> None:
    class FakeRepository:
        def resolve_authorized_facilities(self, principal: Principal, grants: list[ScopeGrant], question: str) -> list[dict[str, Any]]:
            return [{"facility_id": "facility-test", "borrower": "Acme", "facility": "Term Loan B", "portfolio_id": "p1"}]

        def list_facility_facts(self, principal: Principal, grants: list[ScopeGrant], question: str) -> list[dict[str, Any]]:
            return [{"facility_id": "facility-test", "borrower": "Acme", "facility": "Term Loan B", "commitment_amount": 10}]

        def search_document_chunks(self, grants: list[ScopeGrant], facility_ids: list[str], query_embedding: list[float] | None,
                                   query_text: str, limit: int = 6) -> list[dict[str, Any]]:
            return []

    class FakeModel(AzureModel):
        def __init__(self) -> None:
            super().__init__(Settings())

        def route(self, question: str) -> RoutePlan:
            return RoutePlan(use_sql=True, use_rag=False)

        def embed(self, text: str) -> list[float] | None:
            return None

        def answer(self, question: str, facts: list[dict[str, Any]], documents: list[dict[str, Any]],
                   derived_metrics: list[dict[str, Any]] | None = None) -> str:
            return "Persistent checkpoint draft [SQL:facility-test]."

    request_id = str(uuid4())
    principal = Principal(tenant_id="local-demo", object_id="demo-loan-officer", roles=frozenset({"loan_officer"}))
    grant = ScopeGrant(
        id="integration-grant", scope_type="facility", scope_id="facility-test",
        data_classes=frozenset({"transaction"}),
    )
    state = {
        "request_id": request_id,
        "question": "For Acme Term Loan B, what is the commitment?",
        "principal": principal.model_dump(mode="json"),
        "grants": [grant.model_dump(mode="json")],
    }
    config = {"configurable": {"thread_id": request_id}}
    fake_repository = FakeRepository()
    fake_model = FakeModel()
    settings = Settings()
    with PostgresSaver.from_conn_string(settings.database_url) as saver:
        saver.setup()
        create_workflow(fake_repository, fake_model, saver).invoke(state, config=config)

    with PostgresSaver.from_conn_string(settings.database_url) as saver:
        saver.setup()
        graph = create_workflow(fake_repository, fake_model, saver)
        paused = graph.get_state(config)
        assert paused.values["draft_answer"].startswith("Persistent checkpoint")
        final = graph.invoke(Command(resume={"decision": "approve"}), config=config)
        assert final["final_answer"].startswith("Persistent checkpoint")
