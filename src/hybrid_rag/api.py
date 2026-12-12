from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)

from hybrid_rag.auth import CurrentPrincipal, require_any_role
from hybrid_rag.config import Settings, get_settings
from hybrid_rag.database import PostgresRepository
from hybrid_rag.graph import GraphRuntime
from hybrid_rag.iam import (
    QUERY_ROLES,
    authorize_document_ingest,
    authorize_query,
    can_access_facilities,
)
from hybrid_rag.ingestion import ingest_bytes
from hybrid_rag.models import (
    FinalAnswer,
    GrantCreate,
    GrantView,
    QueryAccepted,
    QueryRequest,
    ReviewDecision,
    ReviewItem,
)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def _runtime(request: Request) -> GraphRuntime:
    return request.app.state.runtime


def _repository(request: Request) -> PostgresRepository:
    return request.app.state.repository


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _scope_for_request(
    principal: Any, grants: list[Any], request_state: dict[str, Any], data_class: str
) -> bool:
    facility_ids = request_state.get("facility_ids", [])
    facilities = request_state.get("facilities", [])
    portfolios = {item["facility_id"]: item["portfolio_id"] for item in facilities}
    return can_access_facilities(principal, grants, facility_ids, portfolios, data_class)


def _data_class_for_state(state: dict[str, Any]) -> str:
    if state.get("plan", {}).get("use_rag"):
        return "credit"
    roles = set(state.get("principal", {}).get("roles", []))
    if "operations_specialist" in roles and not roles.intersection({"loan_officer", "portfolio_manager"}):
        return "operational"
    return "transaction"


def create_app(
    settings: Settings | None = None,
    repository: PostgresRepository | None = None,
    runtime: GraphRuntime | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = resolved_settings
        app.state.repository = repository or PostgresRepository(resolved_settings)
        if resolved_settings.app_auto_migrate and repository is None:
            app.state.repository.migrate()
        app.state.runtime = runtime or GraphRuntime(app.state.repository, resolved_settings)
        if runtime is None:
            app.state.runtime.start()
        yield
        if runtime is None:
            app.state.runtime.close()

    app = FastAPI(
        title="Syndicated Loan Hybrid RAG",
        version="0.1.0",
        description="Deal-scoped loan facts and credit-document search with human review.",
        lifespan=lifespan,
        docs_url="/docs" if resolved_settings.app_env == "development" else None,
        redoc_url=None,
    )

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/authenticated", include_in_schema=False)
    def authenticated_health(principal: CurrentPrincipal) -> dict[str, str]:
        require_any_role(principal, "deployment_probe")
        return {"status": "authenticated", "tenant": principal.tenant_id}

    @app.post("/queries", response_model=QueryAccepted, status_code=status.HTTP_202_ACCEPTED)
    def submit_query(
        body: QueryRequest,
        request: Request,
        principal: CurrentPrincipal,
        repo: Annotated[PostgresRepository, Depends(_repository)],
        graph: Annotated[GraphRuntime, Depends(_runtime)],
    ) -> QueryAccepted:
        grants = repo.get_grants(principal)
        try:
            require_any_role(principal, *QUERY_ROLES)
            authorize_query(principal, grants, needs_credit=False)
        except HTTPException as exc:
            repo.record_access_denial(principal, "query", "unresolved", exc.detail)
            raise

        request_id = str(uuid4())
        repo.create_request(request_id, principal, body.question)
        initial = {
            "request_id": request_id,
            "question": body.question,
            "principal": principal.model_dump(mode="json"),
            "grants": [grant.model_dump(mode="json") for grant in grants],
        }
        try:
            graph.invoke(initial)
        except HTTPException as exc:
            repo.update_request(request_id, "denied")
            repo.record_access_denial(principal, "query", request_id, exc.detail)
            raise
        except Exception:
            repo.update_request(request_id, "failed")
            raise
        state = graph.state(request_id)
        if state.get("clarification"):
            repo.save_clarification(request_id, state["clarification"])
            return QueryAccepted(
                request_id=request_id,
                status="needs_clarification",
                message=state["clarification"],
            )
        repo.update_request(
            request_id,
            "pending_review",
            state.get("facility_ids", []),
            state.get("citations", []),
        )
        repo.audit_event(
            principal, "access.allowed.query", request_id,
            {"facility_ids": state.get("facility_ids", []), "citation_count": len(state.get("citations", []))},
        )
        return QueryAccepted(
            request_id=request_id,
            status="pending_review",
            message="The answer is waiting for an authorized reviewer.",
        )

    @app.get("/reviews/pending", response_model=list[ReviewItem])
    def pending_reviews(
        request: Request,
        principal: CurrentPrincipal,
        repo: Annotated[PostgresRepository, Depends(_repository)],
        graph: Annotated[GraphRuntime, Depends(_runtime)],
    ) -> list[ReviewItem]:
        require_any_role(principal, "answer_reviewer")
        grants = repo.get_grants(principal)
        result: list[ReviewItem] = []
        for row in repo.pending_requests():
            if row["tenant_id"] != principal.tenant_id or row["requester_oid"] == principal.object_id:
                continue
            state = graph.state(row["id"])
            if not state or state.get("request_id") != row["id"]:
                continue
            if not _scope_for_request(principal, grants, state, _data_class_for_state(state)):
                continue
            result.append(
                ReviewItem(
                    request_id=row["id"],
                    question=row["question"],
                    draft_answer=state.get("draft_answer", ""),
                    citations=state.get("citations", []),
                    source_user=row["requester_oid"],
                    facility_ids=state.get("facility_ids", []),
                    status=row["status"],
                )
            )
            repo.audit_event(principal, "access.allowed.review.read", row["id"], {})
        return result

    @app.post("/reviews/{request_id}/decision")
    def decide_review(
        request_id: str,
        body: ReviewDecision,
        principal: CurrentPrincipal,
        repo: Annotated[PostgresRepository, Depends(_repository)],
        graph: Annotated[GraphRuntime, Depends(_runtime)],
    ) -> dict[str, str]:
        require_any_role(principal, "answer_reviewer")
        row = repo.get_request(request_id)
        if not row or row["tenant_id"] != principal.tenant_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Review request not found")
        if row["status"] != "pending_review":
            raise HTTPException(status.HTTP_409_CONFLICT, "Review request is no longer pending")
        if row["requester_oid"] == principal.object_id:
            repo.record_access_denial(principal, "review", request_id, "requester cannot self-approve")
            raise HTTPException(status.HTTP_403_FORBIDDEN, "The requester cannot approve their own answer")
        state = graph.state(request_id)
        grants = repo.get_grants(principal)
        data_class = _data_class_for_state(state)
        if not _scope_for_request(principal, grants, state, data_class):
            repo.record_access_denial(principal, "review", request_id, "reviewer lacks deal scope")
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Reviewer lacks access to this deal")
        if body.decision == "edit" and not body.edited_answer:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "edited_answer is required for an edit")
        decision = {
            "decision": body.decision,
            "edited_answer": body.edited_answer,
            "comment": body.comment,
            "reviewer_oid": principal.object_id,
        }
        graph.resume(request_id, decision)
        after = graph.state(request_id)
        final = after.get("final_answer") if body.decision in {"approve", "edit"} else None
        repo.finish_review(request_id, principal, body.decision, final, body.comment)
        return {"request_id": request_id, "status": "approved" if final is not None else "rejected"}

    @app.get("/answers/{request_id}", response_model=FinalAnswer)
    def get_answer(
        request_id: str,
        principal: CurrentPrincipal,
        repo: Annotated[PostgresRepository, Depends(_repository)],
        graph: Annotated[GraphRuntime, Depends(_runtime)],
    ) -> FinalAnswer:
        row = repo.get_request(request_id)
        if not row or row["tenant_id"] != principal.tenant_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Answer not found")
        answer = repo.final_answer(request_id)
        if not answer:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Approved answer not found")
        state = graph.state(request_id)
        grants = repo.get_grants(principal)
        data_class = _data_class_for_state(state)
        if not _scope_for_request(principal, grants, state, data_class):
            repo.record_access_denial(principal, "answer.read", request_id, "no current deal scope")
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Answer not found")
        repo.audit_event(principal, "access.allowed.answer.read", request_id, {})
        reviewed_at = answer["reviewed_at"]
        if isinstance(reviewed_at, datetime):
            reviewed_at = reviewed_at.astimezone(UTC).isoformat()
        return FinalAnswer(
            request_id=request_id,
            answer=answer["final_answer"],
            citations=answer.get("citations") or [],
            reviewer=answer["reviewer_oid"],
            reviewed_at=str(reviewed_at),
        )

    @app.post("/documents", status_code=status.HTTP_201_CREATED)
    def upload_document(
        request: Request,
        principal: CurrentPrincipal,
        facility_id: Annotated[str, Form()],
        document_type: Annotated[Literal["credit_agreement", "borrower_financials", "regulatory"], Form()],
        effective_date: Annotated[date, Form()],
        file: Annotated[UploadFile, File()],
        repo: Annotated[PostgresRepository, Depends(_repository)],
        settings: Annotated[Settings, Depends(_settings)],
    ) -> dict[str, Any]:
        grants = repo.get_grants(principal)
        portfolio = repo.facility_portfolios([facility_id]).get(facility_id)
        if not portfolio:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Facility not found")
        authorize_document_ingest(principal, grants, facility_id, portfolio)
        content = file.file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "File exceeds 25 MB")
        try:
            result = ingest_bytes(repo, request.app.state.runtime.model, settings, principal,
                                  facility_id, file.filename or "upload", content,
                                  document_type, effective_date)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        return result

    @app.get("/iam/grants", response_model=list[GrantView])
    def list_iam_grants(
        principal: CurrentPrincipal,
        repo: Annotated[PostgresRepository, Depends(_repository)],
    ) -> list[GrantView]:
        require_any_role(principal, "access_admin")
        repo.audit_event(principal, "iam.grant.list", principal.tenant_id, {})
        return [GrantView.model_validate(row) for row in repo.list_grants(principal.tenant_id)]

    @app.post("/iam/grants", response_model=GrantView, status_code=status.HTTP_201_CREATED)
    def create_iam_grant(
        body: GrantCreate,
        principal: CurrentPrincipal,
        repo: Annotated[PostgresRepository, Depends(_repository)],
    ) -> GrantView:
        require_any_role(principal, "access_admin")
        if body.tenant_id != principal.tenant_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrators can only manage grants in their tenant")
        if body.user_oid == principal.object_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Access administrators cannot grant data scope to themselves")
        if "transaction" not in body.data_classes:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Transaction scope is required")
        if "credit" in body.data_classes and not {"transaction", "credit"}.issubset(body.data_classes):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Credit grants must include transaction scope")
        if not repo.scope_exists(body.scope_type, body.scope_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Facility or portfolio scope not found")
        row = repo.create_grant(principal, body.model_dump(mode="json"))
        return GrantView.model_validate(row)

    @app.delete("/iam/grants/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
    def revoke_iam_grant(
        grant_id: str,
        principal: CurrentPrincipal,
        repo: Annotated[PostgresRepository, Depends(_repository)],
    ) -> Response:
        require_any_role(principal, "access_admin")
        if not repo.revoke_grant(principal, grant_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Active grant not found")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


app = create_app()
