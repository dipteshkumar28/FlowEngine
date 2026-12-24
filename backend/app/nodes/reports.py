import base64
import json

from app.engine.values import WorkflowError


def lines_of(value):
    items = value if isinstance(value, list) else [value]
    return [
        (item if isinstance(item, str) else json.dumps(item, ensure_ascii=False))[:160]
        for item in items[:42]
    ]


def report(ctx, params):
    return {"title": params["title"][:120], "lines": lines_of(ctx.input)}


def pdf(ctx, params):
    lines = [params["title"][:100], "", *lines_of(ctx.input)]

    def pdf_text(value):
        raw = value.encode("cp1252", errors="replace")
        return (
            raw.replace(b"\\", b"\\\\")
            .replace(b"(", b"\\(")
            .replace(b")", b"\\)")
            .replace(b"\r", b" ")
            .replace(b"\n", b" ")
        )

    content = b"BT /F1 10 Tf 54 780 Td 15 TL "
    content += b" ".join(b"(" + pdf_text(line) + b") Tj T*" for line in lines) + b" ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, value in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode() + value + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    if len(data) > 40_000:
        raise WorkflowError("PDF exceeds the report size limit")
    return {
        "filename": "report.pdf",
        "content_type": "application/pdf",
        "base64": base64.b64encode(data).decode(),
    }
