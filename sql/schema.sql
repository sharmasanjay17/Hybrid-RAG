CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS portfolios (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS borrowers (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS facilities (
    id UUID PRIMARY KEY,
    borrower_id UUID NOT NULL REFERENCES borrowers(id),
    portfolio_id TEXT NOT NULL REFERENCES portfolios(id),
    name TEXT NOT NULL,
    commitment_amount NUMERIC(18,2) NOT NULL,
    drawn_amount NUMERIC(18,2) NOT NULL,
    maturity_date DATE NOT NULL,
    next_payment_date DATE NOT NULL,
    status TEXT NOT NULL,
    servicing_status TEXT NOT NULL,
    UNIQUE (borrower_id, name),
    CHECK (commitment_amount >= 0),
    CHECK (drawn_amount >= 0 AND drawn_amount <= commitment_amount)
);

CREATE TABLE IF NOT EXISTS iam_grants (
    id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_oid TEXT NOT NULL,
    scope_type TEXT NOT NULL CHECK (scope_type IN ('facility', 'portfolio')),
    scope_id TEXT NOT NULL,
    data_classes TEXT[] NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    revoked_by TEXT
);
CREATE INDEX IF NOT EXISTS iam_grants_user_idx ON iam_grants (tenant_id, user_oid) WHERE active;

CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY,
    file_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    facility_id UUID NOT NULL REFERENCES facilities(id),
    portfolio_id TEXT NOT NULL REFERENCES portfolios(id),
    data_class TEXT NOT NULL CHECK (data_class IN ('credit')),
    document_type TEXT NOT NULL CHECK (document_type IN ('credit_agreement','borrower_financials','regulatory')),
    effective_date DATE NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (sha256, facility_id)
);

CREATE TABLE IF NOT EXISTS document_chunks (
    id BIGSERIAL PRIMARY KEY,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    content TEXT NOT NULL,
    location TEXT NOT NULL,
    embedding vector(1536),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS document_chunks_embedding_idx
    ON document_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS documents_scope_idx ON documents (facility_id, portfolio_id, active);

CREATE TABLE IF NOT EXISTS query_requests (
    id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    requester_oid TEXT NOT NULL,
    question TEXT NOT NULL,
    status TEXT NOT NULL,
    facility_ids TEXT[] NOT NULL DEFAULT '{}',
    citations JSONB NOT NULL DEFAULT '[]'::jsonb,
    clarification TEXT,
    reviewer_oid TEXT,
    decision TEXT,
    final_answer TEXT,
    review_comment TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    reviewed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS query_requests_pending_idx ON query_requests (tenant_id, status, created_at);

CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    actor_oid TEXT NOT NULL,
    action TEXT NOT NULL,
    target_id TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_events_actor_idx ON audit_events (tenant_id, actor_oid, created_at DESC);

