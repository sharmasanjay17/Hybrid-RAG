import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from hybrid_rag.config import Settings
from hybrid_rag.models import Principal, ScopeGrant


class PostgresRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def migrate(self, include_demo_data: bool = False) -> None:
        candidates = [Path(__file__).resolve().parents[2] / "sql", Path.cwd() / "sql", Path("/app/sql")]
        sql_dir = next((candidate for candidate in candidates if (candidate / "schema.sql").exists()), None)
        if sql_dir is None:
            raise FileNotFoundError("Could not locate sql/schema.sql")
        files = [sql_dir / "schema.sql"]
        if include_demo_data:
            files.append(sql_dir / "seed_demo.sql")
        with self.connection() as conn:
            for file in files:
                conn.execute(file.read_text(encoding="utf-8"), prepare=False)

    @contextmanager
    def connection(self, *, transactions: bool = False) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        url = self.settings.transactions_url if transactions else self.settings.database_url
        conn: psycopg.Connection[dict[str, Any]] = psycopg.connect(url, row_factory=dict_row)
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_grants(self, principal: Principal) -> list[ScopeGrant]:
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT id::text, scope_type, scope_id, data_classes
                   FROM iam_grants WHERE tenant_id=%s AND user_oid=%s AND active=true""",
                (principal.tenant_id, principal.object_id),
            ).fetchall()
        return [
            ScopeGrant(
                id=row["id"],
                scope_type=row["scope_type"],
                scope_id=row["scope_id"],
                data_classes=frozenset(row["data_classes"]),
            )
            for row in rows
        ]

    def list_facility_facts(
        self, principal: Principal, grants: list[ScopeGrant], question: str
    ) -> list[dict[str, Any]]:
        scopes = [(g.scope_type, g.scope_id) for g in grants if "transaction" in g.data_classes]
        if not scopes:
            return []
        facility_ids = [scope_id for scope_type, scope_id in scopes if scope_type == "facility"]
        portfolio_ids = [scope_id for scope_type, scope_id in scopes if scope_type == "portfolio"]
        operation_only = "operations_specialist" in principal.roles and not principal.roles.intersection(
            {"loan_officer", "portfolio_manager"}
        )
        columns = (
            "f.id::text AS facility_id, f.name AS facility, b.name AS borrower, "
            "f.portfolio_id, f.maturity_date, f.status"
        )
        if operation_only:
            columns += ", f.next_payment_date, f.servicing_status"
        else:
            columns += ", f.commitment_amount, f.drawn_amount, " \
                "(f.commitment_amount - f.drawn_amount) AS undrawn_amount"
        with self.connection(transactions=True) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                rows = conn.execute(
                    f"""SELECT {columns} FROM facilities f
                        JOIN borrowers b ON b.id=f.borrower_id
                        WHERE (f.id::text = ANY(%s) OR f.portfolio_id = ANY(%s))
                        ORDER BY b.name, f.name""",
                    (facility_ids, portfolio_ids),
                ).fetchall()
        query = question.casefold()
        matching = [
            row
            for row in rows
            if row["borrower"].casefold() in query or row["facility"].casefold() in query
        ]
        if matching:
            rows = matching
        elif len(rows) > 1:
            return [{"ambiguous_facilities": [{"facility_id": r["facility_id"], "borrower": r["borrower"], "facility": r["facility"]} for r in rows]}]
        return [dict(row) for row in rows]

    def resolve_authorized_facilities(
        self, principal: Principal, grants: list[ScopeGrant], question: str
    ) -> list[dict[str, Any]]:
        scopes = [(g.scope_type, g.scope_id) for g in grants if "transaction" in g.data_classes]
        facility_ids = [scope_id for scope_type, scope_id in scopes if scope_type == "facility"]
        portfolio_ids = [scope_id for scope_type, scope_id in scopes if scope_type == "portfolio"]
        if not scopes:
            return []
        with self.connection(transactions=True) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                rows = conn.execute(
                    """SELECT f.id::text AS facility_id, f.name AS facility, b.name AS borrower,
                              f.portfolio_id, f.maturity_date
                       FROM facilities f JOIN borrowers b ON b.id=f.borrower_id
                       WHERE f.id::text=ANY(%s) OR f.portfolio_id=ANY(%s)
                       ORDER BY b.name, f.name""",
                    (facility_ids, portfolio_ids),
                ).fetchall()
        query = question.casefold()
        facility_matches = [row for row in rows if row["facility"].casefold() in query]
        borrower_matches = [row for row in rows if row["borrower"].casefold() in query]
        if facility_matches:
            return [dict(row) for row in facility_matches]
        if borrower_matches:
            return [dict(row) for row in borrower_matches]
        return []

    def facility_portfolios(self, facility_ids: list[str]) -> dict[str, str]:
        if not facility_ids:
            return {}
        with self.connection(transactions=True) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                rows = conn.execute(
                    "SELECT id::text AS facility_id, portfolio_id FROM facilities WHERE id::text=ANY(%s)",
                    (facility_ids,),
                ).fetchall()
        return {row["facility_id"]: row["portfolio_id"] for row in rows}

    def scope_exists(self, scope_type: str, scope_id: str) -> bool:
        table = "facilities" if scope_type == "facility" else "portfolios"
        id_column = "id::text" if scope_type == "facility" else "id"
        with self.connection(transactions=True) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                row = conn.execute(f"SELECT 1 FROM {table} WHERE {id_column}=%s", (scope_id,)).fetchone()
        return row is not None

    def search_document_chunks(
        self,
        grants: list[ScopeGrant],
        facility_ids: list[str],
        query_embedding: list[float] | None,
        query_text: str,
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        credit_facilities: set[str] = set()
        portfolio_ids: set[str] = set()
        for grant in grants:
            if "credit" not in grant.data_classes:
                continue
            if grant.scope_type == "facility":
                credit_facilities.add(grant.scope_id)
            else:
                portfolio_ids.add(grant.scope_id)
        allowed_ids = sorted(credit_facilities.intersection(facility_ids) if facility_ids else credit_facilities)
        if not allowed_ids and not portfolio_ids:
            return []
        with self.connection() as conn:
            if query_embedding is not None:
                vector_value = "[" + ",".join(str(value) for value in query_embedding) + "]"
                rows = conn.execute(
                    """SELECT c.id::text AS chunk_id, d.id::text AS document_id, d.file_name,
                              d.facility_id::text AS facility_id, d.portfolio_id, d.data_class,
                              d.document_type, d.effective_date,
                              c.content, c.location, c.embedding <=> %s::vector AS distance
                       FROM document_chunks c JOIN documents d ON d.id=c.document_id
                       WHERE d.active=true AND d.data_class='credit'
                         AND (d.facility_id::text = ANY(%s) OR d.portfolio_id = ANY(%s))
                         AND (%s::text[] IS NULL OR d.facility_id::text=ANY(%s))
                         AND (d.document_type <> 'borrower_financials' OR d.effective_date=(
                              SELECT max(latest.effective_date) FROM documents latest
                              WHERE latest.facility_id=d.facility_id AND latest.document_type='borrower_financials' AND latest.active=true))
                       ORDER BY c.embedding <=> %s::vector LIMIT %s""",
                    (vector_value, allowed_ids, list(portfolio_ids), facility_ids or None, facility_ids or None, vector_value, limit),
                ).fetchall()
            else:
                keywords = [
                    word for word in re.findall(r"[a-zA-Z0-9]{4,}", query_text.casefold())
                    if word not in {"what", "with", "from", "show", "does", "most", "latest", "reported", "their", "about"}
                ]
                patterns = [f"%{word}%" for word in keywords[:12]] or [f"%{query_text[:30]}%"]
                rows = conn.execute(
                    """SELECT c.id::text AS chunk_id, d.id::text AS document_id, d.file_name,
                              d.facility_id::text AS facility_id, d.portfolio_id, d.data_class,
                              d.document_type, d.effective_date,
                              c.content, c.location, 0.0 AS distance
                       FROM document_chunks c JOIN documents d ON d.id=c.document_id
                       WHERE d.active=true AND d.data_class='credit'
                         AND (d.facility_id::text = ANY(%s) OR d.portfolio_id = ANY(%s))
                         AND (d.document_type <> 'borrower_financials' OR d.effective_date=(
                              SELECT max(latest.effective_date) FROM documents latest
                              WHERE latest.facility_id=d.facility_id AND latest.document_type='borrower_financials' AND latest.active=true))
                         AND c.content ILIKE ANY(%s)
                       ORDER BY d.effective_date DESC LIMIT %s""",
                    (allowed_ids, list(portfolio_ids), patterns, limit),
                ).fetchall()
        return [dict(row) for row in rows]

    def create_grant(self, actor: Principal, body: dict[str, Any]) -> dict[str, Any]:
        grant_id = str(uuid4())
        with self.connection() as conn:
            row = conn.execute(
                """INSERT INTO iam_grants
                   (id, tenant_id, user_oid, scope_type, scope_id, data_classes, created_by, reason)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                   RETURNING id::text, tenant_id, user_oid, scope_type, scope_id, data_classes, active""",
                (grant_id, body["tenant_id"], body["user_oid"], body["scope_type"], body["scope_id"],
                 body["data_classes"], actor.object_id, body["reason"]),
            ).fetchone()
            if row is None:
                raise RuntimeError("Grant insert did not return the created grant")
            self._audit(conn, actor, "iam.grant.create", grant_id, {
                "tenant_id": body["tenant_id"], "user_oid": body["user_oid"],
                "scope_type": body["scope_type"], "scope_id": body["scope_id"],
                "data_classes": body["data_classes"], "reason": body["reason"],
            })
        return dict(row)

    def list_grants(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT id::text, tenant_id, user_oid, scope_type, scope_id, data_classes, active
                   FROM iam_grants WHERE (%s IS NULL OR tenant_id=%s) ORDER BY created_at DESC""",
                (tenant_id, tenant_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def revoke_grant(self, actor: Principal, grant_id: str) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                "UPDATE iam_grants SET active=false, revoked_at=now(), revoked_by=%s WHERE id=%s AND tenant_id=%s AND active=true RETURNING id::text",
                (actor.object_id, grant_id, actor.tenant_id),
            ).fetchone()
            if row:
                self._audit(conn, actor, "iam.grant.revoke", grant_id, {})
        return row is not None

    def record_access_denial(self, actor: Principal, action: str, target: str, reason: str) -> None:
        with self.connection() as conn:
            self._audit(conn, actor, f"access.denied.{action}", target, {"reason": reason})

    def audit_event(self, actor: Principal, action: str, target: str, detail: dict[str, Any]) -> None:
        with self.connection() as conn:
            self._audit(conn, actor, action, target, detail)

    def create_request(self, request_id: str, principal: Principal, question: str) -> None:
        with self.connection() as conn:
            conn.execute(
                "INSERT INTO query_requests (id, tenant_id, requester_oid, question, status) VALUES (%s,%s,%s,%s,'running')",
                (request_id, principal.tenant_id, principal.object_id, question),
            )
            self._audit(conn, principal, "query.submit", request_id, {})

    def update_request(
        self, request_id: str, status: str, facility_ids: list[str] | None = None,
        citations: list[dict[str, Any]] | None = None,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE query_requests SET status=%s, facility_ids=%s, citations=%s, updated_at=now() WHERE id=%s",
                (status, facility_ids or [], Jsonb(citations or []), request_id),
            )

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM query_requests WHERE id=%s", (request_id,)).fetchone()
        return dict(row) if row else None

    def pending_requests(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id::text, tenant_id, requester_oid, question, status, facility_ids FROM query_requests WHERE status='pending_review' ORDER BY created_at",
            ).fetchall()
        return [dict(row) for row in rows]

    def save_clarification(self, request_id: str, clarification: str) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE query_requests SET status='needs_clarification', clarification=%s, updated_at=now() WHERE id=%s",
                (clarification, request_id),
            )

    def finish_review(
        self, request_id: str, reviewer: Principal, decision: str, final_answer: str | None, comment: str | None
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """UPDATE query_requests SET status=%s, reviewer_oid=%s, decision=%s,
                   final_answer=%s, review_comment=%s, reviewed_at=now(), updated_at=now() WHERE id=%s""",
                ("approved" if decision in {"approve", "edit"} else "rejected", reviewer.object_id,
                 decision, final_answer, comment, request_id),
            )
            self._audit(conn, reviewer, f"review.{decision}", request_id, {"comment": comment or ""})

    def final_answer(self, request_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT id::text AS request_id, final_answer, citations, reviewer_oid, reviewed_at FROM query_requests WHERE id=%s AND status='approved'",
                (request_id,),
            ).fetchone()
        return dict(row) if row else None

    def _audit(self, conn: psycopg.Connection[dict[str, Any]], actor: Principal, action: str, target: str, detail: dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO audit_events (tenant_id, actor_oid, action, target_id, details) VALUES (%s,%s,%s,%s,%s)",
            (actor.tenant_id, actor.object_id, action, target, Jsonb(detail)),
        )

