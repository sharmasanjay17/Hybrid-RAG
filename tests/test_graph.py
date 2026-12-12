from typing import Any

import pytest
from fastapi import HTTPException
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from hybrid_rag.ai import AzureModel
from hybrid_rag.config import Settings
from hybrid_rag.graph import create_workflow, derive_leverage_comparison
from hybrid_rag.models import Principal, RoutePlan, ScopeGrant

FACILITY_ID = "20000000-0000-0000-0000-000000000001"
OTHER_FACILITY_ID = "20000000-0000-0000-0000-000000000002"


class FakeRepository:
    def __init__(
        self,
        facilities: list[dict[str, Any]] | None = None,
        facts: list[dict[str, Any]] | None = None,
        documents: list[dict[str, Any]] | None = None,
    ) -> None:
        self.facilities = facilities if facilities is not None else [
            {"facility_id": FACILITY_ID, "borrower": "Acme Industrial Holdings", "facility": "Term Loan B", "portfolio_id": "p1"}
        ]
        self.facts = facts if facts is not None else [{
            "facility_id": FACILITY_ID, "borrower": "Acme Industrial Holdings", "facility": "Term Loan B",
            "portfolio_id": "p1", "commitment_amount": 100000000, "drawn_amount": 62500000,
            "undrawn_amount": 37500000, "maturity_date": "2029-06-30",
        }]
        self.documents = documents if documents is not None else [
            {"document_id": "agreement-1", "file_name": "credit-agreement.txt", "facility_id": FACILITY_ID,
             "portfolio_id": "p1", "data_class": "credit", "document_type": "credit_agreement",
             "content": "Maximum total leverage ratio shall not exceed 4.00x.", "location": "page 42"},
            {"document_id": "financials-1", "file_name": "financials.txt", "facility_id": FACILITY_ID,
             "portfolio_id": "p1", "data_class": "credit", "document_type": "borrower_financials",
             "content": "Borrower financials report a total leverage ratio of 3.25x.", "location": "sheet Metrics, row 12"},
        ]
        self.sql_calls = 0
        self.document_calls = 0

    def resolve_authorized_facilities(self, principal: Principal, grants: list[ScopeGrant], question: str) -> list[dict[str, Any]]:
        return self.facilities

    def list_facility_facts(self, principal: Principal, grants: list[ScopeGrant], question: str) -> list[dict[str, Any]]:
        self.sql_calls += 1
        return self.facts

    def search_document_chunks(self, grants: list[ScopeGrant], facility_ids: list[str], query_embedding: list[float] | None,
                               query_text: str, limit: int = 6) -> list[dict[str, Any]]:
        self.document_calls += 1
        return self.documents


class FakeModel(AzureModel):
    def __init__(self, route_plan: RoutePlan | None = None) -> None:
        super().__init__(Settings())
        self.route_plan = route_plan or RoutePlan(use_sql=True, use_rag=True)
        self.received_facts: list[dict[str, Any]] = []
        self.received_documents: list[dict[str, Any]] = []
        self.received_metrics: list[dict[str, Any]] = []

    def route(self, question: str) -> RoutePlan:
        return self.route_plan

    def embed(self, text: str) -> list[float] | None:
        return None

    def answer(self, question: str, facts: list[dict[str, Any]], documents: list[dict[str, Any]],
               derived_metrics: list[dict[str, Any]] | None = None) -> str:
        self.received_facts = facts
        self.received_documents = documents
        self.received_metrics = derived_metrics or []
        citations = [f"[SQL:{fact['facility_id']}]" for fact in facts]
        citations.extend(f"[DOC:{doc['document_id']}:{doc['location']}]" for doc in documents)
        return "Draft with evidence " + " ".join(citations)


def initial_state(user: Principal | None = None) -> dict[str, Any]:
    principal = user or Principal(tenant_id="t1", object_id="requester", roles=frozenset({"loan_officer"}))
    grants = [ScopeGrant(id="g1", scope_type="facility", scope_id=FACILITY_ID,
                         data_classes=frozenset({"transaction", "credit"}))]
    return {
        "request_id": "request-1",
        "question": "For Acme Industrial Holdings Term Loan B, what is exposure and leverage covenant?",
        "principal": principal.model_dump(mode="json"),
        "grants": [grant.model_dump(mode="json") for grant in grants],
    }


def test_graph_pauses_for_review_and_resumes_after_approval() -> None:
    repository = FakeRepository()
    model = FakeModel()
    graph = create_workflow(repository, model, InMemorySaver())
    state = initial_state()
    config = {"configurable": {"thread_id": state["request_id"]}}
    graph.invoke(state, config=config)
    paused = graph.get_state(config)
    assert paused.values["draft_answer"].startswith("Draft")
    assert paused.values["derived_metrics"][0]["headroom"] == pytest.approx(0.75)
    assert "[SQL:" in paused.values["draft_answer"]
    assert "[DOC:agreement-1:page 42]" in paused.values["draft_answer"]
    assert "[DOC:financials-1:sheet Metrics, row 12]" in paused.values["draft_answer"]
    assert paused.values["citations"][0]["type"] == "transaction"
    assert paused.values["citations"][0]["fields"]
    assert paused.next == ("human_review",)

    final = graph.invoke(Command(resume={"decision": "approve"}), config=config)
    assert final["final_answer"].startswith("Draft")


def test_operations_route_cannot_fetch_credit_evidence() -> None:
    graph = create_workflow(FakeRepository(), FakeModel(), InMemorySaver())
    operations = Principal(tenant_id="t1", object_id="ops", roles=frozenset({"operations_specialist"}))
    state = initial_state(operations)
    state["grants"] = [ScopeGrant(
        id="ops-grant", scope_type="facility", scope_id=FACILITY_ID,
        data_classes=frozenset({"transaction", "operational"}),
    ).model_dump(mode="json")]
    with pytest.raises(HTTPException) as denied:
        graph.invoke(state, config={"configurable": {"thread_id": state["request_id"]}})
    assert denied.value.status_code == 403


def test_leverage_headroom_is_calculated_from_cited_documents() -> None:
    documents = FakeRepository().search_document_chunks([], [], None, "leverage")
    metrics = derive_leverage_comparison(documents)
    assert metrics[0]["actual"] == pytest.approx(3.25)
    assert metrics[0]["maximum"] == pytest.approx(4.0)
    assert metrics[0]["headroom"] == pytest.approx(0.75)
    assert "page 42" in metrics[0]["text"]


@pytest.mark.parametrize(
    ("plan", "expected_sql_calls", "expected_document_calls"),
    [
        (RoutePlan(use_sql=True, use_rag=False), 1, 0),
        (RoutePlan(use_sql=False, use_rag=True), 0, 1),
        (RoutePlan(use_sql=True, use_rag=True), 1, 1),
    ],
)
def test_sql_document_and_hybrid_routes(
    plan: RoutePlan, expected_sql_calls: int, expected_document_calls: int
) -> None:
    repository = FakeRepository()
    model = FakeModel(plan)
    state = initial_state()
    if not plan.use_rag:
        state["grants"] = [ScopeGrant(
            id="transaction-only", scope_type="facility", scope_id=FACILITY_ID,
            data_classes=frozenset({"transaction"}),
        ).model_dump(mode="json")]
    graph = create_workflow(repository, model, InMemorySaver())
    graph.invoke(state, config={"configurable": {"thread_id": state["request_id"]}})
    assert repository.sql_calls == expected_sql_calls
    assert repository.document_calls == expected_document_calls
    assert bool(model.received_facts) == bool(expected_sql_calls)
    assert bool(model.received_documents) == bool(expected_document_calls)


def test_ambiguous_facilities_pause_for_clarification_without_retrieval() -> None:
    facilities = [
        {"facility_id": FACILITY_ID, "borrower": "Acme Industrial Holdings", "facility": "Term Loan B", "portfolio_id": "p1"},
        {"facility_id": OTHER_FACILITY_ID, "borrower": "Acme Industrial Holdings", "facility": "Revolver", "portfolio_id": "p1"},
    ]
    repository = FakeRepository(facilities=facilities)
    state = initial_state()
    state["grants"] = [
        ScopeGrant(id="g1", scope_type="facility", scope_id=facility_id,
                   data_classes=frozenset({"transaction", "credit"})).model_dump(mode="json")
        for facility_id in (FACILITY_ID, OTHER_FACILITY_ID)
    ]
    graph = create_workflow(repository, FakeModel(), InMemorySaver())
    result = graph.invoke(state, config={"configurable": {"thread_id": state["request_id"]}})
    assert "Please identify one authorized facility" in result["clarification"]
    assert repository.sql_calls == 0
    assert repository.document_calls == 0


def test_repository_results_are_rechecked_before_they_reach_the_model() -> None:
    facts = FakeRepository().facts + [{
        "facility_id": OTHER_FACILITY_ID, "borrower": "Unauthorized Borrower", "facility": "Secret Loan",
        "commitment_amount": 999,
    }]
    documents = FakeRepository().documents + [
        {"document_id": "outside-scope", "file_name": "secret.txt", "facility_id": OTHER_FACILITY_ID,
         "portfolio_id": "p2", "data_class": "credit", "document_type": "borrower_financials",
         "content": "Confidential ratio 99x", "location": "page 1"},
        {"document_id": "wrong-class", "file_name": "operations.txt", "facility_id": FACILITY_ID,
         "portfolio_id": "p1", "data_class": "operational", "document_type": "regulatory",
         "content": "Not credit evidence", "location": "page 2"},
    ]
    repository = FakeRepository(facts=facts, documents=documents)
    model = FakeModel()
    state = initial_state()
    graph = create_workflow(repository, model, InMemorySaver())
    graph.invoke(state, config={"configurable": {"thread_id": state["request_id"]}})
    assert all(fact["facility_id"] == FACILITY_ID for fact in model.received_facts)
    assert all(doc["facility_id"] == FACILITY_ID and doc["data_class"] == "credit" for doc in model.received_documents)
    assert "outside-scope" not in repr(model.received_documents)
    assert "wrong-class" not in repr(model.received_documents)


def test_credit_grant_must_match_the_resolved_facility() -> None:
    state = initial_state()
    state["grants"] = [
        ScopeGrant(id="transaction", scope_type="facility", scope_id=FACILITY_ID,
                   data_classes=frozenset({"transaction"})).model_dump(mode="json"),
        ScopeGrant(id="other-credit", scope_type="facility", scope_id=OTHER_FACILITY_ID,
                   data_classes=frozenset({"credit"})).model_dump(mode="json"),
    ]
    graph = create_workflow(FakeRepository(), FakeModel(), InMemorySaver())
    with pytest.raises(HTTPException) as denied:
        graph.invoke(state, config={"configurable": {"thread_id": state["request_id"]}})
    assert denied.value.status_code == 403


@pytest.mark.parametrize(
    ("decision", "expected_answer"),
    [({"decision": "edit", "edited_answer": "Reviewed and corrected."}, "Reviewed and corrected."),
     ({"decision": "reject"}, "")],
)
def test_reviewer_can_edit_or_reject_a_paused_draft(
    decision: dict[str, str], expected_answer: str
) -> None:
    graph = create_workflow(FakeRepository(), FakeModel(), InMemorySaver())
    state = initial_state()
    config = {"configurable": {"thread_id": state["request_id"]}}
    graph.invoke(state, config=config)
    result = graph.invoke(Command(resume=decision), config=config)
    assert result["final_answer"] == expected_answer


def test_leverage_comparison_is_unavailable_for_missing_or_conflicting_evidence() -> None:
    missing = derive_leverage_comparison([
        {"document_id": "agreement-1", "document_type": "credit_agreement", "file_name": "agreement.txt",
         "content": "Maximum total leverage ratio is 4.00x", "location": "page 1"},
    ])
    assert missing[0]["status"] == "missing_evidence"
    assert "unavailable" in missing[0]["text"]

    conflicting = derive_leverage_comparison([
        {"document_id": "agreement-1", "document_type": "credit_agreement", "file_name": "agreement.txt",
         "content": "Maximum total leverage ratio is 4.00x", "location": "page 1"},
        {"document_id": "agreement-2", "document_type": "credit_agreement", "file_name": "amendment.txt",
         "content": "Maximum total leverage ratio is 3.50x", "location": "page 3"},
        {"document_id": "financials-1", "document_type": "borrower_financials", "file_name": "financials.txt",
         "content": "Reported total leverage ratio is 3.25x", "location": "sheet Metrics, row 12"},
    ])
    assert conflicting[0]["status"] == "conflicting_evidence"
    assert "unavailable" in conflicting[0]["text"]
    assert "agreement-1" in conflicting[0]["text"]
