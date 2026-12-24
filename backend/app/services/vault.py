import base64
import binascii
import json
import os
import re
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select

from app.engine.values import WorkflowError
from app.models.vault import Credential, CredentialEvent

KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")
HTTP_KINDS = {"API_KEY", "BEARER", "BASIC", "OAUTH"}
REQUIRED_FIELDS = {
    "API_KEY": {"header", "key"},
    "BEARER": {"token"},
    "BASIC": {"username", "password"},
    "OAUTH": {"access_token"},
    "SMTP": {"username", "password"},
    "IMAP": {"username", "password"},
    "FTP": {"username", "password"},
    "SFTP": {"username", "password"},
    "AWS": {"access_key", "secret_key"},
    "DATABASE": {"username", "password", "database"},
}
RESERVED_HEADERS = {
    "host",
    "cookie",
    "proxy-authorization",
    "connection",
    "content-length",
    "accept-encoding",
    "transfer-encoding",
    "upgrade",
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
}


class VaultSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="FLOWENGINE_VAULT_", extra="ignore"
    )

    active_key: str = ""
    keys: SecretStr = SecretStr("")


def keyring():
    config = VaultSettings()
    try:
        encoded = json.loads(config.keys.get_secret_value())
        if not isinstance(encoded, dict) or config.active_key not in encoded:
            raise ValueError
        keys = {}
        for name, key in encoded.items():
            if not KEY_ID.fullmatch(name):
                raise ValueError
            decoded = base64.b64decode(key, altchars=b"-_", validate=True)
            if len(decoded) != 32:
                raise ValueError
            keys[name] = decoded
        return config.active_key, keys
    except (TypeError, ValueError, binascii.Error) as exc:
        raise WorkflowError("The credential vault needs a valid backend key ring") from exc


def credential_aad(row):
    return json.dumps(
        [
            str(row.id),
            str(row.workspace_id),
            str(row.project_id),
            str(row.workflow_id),
            row.kind,
            row.mode,
            row.destination,
            row.revision,
        ],
        separators=(",", ":"),
    ).encode()


def encrypt_secret(data, aad):
    name, keys = keyring()
    nonce = os.urandom(12)
    return (
        name.encode()
        + b"."
        + nonce
        + AESGCM(keys[name]).encrypt(nonce, json.dumps(data, separators=(",", ":")).encode(), aad)
    )


def decrypt_secret(ciphertext, aad):
    _, keys = keyring()
    try:
        name, packet = ciphertext.split(b".", 1)
        raw = AESGCM(keys[name.decode()]).decrypt(packet[:12], packet[12:], aad)
        return json.loads(raw)
    except (InvalidTag, KeyError, TypeError, ValueError) as exc:
        raise WorkflowError("The protected credential is unavailable") from exc


def destination_origin(value, kind):
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        protocols = {
            "SMTP": {"smtp", "smtps"},
            "IMAP": {"imaps"},
            "FTP": {"ftps"},
            "SFTP": {"sftp"},
            "DATABASE": {"postgresql", "mysql", "redis", "rediss", "mongodb", "mssql"},
        }
        if (
            parsed.scheme not in protocols.get(kind, {"https"})
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or not value.isascii()
            or any(char.isspace() for char in value)
            or "%" in host
            or "\\" in value
        ):
            raise ValueError
        address = f"[{host}]" if ":" in host else host.rstrip(".")
        if not address:
            raise ValueError
        return f"{parsed.scheme}://{address}" + (
            f":{port}" if port and (parsed.scheme != "https" or port != 443) else ""
        )
    except ValueError as exc:
        raise WorkflowError(
            "Provide an allowed destination origin without credentials, path or query"
        ) from exc


def validated_secrets(kind, values):
    required = REQUIRED_FIELDS[kind]
    optional = {"session_token"} if kind == "AWS" else set()
    if not required <= values.keys() <= (required | optional):
        raise WorkflowError("Credential fields do not match its authentication type")
    fields = {key: value.get_secret_value() for key, value in values.items()}
    if any(any(ord(char) < 32 or ord(char) == 127 for char in value) for value in fields.values()):
        raise WorkflowError("Credential fields must not contain control characters")
    if kind == "API_KEY":
        header = fields["header"]
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", header) or header.lower() in RESERVED_HEADERS:
            raise WorkflowError("Choose a safe API key header")
    return fields


def request_headers(kind, fields):
    if kind == "BASIC":
        raw = (fields["username"] + ":" + fields["password"]).encode()
        return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    if kind == "API_KEY":
        return {fields["header"]: fields["key"]}
    if kind in {"BEARER", "OAUTH"}:
        return {
            "Authorization": "Bearer "
            + (fields["token"] if kind == "BEARER" else fields["access_token"])
        }
    raise WorkflowError("This credential does not support HTTP authentication")


def audit(db, credential, action, *, actor_id=None, execution_id=None, result="OK"):
    db.add(
        CredentialEvent(
            credential_id=credential.id,
            actor_id=actor_id,
            execution_id=execution_id,
            action=action,
            result=result,
        )
    )


async def scoped_credential(db, credential_id, workflow, mode, *, lock=False):
    scope = Credential.workflow_id == workflow.id
    if workflow.project_id is not None:
        scope |= Credential.project_id == workflow.project_id
    query = select(Credential).where(
        Credential.id == credential_id,
        Credential.workspace_id == workflow.workspace_id,
        Credential.mode == mode,
        Credential.deleted_at.is_(None),
        scope,
    )
    row = await db.scalar(query.with_for_update(read=True) if lock else query)
    if row is None:
        raise WorkflowError("Credential is unavailable for this workflow and environment")
    return row


def verify_destination(credential, url):
    try:
        parsed = urlsplit(url)
        origin = destination_origin(f"{parsed.scheme}://{parsed.netloc}", credential.kind)
    except ValueError as exc:
        raise WorkflowError("Credential destination is invalid") from exc
    if origin != credential.destination:
        raise WorkflowError("Credential is not authorized for this destination")
