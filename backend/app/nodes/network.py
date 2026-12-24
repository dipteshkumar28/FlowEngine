import asyncio
import base64
import ipaddress
import json
import logging
import socket

import httpx

from app.engine.values import MAX_BYTES, RetryableWorkflowError, WorkflowError

SAFE_HEADERS = {"accept", "accept-language", "content-type"}
PUBLIC_PORTS = {"http": 80, "https": 443}

# Some provider protocols carry authentication in the URL path.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def public_address(address):
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo):
        raise WorkflowError("Only public network destinations are allowed")
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local:
        raise WorkflowError("Only public network destinations are allowed")
    # Prevent IPv6 translation of otherwise blocked IPv4 destinations.
    if ip.version == 6 and (ip.is_site_local or ip not in ipaddress.ip_network("2000::/3")):
        raise WorkflowError("Only public network destinations are allowed")
    return str(ip)


async def resolve_public(host, port):
    try:
        records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(public_address(entry[-1][0]) for entry in records))
    except (OSError, ValueError) as exc:
        if isinstance(exc, WorkflowError):
            raise
        raise WorkflowError("Public hostname did not resolve") from exc
    if not addresses:
        raise WorkflowError("Public hostname did not resolve")
    return addresses[0]


async def request_public(
    url,
    method,
    headers,
    body,
    *,
    authenticated=None,
    protocol_headers=None,
    raw_body=False,
    binary=False,
):
    try:
        origin = httpx.URL(url)
        if (
            origin.scheme not in PUBLIC_PORTS
            or not origin.host
            or origin.userinfo
            or origin.fragment
            or len(url) > 2048
            or "%" in origin.host
        ):
            raise WorkflowError("Provide an HTTP or HTTPS URL on a public host")
        if authenticated and origin.scheme != "https":
            raise WorkflowError("Credentials require HTTPS")
        port = PUBLIC_PORTS[origin.scheme]
        if origin.port is not None and origin.port != port:
            raise WorkflowError("Use the default public HTTP or HTTPS port")
        host = origin.raw_host.decode("ascii")
        ip = await resolve_public(host, port)
        pinned = origin.copy_with(host=ip)
        outgoing = {"Host": f"[{host}]" if ":" in host else host, "Accept-Encoding": "identity"}
        for key, value in headers.items():
            if key.lower() not in SAFE_HEADERS or not isinstance(value, str) or len(value) > 512:
                raise WorkflowError(
                    "Only Accept, Accept-Language and Content-Type headers are supported"
                )
            outgoing[key] = value
        if protocol_headers:
            outgoing.update(protocol_headers)
        if authenticated:
            outgoing.update(authenticated)
        payload = {"content": body} if raw_body else {"json": body}
        if raw_body and (not isinstance(body, bytes) or len(body) > MAX_BYTES):
            raise WorkflowError("HTTP request body is too large or not binary")
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=8) as client:
            async with client.stream(
                method, pinned, headers=outgoing, extensions={"sni_hostname": host}, **payload
            ) as response:
                if 300 <= response.status_code < 400:
                    raise WorkflowError("HTTP redirects are disabled")
                if response.status_code in {429, 502, 503, 504}:
                    raise RetryableWorkflowError(
                        f"Remote server returned HTTP {response.status_code}"
                    )
                if response.is_error:
                    raise WorkflowError(f"Remote server returned HTTP {response.status_code}")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise WorkflowError("Compressed HTTP responses are disabled")
                data = bytearray()
                async for chunk in response.aiter_raw(chunk_size=8192):
                    if len(data) + len(chunk) > (80_000 if binary else MAX_BYTES):
                        raise WorkflowError("HTTP response exceeds the size limit")
                    data.extend(chunk)
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                if binary:
                    return {
                        "status": response.status_code,
                        "content_type": content_type,
                        "base64": base64.b64encode(data).decode(),
                    }
                try:
                    value = (
                        None
                        if not data
                        else (
                            json.loads(data)
                            if content_type.endswith("json")
                            else data.decode("utf-8")
                        )
                    )
                except (UnicodeError, ValueError, RecursionError) as exc:
                    raise WorkflowError(
                        "HTTP response must contain valid UTF-8 text or JSON"
                    ) from exc
                return {"status": response.status_code, "content_type": content_type, "body": value}
    except (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
        raise RetryableWorkflowError("Public HTTP request was interrupted") from exc
    except (httpx.HTTPError, UnicodeError, httpx.InvalidURL) as exc:
        raise WorkflowError("Public HTTP request failed") from exc


async def http_request(ctx, params):
    return await ctx.http(params["url"], params["method"], params["headers"], params["body"])


async def rest_api(ctx, params):
    if params["path"].startswith("//") or not params["path"].startswith("/"):
        raise WorkflowError("REST resource path must begin with one slash")
    base = httpx.URL(params["url"])
    if base.query or base.fragment:
        raise WorkflowError("REST base URL cannot include a query or fragment")
    url = params["url"].rstrip("/") + params["path"]
    return await ctx.http(url, params["method"], params["headers"], params["body"])


async def graphql(ctx, params):
    if not params["query"].strip():
        raise WorkflowError("Provide a GraphQL operation")
    result = await ctx.http(
        params["url"],
        "POST",
        {},
        {
            "query": params["query"],
            "variables": params["variables"],
        },
    )
    if isinstance(result["body"], dict) and result["body"].get("errors"):
        raise WorkflowError("GraphQL server returned operation errors")
    return result
