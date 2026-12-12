import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Any, TypedDict

from fastapi import HTTPException
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from hybrid_rag.ai import AzureModel
from hybrid_rag.config import Settings
from hybrid_rag.database import PostgresRepository
from hybrid_rag.models import Principal, RoutePlan, ScopeGrant


class WorkflowState(TypedDict, total=False):
    request_id: str
    question: str
    principal: dict[str, Any]
    grants: list[dict[str, Any]]
    plan: dict[str, Any]
    facilities: list[dict[str, Any]]
    facility_ids: list[str]
    facts: list[dict[str, Any]]
    documents: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    derived_metrics: list[dict[str, Any]]
    draft_answer: str
    clarification: str
    review: dict[str, Any]
    final_answer: str


class GraphRuntime:
    def __init__(self, repository: PostgresRepository, settings: Settings):
        self.repository = repository
        self.settings = settings
        self.model = AzureModel(settings)
        self._checkpoint_context: AbstractContextManager[Any] | None = None
        self.graph: Any = None

    def start(self) -> None:
        self._checkpoint_context = PostgresSaver.from_conn_string(self.settings.database_url)
        checkpointer = self._checkpoint_context.__enter__()
        checkpointer.setup()
        self.graph = create_workflow(self.repository, self.model, checkpointer)

    def close(self) -> None:
        if self._checkpoint_context:
            self._checkpoint_context.__exit__(None, None, None)
            self._checkpoint_context = None

    def invoke(self, state: dict[str, Any]) -> dict[str, Any]:
        return self.graph.invoke(state, config={"configurable": {"thread_id": state["request_id"]}})

    def state(self, request_id: str) -> dict[str, Any]:
        snapshot = self.graph.get_state({"configurable": {"thread_id": request_id}})
        return dict(snapshot.values or {})

    def resume(self, request_id: str, decision: dict[str, Any]) -> dict[str, Any]:
        return self.graph.invoke(
            Command(resume=decision), config={"configurable": {"thread_id": request_id}}
        )


def _principal(state: WorkflowState) -> Principal:
    return Principal.model_validate(state["principal"])


def _grants(state: WorkflowState) -> list[ScopeGrant]:
    return [ScopeGrant.model_validate(grant) for grant in state.get("grants", [])]


def _has_data_scope(
    grants: list[ScopeGrant], data_class: str, facility_id: str, portfolio_id: str | None
) -> bool:
    return any(
        data_class in grant.data_classes
        and (
            (grant.scope_type == "facility" and grant.scope_id == facility_id)
            or (grant.scope_type == "portfolio" and portfolio_id is not None and grant.scope_id == portfolio_id)
        )
        for grant in grants
    )


def derive_leverage_comparison(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    covenants: list[tuple[float, dict[str, Any]]] = []
    reported_values: list[tuple[float, dict[str, Any]]] = []
    for document in documents:
        text = str(document.get("content", ""))
        lower = text.casefold()
        covenant_match = re.search(
            r"maximum(?:\s+total)?\s+leverage(?:\s+ratio)?\s+(?:shall\s+not\s+exceed|of|is|:)?\s*(\d+(?:\.\d+)?)\s*x?",
            lower,
        )
        reported_match = re.search(
            r"(?:reported|report(?:s|ed)?)\s+(?:a\s+)?(?:total\s+)?leverage\s+ratio\s+(?:of|is)?\s*(\d+(?:\.\d+)?)\s*x?",
            lower,
        )
        doc_type = str(document.get("document_type", ""))
        if covenant_match and (
            doc_type == "credit_agreement"
            or "agreement" in str(document.get("file_name", "")).casefold()
            or "covenant" in lower
        ):
            covenants.append((float(covenant_match.group(1)), document))
        if reported_match and (
            doc_type == "borrower_financials"
            or "financial" in str(document.get("file_name", "")).casefold()
            or "financial" in lower
            or "reported" in lower
        ):
            reported_values.append((float(reported_match.group(1)), document))

    def source_list(values: list[tuple[float, dict[str, Any]]]) -> str:
        return ", ".join(
            f"[DOC:{document.get('document_id', 'unknown')}:{document.get('location', 'unknown location')}]"
            for _, document in values
        )

    missing: list[str] = []
    if not covenants:
        missing.append("a maximum leverage covenant")
    if not reported_values:
        missing.append("a latest reported leverage ratio")
    if missing:
        return [{
            "status": "missing_evidence",
            "text": f"Leverage comparison unavailable: missing {' and '.join(missing)} in the authorized documents.",
        }]

    covenant_values = {value for value, _ in covenants}
    leverage_values = {value for value, _ in reported_values}
    if len(covenant_values) > 1 or len(leverage_values) > 1:
        conflicts: list[str] = []
        if len(covenant_values) > 1:
            conflicts.append(
                "covenant values " + ", ".join(f"{value:.2f}x" for value in sorted(covenant_values))
                + f" from {source_list(covenants)}"
            )
        if len(leverage_values) > 1:
            conflicts.append(
                "reported leverage values " + ", ".join(f"{value:.2f}x" for value in sorted(leverage_values))
                + f" from {source_list(reported_values)}"
            )
        return [{
            "status": "conflicting_evidence",
            "text": "Leverage comparison unavailable because authorized documents contain conflicting "
            + "; ".join(conflicts)
            + ".",
        }]

    maximum, covenant_document = covenants[0]
    actual, financial_document = reported_values[0]
    headroom = maximum - actual
    relationship = "within" if headroom >= 0 else "above"
    text = (
        f"Deterministic comparison: reported leverage {actual:.2f}x is {relationship} the "
        f"maximum covenant of {maximum:.2f}x, with {abs(headroom):.2f}x "
        f"{'headroom' if headroom >= 0 else 'excess'}. "
        f"Sources: [DOC:{financial_document['document_id']}:{financial_document['location']}] and "
        f"[DOC:{covenant_document['document_id']}:{covenant_document['location']}]."
    )
    return [{"text": text, "actual": actual, "maximum": maximum, "headroom": headroom}]


def create_workflow(repository: PostgresRepository, model: AzureModel, checkpointer: Any) -> Any:
    def plan_route(state: WorkflowState) -> dict[str, Any]:
        plan = model.route(state["question"])
        if not plan.use_sql and not plan.use_rag:
            plan = RoutePlan(use_sql=True, use_rag=False)
        if plan.use_rag:
            from hybrid_rag.iam import authorize_query

            authorize_query(_principal(state), _grants(state), needs_credit=True)
        return {"plan": plan.model_dump(mode="json")}

    def resolve(state: WorkflowState) -> dict[str, Any]:
        principal = _principal(state)
        grants = _grants(state)
        candidates = repository.resolve_authorized_facilities(principal, grants, state["question"])
        candidates = [
            candidate for candidate in candidates
            if _has_data_scope(
                grants,
                "transaction",
                str(candidate.get("facility_id", "")),
                str(candidate["portfolio_id"]) if candidate.get("portfolio_id") is not None else None,
            )
        ]
        if not candidates:
            return {"clarification": "No accessible facility matched the request. Check the facility name or ask an access administrator to review your grants."}
        if len(candidates) > 1:
            choices = "; ".join(f"{item['borrower']} — {item['facility']}" for item in candidates)
            return {"clarification": f"Please identify one authorized facility: {choices}"}
        facility = candidates[0]
        plan = RoutePlan.model_validate(state["plan"])
        if plan.use_rag and not _has_data_scope(
            grants,
            "credit",
            str(facility["facility_id"]),
            str(facility["portfolio_id"]) if facility.get("portfolio_id") is not None else None,
        ):
            raise HTTPException(status_code=403, detail="Credit-document access is not granted for this facility")
        return {"facilities": candidates, "facility_ids": [facility["facility_id"]]}

    def retrieve(state: WorkflowState) -> dict[str, Any]:
        plan = RoutePlan.model_validate(state["plan"])
        principal = _principal(state)
        grants = _grants(state)
        facility_ids = state.get("facility_ids", [])
        selected_facilities = {
            str(facility["facility_id"]): (
                str(facility["portfolio_id"]) if facility.get("portfolio_id") is not None else None
            )
            for facility in state.get("facilities", [])
        }

        def fetch_sql() -> list[dict[str, Any]]:
            if not plan.use_sql:
                return []
            rows = repository.list_facility_facts(principal, grants, state["question"])
            return [
                row for row in rows
                if str(row.get("facility_id", "")) in facility_ids
                and _has_data_scope(
                    grants,
                    "transaction",
                    str(row.get("facility_id", "")),
                    str(row["portfolio_id"]) if row.get("portfolio_id") is not None else selected_facilities.get(str(row.get("facility_id", ""))),
                )
            ]

        def fetch_docs() -> list[dict[str, Any]]:
            if not plan.use_rag:
                return []
            embedding = model.embed(state["question"])
            documents = repository.search_document_chunks(grants, facility_ids, embedding, state["question"])
            return [
                document for document in documents
                if document.get("data_class") == "credit"
                and str(document.get("facility_id", "")) in facility_ids
                and _has_data_scope(
                    grants,
                    "credit",
                    str(document.get("facility_id", "")),
                    str(document["portfolio_id"]) if document.get("portfolio_id") is not None else selected_facilities.get(str(document.get("facility_id", ""))),
                )
            ]

        with ThreadPoolExecutor(max_workers=2) as pool:
            sql_job = pool.submit(fetch_sql)
            doc_job = pool.submit(fetch_docs)
            facts = sql_job.result()
            documents = doc_job.result()
        citations: list[dict[str, Any]] = []
        for fact in facts:
            cited_fields = [
                field for field in fact
                if field not in {"facility_id", "facility", "borrower", "portfolio_id"}
            ]
            citations.append({
                "type": "transaction",
                "facility_id": fact["facility_id"],
                "fields": cited_fields,
                "source": "PostgreSQL facility record",
            })
        for document in documents:
            citations.append({
                "type": "document", "document_id": document["document_id"],
                "file_name": document["file_name"], "location": document["location"],
            })
        return {"facts": facts, "documents": documents, "citations": citations}

    def synthesize(state: WorkflowState) -> dict[str, Any]:
        metrics = derive_leverage_comparison(state.get("documents", []))
        answer = model.answer(
            state["question"], state.get("facts", []), state.get("documents", []), metrics
        )
        return {"draft_answer": answer, "derived_metrics": metrics}

    def request_review(state: WorkflowState) -> dict[str, Any]:
        decision = interrupt({
            "request_id": state["request_id"],
            "question": state["question"],
            "draft_answer": state["draft_answer"],
            "citations": state.get("citations", []),
            "facility_ids": state.get("facility_ids", []),
            "requester_oid": _principal(state).object_id,
        })
        return {"review": decision}

    def finalize(state: WorkflowState) -> dict[str, Any]:
        decision = state.get("review", {})
        action = decision.get("decision")
        if action == "approve":
            return {"final_answer": state["draft_answer"]}
        if action == "edit":
            return {"final_answer": decision.get("edited_answer", "")}
        return {"final_answer": ""}

    builder = StateGraph(WorkflowState)
    builder.add_node("plan_route", plan_route)
    builder.add_node("resolve_facility", resolve)
    builder.add_node("retrieve", retrieve)
    builder.add_node("synthesize", synthesize)
    builder.add_node("human_review", request_review)
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "plan_route")
    builder.add_edge("plan_route", "resolve_facility")
    builder.add_conditional_edges(
        "resolve_facility",
        lambda state: "clarification" if state.get("clarification") else "retrieve",
        {"clarification": END, "retrieve": "retrieve"},
    )
    builder.add_edge("retrieve", "synthesize")
    builder.add_edge("synthesize", "human_review")
    builder.add_edge("human_review", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)
