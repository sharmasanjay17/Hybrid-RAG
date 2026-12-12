from typing import Any, Literal

from pydantic import BaseModel, Field


class Principal(BaseModel):
    tenant_id: str
    object_id: str
    roles: frozenset[str] = frozenset()

    @property
    def subject_key(self) -> str:
        return f"{self.tenant_id}:{self.object_id}"


class ScopeGrant(BaseModel):
    id: str
    scope_type: Literal["facility", "portfolio"]
    scope_id: str
    data_classes: frozenset[str]


class GrantCreate(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=128)
    user_oid: str = Field(min_length=1, max_length=128)
    scope_type: Literal["facility", "portfolio"]
    scope_id: str = Field(min_length=1, max_length=128)
    data_classes: set[Literal["transaction", "credit", "operational"]] = Field(min_length=1)
    reason: str = Field(min_length=3, max_length=500)


class GrantView(BaseModel):
    id: str
    tenant_id: str
    user_oid: str
    scope_type: str
    scope_id: str
    data_classes: list[str]
    active: bool


class QueryRequest(BaseModel):
    question: str = Field(min_length=8, max_length=4000)


class QueryAccepted(BaseModel):
    request_id: str
    status: Literal["pending_review", "needs_clarification"]
    message: str


class ReviewDecision(BaseModel):
    decision: Literal["approve", "edit", "reject"]
    edited_answer: str | None = Field(default=None, max_length=10000)
    comment: str | None = Field(default=None, max_length=2000)


class ReviewItem(BaseModel):
    request_id: str
    question: str
    draft_answer: str
    citations: list[dict[str, Any]]
    source_user: str
    facility_ids: list[str]
    status: str


class FinalAnswer(BaseModel):
    request_id: str
    answer: str
    citations: list[dict[str, Any]]
    reviewer: str
    reviewed_at: str


class RoutePlan(BaseModel):
    use_sql: bool
    use_rag: bool
    intent: str = "facility_review"


class Evidence(BaseModel):
    source_type: Literal["transaction", "document"]
    source_id: str
    text: str
    location: str
    facility_id: str
    data_class: str


class GraphState(BaseModel):
    request_id: str
    question: str
    principal: Principal
    grants: list[ScopeGrant]
    plan: RoutePlan | None = None
    facilities: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    facility_ids: list[str] = Field(default_factory=list)
    draft_answer: str = ""
    review: dict[str, Any] | None = None
    final_answer: str | None = None
    clarification: str | None = None

    def to_state(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
