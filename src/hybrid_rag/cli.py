import json
import os
from pathlib import Path
from typing import Any

import httpx
import typer
from azure.identity import DeviceCodeCredential
from rich import print as rich_print

from hybrid_rag.config import get_settings

app = typer.Typer(help="Syndicated-loan hybrid RAG API client")
db_app = typer.Typer(help="Local database setup")
app.add_typer(db_app, name="db")


def _headers(dev_user: str | None = None) -> dict[str, str]:
    settings = get_settings()
    token = os.environ.get("HYBRID_RAG_ACCESS_TOKEN")
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif dev_user:
        if settings.app_env != "development" or not settings.dev_auth_enabled:
            raise typer.BadParameter("--dev-user is available only with local development auth enabled")
        headers["X-Dev-User"] = dev_user
    elif settings.entra_cli_client_id and settings.entra_tenant_id:
        credential = DeviceCodeCredential(
            client_id=settings.entra_cli_client_id,
            tenant_id=settings.entra_tenant_id,
        )
        token = credential.get_token(settings.api_scope).token
        headers["Authorization"] = f"Bearer {token}"
    else:
        raise typer.BadParameter(
            "Set HYBRID_RAG_ACCESS_TOKEN, configure Entra CLI settings, or use --dev-user for local demo"
        )
    return headers


def _request(method: str, path: str, dev_user: str | None = None, **kwargs: Any) -> Any:
    base = os.environ.get("HYBRID_RAG_API_URL", "http://localhost:8000").rstrip("/")
    response = httpx.request(
        method, f"{base}{path}", headers=_headers(dev_user), timeout=60, **kwargs
    )
    if response.is_error:
        try:
            detail = response.json().get("detail", response.text)
        except Exception:
            detail = response.text
        typer.echo(f"Request failed ({response.status_code}): {detail}", err=True)
        raise typer.Exit(code=1)
    if response.status_code == 204 or not response.content:
        return None
    return response.json()


@db_app.command("init")
def init_database(demo: bool = typer.Option(False, "--demo", help="Also seed fictional development fixtures")) -> None:
    """Apply the schema and load fictional development records."""
    settings = get_settings()
    from hybrid_rag.database import PostgresRepository

    PostgresRepository(settings).migrate(include_demo_data=demo)
    rich_print("[green]Database schema is ready.[/green]")


@app.command()
def ask(
    question: str = typer.Argument(..., help="Facility question"),
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic demo principal"),
) -> None:
    """Submit a question; complete answers wait for an authorized reviewer."""
    result = _request("POST", "/queries", dev_user, json={"question": question})
    rich_print_json(result)


@app.command()
def reviews(
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic reviewer"),
) -> None:
    """List pending answers in the reviewer's authorized deal scopes."""
    rich_print_json(_request("GET", "/reviews/pending", dev_user))


@app.command()
def review(
    request_id: str,
    decision: str = typer.Option(..., "--decision", help="approve, edit, or reject"),
    edited_answer: str | None = typer.Option(None, "--edited-answer"),
    comment: str | None = typer.Option(None, "--comment"),
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic reviewer"),
) -> None:
    """Approve, edit, or reject a pending draft."""
    if decision not in {"approve", "edit", "reject"}:
        raise typer.BadParameter("--decision must be approve, edit, or reject")
    payload = {"decision": decision, "edited_answer": edited_answer, "comment": comment}
    rich_print_json(_request("POST", f"/reviews/{request_id}/decision", dev_user, json=payload))


@app.command()
def answer(
    request_id: str,
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic principal"),
) -> None:
    """Fetch an approved answer if the caller still has access to its deal."""
    rich_print_json(_request("GET", f"/answers/{request_id}", dev_user))


@app.command()
def ingest(
    facility_id: str,
    path: Path,
    document_type: str = typer.Option(..., help="credit_agreement, borrower_financials, or regulatory"),
    effective_date: str = typer.Option(..., help="Document effective date (YYYY-MM-DD)"),
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic ingestor"),
) -> None:
    """Upload a credit document for a granted facility scope."""
    with path.open("rb") as stream:
        result = _request(
            "POST", "/documents", dev_user,
            data={"facility_id": facility_id, "document_type": document_type, "effective_date": effective_date},
            files={"file": (path.name, stream)},
        )
    rich_print_json(result)


@app.command("iam-list")
def iam_list(
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic access administrator"),
) -> None:
    """List the current tenant's scoped access grants."""
    rich_print_json(_request("GET", "/iam/grants", dev_user))


@app.command("iam-grant")
def iam_grant(
    tenant_id: str,
    user_oid: str,
    scope_type: str,
    scope_id: str,
    data_classes: str = typer.Option(..., help="Comma-separated: transaction,credit,operational"),
    reason: str = typer.Option(...),
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic access administrator"),
) -> None:
    """Create a scoped data grant. Entra app-role assignments remain administrator managed."""
    result = _request(
        "POST", "/iam/grants", dev_user,
        json={
            "tenant_id": tenant_id,
            "user_oid": user_oid,
            "scope_type": scope_type,
            "scope_id": scope_id,
            "data_classes": [item.strip() for item in data_classes.split(",") if item.strip()],
            "reason": reason,
        },
    )
    rich_print_json(result)


@app.command("iam-revoke")
def iam_revoke(
    grant_id: str,
    dev_user: str | None = typer.Option(None, "--dev-user", help="Local synthetic access administrator"),
) -> None:
    """Revoke an active facility or portfolio grant."""
    _request("DELETE", f"/iam/grants/{grant_id}", dev_user)
    rich_print("[green]Grant revoked.[/green]")


def rich_print_json(value: Any) -> None:
    typer.echo(json.dumps(value, indent=2, default=str))


if __name__ == "__main__":
    app()
