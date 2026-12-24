"""Prepare previously Google-verified identities for isolated browser tests."""

import asyncio
import os
import re
import sys
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.core.config import settings
from app.db.session import Session
from app.models.account import User


async def main():
    email = sys.stdin.read().strip()
    database = make_url(settings.database_url).database or ""
    isolated = database.endswith("_test") or os.environ.get("GITHUB_ACTIONS") == "true"
    if settings.app_env != "test" or not isolated:
        raise SystemExit("Browser identity fixtures require an isolated test database")
    if not re.fullmatch(r"(editor|owner|employee)-[0-9a-f-]{36}@example\.com", email):
        raise SystemExit("Invalid browser fixture address")
    async with Session.begin() as db:
        user = await db.scalar(select(User).where(User.email == email).with_for_update())
        if not user or user.verified or user.google_sub:
            raise SystemExit("Expected a fresh browser test account")
        user.verified = True
        user.google_sub = uuid4().hex
        user.google_verified_email = user.email


if __name__ == "__main__":
    asyncio.run(main())
