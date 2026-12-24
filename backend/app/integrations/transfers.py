import base64
import ftplib
import io
import re
import ssl

import asyncssh
import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from app.engine.values import WorkflowError
from app.integrations.local_storage import MAX_FILE, decode_file
from app.nodes.network import resolve_public
from app.services.vault import request_headers, verify_destination


class DirectWebSocket(connect):
    def process_redirect(self, exc):
        return exc


class TransferSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="FLOWENGINE_RESOURCE_", extra="ignore"
    )
    ssh_known_hosts: str = ""


def remote_path(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){0,6}", value
    ):
        raise WorkflowError("Use a relative remote path with simple file names")
    if any(name in {".", ".."} for name in value.split("/")):
        raise WorkflowError("Use a relative remote path with simple file names")
    return value


def transfer_result(path, value):
    if len(value) > MAX_FILE:
        raise WorkflowError("Remote file exceeds the transfer limit")
    return {"filename": path.rsplit("/", 1)[-1], "base64": base64.b64encode(value).decode()}


def ftps(target, address, fields, params, value):
    path = remote_path(params["path"])
    payload = decode_file(value) if params["operation"] == "Upload" else None
    data = bytearray()

    def receive(chunk):
        if len(data) + len(chunk) > MAX_FILE:
            raise WorkflowError("Remote file exceeds the transfer limit")
        data.extend(chunk)

    try:
        with ftplib.FTP_TLS(context=ssl.create_default_context(), timeout=7) as client:
            client.connect(address, target.port or 21)
            client.host = target.hostname
            client.login(fields["username"], fields["password"])
            client.prot_p()
            if params["operation"] == "Probe":
                client.voidcmd("NOOP")
                return True
            if payload is not None:
                client.storbinary("STOR " + path, io.BytesIO(payload), blocksize=8192)
                return {"uploaded": len(payload)}
            client.retrbinary("RETR " + path, receive, blocksize=8192)
            return transfer_result(path, data)
    except ftplib.all_errors as exc:
        raise WorkflowError("The protected FTP transfer failed") from exc


async def sftp(target, address, fields, params, value):
    trusted = TransferSettings().ssh_known_hosts
    if not trusted:
        raise WorkflowError("Configure the SFTP server known_hosts file on the backend")
    path = remote_path(params["path"])
    payload = decode_file(value) if params["operation"] == "Upload" else None
    try:
        async with asyncssh.connect(
            address,
            port=target.port or 22,
            username=fields["username"],
            password=fields["password"],
            known_hosts=trusted,
            host_key_alias=target.hostname,
            client_keys=[],
            agent_path=None,
            config=None,
            connect_timeout=6,
            login_timeout=6,
        ) as connection:
            async with connection.start_sftp_client() as remote:
                if params["operation"] == "Probe":
                    await remote.realpath(".")
                    return True
                if payload is not None:
                    async with remote.open(path, "xb", encoding=None) as handle:
                        await handle.write(payload)
                    return {"uploaded": len(payload)}
                async with remote.open(path, "rb", encoding=None) as handle:
                    data = await handle.read(MAX_FILE + 1)
                return transfer_result(path, data)
    except (OSError, asyncssh.Error) as exc:
        raise WorkflowError("The verified SFTP transfer failed") from exc


async def websocket(params, credential=None, fields=None):
    try:
        address = httpx.URL(params["url"])
        if (
            address.scheme != "wss"
            or address.port not in {None, 443}
            or not address.host
            or address.userinfo
            or address.fragment
            or "%" in address.host
        ):
            raise WorkflowError("Use a public wss URL on port 443")
        headers = {}
        if credential:
            verify_destination(credential, str(address.copy_with(scheme="https")))
            headers = request_headers(credential.kind, fields)
        payload = params["message"]
        if not isinstance(payload, str) or len(payload.encode()) > MAX_FILE:
            raise WorkflowError("WebSocket messages must be bounded text")
        pinned = await resolve_public(address.host, 443)
        async with DirectWebSocket(
            str(address),
            host=pinned,
            port=443,
            proxy=None,
            compression=None,
            additional_headers=headers,
            open_timeout=6,
            close_timeout=2,
            max_size=MAX_FILE,
            max_queue=2,
        ) as client:
            if params["operation"] == "Send and receive":
                await client.send(payload)
            response = await client.recv()
        if credential:
            from app.integrations.http_runtime import redact, secret_variants

            needles = secret_variants(
                [value for key, value in fields.items() if key != "header"] + list(headers.values())
            )
            if isinstance(response, bytes) and any(
                secret.encode() in response for secret in needles
            ):
                return {"message": "[redacted]"}
            if isinstance(response, str):
                response = redact(response, needles)
        if isinstance(response, bytes):
            return {"base64": base64.b64encode(response).decode()}
        return {"message": response}
    except (OSError, httpx.InvalidURL, WebSocketException) as exc:
        raise WorkflowError("The verified WebSocket connection failed") from exc
