import asyncio
import imaplib
import json
import re
import sqlite3
import ssl
from email.message import EmailMessage
from urllib.parse import urlsplit

import aiosmtplib
import asyncpg
from pydantic import EmailStr, TypeAdapter, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.db.session import Session
from app.engine.values import WorkflowError
from app.integrations.cloud_services import s3_request, telegram_request, twilio_request
from app.integrations.http_runtime import redact, secret_variants, verify_actor
from app.integrations.local_storage import file_path, storage
from app.integrations.remote_databases import mongo_find, mssql_select, mysql_select
from app.integrations.transfers import ftps, sftp, websocket
from app.integrations.workflow_limits import gate, integration_quota
from app.models.workspace import Workflow
from app.nodes.network import resolve_public
from app.services.vault import HTTP_KINDS, audit, credential_aad, decrypt_secret, scoped_credential

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
ADDRESS = TypeAdapter(EmailStr)


class ResourceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="FLOWENGINE_RESOURCE_", extra="ignore"
    )
    origins: str = ""
    sql_server_ca_file: str = ""


def sql_identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise WorkflowError("Table and column names require SQL identifiers")
    return '"' + value + '"'


def select_statement(params, marker):
    table = sql_identifier(params["table"])
    column = params["filter_column"]
    limit = min(100, max(1, params["limit"]))
    if column:
        value = params["filter_value"]
        if type(value) not in {str, int, bool, float}:
            raise WorkflowError("Database filter value must be scalar")
        return f"SELECT * FROM {table} WHERE {sql_identifier(column)} = {marker} LIMIT {limit}", [
            value
        ]
    return f"SELECT * FROM {table} LIMIT {limit}", []


def sql_statement(params, dialect):
    mode = params.get("operation", "Read")
    marker = {
        "postgres": lambda index: f"${index}",
        "sqlite": lambda _: "?",
        "mysql": lambda _: "%s",
        "mssql": lambda _: "%s",
    }[dialect]
    quote_name = (
        (lambda name: sql_identifier(name).replace('"', "`"))
        if dialect == "mysql"
        else sql_identifier
    )
    table = quote_name(params["table"])
    field = params["filter_column"]
    if mode == "Read":
        values = []
        conditions = ""
        if field:
            values = [params["filter_value"]]
            if type(values[0]) not in {str, int, bool, float}:
                raise WorkflowError("Database filter value must be scalar")
            conditions = f" WHERE {quote_name(field)} = {marker(1)}"
        limit = min(100, max(1, params["limit"]))
        if dialect == "mssql":
            return f"SELECT TOP ({limit}) * FROM {table}{conditions}", values
        return f"SELECT * FROM {table}{conditions} LIMIT {limit}", values

    columns = params.get("values")
    if mode != "Delete":
        if (
            not isinstance(columns, dict)
            or not 1 <= len(columns) <= 30
            or any(
                type(value) not in {str, int, bool, float, type(None)} for value in columns.values()
            )
        ):
            raise WorkflowError("Use a bounded object of scalar column values")
        names = [quote_name(name) for name in columns]
        values = list(columns.values())
    else:
        names, values = [], []
    placeholders = [marker(index) for index in range(1, len(values) + 1)]
    if mode == "Create":
        return (
            f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join(placeholders)})",
            values,
        )
    if not field or type(params["filter_value"]) not in {str, int, bool, float}:
        raise WorkflowError("Update and delete operations require an equality filter")
    values.append(params["filter_value"])
    predicate = f"{quote_name(field)} = {marker(len(values))}"
    if dialect in {"sqlite", "postgres"}:
        row = "ctid" if dialect == "postgres" else "rowid"
        predicate = f"{row} = (SELECT {row} FROM {table} WHERE {predicate} LIMIT 1)"
    limit_clause = " LIMIT 1" if dialect == "mysql" else ""
    top = " TOP (1)" if dialect == "mssql" else ""
    if mode == "Delete":
        return f"DELETE{top} FROM {table} WHERE {predicate}{limit_clause}", values
    assignment = ", ".join(
        f"{name} = {value}" for name, value in zip(names, placeholders, strict=True)
    )
    return f"UPDATE{top} {table} SET {assignment} WHERE {predicate}{limit_clause}", values


def sqlite_select(workflow_id, params):
    location = file_path(workflow_id, "PRODUCTION", params["filename"])
    reading = params.get("operation", "Read") == "Read"
    statement, values = sql_statement(params, "sqlite")
    try:
        with sqlite3.connect(
            location.as_uri() + ("?mode=ro" if reading else "?mode=rw"), uri=True, timeout=3
        ) as connection:
            if reading:
                connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.row_factory = sqlite3.Row
            cursor = connection.execute(statement, values)
            return [dict(row) for row in cursor] if reading else {"affected": cursor.rowcount}
    except sqlite3.Error as exc:
        raise WorkflowError("SQLite could not read the selected table") from exc


async def postgres_select(target, fields, params):
    probe = params.get("operation") == "Probe"
    reading = probe or params.get("operation", "Read") == "Read"
    statement, values = ("SELECT 1", []) if probe else sql_statement(params, "postgres")
    connection = None
    try:
        connection = await asyncpg.connect(
            host=target.hostname,
            port=target.port or 5432,
            user=fields["username"],
            password=fields["password"],
            database=fields["database"],
            ssl="verify-full",
            timeout=5,
            command_timeout=5,
        )
        async with connection.transaction(readonly=reading):
            await connection.execute("SET LOCAL statement_timeout = 3000")
            if not reading:
                status = await connection.execute(statement, *values)
                return {"affected": int(status.split()[-1])}
            records = await connection.fetch(statement, *values)
            return json.loads(json.dumps([dict(row) for row in records], default=str))
    except (OSError, TimeoutError, asyncpg.PostgresError) as exc:
        raise WorkflowError("PostgreSQL could not read the selected table") from exc
    finally:
        if connection:
            await connection.close(timeout=2)


async def redis_value(target, fields, params):
    try:
        database = int(fields["database"])
        if not 0 <= database <= 15 or not 1 <= len(params.get("key", "probe")) <= 200:
            raise ValueError
        client = Redis(
            host=target.hostname,
            port=target.port or 6379,
            db=database,
            username=fields["username"],
            password=fields["password"],
            ssl=True,
            socket_connect_timeout=4,
            socket_timeout=4,
            ssl_cert_reqs="required",
            ssl_check_hostname=True,
            decode_responses=True,
        )
        async with client:
            if params["operation"] == "Probe":
                return await client.ping()
            if params["operation"] == "Read":
                return {"value": await client.get(params["key"])}
            if params["operation"] == "Delete":
                return {"deleted": bool(await client.delete(params["key"]))}
            if params["operation"] == "Update":
                if not 1 <= params["ttl"] <= 86400 or len(params["value"].encode()) > 32_000:
                    raise ValueError
                return {
                    "updated": await client.set(
                        params["key"], params["value"], ex=params["ttl"], xx=True
                    )
                    is True
                }
            if not 1 <= params["ttl"] <= 86400 or len(params["value"].encode()) > 32_000:
                raise ValueError
            return {
                "created": await client.set(
                    params["key"], params["value"], ex=params["ttl"], nx=True
                )
                is True
            }
    except (RedisError, ValueError) as exc:
        raise WorkflowError("Redis could not complete the bounded operation") from exc


async def smtp_send(target, fields, params):
    try:
        if params.get("operation") == "Probe":
            async with aiosmtplib.SMTP(
                hostname=target.hostname,
                port=target.port or (465 if target.scheme == "smtps" else 587),
                use_tls=target.scheme == "smtps",
                start_tls=target.scheme == "smtp",
                validate_certs=True,
                timeout=6,
            ) as server:
                await server.login(fields["username"], fields["password"])
                await server.noop()
                return True
        sender = ADDRESS.validate_python(fields["username"])
        recipient = ADDRESS.validate_python(params["recipient"])
        if (
            any(character in params["subject"] for character in "\r\n")
            or len(params["subject"]) > 180
            or len(params["body"].encode()) > 45_000
        ):
            raise ValueError
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = sender, recipient, params["subject"]
        message.set_content(params["body"])
        await aiosmtplib.send(
            message,
            hostname=target.hostname,
            port=target.port or (465 if target.scheme == "smtps" else 587),
            username=fields["username"],
            password=fields["password"],
            validate_certs=True,
            use_tls=target.scheme == "smtps",
            start_tls=target.scheme == "smtp",
            timeout=6,
        )
        return {"state": "ACCEPTED"}
    except (aiosmtplib.SMTPException, OSError, ValueError, ValidationError) as exc:
        raise WorkflowError("SMTP delivery failed or has an uncertain status") from exc


def imap_headers(target, fields, params):
    try:
        with imaplib.IMAP4_SSL(
            target.hostname, target.port or 993, ssl_context=ssl.create_default_context(), timeout=6
        ) as client:
            client.login(fields["username"], fields["password"])
            code, data = client.select("INBOX", readonly=True)
            if params.get("operation") == "Probe":
                if code != "OK":
                    raise WorkflowError("IMAP inbox is unavailable")
                return True
            size = int(data[0]) if code == "OK" else 0
            output = []
            for number in range(size, max(0, size - min(10, max(1, params["limit"]))), -1):
                code, parts = client.fetch(
                    str(number), "BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID)]"
                )
                if code != "OK":
                    raise WorkflowError("IMAP could not read message headers")
                header = next((entry[1] for entry in parts if isinstance(entry, tuple)), b"")
                output.append(header[:4000].decode("utf-8", errors="replace"))
            return output
    except (OSError, imaplib.IMAP4.error, ValueError) as exc:
        raise WorkflowError("IMAP could not read the protected mailbox") from exc


async def probe_resource(row, fields):
    if row.destination not in {origin.strip() for origin in ResourceSettings().origins.split(",")}:
        raise WorkflowError("Destination is not enabled for backend integrations")
    target = urlsplit(row.destination)
    params = {"operation": "Probe", "path": "probe"}
    if target.scheme == "imaps":
        return await asyncio.to_thread(imap_headers, target, fields, params)
    if target.scheme in {"smtp", "smtps"}:
        return await smtp_send(target, fields, params)
    if target.scheme in {"ftps", "sftp"}:
        address = await resolve_public(
            target.hostname, target.port or (21 if target.scheme == "ftps" else 22)
        )
        if target.scheme == "ftps":
            return await asyncio.to_thread(ftps, target, address, fields, params, None)
        return await sftp(target, address, fields, params, None)
    if target.scheme == "mssql":
        return await asyncio.to_thread(
            mssql_select, target, fields, params, ResourceSettings().sql_server_ca_file
        )
    if target.scheme == "https" and row.kind == "AWS":
        from app.integrations.cloud_services import s3_probe

        return await s3_probe(target, fields)
    service = {
        "postgresql": postgres_select,
        "mysql": mysql_select,
        "mongodb": mongo_find,
        "rediss": redis_value,
    }.get(target.scheme)
    if service is None:
        raise WorkflowError("Choose a supported secure connection protocol")
    return await service(target, fields, params)


class ResourceRuntime:
    def __init__(self, node, mode, workflow_id, actor_id, execution_id=None):
        self.node = node
        self.mode = mode
        self.workflow_id = workflow_id
        self.actor_id = actor_id
        self.execution_id = execution_id

    async def credential(self, service, permitted):
        identifier = (
            self.node.credential_test_id
            if self.mode == "TEST"
            else self.node.credential_production_id
        )
        if not identifier:
            if self.mode == "TEST":
                return None, {}
            raise WorkflowError("Choose a production credential for this integration")
        async with Session.begin() as db:
            workflow = await db.get(Workflow, self.workflow_id)
            row = await scoped_credential(db, identifier, workflow, self.mode, lock=True)
            await verify_actor(db, row, workflow, self.actor_id)
            if row.kind != service or urlsplit(row.destination).scheme not in permitted:
                raise WorkflowError("The selected credential does not match this integration")
            if self.mode == "PRODUCTION" and row.destination not in {
                origin.strip() for origin in ResourceSettings().origins.split(",")
            }:
                raise WorkflowError("Destination is not enabled for backend integrations")
            fields = decrypt_secret(row.ciphertext, credential_aad(row))
            audit(
                db,
                row,
                "USED",
                actor_id=self.actor_id,
                execution_id=self.execution_id,
                result="MOCK" if self.mode == "TEST" else "AUTHORIZED",
            )
            return urlsplit(row.destination), fields

    async def websocket_call(self, params):
        identifier = (
            self.node.credential_test_id
            if self.mode == "TEST"
            else self.node.credential_production_id
        )
        row, fields = None, None
        if identifier:
            async with Session.begin() as db:
                workflow = await db.get(Workflow, self.workflow_id)
                row = await scoped_credential(db, identifier, workflow, self.mode, lock=True)
                await verify_actor(db, row, workflow, self.actor_id)
                if row.kind not in HTTP_KINDS:
                    raise WorkflowError("Choose an HTTP credential for WebSocket authentication")
                fields = decrypt_secret(row.ciphertext, credential_aad(row))
                audit(
                    db,
                    row,
                    "USED",
                    actor_id=self.actor_id,
                    execution_id=self.execution_id,
                    result="MOCK" if self.mode == "TEST" else "AUTHORIZED",
                )
        if self.mode == "TEST":
            return {"state": "MOCK", "body": self.node.mock_response}
        await integration_quota(self.node.type, identifier or self.workflow_id)
        return await websocket(params, row, fields)

    async def __call__(self, operation, params, value):
        if operation == "WEBSOCKET":
            return await self.websocket_call(params)
        if operation == "GATE":
            return await gate(self.node, self.mode, self.workflow_id, self.execution_id, params)
        if operation in {"FILE", "SQLITE"}:
            if self.mode == "TEST":
                return {"state": "MOCK", "body": self.node.mock_response}
            if operation == "SQLITE":
                return await asyncio.to_thread(sqlite_select, self.workflow_id, params)
            return await asyncio.to_thread(
                storage, self.workflow_id, self.mode, params["operation"], params["filename"], value
            )
        kind, schemes = {
            "POSTGRES": ("DATABASE", {"postgresql"}),
            "MYSQL": ("DATABASE", {"mysql"}),
            "MONGO": ("DATABASE", {"mongodb"}),
            "MSSQL": ("DATABASE", {"mssql"}),
            "FTP": ("FTP", {"ftps"}),
            "SFTP": ("SFTP", {"sftp"}),
            "S3": ("AWS", {"https"}),
            "TELEGRAM": ("BEARER", {"https"}),
            "TWILIO": ("BASIC", {"https"}),
            "REDIS": ("DATABASE", {"rediss"}),
            "SMTP": ("SMTP", {"smtp", "smtps"}),
            "IMAP": ("IMAP", {"imaps"}),
        }[operation]
        target, fields = await self.credential(kind, schemes)
        if self.mode == "TEST":
            return {"state": "MOCK", "body": self.node.mock_response}
        await integration_quota(
            self.node.type, self.node.credential_production_id or self.workflow_id
        )
        result = await self.run_authenticated(operation, target, fields, params, value)
        secrets = secret_variants(
            [
                value
                for name, value in fields.items()
                if name not in {"username", "database", "header"}
            ]
        )
        return redact(result, secrets)

    async def run_authenticated(self, operation, target, fields, params, value):
        if operation == "MSSQL":
            return await asyncio.to_thread(
                mssql_select, target, fields, params, ResourceSettings().sql_server_ca_file
            )
        if operation == "S3":
            return await s3_request(target, fields, params, value)
        if operation == "TELEGRAM":
            return await telegram_request(target, fields, params)
        if operation == "TWILIO":
            return await twilio_request(target, fields, params)
        if operation in {"FTP", "SFTP"}:
            address = await resolve_public(
                target.hostname, target.port or (21 if operation == "FTP" else 22)
            )
            if operation == "FTP":
                return await asyncio.to_thread(ftps, target, address, fields, params, value)
            return await sftp(target, address, fields, params, value)
        if operation == "IMAP":
            return await asyncio.to_thread(imap_headers, target, fields, params)
        return await {
            "POSTGRES": postgres_select,
            "MYSQL": mysql_select,
            "MONGO": mongo_find,
            "REDIS": redis_value,
            "SMTP": smtp_send,
        }[operation](target, fields, params)
