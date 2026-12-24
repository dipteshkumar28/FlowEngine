import base64
import binascii
import csv
import hashlib
import io
import json
import math
import zlib
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

import regex
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from app.engine.values import (
    MAX_BYTES,
    MAX_DEPTH,
    MAX_ITEMS,
    WorkflowError,
    evaluate,
    field,
    integer,
    number,
    object_item,
    rows,
)


def map_rows(value, transform):
    return [transform(item) for item in value] if isinstance(value, list) else transform(value)


def set_fields(ctx, params):
    return map_rows(ctx.input, lambda item: {**object_item(item), **params["fields"]})


def edit_fields(ctx, params):
    def edit(item):
        return {key: params["fields"].get(key, value) for key, value in object_item(item).items()}

    return map_rows(ctx.input, edit)


def rename_fields(ctx, params):
    if any(not isinstance(name, str) for name in params["mapping"].values()):
        raise WorkflowError("New field names must be strings")
    return map_rows(
        ctx.input,
        lambda item: {
            params["mapping"].get(key, key): value for key, value in object_item(item).items()
        },
    )


def remove_fields(ctx, params):
    return map_rows(
        ctx.input,
        lambda item: {
            key: value for key, value in object_item(item).items() if key not in params["fields"]
        },
    )


def map_data(ctx, params):
    return map_rows(
        ctx.input,
        lambda item: {
            key: field(item, path)
            for key, path in params["mapping"].items()
            if isinstance(path, str)
        },
    )


def as_text(value):
    if not isinstance(value, str):
        raise WorkflowError("Expected text input")
    return value


def json_data(ctx, params):
    if params["mode"] == "stringify":
        return json.dumps(ctx.input, ensure_ascii=False, indent=2 if params["pretty"] else None)
    try:
        return json.loads(as_text(ctx.input))
    except (ValueError, RecursionError) as exc:
        raise WorkflowError("Invalid JSON input") from exc


def xml_data(ctx, _):
    def convert(element, depth=0):
        if depth > MAX_DEPTH // 3 or len(element) > MAX_ITEMS:
            raise WorkflowError("XML nesting or collection limit exceeded")
        return {
            "tag": element.tag,
            "attributes": element.attrib,
            "text": (element.text or "").strip(),
            "children": [convert(child, depth + 1) for child in element],
        }

    try:
        root = ElementTree.fromstring(as_text(ctx.input), forbid_dtd=True)
        return convert(root)
    except (ElementTree.ParseError, DefusedXmlException) as exc:
        raise WorkflowError("Unsafe or invalid XML") from exc


def csv_data(ctx, params):
    delimiter = params["delimiter"]
    if len(delimiter) != 1 or delimiter in "\r\n":
        raise WorkflowError("CSV delimiter must be one character")
    try:
        if params["mode"] == "parse":
            reader = csv.DictReader(
                io.StringIO(as_text(ctx.input)), delimiter=delimiter, strict=True
            )
            columns = reader.fieldnames
            if not columns or len(columns) > 100 or len(set(columns)) != len(columns):
                raise WorkflowError("CSV requires up to 100 unique headers")
            result = []
            for row in reader:
                if len(result) >= MAX_ITEMS or None in row:
                    raise WorkflowError("CSV row limit exceeded or row has extra columns")
                result.append(row)
            return result
        items = [object_item(item) for item in rows(ctx.input)]
        columns = list(dict.fromkeys(key for item in items for key in item))
        if len(columns) > 100:
            raise WorkflowError("CSV accepts up to 100 columns")
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=columns, delimiter=delimiter)
        writer.writeheader()
        for item in items:
            writer.writerow(
                {
                    key: "'" + value
                    if isinstance(value, str) and value.lstrip()[:1] in {"=", "+", "-", "@"}
                    else value
                    for key, value in item.items()
                }
            )
        return output.getvalue()
    except csv.Error as exc:
        raise WorkflowError("Invalid CSV input") from exc


class TextHTML(HTMLParser):
    def __init__(self, tag):
        super().__init__(convert_charrefs=True)
        self.tag = tag
        self.values = []
        self.active = 0
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "template"):
            self.hidden.append(tag)
        if tag == self.tag:
            self.active += 1

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if tag == self.tag:
            self.active = max(0, self.active - 1)

    def handle_data(self, data):
        if not self.hidden and (not self.tag or self.active) and data.strip():
            self.values.append(data.strip())


def html_data(ctx, params):
    parser = TextHTML(params["tag"].lower())
    parser.feed(as_text(ctx.input))
    parser.close()
    return " ".join(parser.values)


def aggregate(ctx, params):
    values = [field(item, params["field"]) if params["field"] else item for item in rows(ctx.input)]
    if params["operation"] == "count":
        return len(values)
    numbers = [number(value) for value in values]
    if not numbers:
        return None
    match params["operation"]:
        case "sum":
            return sum(numbers)
        case "average":
            return sum(numbers) / len(numbers)
        case "min":
            return min(numbers)
        case "max":
            return max(numbers)


def sort_rows(ctx, params):
    def sort_key(item):
        value = field(item, params["field"]) if params["field"] else item
        if type(value) in (float, int):
            return (0, number(value))
        if isinstance(value, str):
            return (1, value.casefold())
        return (2, json.dumps(value, sort_keys=True))

    return sorted(rows(ctx.input), key=sort_key, reverse=params["descending"])


def limit_rows(ctx, params):
    offset = integer(params["offset"])
    return rows(ctx.input)[offset : offset + integer(params["count"])]


def serialized(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def deduplicate(ctx, params):
    seen = set()
    result = []
    for item in rows(ctx.input):
        key = serialized(field(item, params["field"]) if params["field"] else item)
        if key not in seen:
            result.append(item)
            seen.add(key)
    return result


def split_out(ctx, params):
    result = []
    for item in rows(ctx.input):
        value = field(item, params["field"])
        if isinstance(value, list):
            if len(result) + len(value) > MAX_ITEMS:
                raise WorkflowError("Split output exceeds the item limit")
            result.extend(value)
    return result


def compare(ctx, params):
    def key(item):
        return serialized(field(item, params["field"]) if params["field"] else item)

    left, right = rows(ctx.input), params["other"]
    received, expected = {key(item) for item in left}, {key(item) for item in right}
    return {
        "only_input": [item for item in left if key(item) not in expected],
        "only_other": [item for item in right if key(item) not in received],
        "matching": [item for item in left if key(item) in expected],
    }


def text_ops(ctx, params):
    value = as_text(ctx.input)
    match params["operation"]:
        case "upper":
            return value.upper()
        case "lower":
            return value.lower()
        case "trim":
            return value.strip()
        case "replace":
            search, replacement = params["search"], params["replacement"]
            if not search:
                raise WorkflowError("Provide text to replace")
            if (
                len(value) + value.count(search) * max(0, len(replacement) - len(search))
                > MAX_BYTES
            ):
                raise WorkflowError("Replacement exceeds the text limit")
            return value.replace(search, replacement)
        case "split":
            if not params["search"]:
                raise WorkflowError("Provide text to split on")
            return value.split(params["search"], MAX_ITEMS - 1)


def number_ops(ctx, params):
    try:
        value = number(float(ctx.input)) if isinstance(ctx.input, str) else number(ctx.input)
    except (ValueError, OverflowError) as exc:
        raise WorkflowError("Invalid numeric input") from exc
    match params["operation"]:
        case "round":
            return round(value, integer(params["digits"], 0, 12))
        case "floor":
            return math.floor(value)
        case "ceil":
            return math.ceil(value)
        case "absolute":
            return abs(value)
        case "parse":
            return value


def date_ops(ctx, params):
    try:
        value = (
            datetime.now(UTC)
            if params["mode"] == "now"
            else datetime.fromisoformat(as_text(ctx.input))
        )
        value = value if value.tzinfo else value.replace(tzinfo=UTC)
        if params["mode"] == "add_days":
            value += timedelta(days=integer(params["days"], -36500, 36500))
        return value.astimezone(UTC).isoformat()
    except (ValueError, OverflowError) as exc:
        raise WorkflowError("Invalid ISO 8601 date or resulting date is out of range") from exc


def math_ops(ctx, params):
    return number(evaluate(params["expression"], ctx.environment()))


def regex_ops(ctx, params):
    value = as_text(ctx.input)
    if len(params["pattern"]) > 300 or len(value) > 32000:
        raise WorkflowError("Regex pattern or input exceeds the limit")
    try:
        pattern = regex.compile(params["pattern"])
        if params["operation"] == "replace":
            if len(params["replacement"]) > 256:
                raise WorkflowError("Regex replacement exceeds the length limit")
            return pattern.sub(params["replacement"], value, count=500, timeout=0.05)
        return [
            match.group() for _, match in zip(range(500), pattern.finditer(value, timeout=0.05))
        ]
    except (regex.error, TimeoutError) as exc:
        raise WorkflowError("Invalid regex or regex execution timed out") from exc


def validate_input(ctx, params):
    value = ctx.input
    expected = params["type"]
    kinds = {"object": dict, "array": list, "string": str, "number": (int, float), "boolean": bool}
    if expected != "any" and (
        not isinstance(value, kinds[expected]) or expected == "number" and isinstance(value, bool)
    ):
        raise WorkflowError(f"Expected {expected} input")
    missing = [
        name
        for name in params["required_fields"]
        if not isinstance(name, str) or field(value, name) is None
    ]
    if missing:
        raise WorkflowError("Required input fields are missing")
    return value


def crypto(ctx, params):
    raw = (ctx.input if isinstance(ctx.input, str) else serialized(ctx.input)).encode()
    if params["algorithm"] == "base64":
        return base64.b64encode(raw).decode()
    return hashlib.new(params["algorithm"], raw).hexdigest()


def compression(ctx, params):
    if params["mode"] == "compress":
        return base64.b64encode(zlib.compress(as_text(ctx.input).encode())).decode()
    try:
        compressed = base64.b64decode(as_text(ctx.input), validate=True)
        decoder = zlib.decompressobj()
        result = decoder.decompress(compressed, MAX_BYTES + 1)
        if len(result) > MAX_BYTES or not decoder.eof or decoder.unused_data:
            raise WorkflowError("Invalid compressed data or decompression limit exceeded")
        return result.decode()
    except (binascii.Error, zlib.error, UnicodeError) as exc:
        raise WorkflowError("Expected base64-encoded compressed UTF-8 text") from exc
