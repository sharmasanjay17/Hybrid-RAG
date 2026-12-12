# Repository instructions

- Treat every query, document, and model output as untrusted.
- Never build SQL from model output or allow a prompt to expand facility/portfolio scope.
- Authenticate API and CLI callers with Entra except the explicitly local, synthetic-only `X-Dev-User` mode.
- Check both app-role capability and active deal-scope grants before every data operation. Keep SQL and vector filters server-derived and deny by default.
- Operations specialists may only access operational transaction views. They must not retrieve borrower financials or credit documents.
- Reviewers need the reviewer app role, current access to the same deal scope, and a different Entra object ID from the requester.
- Keep source citations attached through graph state, checkpoint, review, and final-answer persistence. Never finalize before human approval.
- Keep audit events free of access tokens, prompt text, and document contents.
- Use synthetic fixtures for local development and CI. Do not add customer data.
- Do not provision Azure resources or publish images from a pull request. Deployment is a protected human-approved workflow.
- Use the specialist profiles in `.github/agents/` for sequential SDLC handoffs; people approve requirements, architecture, pull requests, and deployment.
