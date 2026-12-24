import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ENV = Path(__file__).resolve().parents[2] / ".env"
CAPTCHA_KEYS = ("recaptcha_site_key", "recaptcha_secret_key")
LOCAL_GOOGLE_REDIRECT_URI = "http://localhost:8100/api/v1/auth/google/callback"


def captcha_problem(site: str, secret: str, *, allow_test: bool) -> str | None:
    if not site or not secret:
        return "missing_keys"
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (site, secret)):
        return "invalid_key_format"
    if not allow_test and any(value.startswith("6LeIxAcT") for value in (site, secret)):
        return "public_test_keys"
    return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_ENV,
        env_file_encoding="utf-8-sig",
        extra="ignore",
        hide_input_in_errors=True,
    )
    app_env: Literal["development", "test", "production"] = "production"
    jwt_secret: SecretStr
    database_url: str
    redis_url: str
    frontend_origin: str = "http://localhost:3100"
    cookie_secure: bool = True
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_redirect_uri: str = LOCAL_GOOGLE_REDIRECT_URI
    recaptcha_site_key: str = ""
    recaptcha_secret_key: SecretStr = SecretStr("")
    recaptcha_hostname: str = "localhost"
    disposable_demo_emails: str = ""
    gmail_client_id: str = ""
    gmail_client_secret: SecretStr = SecretStr("")
    gmail_refresh_token: SecretStr = SecretStr("")
    gmail_sender_email: str = ""
    gmail_sender_name: str = "FlowEngine"

    @property
    def transactional_gmail_enabled(self) -> bool:
        return bool(
            self.gmail_client_id
            and self.gmail_client_secret.get_secret_value()
            and self.gmail_refresh_token.get_secret_value()
            and self.gmail_sender_email
        )

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        def configuration():
            environment = env_settings()
            dotenv = dotenv_settings()
            mode = init_settings().get("app_env", environment.get("app_env", dotenv.get("app_env")))
            # Prefer the complete local pair in development. Never combine a site
            # key from the terminal with a secret from the file.
            if mode == "development":
                # The local callback belongs to the backend, even when the shell
                # carries an old frontend URL from another project.
                environment.pop("google_redirect_uri", None)
                if not dotenv.get("google_redirect_uri"):
                    dotenv["google_redirect_uri"] = LOCAL_GOOGLE_REDIRECT_URI
                file_pair = tuple(dotenv.get(key) or "" for key in CAPTCHA_KEYS)
                if not captcha_problem(*file_pair, allow_test=False) or not any(
                    environment.get(key) for key in CAPTCHA_KEYS
                ):
                    for key in CAPTCHA_KEYS:
                        environment.pop(key, None)
                else:
                    for key in CAPTCHA_KEYS:
                        dotenv.pop(key, None)
            return environment | {
                key: value for key, value in dotenv.items() if key not in environment
            }

        return init_settings, configuration, file_secret_settings

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret.get_secret_value())

    @property
    def captcha_status(self) -> Literal["ready", "unavailable", "test-disabled"]:
        secret = self.recaptcha_secret_key.get_secret_value()
        if self.app_env == "test" and not self.recaptcha_site_key and not secret:
            return "test-disabled"
        return "unavailable" if self.captcha_diagnostic else "ready"

    @property
    def captcha_diagnostic(self) -> str | None:
        return captcha_problem(
            self.recaptcha_site_key,
            self.recaptcha_secret_key.get_secret_value(),
            allow_test=self.app_env == "test",
        )

    @model_validator(mode="after")
    def validate_security(self):
        if len(self.jwt_secret.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET needs at least 32 characters")
        frontend = urlsplit(self.frontend_origin)
        if (
            frontend.scheme not in {"http", "https"}
            or not frontend.netloc
            or (frontend.path or frontend.query or frontend.fragment)
        ):
            raise ValueError("FRONTEND_ORIGIN must be a web origin")
        if bool(self.google_client_id) != bool(self.google_client_secret.get_secret_value()):
            raise ValueError("Configure both Google OAuth credentials")
        if self.gmail_client_id and self.gmail_client_id == self.google_client_id:
            raise ValueError("Use a separate OAuth client for transactional Gmail")
        if self.app_env == "production":
            if not self.cookie_secure or frontend.scheme != "https":
                raise ValueError("Production requires HTTPS and secure cookies")
            if self.google_enabled and not self.google_redirect_uri.startswith("https://"):
                raise ValueError("Production Google redirect requires HTTPS")
            if self.captcha_status != "ready":
                raise ValueError(f"Production requires reCAPTCHA v2 ({self.captcha_diagnostic})")
        return self


settings = Settings()
