import base64
import binascii
import csv
import io
import json
import os
import re
import stat
import zipfile
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.engine.values import WorkflowError

MAX_FILE = 80_000
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")


class FileSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="FLOWENGINE_FILE_", extra="ignore"
    )
    root: str = ""


def file_path(workflow_id, mode, name, *, create=False):
    if (
        not isinstance(name, str)
        or not NAME.fullmatch(name)
        or ".." in name
        or name.endswith(".")
        or re.fullmatch(r"(?i:con|nul|prn|aux|com[1-9]|lpt[1-9])", name.split(".")[0])
    ):
        raise WorkflowError("Choose a simple file name without path segments")
    root = FileSettings().root
    if not root:
        raise WorkflowError("A local file root must be configured on the backend")
    base = Path(root).expanduser().resolve()
    scoped = base / mode.lower() / str(workflow_id)
    try:
        if not scoped.resolve().is_relative_to(base) or scoped.resolve() != scoped:
            raise WorkflowError("The workspace file directory is unsafe")
        if create:
            scoped.mkdir(parents=True, exist_ok=True)
        path = scoped / name
        if path.is_symlink():
            raise WorkflowError("Symbolic links are not supported in local storage")
        return path
    except OSError as exc:
        raise WorkflowError("The local file directory is unavailable") from exc


def decode_file(value):
    if not isinstance(value, str) or len(value) > MAX_FILE * 2:
        raise WorkflowError("Provide a bounded base64 file")
    try:
        result = base64.b64decode(value, validate=True)
        if len(result) > MAX_FILE:
            raise ValueError
        return result
    except (ValueError, binascii.Error) as exc:
        raise WorkflowError("Provide a bounded base64 file") from exc


def storage(workflow_id, mode, operation, name, value=None):
    path = file_path(workflow_id, mode, name, create=operation == "Write")
    try:
        if operation == "Read":
            with path.open("rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise WorkflowError("Only ordinary files can be read")
                data = handle.read(MAX_FILE + 1)
        else:
            data = decode_file(value)
            with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
                temporary.write(data)
                temporary.flush()
            try:
                os.replace(temporary.name, path)
            finally:
                Path(temporary.name).unlink(missing_ok=True)
        if len(data) > MAX_FILE:
            raise WorkflowError("File exceeds the integration size limit")
        return {"filename": name, "size": len(data), "base64": base64.b64encode(data).decode()}
    except OSError as exc:
        raise WorkflowError("The file could not be accessed") from exc


def extract(ctx, params):
    try:
        with zipfile.ZipFile(io.BytesIO(decode_file(ctx.input))) as archive:
            members = archive.infolist()
            if len(members) > 20 or sum(member.file_size for member in members) > MAX_FILE:
                raise WorkflowError("Archive exceeds extraction limits")
            files = []
            used = set()
            for member in members:
                name = member.filename
                if member.is_dir():
                    continue
                if (
                    not NAME.fullmatch(name)
                    or ".." in name
                    or name in used
                    or stat.S_ISLNK(member.external_attr >> 16)
                ):
                    raise WorkflowError("Archives must contain unique ordinary files without paths")
                used.add(name)
                with archive.open(member, "r") as handle:
                    data = handle.read(MAX_FILE + 1)
                    if len(data) > MAX_FILE:
                        raise WorkflowError("Archive exceeds extraction limits")
                    files.append({"filename": name, "base64": base64.b64encode(data).decode()})
            return files
    except (OSError, RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
        raise WorkflowError("Archive could not be extracted") from exc


def convert(ctx, params):
    try:
        if params["operation"] == "CSV to JSON":
            if not isinstance(ctx.input, str) or len(ctx.input) > MAX_FILE:
                raise WorkflowError("Provide bounded CSV text")
            reader = csv.DictReader(io.StringIO(ctx.input), strict=True)
            rows = [row for row in reader]
            if len(rows) > 500 or any(None in row for row in rows):
                raise WorkflowError("Provide CSV with up to 500 consistently shaped rows")
            return rows
        return json.dumps(ctx.input, ensure_ascii=False)
    except (TypeError, csv.Error) as exc:
        raise WorkflowError("File could not be converted") from exc
