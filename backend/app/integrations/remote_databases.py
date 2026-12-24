import json
import ssl

import aiomysql
import pytds
from bson import ObjectId
from bson.json_util import dumps
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from app.engine.values import WorkflowError


def mssql_select(target, fields, params, ca_file):
    from app.integrations.resource_runtime import sql_statement

    if not ca_file:
        raise WorkflowError("Configure the SQL Server CA certificate on the backend")
    probe = params.get("operation") == "Probe"
    statement, values = ("SELECT 1", []) if probe else sql_statement(params, "mssql")
    reading = probe or params.get("operation", "Read") == "Read"
    try:
        with pytds.connect(
            target.hostname,
            port=target.port or 1433,
            database=fields["database"],
            user=fields["username"],
            password=fields["password"],
            login_timeout=5,
            timeout=5,
            readonly=reading,
            autocommit=True,
            as_dict=True,
            cafile=ca_file,
            validate_host=True,
            enc_login_only=False,
            disable_connect_retry=True,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(statement, values)
                return (
                    json.loads(json.dumps(cursor.fetchall(), default=str))
                    if reading
                    else {"affected": cursor.rowcount}
                )
    except (OSError, pytds.Error) as exc:
        raise WorkflowError("SQL Server could not read the selected table") from exc


async def mysql_select(target, fields, params):
    from app.integrations.resource_runtime import sql_statement

    probe = params.get("operation") == "Probe"
    statement, values = ("SELECT 1", []) if probe else sql_statement(params, "mysql")
    reading = probe or params.get("operation", "Read") == "Read"
    connection = None
    try:
        connection = await aiomysql.connect(
            host=target.hostname,
            port=target.port or 3306,
            user=fields["username"],
            password=fields["password"],
            db=fields["database"],
            ssl=ssl.create_default_context(),
            connect_timeout=5,
            autocommit=True,
            local_infile=False,
        )
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(statement, values)
            return (
                json.loads(json.dumps(await cursor.fetchall(), default=str))
                if reading
                else {"affected": cursor.rowcount}
            )
    except (OSError, aiomysql.Error) as exc:
        raise WorkflowError("MySQL could not read the selected table") from exc
    finally:
        if connection:
            connection.close()


async def mongo_find(target, fields, params):
    from app.integrations.resource_runtime import IDENTIFIER

    probe = params.get("operation") == "Probe"
    collection = params.get("collection", "probe")
    field = params.get("filter_column", "")
    value = params.get("filter_value")
    if not IDENTIFIER.fullmatch(collection) or (
        field and (not IDENTIFIER.fullmatch(field) or type(value) not in {str, int, bool, float})
    ):
        raise WorkflowError("Choose a collection and scalar equality filter")
    if field == "_id" and ObjectId.is_valid(value):
        value = ObjectId(value)
    operation = params.get("operation", "Read")
    data = params.get("values", {})
    if operation in {"Create", "Update"} and (
        not 1 <= len(data) <= 30 or any(not IDENTIFIER.fullmatch(key) for key in data)
    ):
        raise WorkflowError("Provide a bounded MongoDB document with ordinary field names")
    if operation in {"Update", "Delete"} and not field:
        raise WorkflowError("MongoDB update and delete require a scalar equality filter")
    query = {field: value} if field else {}
    try:
        async with AsyncMongoClient(
            target.hostname,
            target.port or 27017,
            username=fields["username"],
            password=fields["password"],
            tls=True,
            directConnection=True,
            authSource=fields["database"],
            serverSelectionTimeoutMS=5000,
            socketTimeoutMS=5000,
        ) as connection:
            if probe:
                return await connection[fields["database"]].command("ping")
            selected = connection[fields["database"]][collection]
            if operation == "Create":
                return {"id": str((await selected.insert_one(data)).inserted_id)}
            if operation == "Update":
                return {
                    "affected": (await selected.update_one(query, {"$set": data})).modified_count
                }
            if operation == "Delete":
                return {"affected": (await selected.delete_one(query)).deleted_count}
            rows = selected.find(query, limit=min(100, max(1, params["limit"])), max_time_ms=3000)
            return json.loads(dumps([row async for row in rows]))
    except (PyMongoError, OSError, ValueError) as exc:
        raise WorkflowError("MongoDB could not read the selected collection") from exc
