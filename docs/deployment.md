# Deployment Setup

## Azure resources

The Bicep starter provisions Azure Container Apps, a container registry, Azure Database for PostgreSQL Flexible Server, Blob Storage, Document Intelligence, and an Azure OpenAI account with parameterized chat and embedding deployments. Choose model names/versions and a region with available quota before deployment. The database template enables the `vector` extension allow-list; run the schema after first provisioning.

## Entra setup

1. Register the API using the app-role fragment at `infra/entra-app-roles.json`; expose delegated scope `access_as_user` and set the API App ID URI to match `ENTRA_API_AUDIENCE`.
2. Register a public CLI client, allow device-code sign-in for the intended tenant, and grant the API's `access_as_user` delegated permission. Set `ENTRA_CLI_CLIENT_ID` and `API_SCOPE` in the CLI environment.
3. Assign business roles to users/groups through Entra. Grant facility or portfolio data scopes later through an `access_admin` using `/iam/grants` or `hybrid-rag iam-grant`.
4. Configure the API with the single allowed tenant ID and API audience. Do not enable local development authentication in Azure.

## GitHub Actions

Create an Azure federated identity credential for the repository and protected `production` environment. The deploy identity needs resource deployment permissions, `AcrPush`, and permission to create the template's scoped role assignments. Assign it the `deployment_probe` app role for the API so it can make a non-data authenticated smoke check. Set repository/environment variables for tenant, subscription, resource group, registry, app name, and model deployment settings; set `DATABASE_URL`, the PostgreSQL admin password, Azure OpenAI key, and Document Intelligence key as protected environment secrets. `DATABASE_URL` must point at the provisioned Flexible Server's private DNS name, use `sslmode=require`, and authenticate as an app database user with schema/checkpoint creation permissions. Set `TRANSACTION_DATABASE_URL` only when the loan system uses a separate PostgreSQL instance. The deploy workflow waits for successful CI, uses OIDC, builds the image, deploys the Bicep template, and performs an authenticated health check. Configure required reviewers on the GitHub `production` Environment so a person must approve each deployment.

CI does not need Azure credentials. It uses synthetic data and runs unit plus PostgreSQL integration tests. The deploy smoke check validates the public health endpoint and then makes an authenticated request with a configured test principal; do not place production user tokens in GitHub Actions.
