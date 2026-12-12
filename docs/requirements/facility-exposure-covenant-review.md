# Requirement: Facility Exposure and Covenant Review

## Users and outcome

Loan officers and portfolio managers need a concise, cited facility review assembled from loan-system facts and credit documents. Operations specialists can ask for permitted servicing facts. The system must not release a completed answer until an independent, authorized human approves or edits it.

## Example question

> For Acme Industrial Holdings Term Loan B, show current commitment, drawn and undrawn exposure, and maturity. What maximum leverage covenant applies, and how does the latest reported leverage compare?

## Sources of truth

- PostgreSQL transaction source: borrower/facility identity, commitment, drawn amount, computed undrawn amount, maturity, status, and servicing dates.
- Credit agreement: maximum total leverage covenant and test schedule.
- Latest borrower financial package: reported leverage ratio and reporting period.
- Derived comparison: application code subtracts reported leverage from the covenant maximum only when both ratios are explicitly extracted and comparable. It does not infer missing values.

## Behavior

1. Authenticate the caller and resolve current Entra roles and application-managed facility/portfolio grants.
2. Resolve the requested facility only inside the caller's authorized scope. If the request matches multiple authorized facilities, ask the user to clarify; never reveal inaccessible facilities.
3. Let the LLM select SQL, document retrieval, or both. Construct SQL only from fixed parameterized query functions. Run eligible SQL and document searches in parallel after the facility is resolved.
4. Send only authorized source rows/chunks to the answer model. Return a pending request to the requester and place the draft, evidence, and citations in the authorized review queue.
5. Require a different reviewer with `answer_reviewer` and matching deal scope to approve, edit, or reject. Only an approved or edited response is retrievable as a final answer.

## Access rules

| Capability | Allowed scope and data |
|---|---|
| `loan_officer` | Transaction and credit data for granted facilities |
| `portfolio_manager` | Transaction and credit data for facilities in granted portfolios |
| `operations_specialist` | Operational transaction views for granted facilities; no credit documents or borrower financials |
| `answer_reviewer` | Review capability only; must also hold a qualifying business role and matching deal scope |
| `knowledge_ingestor` | Upload credit documents only for granted facility/portfolio credit scope |
| `access_admin` | Manage scoped application grants; no deal-data access by default |

Application grants are tenant and Entra object-ID scoped. Entra administrators own app-role assignment; application access administrators own facility/portfolio grants. Every grant change, query authorization, retrieval, ingestion, review decision, and final-answer read is audited. Access is denied by default.

## Acceptance criteria

- Exposure facts match the transaction source, with explicit SQL evidence references.
- Covenant and reported-ratio claims have file and page/sheet locations.
- A combined request performs both authorized retrieval paths and calculates headroom in application code.
- A query cannot retrieve data outside its scope by changing prompt wording or supplying SQL-like text.
- An operations-only caller cannot retrieve credit documents or borrower financials.
- No complete answer is exposed before approval; self-approval and out-of-scope reviews fail.
- Missing, conflicting, or incomparable evidence is stated as unavailable and is not fabricated.
