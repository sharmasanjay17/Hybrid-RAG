INSERT INTO portfolios (id, name) VALUES
    ('portfolio-industrials', 'Industrials Credit Portfolio'),
    ('portfolio-energy', 'Energy Credit Portfolio')
ON CONFLICT (id) DO NOTHING;

INSERT INTO borrowers (id, name) VALUES
    ('10000000-0000-0000-0000-000000000001', 'Acme Industrial Holdings'),
    ('10000000-0000-0000-0000-000000000002', 'Northstar Components')
ON CONFLICT (id) DO NOTHING;

INSERT INTO facilities (id, borrower_id, portfolio_id, name, commitment_amount, drawn_amount,
                        maturity_date, next_payment_date, status, servicing_status) VALUES
    ('20000000-0000-0000-0000-000000000001', '10000000-0000-0000-0000-000000000001',
     'portfolio-industrials', 'Term Loan B', 100000000, 62500000, '2029-06-30', '2026-12-31', 'active', 'current'),
    ('20000000-0000-0000-0000-000000000002', '10000000-0000-0000-0000-000000000001',
     'portfolio-industrials', 'Revolving Credit Facility', 50000000, 14000000, '2028-12-15', '2026-12-31', 'active', 'current'),
    ('20000000-0000-0000-0000-000000000003', '10000000-0000-0000-0000-000000000002',
     'portfolio-industrials', 'Term Loan A', 40000000, 32000000, '2030-03-31', '2026-12-31', 'active', 'current')
ON CONFLICT (id) DO NOTHING;

INSERT INTO documents (id, file_name, sha256, facility_id, portfolio_id, data_class, document_type, effective_date) VALUES
    ('30000000-0000-0000-0000-000000000001', 'acme-term-loan-credit-agreement.txt', 'demo-agreement-acme-term-loan-b',
     '20000000-0000-0000-0000-000000000001', 'portfolio-industrials', 'credit', 'credit_agreement', '2025-01-15'),
    ('30000000-0000-0000-0000-000000000002', 'acme-q3-2026-financials.txt', 'demo-financials-acme-q3-2026',
     '20000000-0000-0000-0000-000000000001', 'portfolio-industrials', 'credit', 'borrower_financials', '2026-09-30')
ON CONFLICT (sha256, facility_id) DO NOTHING;

INSERT INTO document_chunks (document_id, content, location, embedding)
SELECT '30000000-0000-0000-0000-000000000001',
       'The executed credit agreement for Acme Industrial Holdings Term Loan B states the maximum total leverage ratio shall not exceed 4.00x as of each quarterly test date.',
       'page 42', array_fill(0::real, ARRAY[1536])::vector
WHERE NOT EXISTS (SELECT 1 FROM document_chunks WHERE document_id='30000000-0000-0000-0000-000000000001');
INSERT INTO document_chunks (document_id, content, location, embedding)
SELECT '30000000-0000-0000-0000-000000000002',
       'Acme Industrial Holdings Q3 2026 borrower financials report a total leverage ratio of 3.25x for the quarter ended September 30, 2026.',
       'sheet Credit Metrics, row 12', array_fill(0::real, ARRAY[1536])::vector
WHERE NOT EXISTS (SELECT 1 FROM document_chunks WHERE document_id='30000000-0000-0000-0000-000000000002');

INSERT INTO iam_grants (id, tenant_id, user_oid, scope_type, scope_id, data_classes, created_by, reason) VALUES
    ('40000000-0000-0000-0000-000000000001', 'local-demo', 'demo-loan-officer', 'facility',
     '20000000-0000-0000-0000-000000000001', ARRAY['transaction','credit'], 'seed', 'Local synthetic demo'),
    ('40000000-0000-0000-0000-000000000002', 'local-demo', 'demo-portfolio-manager', 'portfolio',
     'portfolio-industrials', ARRAY['transaction','credit'], 'seed', 'Local synthetic demo'),
    ('40000000-0000-0000-0000-000000000003', 'local-demo', 'demo-operations-specialist', 'facility',
     '20000000-0000-0000-0000-000000000001', ARRAY['transaction','operational'], 'seed', 'Local synthetic demo'),
    ('40000000-0000-0000-0000-000000000004', 'local-demo', 'demo-reviewer', 'facility',
     '20000000-0000-0000-0000-000000000001', ARRAY['transaction','credit'], 'seed', 'Local synthetic demo')
ON CONFLICT (id) DO NOTHING;
