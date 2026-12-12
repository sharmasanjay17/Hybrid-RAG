# Syndicated Loan Hybrid RAG

A starter service for deal-scoped syndicated-loan research. The first vertical slice combines facility facts from PostgreSQL with covenant and borrower-financial evidence from credit documents. Every generated answer pauses for a different, authorized reviewer before it can be read as final.

## Local quick start

Requirements: Python 3.12+, `uv`, Docker Desktop, and PowerShell or a compatible shell.

1. Copy `.env.example` to `.env`. The example enables development-only synthetic identities; never enable `DEV_AUTH_ENABLED` outside a local development environment.
2. Start PostgreSQL with the vector extension and schema seed:

   ```powershell
   docker compose up -d postgres
   ```

   The `sql/schema.sql` file creates fictional Acme and Northstar facilities, synthetic credit evidence, and local-only demo grants.
3. Install the project and start the API:

   ```powershell
   uv sync --extra dev
   uv run uvicorn hybrid_rag.api:app --reload
   ```

4. Submit a synthetic query and review it as another user:

   ```powershell
   uv run hybrid-rag ask "For Acme Industrial Holdings Term Loan B, show current commitment, drawn and undrawn, maturity, the leverage covenant, and latest reported leverage." --dev-user demo-loan-officer
   uv run hybrid-rag reviews --dev-user demo-portfolio-manager
   uv run hybrid-rag review <request-id> --decision approve --dev-user demo-portfolio-manager
   uv run hybrid-rag answer <request-id> --dev-user demo-loan-officer
   ```

Without Azure OpenAI credentials, the local demo uses keyword document search and a deterministic evidence summary. Configure Azure OpenAI deployments in `.env` for model-routed retrieval, embeddings, and synthesized answers. Scanned-PDF OCR requires Azure Document Intelligence. Azure OpenAI and Document Intelligence keys are supplied as protected Container Apps secrets; the database connection is also a protected secret. The Azure storage account is private and the app stores originals in the configured container.

## Identity and scoped access

The API accepts Entra access tokens for its configured audience and tenant. Configure the app registration with the roles in `infra/entra-app-roles.json`, assign users or groups to those roles in Entra, and configure the CLI public-client ID for device-code authentication. `hybrid-rag db init` applies the schema to an existing database.

Entra app roles grant capabilities; application grants restrict each identity to facilities or portfolios and data classes. An `access_admin` can list, create, and revoke scoped grants, but cannot grant themselves access. Grant changes are audited. The three query roles are `loan_officer`, `portfolio_manager`, and `operations_specialist`; `answer_reviewer`, `knowledge_ingestor`, and `access_admin` are additional capabilities. Reviewers must also have matching deal scope and cannot approve their own request. See [IAM and security design](docs/architecture.md#identity-and-authorization).

The local demo principal header is accepted only when both `APP_ENV=development` and `DEV_AUTH_ENABLED=true`. The seeded records contain no customer information. Production rejects this header and requires Entra bearer tokens.

## API outline

| Endpoint | Permission | Purpose |
|---|---|---|
| `POST /queries` | Loan officer, portfolio manager, or operations specialist with transaction scope | Start a scoped query; complete drafts pause for review |
| `GET /reviews/pending` | `answer_reviewer` plus matching credit scope | List drafts the reviewer may access |
| `POST /reviews/{id}/decision` | Same as above; reviewer differs from requester | Approve, edit, or reject |
| `GET /answers/{id}` | Current authorized deal scope | Read an approved answer |
| `POST /documents` | `knowledge_ingestor` plus credit scope | Ingest a PDF, DOCX, XLSX, TXT, or Markdown document with type and effective date |
| `/iam/grants` | `access_admin` | List/create/revoke application-managed scope grants |

For API docs in local development, visit `/docs`. The API uses 401 for invalid or absent authentication, 403 for insufficient role/scope, and 404 for inaccessible final answers.

## Development checks

```powershell
uv sync --extra dev
uv run ruff check .
uv run mypy src/hybrid_rag
uv run pytest
```

The GitHub Actions CI workflow runs the same checks. Azure deployment runs only after CI and requires an approved GitHub Environment and configured Azure OIDC credentials. See [deployment setup](docs/deployment.md).
