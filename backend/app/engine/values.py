import ast
import json
import math
import operator
import re


class WorkflowError(ValueError):
    pass


class RetryableWorkflowError(WorkflowError):
    pass


MAX_BYTES = 256_000
MAX_ITEMS = 2_000
MAX_DEPTH = 24
MAX_NUMBER = 10**15


def bounded(value, max_bytes=MAX_BYTES):
    def inspect(item, depth=0):
        if depth > MAX_DEPTH:
            raise WorkflowError("JSON nesting limit exceeded")
        if isinstance(item, (list, dict)):
            if len(item) > MAX_ITEMS:
                raise WorkflowError("JSON collection size limit exceeded")
            if isinstance(item, dict) and any(not isinstance(key, str) for key in item):
                raise WorkflowError("Object keys must be strings")
            for child in item.values() if isinstance(item, dict) else item:
                inspect(child, depth + 1)
        elif isinstance(item, (int, float)):
            if abs(item) > MAX_NUMBER or isinstance(item, float) and not math.isfinite(item):
                raise WorkflowError("Number is out of range")
        elif isinstance(item, str):
            if len(item) > max_bytes:
                raise WorkflowError("Text size limit exceeded")
        elif item is not None:
            raise WorkflowError("Expected JSON data")

    inspect(value)
    try:
        if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode()) > max_bytes:
            raise WorkflowError("JSON size limit exceeded")
    except (UnicodeError, ValueError) as exc:
        raise WorkflowError("Expected bounded UTF-8 JSON data") from exc
    return value


def rows(value):
    return value if isinstance(value, list) else [value]


def object_item(value):
    if not isinstance(value, dict):
        raise WorkflowError("Expected an object")
    return value


def field(value, name):
    result = value
    for key in name.split("."):
        if isinstance(result, list) and key.isdecimal() and len(key) < 6:
            index = int(key)
            result = result[index] if index < len(result) else None
        else:
            result = result.get(key) if isinstance(result, dict) else None
    return result


def integer(value, minimum=0, maximum=MAX_ITEMS):
    if type(value) is not int or not minimum <= value <= maximum:
        raise WorkflowError(f"Expected an integer between {minimum} and {maximum}")
    return value


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > MAX_NUMBER:
        raise WorkflowError("Expected a bounded number")
    return value


OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.In: lambda left, right: left in right,
    ast.NotIn: lambda left, right: left not in right,
}
TEMPLATE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)


def expression_tree(source):
    if not isinstance(source, str) or len(source) > 1024:
        raise WorkflowError("Expression must be text of up to 1024 characters")
    try:
        tree = ast.parse(source.strip(), mode="eval")
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise WorkflowError("Invalid expression") from exc
    if sum(1 for _ in ast.walk(tree)) > 80:
        raise WorkflowError("Expression is too complex")

    allowed = (
        ast.Expression,
        ast.Load,
        ast.Constant,
        ast.Name,
        ast.Subscript,
        ast.BoolOp,
        ast.And,
        ast.Or,
        ast.IfExp,
        ast.UnaryOp,
        ast.USub,
        ast.UAdd,
        ast.Not,
        ast.BinOp,
        ast.Compare,
        ast.List,
        ast.Tuple,
        ast.Dict,
        *OPERATORS,
    )
    if any(not isinstance(node, allowed) for node in ast.walk(tree)):
        raise WorkflowError("Unsupported expression syntax")
    return tree


def evaluate(source, context):
    tree = expression_tree(source)

    def run(node):
        if isinstance(node, ast.Constant) and type(node.value) in (
            str,
            int,
            float,
            bool,
            type(None),
        ):
            return bounded(node.value)
        if isinstance(node, ast.Name) and node.id in context:
            return context[node.id]
        if isinstance(node, ast.Subscript):
            value, key = run(node.value), run(node.slice)
            if isinstance(value, dict) and isinstance(key, str):
                return value.get(key)
            if isinstance(value, (list, str)) and type(key) is int:
                return value[key] if -len(value) <= key < len(value) else None
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(run(value) for value in node.values)
            return any(run(value) for value in node.values)
        if isinstance(node, ast.IfExp):
            return run(node.body if run(node.test) else node.orelse)
        if isinstance(node, ast.UnaryOp):
            value = run(node.operand)
            if isinstance(node.op, ast.Not):
                return not value
            if isinstance(node.op, (ast.USub, ast.UAdd)):
                return -number(value) if isinstance(node.op, ast.USub) else number(value)
        if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            left, right = number(run(node.left)), number(run(node.right))
            return number(OPERATORS[type(node.op)](left, right))
        if isinstance(node, ast.Compare):
            left = run(node.left)
            for op, comparator in zip(node.ops, node.comparators, strict=True):
                if type(op) not in OPERATORS:
                    break
                right = run(comparator)
                if not OPERATORS[type(op)](left, right):
                    return False
                left = right
            else:
                return True
        if isinstance(node, (ast.List, ast.Tuple)):
            return [run(element) for element in node.elts]
        if isinstance(node, ast.Dict) and all(key is not None for key in node.keys):
            return bounded(
                {run(key): run(value) for key, value in zip(node.keys, node.values, strict=True)}
            )
        raise WorkflowError("Unsupported expression syntax")

    try:
        return bounded(run(tree.body))
    except (TypeError, ArithmeticError, IndexError) as exc:
        raise WorkflowError("Expression could not be evaluated for this input") from exc


def resolve(value, context):
    if isinstance(value, dict):
        return {key: resolve(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve(item, context) for item in value]
    if not isinstance(value, str):
        return value
    match = TEMPLATE.fullmatch(value)
    if match:
        return evaluate(match.group(1), context)
    parts = []
    length = 0
    position = 0
    for match in TEMPLATE.finditer(value):
        if len(parts) >= 64:
            raise WorkflowError("Too many expressions in one value")
        item = evaluate(match.group(1), context)
        part = value[position : match.start()] + (
            item if isinstance(item, str) else json.dumps(item)
        )
        length += len(part)
        if length > MAX_BYTES:
            raise WorkflowError("Interpolated value exceeds the text limit")
        parts.append(part)
        position = match.end()
    parts.append(value[position:])
    return "".join(parts)
