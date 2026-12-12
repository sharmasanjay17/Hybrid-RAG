from fastapi import HTTPException, status

from hybrid_rag.auth import require_any_role
from hybrid_rag.models import Principal, ScopeGrant

QUERY_ROLES = {"loan_officer", "portfolio_manager", "operations_specialist"}
CREDIT_ROLES = {"loan_officer", "portfolio_manager"}


def authorize_query(principal: Principal, grants: list[ScopeGrant], needs_credit: bool = False) -> None:
    require_any_role(principal, *QUERY_ROLES)
    if not any("transaction" in grant.data_classes for grant in grants):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No authorized transaction scope for this request")
    operations_only = "operations_specialist" in principal.roles and not principal.roles.intersection(CREDIT_ROLES)
    if operations_only and not any("operational" in grant.data_classes for grant in grants):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No authorized operational scope for this request")
    if needs_credit and not principal.roles.intersection(CREDIT_ROLES):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This role cannot retrieve credit documents")
    if needs_credit and not any("credit" in grant.data_classes for grant in grants):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No authorized credit-document scope for this request")


def authorize_document_ingest(
    principal: Principal, grants: list[ScopeGrant], facility_id: str, portfolio_id: str
) -> None:
    require_any_role(principal, "knowledge_ingestor")
    if not any(
        ((grant.scope_type == "facility" and grant.scope_id == facility_id)
         or (grant.scope_type == "portfolio" and grant.scope_id == portfolio_id))
        and "credit" in grant.data_classes
        for grant in grants
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No credit-document ingestion grant for this facility")


def can_access_facilities(
    principal: Principal,
    grants: list[ScopeGrant],
    facility_ids: list[str],
    facility_portfolios: dict[str, str],
    data_class: str,
) -> bool:
    if not facility_ids:
        return False
    if "operations_specialist" in principal.roles and not principal.roles.intersection(CREDIT_ROLES):
        if data_class != "operational":
            return False
    if data_class == "credit" and not principal.roles.intersection(CREDIT_ROLES):
        return False
    for facility_id in facility_ids:
        portfolio_id = facility_portfolios.get(facility_id)
        if not any(
            data_class in grant.data_classes
            and ((grant.scope_type == "facility" and grant.scope_id == facility_id)
                 or (grant.scope_type == "portfolio" and grant.scope_id == portfolio_id))
            for grant in grants
        ):
            return False
    return True
