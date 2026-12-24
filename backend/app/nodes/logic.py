from app.engine.values import WorkflowError, bounded, evaluate, field, integer, rows


def trigger(ctx, params):
    required = params.get("required_fields", [])
    if any(not isinstance(name, str) or field(ctx.input, name) in (None, "") for name in required):
        raise WorkflowError("Trigger input is missing a required field")
    return ctx.input


def event(ctx, params):
    expected = params["event_name"]
    if expected and field(ctx.input, "event") != expected:
        raise WorkflowError("Event name does not match this trigger")
    return ctx.input


def condition(ctx, params):
    port = "true" if evaluate(params["condition"], ctx.environment()) else "false"
    return ctx.branch(**{port: ctx.input})


def switch(ctx, params):
    value = evaluate(params["value"], ctx.environment())
    for index, case in enumerate(params["cases"], 1):
        if value == case:
            return ctx.branch(**{f"case-{index}": ctx.input})
    return ctx.branch(default=ctx.input)


def filter_rows(ctx, params):
    return [
        item
        for index, item in enumerate(rows(ctx.input))
        if evaluate(params["condition"], ctx.environment(item=item, index=index))
    ]


def route(ctx, params):
    selected = {
        f"path-{index}": ctx.input
        for index, expression in enumerate(params["conditions"], 1)
        if evaluate(expression, ctx.environment())
    }
    return ctx.branch(**(selected or {"default": ctx.input}))


def merge(ctx, params):
    inputs = list(ctx.inputs.values())
    if params["mode"] == "join":
        return inputs
    if params["mode"] == "combine":
        result = {}
        for value in inputs:
            if not isinstance(value, dict):
                raise WorkflowError("Combine requires each branch to produce an object")
            result.update(value)
        return result
    result = []
    for value in inputs:
        result.extend(rows(value))
    return result


def split(ctx, params):
    items = rows(ctx.input)
    index = integer(params["index"])
    return ctx.branch(first=items[:index], rest=items[index:])


def loop(ctx, params):
    count = integer(params["iterations"], 0, 100)
    value = ctx.input
    for index in range(count):
        env = ctx.environment(item=value, index=index)
        if not evaluate(params["while"], env):
            break
        value = evaluate(params["expression"], env)
    return value


def batch(ctx, params):
    items = rows(ctx.input)
    size = integer(params["size"], 1, 500)
    return [items[index : index + size] for index in range(0, len(items), size)]


def parallel(ctx, params):
    return ctx.branch(
        **{f"branch-{index}": ctx.input for index in range(1, params["branches"] + 1)}
    )


def stop(ctx, params):
    if params["fail"]:
        raise WorkflowError(params["message"][:240] or "Workflow stopped by node")
    return ctx.branch()


def passthrough(ctx, _):
    return ctx.input


def log(ctx, params):
    ctx.log(params["message"])
    return ctx.input


def debug(ctx, params):
    ctx.log(
        f"{params['label']}: {type(ctx.input).__name__}, {len(rows(bounded(ctx.input)))} item(s)"
    )
    return ctx.input


def activity(ctx, params):
    result = evaluate(params["expression"], ctx.environment())
    ctx.log("Activity completed")
    return result
