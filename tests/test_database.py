from contextlib import nullcontext
from typing import Any

from hybrid_rag.config import Settings
from hybrid_rag.database import PostgresRepository
from hybrid_rag.models import Principal, ScopeGrant


class FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows


class FakeConnection:
    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    def transaction(self) -> Any:
        return nullcontext()

    def execute(self, statement: str, params: tuple[Any, ...] = ()) -> FakeCursor:
        self.statements.append((statement, params))
        rows = [{
            "facility_id": "facility-a",
            "borrower": "Acme Industrial Holdings",
            "facility": "Term Loan B",
            "portfolio_id": "portfolio-a",
            "commitment_amount": 100,
            "drawn_amount": 60,
            "undrawn_amount": 40,
            "maturity_date": "2029-06-30",
            "status": "active",
        }] if "SELECT" in statement else []
        return FakeCursor(rows)


def test_user_question_is_never_interpolated_into_transaction_sql(monkeypatch: Any) -> None:
    repository = PostgresRepository(Settings())
    connection = FakeConnection()
    monkeypatch.setattr(repository, "connection", lambda **kwargs: nullcontext(connection))
    principal = Principal(tenant_id="tenant", object_id="loan-officer", roles=frozenset({"loan_officer"}))
    grants = [ScopeGrant(
        id="grant-a", scope_type="facility", scope_id="facility-a",
        data_classes=frozenset({"transaction"}),
    )]
    question = "Acme Industrial Holdings Term Loan B' OR 1=1 --"

    rows = repository.list_facility_facts(principal, grants, question)

    select_statement, parameters = next((sql, params) for sql, params in connection.statements if "SELECT" in sql)
    assert len(rows) == 1
    assert "OR 1=1" not in select_statement
    assert all("OR 1=1" not in str(parameter) for parameter in parameters)
    assert "ANY(%s)" in select_statement
