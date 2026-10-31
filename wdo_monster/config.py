from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WDO_", env_file=".env", extra="ignore")
    database_url: SecretStr
    api_token: SecretStr
    openai_api_key: SecretStr = SecretStr("")
    mt5_path: str = "C:/Program Files/MetaTrader 5/terminal64.exe"
    port: int = Field(default=8765, ge=1024, le=65535)

    @field_validator("api_token")
    @classmethod
    def token(cls, value):
        if len(value.get_secret_value()) < 24 or "CHANGE_ME" in value.get_secret_value():
            raise ValueError("Defina WDO_API_TOKEN aleatório com pelo menos 24 caracteres")
        return value
