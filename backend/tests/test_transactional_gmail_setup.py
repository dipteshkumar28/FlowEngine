import base64
import hashlib
import sys
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from scripts import authorize_transactional_gmail as authorization


def test_desktop_callback_binds_consent_to_state_and_pkce(monkeypatch):
    def simulated_consent(params):
        redirect = params["redirect_uri"][0]
        assert urlsplit(redirect).hostname == "127.0.0.1"
        with httpx.Client(timeout=5, trust_env=False) as browser:
            wrong_state = urlencode({"state": "unrelated", "code": "unrelated"})
            assert browser.get(f"{redirect}/?{wrong_state}").status_code == 400
            result = urlencode({"state": params["state"][0], "code": "authorization-code"})
            assert browser.get(f"{redirect}/?{result}").status_code == 200

    with ThreadPoolExecutor(max_workers=1) as browser_worker:

        def open_consent(url):
            nonlocal params, callback
            assert urlsplit(url).hostname == "accounts.google.com"
            params = parse_qs(urlsplit(url).query)
            callback = browser_worker.submit(simulated_consent, params)
            return True

        params, callback = {}, None
        monkeypatch.setattr(authorization.webbrowser, "open", open_consent)
        # Bound the test to 15 real seconds without assuming how many times the
        # server polls before the browser thread reaches the callback.
        clock = SimpleNamespace(monotonic=lambda: monotonic() * 12)
        monkeypatch.setattr(authorization, "time", clock)
        code, redirect, verifier, nonce = authorization.receive_code()
        callback.result()

    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert params["code_challenge"] == [challenge.decode().rstrip("=")]
    assert params["code_challenge_method"] == ["S256"]
    assert params["access_type"] == ["offline"]
    assert authorization.SEND_SCOPE in params["scope"][0].split()
    assert (code, redirect, nonce) == (
        "authorization-code",
        params["redirect_uri"][0],
        params["nonce"][0],
    )


@pytest.mark.parametrize(
    ("identity", "verified", "expected"),
    [
        ("sender@example.com", True, True),
        ("other@example.com", True, False),
        ("sender@example.com", False, False),
    ],
)
def test_sender_authorization_updates_only_matching_verified_account(
    tmp_path, monkeypatch, capsys, identity, verified, expected
):
    env = tmp_path / ".env"
    config = "# sender settings\nexport gmail_refresh_token=old-demo-token\nOTHER_SETTING=keep\n"
    env.write_text(config, encoding="utf-8")
    refresh = "fake-test-refresh-token"
    monkeypatch.setattr(authorization, "BACKEND_ENV", env)
    monkeypatch.setattr(authorization.settings, "gmail_client_id", "desktop-test")
    monkeypatch.setattr(authorization.settings, "gmail_client_secret", SecretStr("client-secret"))
    monkeypatch.setattr(authorization.settings, "gmail_refresh_token", SecretStr("old-demo-token"))
    monkeypatch.setattr(authorization.settings, "gmail_sender_email", "sender@example.com")
    monkeypatch.setattr(sys, "argv", ["authorize_transactional_gmail", "--replace"])
    monkeypatch.setattr(
        authorization, "receive_code", lambda: ("code", "http://127.0.0.1:12345", "pkce", "nonce")
    )

    async def exchange(_, code, verifier, nonce):
        assert (code, verifier, nonce) == ("code", "pkce", "nonce")
        return {"email": identity, "email_verified": verified}, refresh

    monkeypatch.setattr(authorization, "exchange_identity", exchange)
    if expected:
        authorization.main()
        assert env.read_text(encoding="utf-8") == (
            f"# sender settings\nGMAIL_REFRESH_TOKEN={refresh}\nOTHER_SETTING=keep\n"
        )
    else:
        with pytest.raises(SystemExit) as error:
            authorization.main()
        assert error.value.code == 1
        assert env.read_text(encoding="utf-8") == config
    captured = capsys.readouterr()
    assert refresh not in captured.out + captured.err
