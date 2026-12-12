from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    app_auto_migrate: bool = True
    database_url: str = "postgresql://hybridrag:hybridrag@localhost:5432/hybridrag"
    transaction_database_url: str | None = None
    entra_tenant_id: str = ""
    entra_api_audience: str = ""
    entra_cli_client_id: str = ""
    entra_jwks_url: str = ""
    dev_auth_enabled: bool = False
    dev_tenant_id: str = "local-demo"
    dev_loan_officer_oid: str = "demo-loan-officer"
    dev_portfolio_manager_oid: str = "demo-portfolio-manager"
    dev_operations_oid: str = "demo-operations-specialist"
    dev_reviewer_oid: str = "demo-reviewer"
    dev_admin_oid: str = "demo-access-admin"
    azure_openai_endpoint: str = ""
    azure_openai_chat_deployment: str = ""
    azure_openai_embedding_deployment: str = ""
    azure_openai_api_key: str = ""
    azure_openai_embedding_dimensions: int = 1536
    document_intelligence_endpoint: str = ""
    document_intelligence_key: str = ""
    azure_storage_connection_string: str = ""
    azure_storage_account_url: str = ""
    azure_storage_container: str = "loan-documents"
    local_document_dir: str = "local-data/documents"
    api_scope: str = "api://hybrid-rag-api/access_as_user"

    @property
    def jwks_url(self) -> str:
        if self.entra_jwks_url:
            return self.entra_jwks_url
        return f"https://login.microsoftonline.com/{self.entra_tenant_id}/discovery/v2.0/keys"

    @property
    def issuer(self) -> str:
        return f"https://login.microsoftonline.com/{self.entra_tenant_id}/v2.0"

    @property
    def transactions_url(self) -> str:
        return self.transaction_database_url or self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
