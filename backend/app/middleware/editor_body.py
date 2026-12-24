from starlette.responses import JSONResponse


class EditorBodyLimit:
    def __init__(self, app, limit=512_000):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] not in {"POST", "PUT", "PATCH"}
            or not any(part in scope["path"] for part in ("/workflows/", "/credentials", "/gmail"))
        ):
            await self.app(scope, receive, send)
            return
        data = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(data) + len(chunk) > self.limit:
                response = JSONResponse(
                    {"detail": "Workflow request exceeds the size limit"}, status_code=413
                )
                await response(scope, receive, send)
                return
            data.extend(chunk)
            if not message.get("more_body", False):
                break
        pending = True

        async def replay():
            nonlocal pending
            if pending:
                pending = False
                return {"type": "http.request", "body": bytes(data), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
