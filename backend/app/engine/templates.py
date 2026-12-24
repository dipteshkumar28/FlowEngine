from app.schemas.flows import Graph


def make_template(label, description, nodes, links):
    return {
        "label": label,
        "description": description,
        "graph": Graph(
            nodes=[
                {
                    "id": key,
                    "type": slug,
                    "parameters": params,
                    "position": {"x": x, "y": y},
                }
                for key, slug, params, x, y in nodes
            ],
            edges=[
                {"id": f"edge-{index}", "source": source, "target": target, "sourceHandle": port}
                for index, (source, target, port) in enumerate(links)
            ],
        ).model_dump(mode="json"),
    }


def sequence(label, description, steps, *, sample=None, mocks=None):
    template = make_template(
        label,
        description,
        [
            (f"step-{index}", slug, options, 35 + index * 245, 100)
            for index, (slug, options) in enumerate(steps)
        ],
        [(f"step-{index}", f"step-{index + 1}", "main") for index in range(len(steps) - 1)],
    )
    for index, value in (mocks or {}).items():
        template["graph"]["nodes"][index]["mock_response"] = value
    template["sample"] = sample
    return template


TEMPLATES = [
    sequence(
        "Daily sales report",
        "Summarize the supplied sales records on a daily schedule.",
        [("schedule", {}), ("report", {"title": "Daily sales"})],
        sample=[{"total": 25}],
    ),
    sequence(
        "Order processing",
        "Validate an order and generate its receipt.",
        [
            ("webhook", {}),
            ("validation", {"type": "object", "required_fields": ["order"]}),
            ("report", {"title": "Order receipt"}),
        ],
        sample={"order": "example"},
    ),
    sequence(
        "API monitoring",
        "Check a public endpoint using a sample response in Test.",
        [
            ("manual", {}),
            ("http-request", {"url": "https://example.com"}),
            ("report", {"title": "API status"}),
        ],
        mocks={1: {"status": "healthy"}},
    ),
    sequence(
        "Employee onboarding",
        "Collect an onboarding form and require human approval.",
        [
            ("form", {"required_fields": ["employee"]}),
            ("approval", {}),
            ("report", {"title": "Onboarding"}),
        ],
        sample={"employee": "Example employee"},
    ),
    sequence(
        "GitHub PR automation",
        "List pull requests in a configured GitHub repository.",
        [
            ("github-trigger", {}),
            (
                "github",
                {
                    "operation": "List pull requests",
                    "arguments": {"owner": "example", "repo": "example"},
                },
            ),
        ],
        mocks={1: [{"number": 1}]},
    ),
    sequence(
        "Data pipeline",
        "Parse CSV records and summarize the result.",
        [("manual", {}), ("csv", {}), ("report", {"title": "Pipeline output"})],
        sample="name,amount\nSample,5",
    ),
    sequence(
        "Scheduled email",
        "Send a scheduled message from the authorized Gmail account after publication.",
        [
            ("schedule", {}),
            (
                "gmail-send",
                {
                    "recipient": "recipient@example.com",
                    "subject": "Scheduled reminder",
                    "body": "Sample reminder",
                },
            ),
        ],
    ),
    sequence(
        "Human approval",
        "Wait for an approval signal before continuing.",
        [("manual", {}), ("approval", {"signal": "approval"}), ("report", {})],
        sample={"request": 1},
    ),
    sequence(
        "Failure recovery",
        "Handle a failed workflow using its Error trigger.",
        [("error", {}), ("report", {"title": "Failure report"})],
        sample={"error": "Sample failure"},
    ),
    sequence(
        "Database report",
        "Summarize rows received from the configured database trigger during production.",
        [("database-trigger", {}), ("report", {"title": "Database snapshot"})],
        sample=[{"id": 1}],
    ),
    sequence(
        "Inventory monitoring",
        "Summarize inventory from a scheduled public API.",
        [
            ("schedule", {}),
            ("http-request", {"url": "https://example.com/inventory"}),
            ("report", {"title": "Inventory"}),
        ],
        mocks={1: [{"item": "Example", "quantity": 10}]},
    ),
    sequence(
        "Webhook processing",
        "Validate an event and return a synchronous response.",
        [
            ("webhook", {}),
            ("validation", {"type": "object", "required_fields": ["event"]}),
            ("webhook-response", {}),
        ],
        sample={"event": "example"},
    ),
    sequence(
        "CSV-to-PDF",
        "Render CSV rows as a downloadable base64 PDF.",
        [("manual", {}), ("csv", {}), ("pdf", {"title": "CSV export"})],
        sample="name,amount\nSample,5",
    ),
    make_template(
        "Parallel processing",
        "Run independent branches and join their outputs.",
        [
            ("start", "manual", {}, 30, 120),
            ("left", "noop", {}, 280, 60),
            ("right", "noop", {}, 280, 200),
            ("join", "merge", {"mode": "join"}, 535, 120),
        ],
        [
            ("start", "left", "main"),
            ("start", "right", "main"),
            ("left", "join", "main"),
            ("right", "join", "main"),
        ],
    ),
    sequence(
        "Scheduled health checks",
        "Run a scheduled HTTP check and retain a report.",
        [
            ("schedule", {}),
            ("http-request", {"url": "https://example.com/health"}),
            ("report", {"title": "Service health"}),
        ],
        mocks={1: {"status": "ok"}},
    ),
    make_template(
        "Normalize records",
        "Keep selected fields and remove duplicates.",
        [
            ("start", "manual", {}, 30, 90),
            ("map", "data-mapping", {"mapping": {"email": "email"}}, 280, 90),
            ("unique", "remove-duplicates", {"field": "email"}, 530, 90),
        ],
        [("start", "map", "main"), ("map", "unique", "main")],
    ),
    make_template(
        "Route by priority",
        "Choose a branch according to the priority field.",
        [
            ("start", "manual", {}, 30, 150),
            ("gate", "if", {"condition": 'input["priority"] == "high"'}, 280, 150),
            ("urgent", "log", {"message": "High priority"}, 550, 75),
            ("regular", "log", {"message": "Regular priority"}, 550, 230),
        ],
        [("start", "gate", "main"), ("gate", "urgent", "true"), ("gate", "regular", "false")],
    ),
    make_template(
        "Validate a form submission",
        "Require an email field before recording receipt.",
        [
            ("form", "form", {"required_fields": ["email"]}, 30, 90),
            ("validate", "validation", {"type": "object", "required_fields": ["email"]}, 280, 90),
            ("log", "log", {"message": "Submission received"}, 530, 90),
        ],
        [("form", "validate", "main"), ("validate", "log", "main")],
    ),
]
