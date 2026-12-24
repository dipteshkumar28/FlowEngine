import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from urllib.parse import quote, urlencode

from app.engine.values import WorkflowError
from app.integrations.local_storage import decode_file
from app.nodes.network import request_public
from app.services.vault import request_headers


def hashed(value):
    return hashlib.sha256(value).hexdigest()


def s3_signature(fields, region, method, host, path, query, payload, stamp):
    date = stamp.strftime("%Y%m%d")
    moment = stamp.strftime("%Y%m%dT%H%M%SZ")
    headers = {"host": host, "x-amz-content-sha256": hashed(payload), "x-amz-date": moment}
    if fields.get("session_token"):
        headers["x-amz-security-token"] = fields["session_token"]
    ordered = sorted(headers)
    names = ";".join(ordered)
    canonical = "\n".join(
        [
            method,
            path,
            query,
            "".join(f"{key}:{headers[key]}\n" for key in ordered),
            names,
            headers["x-amz-content-sha256"],
        ]
    )
    scope = f"{date}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", moment, scope, hashed(canonical.encode())])
    key = ("AWS4" + fields["secret_key"]).encode()
    for component in (date, region, "s3", "aws4_request"):
        key = hmac.digest(key, component.encode(), "sha256")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers.pop("host")
    headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={fields['access_key']}/{scope}, "
        f"SignedHeaders={names}, Signature={signature}"
    )
    return headers


async def s3_request(target, fields, params, value):
    region, bucket, key = params["region"], params["bucket"], params["key"]
    if not re.fullmatch(r"[a-z]{2}-(?:[a-z]+-){1,3}[1-9][0-9]?", region) or not re.fullmatch(
        r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket
    ):
        raise WorkflowError("Provide an AWS region and an ordinary S3 bucket name")
    host = f"s3.{region}.amazonaws.com"
    if target.hostname != host or target.port not in {None, 443}:
        raise WorkflowError("Choose the regional S3 origin bound to this credential")
    operation = params["operation"]
    if operation != "List objects" and (
        not key
        or len(key.encode()) > 1024
        or any(part in {"", ".", ".."} for part in key.split("/"))
    ):
        raise WorkflowError("Provide a bounded object key without relative path components")
    path = "/" + bucket
    query = ""
    if operation == "List objects":
        query = urlencode({"list-type": 2, "max-keys": 100})
    else:
        path += "/" + quote(key, safe="/")
    method = {"List objects": "GET", "Download": "GET", "Upload": "PUT", "Delete object": "DELETE"}[
        operation
    ]
    payload = decode_file(value) if method == "PUT" else b""
    auth = s3_signature(fields, region, method, host, path, query, payload, datetime.now(UTC))
    return await request_public(
        "https://" + host + path + ("?" + query if query else ""),
        method,
        {},
        payload if method == "PUT" else None,
        authenticated=auth,
        raw_body=method == "PUT",
        binary=operation == "Download",
    )


async def s3_probe(target, fields):
    match = re.fullmatch(r"s3\.([a-z0-9-]+)\.amazonaws\.com", target.hostname or "")
    if not match or target.port not in {None, 443}:
        raise WorkflowError("Choose the regional S3 origin bound to this credential")
    auth = s3_signature(fields, match[1], "GET", target.hostname, "/", "", b"", datetime.now(UTC))
    await request_public("https://" + target.hostname + "/", "GET", {}, None, authenticated=auth)
    return True


async def telegram_request(target, fields, params):
    if target.hostname != "api.telegram.org" or target.port not in {None, 443}:
        raise WorkflowError("Choose the official Telegram API origin")
    token = fields["token"]
    if not re.fullmatch(r"[0-9]{4,20}:[A-Za-z0-9_-]{18,100}", token):
        raise WorkflowError("Telegram credential needs a bot token")
    method = params["operation"]
    message = params["message"]
    channel = params["chat"]
    if method == "Send message" and (
        not 1 <= len(message) <= 4096
        or not re.fullmatch(r"@[A-Za-z0-9_]{3,64}|-?[0-9]{1,20}", channel)
    ):
        raise WorkflowError("Provide a valid Telegram chat and bounded message")
    path = "https://api.telegram.org/bot" + token
    if method == "Send message":
        result = await request_public(
            path + "/sendMessage", "POST", {}, {"chat_id": channel, "text": message}
        )
    else:
        result = await request_public(path + "/getMe", "GET", {}, None)
    data = result.get("body")
    if not isinstance(data, dict) or data.get("ok") is not True or token in json.dumps(data):
        raise WorkflowError("Telegram could not confirm the operation")
    return data["result"]


async def twilio_request(target, fields, params):
    if target.hostname != "api.twilio.com" or target.port not in {None, 443}:
        raise WorkflowError("Choose the official Twilio API origin")
    sid = fields["username"]
    if not re.fullmatch(r"AC[0-9a-fA-F]{32}", sid):
        raise WorkflowError("Use the Twilio Account SID as the Basic username")
    root = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages"
    if params["operation"] == "Read message":
        message = params["message_id"]
        if not re.fullmatch(r"(?:SM|MM)[0-9a-fA-F]{32}", message):
            raise WorkflowError("Enter a valid Twilio message SID")
        return await request_public(
            root + "/" + message + ".json",
            "GET",
            {},
            None,
            authenticated=request_headers("BASIC", fields),
        )
    if (
        any(
            not re.fullmatch(r"\+[1-9][0-9]{7,14}", params[name])
            for name in ("sender", "recipient")
        )
        or not 1 <= len(params["body"]) <= 900
    ):
        raise WorkflowError("Use valid E.164 numbers and a bounded SMS message")
    return await request_public(
        root + ".json",
        "POST",
        {"Content-Type": "application/x-www-form-urlencoded"},
        urlencode(
            {"From": params["sender"], "To": params["recipient"], "Body": params["body"]}
        ).encode(),
        authenticated=request_headers("BASIC", fields),
        raw_body=True,
    )
