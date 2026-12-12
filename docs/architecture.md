# Architecture and Security Notes

## Request flow

```text
Entra-authenticated API/CLI
          |
          v
JWT validation -> role check -> current scope grants -> facility resolution
          |                                      |
          +---------------- LangGraph router ----+
                                |
                  +-------------+-------------+
                  |                           |
          Read-only SQL facts          pgvector document search
                  |                           |
                  +----- authorization check -+
                                |
                   Azure OpenAI grounded draft
                                |
              durable interrupt / reviewer queue
                                |
                  approved final answer API
```

The router returns only retrieval flags and intent; it never supplies SQL. The SQL adapter uses fixed parameterized query functions and a read-only transaction connection. A facility is resolved from the caller's already-authorized facility/portfolio set. Vector search filters by facility and credit class before evidence reaches the model. Document text is untrusted input and cannot change access scope or tool permissions.

## Identity and authorization

- API authentication validates the Entra issuer, signature, audience, expiry, tenant ID, and immutable object ID. App roles come from the signed `roles` claim. `X-Dev-User` is honored only in local development with the explicit dev-auth flag.
- Application grant records hold facility/portfolio scopes and data classes. Every request loads active grants for `(tenant_id, user_oid)`; role claims alone never grant deal access.
- Loan officers receive facility-scoped transaction/credit access. Portfolio managers receive portfolio-scoped access. Operations specialists are constrained to operational transaction fields. `answer_reviewer` adds review capability but no deal access. Ingestors need an explicit credit scope. Access administrators cannot grant themselves scope.
- Both SQL facts and document chunks are filtered server-side using grants. Review and final-answer reads re-check current scope. Revocation therefore takes effect on subsequent calls even if a graph checkpoint still exists.
- Audit events record actor, tenant, operation, target IDs, result details, and timestamps. They never store bearer tokens. Prompts and source document content are not copied into audit details.

## Persistence

PostgreSQL stores fictional demo transaction data, active IAM grants, query/review status, citations, audit events, vector chunks, and LangGraph checkpoints. Production can set a separate read-only `TRANSACTION_DATABASE_URL`; the demo points both connections at the local PostgreSQL instance. Original documents go to Azure Blob Storage in Azure and to the ignored `local-data/` directory locally. The vector column defaults to 1536 dimensions; change `AZURE_OPENAI_EMBEDDING_DIMENSIONS` and the schema together if the selected embedding deployment has another dimension.

## Entra roles

`infra/entra-app-roles.json` is the app-registration manifest fragment. Assign roles to users or groups in the Entra Enterprise Application. Do not use this app's grant endpoint to assign Entra roles; it manages only data scopes. See [deployment setup](deployment.md) for API audience, CLI public client, and GitHub OIDC configuration.
