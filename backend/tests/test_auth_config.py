import pytest
from pydantic import ValidationError

from app.core.config import BACKEND_ENV, LOCAL_GOOGLE_REDIRECT_URI, Settings

LOCAL = {
    "jwt_secret": "local-test-signing-value-not-a-real-secret",
    "database_url": "postgresql+asyncpg://localhost/example",
    "redis_url": "redis://localhost/0",
}


@pytest.mark.parametrize("inherited", ["", "6LeIxAcT-stale"])
def test_development_pair_survives_inherited_site_key_and_working_directory(
    tmp_path, monkeypatch, inherited
):
    assert Settings.model_config["env_file"] == BACKEND_ENV
    assert BACKEND_ENV.is_absolute()
    local_env = tmp_path / "backend.env"
    local_env.write_text(
        "APP_ENV=development\nRECAPTCHA_SITE_KEY=fixture-site\n"
        "RECAPTCHA_SECRET_KEY=fixture-secret\n",
        encoding="utf-8-sig",
    )
    elsewhere = tmp_path / "other-directory"
    elsewhere.mkdir()
    (elsewhere / ".env").write_text("APP_ENV=production\n", encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("RECAPTCHA_SITE_KEY", inherited)
    monkeypatch.delenv("RECAPTCHA_SECRET_KEY", raising=False)
    settings = Settings(_env_file=local_env, **LOCAL)
    assert settings.app_env == "development"
    assert settings.captcha_status == "ready"
    assert (settings.recaptcha_site_key, settings.recaptcha_secret_key.get_secret_value()) == (
        "fixture-site",
        "fixture-secret",
    )
    assert not settings.google_enabled


def test_partial_environment_pair_does_not_mix_with_file(tmp_path, monkeypatch):
    local_env = tmp_path / "backend.env"
    local_env.write_text("RECAPTCHA_SECRET_KEY=fixture-secret\n", encoding="utf-8")
    monkeypatch.setenv("RECAPTCHA_SITE_KEY", "unmatched-site")
    monkeypatch.delenv("RECAPTCHA_SECRET_KEY", raising=False)
    settings = Settings(_env_file=local_env, app_env="development", **LOCAL)
    assert settings.captcha_status == "unavailable"
    assert settings.captcha_diagnostic == "missing_keys"


@pytest.mark.parametrize("file_callback", [None, "", LOCAL_GOOGLE_REDIRECT_URI])
def test_development_google_callback_ignores_inherited_frontend_port(
    tmp_path, monkeypatch, file_callback
):
    local_env = tmp_path / "backend.env"
    lines = ["APP_ENV=development"]
    if file_callback is not None:
        lines.append(f"GOOGLE_REDIRECT_URI={file_callback}")
    local_env.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "http://127.0.0.1:5173/api/v1/auth/google/callback")
    assert Settings(_env_file=local_env, **LOCAL).google_redirect_uri == LOCAL_GOOGLE_REDIRECT_URI


def test_explicit_automated_test_settings_can_use_google_test_keys(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("RECAPTCHA_SITE_KEY", "6LeIxAcT-fixture-site")
    monkeypatch.setenv("RECAPTCHA_SECRET_KEY", "6LeIxAcT-fixture-secret")
    settings = Settings(_env_file=None, **LOCAL)
    assert settings.app_env == "test"
    assert settings.captcha_status == "ready"


def test_production_keeps_explicit_environment_precedence(tmp_path, monkeypatch):
    local_env = tmp_path / "backend.env"
    local_env.write_text(
        "RECAPTCHA_SITE_KEY=fixture-local-site\nRECAPTCHA_SECRET_KEY=fixture-local-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RECAPTCHA_SITE_KEY", "fixture-production-site")
    monkeypatch.setenv("RECAPTCHA_SECRET_KEY", "fixture-production-secret")
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://api.example.com/api/v1/auth/google/callback")
    settings = Settings(
        _env_file=local_env,
        app_env="production",
        frontend_origin="https://app.example.com",
        cookie_secure=True,
        **LOCAL,
    )
    assert settings.recaptcha_site_key == "fixture-production-site"
    assert settings.captcha_status == "ready"
    assert settings.google_redirect_uri == "https://api.example.com/api/v1/auth/google/callback"


@pytest.mark.parametrize(
    "site,secret,reason",
    [
        ("", "", "missing_keys"),
        ("6LeIxAcT-fixture", "fixture-secret", "public_test_keys"),
        ("invalid site", "fixture-secret", "invalid_key_format"),
    ],
)
def test_production_rejects_missing_or_unsafe_captcha(site, secret, reason):
    with pytest.raises(ValidationError, match=reason):
        Settings(
            _env_file=None,
            app_env="production",
            frontend_origin="https://app.example.com",
            cookie_secure=True,
            recaptcha_site_key=site,
            recaptcha_secret_key=secret,
            **LOCAL,
        )
