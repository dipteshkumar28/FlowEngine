import asyncio
from dataclasses import dataclass, field
from typing import Callable

from app.engine.values import (
    TEMPLATE,
    RetryableWorkflowError,
    WorkflowError,
    bounded,
    expression_tree,
    resolve,
)
from app.integrations.catalog import CONNECTORS, custom_catalog, provider_executor, rss
from app.integrations.local_storage import convert, extract
from app.nodes import logic, network, reports, transforms


@dataclass(frozen=True)
class Parameter:
    kind: str
    default: object
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Spec:
    slug: str
    label: str
    category: str
    icon: str
    executor: Callable
    parameters: dict[str, Parameter] = field(default_factory=dict)
    outputs: tuple[str, ...] = ("main",)
    trigger: str | None = None
    dynamic_ports: str | None = None
    version: int = 1
    timeout: int = 5
    retries: int = 2
    asynchronous: bool = False
    credentials: tuple[str, ...] = ()
    test_behavior: str = "sample"


def text(default=""):
    return Parameter("text", default)


def expression(default):
    return Parameter("expression", default)


def choice(default, *options):
    return Parameter("select", default, options)


def data(default):
    return Parameter("json", default)


def count(default):
    return Parameter("integer", default)


def toggle(default=False):
    return Parameter("boolean", default)


def logic_node(slug, label, icon, executor, parameters=None, **kwargs):
    return Spec(slug, label, "Logic", icon, executor, parameters or {}, **kwargs)


def transform(slug, label, icon, executor, **parameters):
    return Spec(slug, label, "Transformations", icon, executor, parameters)


METHOD = choice("GET", "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
HTTP_FIELDS = {"url": text("https://"), "method": METHOD, "headers": data({}), "body": data(None)}


def durable(slug, label, **parameters):
    # Loaded lazily to keep the registry independent from the persistence layer.
    def full_workflow(_context, _parameters):
        raise WorkflowError("This node requires a durable workflow execution")

    return Spec(
        slug, label, "Durable", "Layers", full_workflow, parameters, test_behavior="full workflow"
    )


async def gmail_send(ctx, params):
    if ctx.gmail is None:
        raise WorkflowError("Gmail sending requires a workflow execution")
    return await ctx.gmail(
        params["recipient"], params["subject"], params["body"], params["purpose"]
    )


def webhook_response(ctx, params):
    status = params["status"]
    if status < 200 or status > 599 or 300 <= status < 400:
        raise WorkflowError("Choose a non-redirect HTTP status from 200 to 599")
    return {"status": status, "body": ctx.input if params["body"] is None else params["body"]}


def catalog_spec(connector):
    return Spec(
        connector.slug,
        connector.label,
        connector.category,
        connector.icon,
        provider_executor(connector),
        {
            "operation": choice(next(iter(connector.operations)), *connector.operations),
            "arguments": data({}),
            "query": data({}),
            "body": data(None),
        },
        asynchronous=True,
        credentials=("API_KEY", "BEARER", "BASIC", "OAUTH"),
        version=connector.version,
        timeout=12,
    )


def resource_executor(operation):
    async def call(ctx, params):
        if ctx.resource is None:
            raise WorkflowError("This integration requires a workflow execution")
        return await ctx.resource(operation, params, ctx.input)

    return call


READ_OPTIONS = {
    "operation": choice("Read", "Read", "Create", "Update", "Delete"),
    "values": data({}),
    "table": text(),
    "filter_column": text(),
    "filter_value": data(None),
    "limit": count(30),
}


async def gate_execution(ctx, params):
    if ctx.resource is None:
        raise WorkflowError("Execution gate requires a workflow execution")
    if await ctx.resource("GATE", params, ctx.input):
        return ctx.branch(main=ctx.input)
    return ctx.branch(rejected=ctx.input)


def notification(ctx, params):
    return {"notice": params["message"][:1000], "data": ctx.input}


TRANSFER_OPTIONS = {"operation": choice("Download", "Download", "Upload"), "path": text("file.txt")}


SPECS = (
    Spec(
        "mssql",
        "Microsoft SQL Server",
        "Databases",
        "Database",
        resource_executor("MSSQL"),
        READ_OPTIONS,
        asynchronous=True,
        credentials=("DATABASE",),
        timeout=15,
    ),
    Spec(
        "amazon-s3",
        "Amazon S3",
        "Storage",
        "Archive",
        resource_executor("S3"),
        {
            "operation": choice(
                "List objects", "List objects", "Download", "Upload", "Delete object"
            ),
            "region": text("us-east-1"),
            "bucket": text(),
            "key": text(),
        },
        asynchronous=True,
        credentials=("AWS",),
        timeout=15,
    ),
    Spec(
        "telegram",
        "Telegram",
        "Communication",
        "MessageCircle",
        resource_executor("TELEGRAM"),
        {
            "operation": choice("Bot details", "Bot details", "Send message"),
            "chat": text(),
            "message": text(),
        },
        asynchronous=True,
        credentials=("BEARER",),
        timeout=10,
    ),
    Spec(
        "twilio",
        "Twilio",
        "Communication",
        "Inbox",
        resource_executor("TWILIO"),
        {
            "operation": choice("Read message", "Read message", "Send SMS"),
            "message_id": text(),
            "sender": text(),
            "recipient": text(),
            "body": text(),
        },
        asynchronous=True,
        credentials=("BASIC",),
        timeout=10,
    ),
    Spec(
        "mysql",
        "MySQL",
        "Databases",
        "Database",
        resource_executor("MYSQL"),
        READ_OPTIONS,
        asynchronous=True,
        credentials=("DATABASE",),
        timeout=12,
    ),
    Spec(
        "mongodb",
        "MongoDB",
        "Databases",
        "Database",
        resource_executor("MONGO"),
        {
            "collection": text(),
            "operation": choice("Read", "Read", "Create", "Update", "Delete"),
            "values": data({}),
            "filter_column": text(),
            "filter_value": data(None),
            "limit": count(30),
        },
        asynchronous=True,
        credentials=("DATABASE",),
        timeout=12,
    ),
    Spec(
        "ftp",
        "FTP over TLS",
        "Networking",
        "Folder",
        resource_executor("FTP"),
        TRANSFER_OPTIONS,
        asynchronous=True,
        credentials=("FTP",),
        timeout=20,
    ),
    Spec(
        "sftp",
        "SFTP",
        "Networking",
        "Folder",
        resource_executor("SFTP"),
        TRANSFER_OPTIONS,
        asynchronous=True,
        credentials=("SFTP",),
        timeout=20,
    ),
    Spec(
        "websocket",
        "WebSocket",
        "Networking",
        "Network",
        resource_executor("WEBSOCKET"),
        {
            "operation": choice("Receive", "Receive", "Send and receive"),
            "url": text(),
            "message": text(),
        },
        asynchronous=True,
        credentials=("API_KEY", "BEARER", "BASIC", "OAUTH"),
        timeout=15,
    ),
    Spec(
        "idempotency",
        "Idempotency",
        "Utilities",
        "LockKeyhole",
        gate_execution,
        {"key": text()},
        outputs=("main", "rejected"),
        asynchronous=True,
    ),
    Spec(
        "rate-limit",
        "Rate Limit",
        "Utilities",
        "Clock",
        gate_execution,
        {"key": text("default"), "limit": count(10), "window_seconds": count(60)},
        outputs=("main", "rejected"),
        asynchronous=True,
    ),
    Spec(
        "notification",
        "Notification",
        "Utilities",
        "Bell",
        notification,
        {"message": text("Workflow update")},
    ),
    Spec(
        "local-storage",
        "Local Storage",
        "Storage",
        "Folder",
        resource_executor("FILE"),
        {"operation": choice("Read", "Read", "Write"), "filename": text("file.txt")},
        asynchronous=True,
    ),
    Spec(
        "file-upload",
        "File Upload",
        "Storage",
        "Folder",
        resource_executor("FILE"),
        {"operation": choice("Write", "Write"), "filename": text("file.txt")},
        asynchronous=True,
    ),
    Spec(
        "file-download",
        "File Download",
        "Storage",
        "Folder",
        resource_executor("FILE"),
        {"operation": choice("Read", "Read"), "filename": text("file.txt")},
        asynchronous=True,
    ),
    Spec(
        "file-conversion",
        "File Conversion",
        "Storage",
        "FileText",
        convert,
        {"operation": choice("CSV to JSON", "CSV to JSON", "JSON to text")},
    ),
    Spec("file-extraction", "File Extraction", "Storage", "Archive", extract),
    Spec(
        "sqlite",
        "SQLite",
        "Databases",
        "Database",
        resource_executor("SQLITE"),
        {**READ_OPTIONS, "filename": text("source.sqlite")},
        asynchronous=True,
    ),
    Spec(
        "postgresql",
        "PostgreSQL",
        "Databases",
        "Database",
        resource_executor("POSTGRES"),
        READ_OPTIONS,
        asynchronous=True,
        credentials=("DATABASE",),
        timeout=12,
    ),
    Spec(
        "redis",
        "Redis",
        "Databases",
        "Database",
        resource_executor("REDIS"),
        {
            "operation": choice("Read", "Read", "Create", "Update", "Delete"),
            "key": text(),
            "value": text(),
            "ttl": count(300),
        },
        asynchronous=True,
        credentials=("DATABASE",),
        timeout=12,
    ),
    Spec(
        "smtp",
        "SMTP",
        "Communication",
        "Inbox",
        resource_executor("SMTP"),
        {"recipient": text(), "subject": text(), "body": text()},
        asynchronous=True,
        credentials=("SMTP",),
        timeout=18,
    ),
    Spec(
        "imap",
        "IMAP",
        "Communication",
        "Inbox",
        resource_executor("IMAP"),
        {"limit": count(5)},
        asynchronous=True,
        credentials=("IMAP",),
        timeout=18,
    ),
    Spec(
        "report",
        "Generate Report",
        "Utilities",
        "ClipboardList",
        reports.report,
        {"title": text("Report")},
    ),
    Spec("pdf", "Generate PDF", "Utilities", "FileText", reports.pdf, {"title": text("Report")}),
    *(catalog_spec(connector) for connector in (*CONNECTORS, *custom_catalog())),
    Spec(
        "rss",
        "RSS",
        "Networking",
        "Rss",
        rss,
        {"url": text("https://example.com/feed.xml"), "limit": count(10)},
        asynchronous=True,
        timeout=12,
    ),
    Spec(
        "gmail-send",
        "Gmail",
        "Communication",
        "Inbox",
        gmail_send,
        {
            "recipient": text(),
            "subject": text(),
            "body": text(),
            "purpose": choice("AUTOMATION", "AUTOMATION", "REPORT"),
        },
        asynchronous=True,
        timeout=25,
    ),
    durable("delay", "Durable Delay", seconds=count(60)),
    durable("wait-until", "Wait Until", at=text()),
    durable(
        "wait-condition", "Wait for Condition", signal=text("ready"), condition=expression("False")
    ),
    durable("approval", "Human Approval", signal=text("approval")),
    durable(
        "child-workflow",
        "Child Workflow",
        workflow_id=text(),
        trigger=choice("MANUAL", "MANUAL", "FORM", "EVENT"),
    ),
    durable(
        "continue-as-new", "Continue as New", trigger=choice("MANUAL", "MANUAL", "FORM", "EVENT")
    ),
    durable(
        "compensate",
        "Register Compensation",
        workflow_id=text(),
        trigger=choice("MANUAL", "MANUAL", "EVENT"),
    ),
    Spec(
        "activity",
        "Activity",
        "Durable",
        "Zap",
        logic.activity,
        {"expression": expression("input")},
    ),
    Spec("webhook", "Webhook", "Triggers", "Plug", logic.trigger, trigger="EVENT"),
    Spec("schedule", "Schedule", "Triggers", "CalendarClock", logic.trigger, trigger="EVENT"),
    Spec("email-trigger", "Email", "Triggers", "Inbox", logic.trigger, trigger="EVENT"),
    Spec("file-trigger", "File", "Triggers", "Folder", logic.trigger, trigger="EVENT"),
    Spec("database-trigger", "Database", "Triggers", "Database", logic.trigger, trigger="EVENT"),
    Spec("poll-trigger", "Polling", "Triggers", "Globe", logic.trigger, trigger="EVENT"),
    Spec("github-trigger", "GitHub", "Triggers", "Github", logic.trigger, trigger="EVENT"),
    Spec(
        "sub-workflow",
        "Sub-workflow Trigger",
        "Triggers",
        "Network",
        logic.trigger,
        trigger="EVENT",
    ),
    Spec(
        "webhook-response",
        "Webhook Response",
        "Utilities",
        "ArrowRight",
        webhook_response,
        {"status": count(200), "body": data(None)},
    ),
    Spec("manual", "Manual", "Triggers", "Play", logic.trigger, trigger="MANUAL"),
    Spec(
        "form",
        "Form",
        "Triggers",
        "ClipboardList",
        logic.trigger,
        {"required_fields": data([])},
        trigger="FORM",
    ),
    Spec("event", "Event", "Triggers", "Zap", logic.event, {"event_name": text()}, trigger="EVENT"),
    Spec("error", "Error", "Triggers", "TriangleAlert", logic.trigger, trigger="ERROR"),
    logic_node(
        "if",
        "If/Else",
        "GitBranch",
        logic.condition,
        {"condition": expression("bool_value")},
        outputs=("true", "false"),
    ),
    logic_node(
        "switch",
        "Switch",
        "Route",
        logic.switch,
        {"value": expression("input"), "cases": data([1, 2])},
        outputs=("default",),
        dynamic_ports="cases",
    ),
    logic_node("filter", "Filter", "Filter", logic.filter_rows, {"condition": expression("True")}),
    logic_node(
        "router",
        "Router",
        "Route",
        logic.route,
        {"conditions": data(["True", "False"])},
        outputs=("default",),
        dynamic_ports="conditions",
    ),
    logic_node(
        "paths",
        "Paths",
        "Route",
        logic.route,
        {"conditions": data(["True", "False"])},
        outputs=("default",),
        dynamic_ports="conditions",
    ),
    logic_node(
        "merge",
        "Merge",
        "GitMerge",
        logic.merge,
        {"mode": choice("append", "append", "combine", "join")},
    ),
    logic_node(
        "split", "Split", "Split", logic.split, {"index": count(1)}, outputs=("first", "rest")
    ),
    logic_node(
        "loop",
        "Loop",
        "Repeat2",
        logic.loop,
        {"iterations": count(3), "while": expression("True"), "expression": expression("item")},
    ),
    logic_node("batch", "Batch", "Layers", logic.batch, {"size": count(10)}),
    logic_node(
        "parallel",
        "Parallel",
        "Network",
        logic.parallel,
        {"branches": count(2)},
        outputs=(),
        dynamic_ports="branches",
    ),
    logic_node(
        "stop", "Stop", "Octagon", logic.stop, {"fail": toggle(), "message": text()}, outputs=()
    ),
    logic_node("continue", "Continue", "ArrowRight", logic.passthrough),
    transform("set-fields", "Set Fields", "ListPlus", transforms.set_fields, fields=data({})),
    transform("edit-fields", "Edit Fields", "Pencil", transforms.edit_fields, fields=data({})),
    transform(
        "rename-fields",
        "Rename Fields",
        "CaseSensitive",
        transforms.rename_fields,
        mapping=data({}),
    ),
    transform(
        "remove-fields", "Remove Fields", "ListMinus", transforms.remove_fields, fields=data([])
    ),
    transform("data-mapping", "Data Mapping", "Map", transforms.map_data, mapping=data({})),
    transform(
        "json",
        "JSON",
        "Braces",
        transforms.json_data,
        mode=choice("parse", "parse", "stringify"),
        pretty=toggle(),
    ),
    transform("xml", "XML", "CodeXml", transforms.xml_data),
    transform(
        "csv",
        "CSV",
        "Table",
        transforms.csv_data,
        mode=choice("parse", "parse", "stringify"),
        delimiter=text(","),
    ),
    transform("html", "HTML", "Code", transforms.html_data, tag=text()),
    transform(
        "aggregate",
        "Aggregate",
        "Sigma",
        transforms.aggregate,
        field=text(),
        operation=choice("count", "count", "sum", "average", "min", "max"),
    ),
    transform(
        "sort", "Sort", "ArrowDownUp", transforms.sort_rows, field=text(), descending=toggle()
    ),
    transform(
        "limit", "Limit", "ListFilter", transforms.limit_rows, offset=count(0), count=count(10)
    ),
    transform(
        "remove-duplicates", "Remove Duplicates", "CopyMinus", transforms.deduplicate, field=text()
    ),
    transform("split-out", "Split Out", "Split", transforms.split_out, field=text("items")),
    transform(
        "compare-datasets",
        "Compare Datasets",
        "Diff",
        transforms.compare,
        field=text(),
        other=data([]),
    ),
    transform(
        "text",
        "Text",
        "Type",
        transforms.text_ops,
        operation=choice("trim", "upper", "lower", "trim", "replace", "split"),
        search=text(),
        replacement=text(),
    ),
    transform(
        "number",
        "Number",
        "Hash",
        transforms.number_ops,
        operation=choice("parse", "parse", "round", "floor", "ceil", "absolute"),
        digits=count(2),
    ),
    transform(
        "date-time",
        "Date and Time",
        "CalendarClock",
        transforms.date_ops,
        mode=choice("parse", "parse", "now", "add_days"),
        days=count(0),
    ),
    transform("math", "Math", "Calculator", transforms.math_ops, expression=expression("input")),
    transform(
        "regex",
        "Regex",
        "Regex",
        transforms.regex_ops,
        pattern=text(),
        operation=choice("match", "match", "replace"),
        replacement=text(),
    ),
    transform(
        "validation",
        "Validation",
        "BadgeCheck",
        transforms.validate_input,
        type=choice("object", "any", "object", "array", "string", "number", "boolean"),
        required_fields=data([]),
    ),
    transform(
        "crypto",
        "Crypto",
        "LockKeyhole",
        transforms.crypto,
        algorithm=choice("sha256", "sha256", "sha384", "sha512", "base64"),
    ),
    transform(
        "compression",
        "Compression",
        "Archive",
        transforms.compression,
        mode=choice("compress", "compress", "decompress"),
    ),
    Spec(
        "http-request",
        "HTTP Request",
        "Utilities",
        "Globe",
        network.http_request,
        HTTP_FIELDS,
        timeout=12,
        retries=2,
        asynchronous=True,
        test_behavior="outbound request",
    ),
    Spec(
        "rest-api",
        "REST API",
        "Utilities",
        "Plug",
        network.rest_api,
        {**HTTP_FIELDS, "path": text("/")},
        timeout=12,
        retries=2,
        asynchronous=True,
        test_behavior="outbound request",
    ),
    Spec(
        "graphql",
        "GraphQL",
        "Utilities",
        "Network",
        network.graphql,
        {"url": text("https://"), "query": text(), "variables": data({})},
        timeout=12,
        retries=2,
        asynchronous=True,
        test_behavior="outbound request",
    ),
    Spec("debug", "Debug", "Utilities", "Bug", logic.debug, {"label": text("Debug")}),
    Spec("log", "Log", "Utilities", "ScrollText", logic.log, {"message": text("Node reached")}),
    Spec("noop", "No Operation", "Utilities", "CircleDot", logic.passthrough),
)
REGISTRY = {(spec.slug, spec.version): spec for spec in SPECS}


def ports(spec, parameters):
    key = spec.dynamic_ports
    if not key:
        return spec.outputs
    value = parameters.get(key, spec.parameters[key].default)
    if key == "branches":
        size = value if type(value) is int else 0
        prefix = "branch"
    else:
        size = len(value) if isinstance(value, list) else 0
        prefix = "case" if key == "cases" else "path"
    return (*spec.outputs, *(f"{prefix}-{index}" for index in range(1, min(8, size) + 1)))


def describe(spec):
    return {
        "type": spec.slug,
        "label": spec.label,
        "version": spec.version,
        "category": spec.category,
        "icon": spec.icon,
        "trigger": spec.trigger,
        "outputs": spec.outputs,
        "dynamic_ports": spec.dynamic_ports,
        "configuration_schema": {
            name: {
                "kind": descriptor.kind,
                "default": descriptor.default,
                "options": descriptor.options,
            }
            for name, descriptor in spec.parameters.items()
        },
        "input_schema": {
            "description": "Bounded JSON input; fan-in also exposes inputs by edge ID"
        },
        "output_schema": {
            "type": "object",
            "description": "Named output ports containing bounded JSON",
        },
        "credentials": spec.credentials,
        "retry_policy": {"max_retries": spec.retries},
        "timeout": spec.timeout,
        "test_behavior": spec.test_behavior,
    }


def configuration(spec, raw, context=None):
    if set(raw) - spec.parameters.keys():
        raise WorkflowError("Unknown node parameter")
    result = {}
    for name, descriptor in spec.parameters.items():
        value = raw.get(name, descriptor.default)
        if descriptor.kind == "expression":
            if context is None:
                expression_tree(value)
        elif context is not None:
            value = resolve(value, context)
        elif isinstance(value, str) and TEMPLATE.search(value):
            for template in TEMPLATE.finditer(value):
                expression_tree(template.group(1))
            result[name] = value
            continue
        expected = {"text": str, "select": str, "expression": str, "integer": int, "boolean": bool}
        if descriptor.kind in expected and type(value) is not expected[descriptor.kind]:
            raise WorkflowError(f"Invalid value for {name}")
        if descriptor.options and value not in descriptor.options:
            raise WorkflowError(f"Invalid option for {name}")
        if descriptor.kind == "json" and isinstance(descriptor.default, (list, dict)):
            if not isinstance(value, type(descriptor.default)):
                raise WorkflowError(f"Invalid JSON shape for {name}")
        result[name] = value
    if spec.dynamic_ports:
        key = spec.dynamic_ports
        value = result[key]
        if context is None and isinstance(value, str):
            raise WorkflowError("Dynamic outputs must be configured as literal values")
        if context is None and key == "conditions":
            for source in value:
                expression_tree(source)
        size = value if key == "branches" else len(value)
        if not 1 <= size <= 8:
            raise WorkflowError("Use between one and eight dynamic outputs")
    return bounded(result)


@dataclass(frozen=True)
class Branch:
    outputs: dict


@dataclass
class Context:
    input: object
    inputs: dict
    variables: dict
    logs: list[str] = field(default_factory=list)
    http: Callable = network.request_public
    gmail: Callable | None = None
    resource: Callable | None = None

    def environment(self, **extra):
        return {
            "input": self.input,
            "inputs": self.inputs,
            "vars": self.variables,
            "item": self.input,
            "bool_value": bool(self.input),
            **extra,
        }

    def branch(self, **outputs):
        return Branch(outputs)

    def log(self, message):
        if len(self.logs) < 25:
            self.logs.append(message[:1000])


async def execute(
    node, input_value, inputs, variables, *, classify=False, http=None, gmail=None, resource=None
):
    spec = REGISTRY[node.type, node.version]
    context = Context(
        input_value,
        inputs,
        variables,
        http=http or network.request_public,
        gmail=gmail,
        resource=resource,
    )
    try:
        params = configuration(spec, node.parameters, context.environment())
    except WorkflowError as exc:
        result = ({}, [], 0, str(exc)[:300])
        return (*result, "PERMANENT") if classify else result
    timeout = node.settings.timeout or spec.timeout
    retries = min(node.settings.retries, spec.retries)
    if spec.asynchronous and (
        spec.slug not in {"http-request", "rest-api"} or params["method"] not in {"GET", "HEAD"}
    ):
        retries = 0
    for attempt in range(1, retries + 2):
        try:
            async with asyncio.timeout(timeout):
                result = (
                    await spec.executor(context, params)
                    if spec.asynchronous
                    else await asyncio.to_thread(spec.executor, context, params)
                )
            outputs = result.outputs if isinstance(result, Branch) else {"main": result}
            if set(outputs) - set(ports(spec, node.parameters)):
                raise WorkflowError("Node tried to produce an unconfigured output")
            result = (bounded(outputs), context.logs, attempt, None)
            return (*result, None) if classify else result
        except TimeoutError:
            error = "Node exceeded its timeout"
            classification = "RETRYABLE"
        except RetryableWorkflowError as exc:
            error, classification = str(exc)[:300], "RETRYABLE"
        except WorkflowError as exc:
            error, classification = str(exc)[:300], "PERMANENT"
        except Exception:
            error, classification = "Node could not process its input", "PERMANENT"
        context.log(f"Attempt {attempt}: {error}")
        if classify or classification == "PERMANENT":
            break
    result = ({}, context.logs, attempt, error)
    return (*result, classification) if classify else result
