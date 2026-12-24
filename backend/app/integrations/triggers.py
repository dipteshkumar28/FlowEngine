import asyncio
import hashlib
import imaplib
import json
import re
import ssl
from pathlib import Path

import asyncpg
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.engine.values import WorkflowError, bounded
from app.nodes.network import request_public

MAX_SOURCE = 96_000
SLUG = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")


class TriggerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="FLOWENGINE_POLL_", extra="ignore"
    )

    workspaces: str = ""
    file_root: str = ""
    imap_host: str = ""
    imap_user: str = ""
    imap_password: SecretStr = SecretStr("")
    readonly_dsn: SecretStr = SecretStr("")
    database_view: str = ""


def provider_allowed(provider, workspace_id):
    if provider not in {"EMAIL", "FILE", "DATABASE"}:
        return True
    allowed = TriggerSettings().workspaces.split(",")
    return str(workspace_id) in {workspace.strip().lower() for workspace in allowed}


def signature(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


async def http_snapshot(provider, config):
    url = config.get("url")
    if provider == "GITHUB":
        repo = config.get("repository", "")
        if not isinstance(repo, str) or not REPO.fullmatch(repo):
            raise WorkflowError("Use a GitHub repository in owner/repository form")
        url = f"https://api.github.com/repos/{repo}/events?per_page=10"
    if not isinstance(url, str) or not url:
        raise WorkflowError("Provide a public polling URL")
    result = await request_public(url, "GET", {"accept": "application/json"}, None)
    return result["body"]


def file_snapshot(config):
    root = TriggerSettings().file_root
    relative = config.get("path")
    if not root or not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise WorkflowError("Configure the file root and a relative file path")
    directory = Path(root).resolve()
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise WorkflowError("File is unavailable inside the configured root")
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_SOURCE + 1)
        if len(data) > MAX_SOURCE:
            raise WorkflowError("File exceeds the trigger size limit")
        return {"path": relative, "content": data.decode("utf-8")}
    except (OSError, UnicodeError) as exc:
        raise WorkflowError("File trigger needs a readable UTF-8 file") from exc


def email_snapshot(checkpoint):
    config = TriggerSettings()
    host, user, password = (
        config.imap_host,
        config.imap_user,
        config.imap_password.get_secret_value(),
    )
    if not (host and user and password):
        raise WorkflowError("Configure the IMAP host and credentials on the backend")
    try:
        with imaplib.IMAP4_SSL(host, ssl_context=ssl.create_default_context(), timeout=6) as client:
            client.login(user, password)
            status, _ = client.select("INBOX", readonly=True)
            if status != "OK":
                raise WorkflowError("IMAP inbox is unavailable")
            validity = client.response("UIDVALIDITY")[1][0].decode()
            last = int(checkpoint.get("uid", 0)) if checkpoint.get("validity") == validity else 0
            status, result = client.uid("SEARCH", None, f"UID {last + 1}:*")
            if status != "OK":
                raise WorkflowError("IMAP UID search failed")
            ids = [int(uid) for uid in result[0].split() if int(uid) > last][:5]
            if not ids:
                return None, checkpoint
            events = []
            for uid in ids:
                status, data = client.uid(
                    "FETCH", str(uid), "BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID)]"
                )
                if status != "OK":
                    raise WorkflowError("IMAP header fetch failed")
                raw = next((entry[1] for entry in data if isinstance(entry, tuple)), b"")
                events.append(
                    {"uid": uid, "headers": raw[:12000].decode("utf-8", errors="replace")}
                )
            return events, {"uid": ids[-1], "validity": validity}
    except (OSError, imaplib.IMAP4.error) as exc:
        raise WorkflowError("IMAP connection or authentication failed") from exc


async def database_snapshot():
    config = TriggerSettings()
    url, view = config.readonly_dsn.get_secret_value(), config.database_view
    if not url or not SLUG.fullmatch(view) or "." in view:
        raise WorkflowError("Configure a read-only PostgreSQL DSN and a view name on the backend")
    connection = None
    try:
        connection = await asyncpg.connect(url, timeout=5, command_timeout=5)
        async with connection.transaction(readonly=True):
            rows = await connection.fetch(
                f'SELECT to_jsonb(item) row FROM (SELECT * FROM "{view}" LIMIT 100) item'
            )
            return [json.loads(row["row"]) for row in rows]
    except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
        raise WorkflowError("Read-only database trigger failed") from exc
    finally:
        if connection is not None:
            await connection.close(timeout=3)


async def poll_provider(provider, config, checkpoint):
    if provider == "EMAIL":
        value, next_checkpoint = await asyncio.to_thread(email_snapshot, checkpoint)
        return bounded(value), next_checkpoint
    if provider == "FILE":
        value = await asyncio.to_thread(file_snapshot, config)
    elif provider == "DATABASE":
        value = await database_snapshot()
    else:
        value = await http_snapshot(provider, config)
    value = bounded(value)
    digest = signature(value)
    return (None if digest == checkpoint.get("digest") else value), {"digest": digest}
