import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlencode, urlsplit

from defusedxml import ElementTree
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.engine.values import WorkflowError


@dataclass(frozen=True)
class Operation:
    method: str
    path: str


@dataclass(frozen=True)
class Connector:
    slug: str
    label: str
    category: str
    icon: str
    origin: str
    operations: dict[str, Operation]
    headers: tuple[tuple[str, str], ...] = ()
    checks_ok: bool = False
    version: int = 1


CONNECTORS = (
    Connector(
        "github",
        "GitHub",
        "Development",
        "Github",
        "https://api.github.com",
        {
            "Repository": Operation("GET", "/repos/{owner}/{repo}"),
            "List issues": Operation("GET", "/repos/{owner}/{repo}/issues"),
            "Create issue": Operation("POST", "/repos/{owner}/{repo}/issues"),
            "Update issue": Operation("PATCH", "/repos/{owner}/{repo}/issues/{issue}"),
            "List pull requests": Operation("GET", "/repos/{owner}/{repo}/pulls"),
        },
        (("Accept", "application/vnd.github+json"),),
    ),
    Connector(
        "slack",
        "Slack",
        "Communication",
        "Hash",
        "https://slack.com",
        {
            "Conversation details": Operation("GET", "/api/conversations.info"),
            "Send message": Operation("POST", "/api/chat.postMessage"),
            "Update message": Operation("POST", "/api/chat.update"),
            "Delete message": Operation("POST", "/api/chat.delete"),
        },
        checks_ok=True,
    ),
    Connector(
        "discord",
        "Discord",
        "Communication",
        "MessageCircle",
        "https://discord.com",
        {
            "Read messages": Operation("GET", "/api/v10/channels/{channel}/messages"),
            "Send message": Operation("POST", "/api/v10/channels/{channel}/messages"),
            "Edit message": Operation("PATCH", "/api/v10/channels/{channel}/messages/{message}"),
            "Delete message": Operation("DELETE", "/api/v10/channels/{channel}/messages/{message}"),
        },
    ),
    Connector(
        "notion",
        "Notion",
        "Productivity",
        "Book",
        "https://api.notion.com",
        {
            "Search": Operation("POST", "/v1/search"),
            "Read page": Operation("GET", "/v1/pages/{page}"),
            "Create page": Operation("POST", "/v1/pages"),
            "Update page": Operation("PATCH", "/v1/pages/{page}"),
        },
        (("Notion-Version", "2025-09-03"),),
    ),
    Connector(
        "stripe",
        "Stripe",
        "Business",
        "CreditCard",
        "https://api.stripe.com",
        {
            "List customers": Operation("GET", "/v1/customers"),
            "Read customer": Operation("GET", "/v1/customers/{customer}"),
            "List invoices": Operation("GET", "/v1/invoices"),
            "Read invoice": Operation("GET", "/v1/invoices/{invoice}"),
        },
    ),
    Connector(
        "google-sheets",
        "Google Sheets",
        "Productivity",
        "Table",
        "https://sheets.googleapis.com",
        {
            "Read values": Operation("GET", "/v4/spreadsheets/{spreadsheet}/values/{range}"),
            "Update values": Operation("PUT", "/v4/spreadsheets/{spreadsheet}/values/{range}"),
            "Append values": Operation(
                "POST", "/v4/spreadsheets/{spreadsheet}/values/{range}:append"
            ),
        },
    ),
    Connector(
        "google-drive",
        "Google Drive",
        "Storage",
        "Folder",
        "https://www.googleapis.com",
        {
            "List files": Operation("GET", "/drive/v3/files"),
            "Read file metadata": Operation("GET", "/drive/v3/files/{file}"),
            "Create metadata": Operation("POST", "/drive/v3/files"),
            "Update metadata": Operation("PATCH", "/drive/v3/files/{file}"),
        },
    ),
    Connector(
        "google-calendar",
        "Google Calendar",
        "Productivity",
        "CalendarClock",
        "https://www.googleapis.com",
        {
            "List events": Operation("GET", "/calendar/v3/calendars/{calendar}/events"),
            "Create event": Operation("POST", "/calendar/v3/calendars/{calendar}/events"),
            "Update event": Operation("PATCH", "/calendar/v3/calendars/{calendar}/events/{event}"),
            "Delete event": Operation("DELETE", "/calendar/v3/calendars/{calendar}/events/{event}"),
        },
    ),
    Connector(
        "trello",
        "Trello",
        "Productivity",
        "ClipboardList",
        "https://api.trello.com",
        {
            "Read board": Operation("GET", "/1/boards/{board}"),
            "List cards": Operation("GET", "/1/boards/{board}/cards"),
            "Create card": Operation("POST", "/1/cards"),
            "Update card": Operation("PUT", "/1/cards/{card}"),
            "Delete card": Operation("DELETE", "/1/cards/{card}"),
        },
    ),
)


def resources(origin, slug, label, category, icon, operations, headers=()):
    return Connector(
        slug,
        label,
        category,
        icon,
        origin,
        {name: Operation(method, path) for name, method, path in operations},
        headers,
    )


CONNECTORS += (
    resources(
        "https://graph.facebook.com",
        "whatsapp-business",
        "WhatsApp Business",
        "Communication",
        "MessageCircle",
        (("Send message", "POST", "/{api_version}/{phone}/messages"),),
    ),
    resources(
        "https://{server}",
        "jenkins",
        "Jenkins",
        "Development",
        "Network",
        (
            ("Read job", "GET", "/job/{job}/api/json"),
            ("Last successful build", "GET", "/job/{job}/lastSuccessfulBuild/api/json"),
        ),
    ),
    resources(
        "https://docs.googleapis.com",
        "google-docs",
        "Google Docs",
        "Productivity",
        "FileText",
        (
            ("Read document", "GET", "/v1/documents/{document}"),
            ("Create document", "POST", "/v1/documents"),
            ("Update document", "POST", "/v1/documents/{document}:batchUpdate"),
        ),
    ),
    resources(
        "https://forms.googleapis.com",
        "google-forms",
        "Google Forms",
        "Productivity",
        "ClipboardList",
        (
            ("Read form", "GET", "/v1/forms/{form}"),
            ("Create form", "POST", "/v1/forms"),
            ("Update form", "POST", "/v1/forms/{form}:batchUpdate"),
            ("List responses", "GET", "/v1/forms/{form}/responses"),
        ),
    ),
    resources(
        "https://graph.microsoft.com",
        "outlook",
        "Outlook",
        "Communication",
        "Inbox",
        (
            ("List messages", "GET", "/v1.0/me/messages"),
            ("Read message", "GET", "/v1.0/me/messages/{message}"),
            ("Send message", "POST", "/v1.0/me/sendMail"),
        ),
    ),
    resources(
        "https://graph.microsoft.com",
        "teams",
        "Microsoft Teams",
        "Communication",
        "MessageCircle",
        (
            ("List joined teams", "GET", "/v1.0/me/joinedTeams"),
            ("List channel messages", "GET", "/v1.0/teams/{team}/channels/{channel}/messages"),
            ("Send channel message", "POST", "/v1.0/teams/{team}/channels/{channel}/messages"),
        ),
    ),
    resources(
        "https://api.dropboxapi.com",
        "dropbox",
        "Dropbox",
        "Storage",
        "Folder",
        (
            ("List folder", "POST", "/2/files/list_folder"),
            ("Read metadata", "POST", "/2/files/get_metadata"),
            ("Create folder", "POST", "/2/files/create_folder_v2"),
            ("Delete file or folder", "POST", "/2/files/delete_v2"),
        ),
    ),
    resources(
        "https://api.airtable.com",
        "airtable",
        "Airtable",
        "Productivity",
        "Table",
        (
            ("List records", "GET", "/v0/{base}/{table}"),
            ("Read record", "GET", "/v0/{base}/{table}/{record}"),
            ("Create record", "POST", "/v0/{base}/{table}"),
            ("Update record", "PATCH", "/v0/{base}/{table}/{record}"),
            ("Delete record", "DELETE", "/v0/{base}/{table}/{record}"),
        ),
    ),
    resources(
        "https://app.asana.com",
        "asana",
        "Asana",
        "Productivity",
        "ClipboardList",
        (
            ("List project tasks", "GET", "/api/1.0/projects/{project}/tasks"),
            ("Read task", "GET", "/api/1.0/tasks/{task}"),
            ("Create task", "POST", "/api/1.0/tasks"),
            ("Update task", "PUT", "/api/1.0/tasks/{task}"),
            ("Delete task", "DELETE", "/api/1.0/tasks/{task}"),
        ),
    ),
    resources(
        "https://api.clickup.com",
        "clickup",
        "ClickUp",
        "Productivity",
        "ClipboardList",
        (
            ("List tasks", "GET", "/api/v2/list/{list}/task"),
            ("Create task", "POST", "/api/v2/list/{list}/task"),
            ("Read task", "GET", "/api/v2/task/{task}"),
            ("Update task", "PUT", "/api/v2/task/{task}"),
            ("Delete task", "DELETE", "/api/v2/task/{task}"),
        ),
    ),
    resources(
        "https://{tenant}.atlassian.net",
        "jira",
        "Jira",
        "Productivity",
        "ClipboardList",
        (
            ("Search issues", "POST", "/rest/api/3/search/jql"),
            ("Read issue", "GET", "/rest/api/3/issue/{issue}"),
            ("Create issue", "POST", "/rest/api/3/issue"),
            ("Update issue", "PUT", "/rest/api/3/issue/{issue}"),
            ("Delete issue", "DELETE", "/rest/api/3/issue/{issue}"),
        ),
    ),
    resources(
        "https://api.hubapi.com",
        "hubspot",
        "HubSpot",
        "Business",
        "Users",
        (
            ("List contacts", "GET", "/crm/v3/objects/contacts"),
            ("Read contact", "GET", "/crm/v3/objects/contacts/{contact}"),
            ("Search contacts", "POST", "/crm/v3/objects/contacts/search"),
            ("Create contact", "POST", "/crm/v3/objects/contacts"),
            ("Update contact", "PATCH", "/crm/v3/objects/contacts/{contact}"),
            ("Archive contact", "DELETE", "/crm/v3/objects/contacts/{contact}"),
        ),
    ),
    resources(
        "https://{tenant}.my.salesforce.com",
        "salesforce",
        "Salesforce",
        "Business",
        "Users",
        (
            ("Read account", "GET", "/services/data/v62.0/sobjects/Account/{account}"),
            ("Create account", "POST", "/services/data/v62.0/sobjects/Account"),
            ("Update account", "PATCH", "/services/data/v62.0/sobjects/Account/{account}"),
            ("Delete account", "DELETE", "/services/data/v62.0/sobjects/Account/{account}"),
        ),
    ),
    resources(
        "https://{tenant}.myshopify.com",
        "shopify",
        "Shopify",
        "Business",
        "ShoppingBag",
        (("Admin GraphQL query or mutation", "POST", "/admin/api/2026-07/graphql.json"),),
    ),
    resources(
        "https://api.razorpay.com",
        "razorpay",
        "Razorpay",
        "Business",
        "CreditCard",
        (
            ("List orders", "GET", "/v1/orders"),
            ("Read order", "GET", "/v1/orders/{order}"),
            ("List payments", "GET", "/v1/payments"),
            ("Read payment", "GET", "/v1/payments/{payment}"),
        ),
    ),
    resources(
        "https://gitlab.com",
        "gitlab",
        "GitLab",
        "Development",
        "GitBranch",
        (
            ("List merge requests", "GET", "/api/v4/projects/{project}/merge_requests"),
            ("Read merge request", "GET", "/api/v4/projects/{project}/merge_requests/{request}"),
            ("Create issue", "POST", "/api/v4/projects/{project}/issues"),
            ("Update issue", "PUT", "/api/v4/projects/{project}/issues/{issue}"),
        ),
    ),
    resources(
        "https://{tenant}.supabase.co",
        "supabase",
        "Supabase",
        "Databases",
        "Database",
        (
            ("Read rows", "GET", "/rest/v1/{table}"),
            ("Insert rows", "POST", "/rest/v1/{table}"),
            ("Update rows", "PATCH", "/rest/v1/{table}"),
            ("Delete rows", "DELETE", "/rest/v1/{table}"),
        ),
    ),
    resources(
        "https://firestore.googleapis.com",
        "firebase",
        "Firebase",
        "Databases",
        "Database",
        (
            (
                "Read document",
                "GET",
                "/v1/projects/{project}/databases/(default)/documents/{collection}/{document}",
            ),
            (
                "Create document",
                "POST",
                "/v1/projects/{project}/databases/(default)/documents/{collection}",
            ),
            (
                "Update document",
                "PATCH",
                "/v1/projects/{project}/databases/(default)/documents/{collection}/{document}",
            ),
            (
                "Delete document",
                "DELETE",
                "/v1/projects/{project}/databases/(default)/documents/{collection}/{document}",
            ),
        ),
    ),
)


def connector_origin(connector, arguments):
    if connector.slug == "jenkins":
        server = arguments.get("server", "")
        if not isinstance(server, str) or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9.-]{1,170}", server
        ):
            raise WorkflowError("Provide the Jenkins server hostname")
        return "https://" + server
    if "{tenant}" not in connector.origin:
        return connector.origin
    tenant = arguments.get("tenant", "")
    if not isinstance(tenant, str) or not re.fullmatch(
        r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,60}[a-zA-Z0-9])?", tenant
    ):
        raise WorkflowError("Provide the provider tenant name without a URL")
    return connector.origin.format(tenant=tenant)


def expand_path(path, arguments):
    try:
        escaped = {}
        for key, value in arguments.items():
            if (
                not isinstance(value, (str, int))
                or value in {"", ".", ".."}
                or len(str(value)) > 250
            ):
                raise ValueError
            escaped[key] = quote(str(value), safe="")
        return path.format_map(escaped)
    except (KeyError, ValueError) as exc:
        raise WorkflowError("Provide valid resource identifiers for this operation") from exc


def provider_executor(connector):
    async def call(ctx, params):
        operation = connector.operations[params["operation"]]
        if not isinstance(params["arguments"], dict) or not isinstance(params["query"], dict):
            raise WorkflowError("Provider arguments and query must be JSON objects")
        if any(
            key.casefold() in {"token", "access_token", "key", "auth", "password", "api_key"}
            or not isinstance(value, (str, bool, int, float))
            for key, value in params["query"].items()
        ):
            raise WorkflowError(
                "Use credentials for provider authentication and scalar query values"
            )
        if connector.slug == "whatsapp-business":
            api_version = params["arguments"].get("api_version", "")
            phone = params["arguments"].get("phone", "")
            if not re.fullmatch(r"v[0-9]{1,2}[.]0", str(api_version)) or not str(phone).isdecimal():
                raise WorkflowError("Provide a Graph API version and business phone number ID")
        if (
            connector.slug == "supabase"
            and operation.method in {"PATCH", "DELETE"}
            and not any(
                key != "limit"
                and isinstance(value, str)
                and value.startswith("eq.")
                and len(value) > 3
                for key, value in params["query"].items()
            )
        ):
            raise WorkflowError("Supabase updates and deletes require a filter")
        origin = connector_origin(connector, params["arguments"])
        path = expand_path(operation.path, params["arguments"])
        query = "?" + urlencode(params["query"]) if params["query"] else ""
        body = params["body"] if operation.method in {"POST", "PUT", "PATCH"} else None
        result = await ctx.http(
            origin + path + query,
            operation.method,
            {},
            body,
            protocol_headers=dict(connector.headers),
        )
        if (
            connector.checks_ok
            and not result.get("mock")
            and (not isinstance(result.get("body"), dict) or result["body"].get("ok") is not True)
        ):
            raise WorkflowError("Provider rejected the operation")
        return result

    return call


class CustomOperation(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(min_length=1, max_length=220)


class CustomConnector(BaseModel):
    slug: str = Field(pattern=r"^custom-[a-z0-9][a-z0-9-]{0,49}$")
    label: str = Field(min_length=1, max_length=80)
    version: int = Field(ge=1, le=1000)
    origin: str = Field(max_length=220)
    operations: dict[str, CustomOperation] = Field(min_length=1, max_length=12)


class CustomCatalogSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="FLOWENGINE_", extra="ignore")
    custom_nodes: list[CustomConnector] = Field(default_factory=list, max_length=30)


def custom_catalog():
    registered = set()
    for entry in CustomCatalogSettings().custom_nodes:
        identity = entry.slug, entry.version
        if identity in registered:
            raise WorkflowError("Custom node versions must be unique")
        registered.add(identity)
        address = urlsplit(entry.origin)
        if (
            address.scheme != "https"
            or not address.hostname
            or address.port not in {None, 443}
            or address.username is not None
            or address.password is not None
            or address.path
            or address.query
            or address.fragment
            or "%" in address.netloc
        ):
            raise WorkflowError("Custom nodes require a fixed HTTPS origin")
        operations = {}
        for name, operation in entry.operations.items():
            if (
                not 1 <= len(name) <= 70
                or not re.fullmatch(r"/[A-Za-z0-9._:/{}-]*", operation.path)
                or operation.path.startswith("//")
                or ".." in operation.path
            ):
                raise WorkflowError("Custom operations require explicit HTTPS resource paths")
            operations[name] = Operation(operation.method, operation.path)
        yield Connector(
            entry.slug,
            entry.label,
            "Development",
            "Plug",
            entry.origin,
            operations,
            version=entry.version,
        )


async def rss(ctx, params):
    response = await ctx.http(
        params["url"],
        "GET",
        {"Accept": "application/rss+xml, application/atom+xml, application/xml"},
        None,
    )
    if response.get("mock"):
        return response
    raw = response.get("body")
    if not isinstance(raw, str):
        raise WorkflowError("RSS endpoint must return XML text")
    try:
        document = ElementTree.fromstring(raw)
    except (ElementTree.ParseError, ValueError) as exc:
        raise WorkflowError("RSS endpoint returned invalid XML") from exc
    entries = list(document.findall("./channel/item")) + list(document.findall("./{*}entry"))
    return [
        {
            "title": item.findtext("{*}title", default="")[:500],
            "link": next(
                (link.get("href") or (link.text or "") for link in item.findall("{*}link")), ""
            )[:2000],
            "summary": (item.findtext("{*}description") or item.findtext("{*}summary") or "")[
                :2500
            ],
        }
        for item in entries[: max(1, min(30, params["limit"]))]
    ]
