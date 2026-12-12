from typing import Annotated, cast

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from hybrid_rag.config import Settings, get_settings
from hybrid_rag.models import Principal

bearer = HTTPBearer(auto_error=False)


def _dev_principal(user: str, settings: Settings) -> Principal:
    users = {
        settings.dev_loan_officer_oid: {"loan_officer"},
        settings.dev_portfolio_manager_oid: {"portfolio_manager", "answer_reviewer"},
        settings.dev_operations_oid: {"operations_specialist"},
        settings.dev_reviewer_oid: {"loan_officer", "answer_reviewer"},
        settings.dev_admin_oid: {"access_admin", "knowledge_ingestor"},
    }
    roles = users.get(user)
    if not roles:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown local demo principal")
    return Principal(tenant_id=settings.dev_tenant_id, object_id=user, roles=frozenset(roles))


def authenticate_request(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Principal:
    if settings.app_env == "development" and settings.dev_auth_enabled:
        dev_user = request.headers.get("x-dev-user")
        if dev_user:
            return _dev_principal(dev_user, settings)

    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bearer token required")
    if not settings.entra_tenant_id or not settings.entra_api_audience:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Entra authentication is not configured")
    try:
        signing_key = PyJWKClient(settings.jwks_url).get_signing_key_from_jwt(credentials.credentials)
        claims = cast(
            dict[str, object],
            jwt.decode(
                credentials.credentials,
                signing_key.key,
                algorithms=["RS256"],
                audience=settings.entra_api_audience,
                issuer=settings.issuer,
                options={"require": ["exp", "iat", "iss", "aud"]},
            ),
        )
        tenant = str(claims.get("tid", ""))
        object_id = str(claims.get("oid", ""))
        if tenant != settings.entra_tenant_id or not object_id:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token tenant or user identity is invalid")
        role_claim = claims.get("roles", [])
        roles = frozenset(str(role) for role in role_claim) if isinstance(role_claim, list) else frozenset()
        return Principal(tenant_id=tenant, object_id=object_id, roles=roles)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid Entra access token") from exc


CurrentPrincipal = Annotated[Principal, Depends(authenticate_request)]


def require_any_role(principal: Principal, *roles: str) -> None:
    if not principal.roles.intersection(roles):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient application role")


def api_principal(request: Request) -> Principal | None:
    return getattr(request.state, "principal", None)
