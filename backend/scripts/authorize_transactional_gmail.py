"""Authorize the dedicated Gmail sender using a loopback Desktop OAuth client."""

import argparse
import asyncio
import base64
import hashlib
import hmac
import re
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from app.core.config import BACKEND_ENV, settings
from app.core.security import random_token
from app.email.delivery import GmailSender
from app.integrations.gmail import SEND_SCOPE, exchange_identity


def receive_code():
    state, verifier, nonce = random_token(), random_token(), random_token()
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            args = parse_qs(url.query)
            supplied = args.get("state", [""])[0]
            valid = url.path == "/" and supplied.isascii() and hmac.compare_digest(supplied, state)
            if valid:
                result.update(code=args.get("code", [None])[0])
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(
                b"Return to the FlowEngine terminal."
                if valid
                else b"Invalid authorization response."
            )

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 1
        redirect = f"http://127.0.0.1:{server.server_port}"
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        params = urlencode(
            {
                "client_id": settings.gmail_client_id,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": f"openid email {SEND_SCOPE}",
                "access_type": "offline",
                "prompt": "consent select_account",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "login_hint": settings.gmail_sender_email,
            }
        )
        if not webbrowser.open(f"https://accounts.google.com/o/oauth2/v2/auth?{params}"):
            raise RuntimeError("Could not open the system browser")
        deadline = time.monotonic() + 180
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result.get("code"):
        raise RuntimeError("Google consent was cancelled or timed out")
    return result["code"], redirect, verifier, nonce


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replace", action="store_true", help="Replace the existing .env refresh token"
    )
    parser.add_argument(
        "--send-test", action="store_true", help="Send one test email to the dedicated sender inbox"
    )
    args = parser.parse_args()
    if args.send_test:
        if not settings.transactional_gmail_enabled:
            parser.error("Authorize and configure the dedicated sender first.")
        try:
            asyncio.run(
                GmailSender().deliver(
                    settings.gmail_sender_email,
                    "FlowEngine Gmail delivery test",
                    "This message checks FlowEngine's dedicated transactional Gmail sender.",
                    uuid4(),
                )
            )
        except Exception as exc:
            parser.exit(1, f"Gmail test did not confirm delivery ({type(exc).__name__}).\n")
        print("Gmail accepted the message. Check the dedicated sender inbox to verify receipt.")
        return
    if not (
        settings.gmail_client_id
        and settings.gmail_client_secret.get_secret_value()
        and settings.gmail_sender_email
    ):
        parser.error(
            "Set GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET and GMAIL_SENDER_EMAIL in backend/.env first."
        )
    if settings.gmail_refresh_token.get_secret_value() and not args.replace:
        parser.error("A refresh token already exists. Use --replace to rotate it.")
    try:
        code, redirect, verifier, nonce = receive_code()
        config = SimpleNamespace(
            client_id=settings.gmail_client_id,
            client_secret=settings.gmail_client_secret,
            redirect_uri=redirect,
        )
        claims, refresh = asyncio.run(exchange_identity(config, code, verifier, nonce))
        if (
            claims.get("email_verified") is not True
            or claims["email"].casefold() != settings.gmail_sender_email.casefold()
        ):
            raise RuntimeError("The selected Google account does not match GMAIL_SENDER_EMAIL")
        if not re.fullmatch(r"[A-Za-z0-9_./~+\-=]+", refresh):
            raise RuntimeError("Google returned an unexpected refresh-token format")
        content = BACKEND_ENV.read_text(encoding="utf-8-sig")
        entry = "GMAIL_REFRESH_TOKEN=" + refresh
        pattern = r"(?im)^[ \t]*(?:export[ \t]+)?GMAIL_REFRESH_TOKEN[ \t]*=.*$"
        if re.search(pattern, content):
            content = re.sub(pattern, lambda _: entry, content)
        else:
            content = content.rstrip("\n") + "\n" + entry + "\n"
        BACKEND_ENV.write_text(content, encoding="utf-8")
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    except Exception as exc:
        parser.exit(
            1,
            f"Gmail authorization failed ({type(exc).__name__}). Check the OAuth client and consent configuration.\n",
        )
    print(
        "Gmail refresh token saved to backend/.env. Restart the backend and notification worker when ready."
    )


if __name__ == "__main__":
    main()
