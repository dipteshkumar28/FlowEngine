from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.api.editor import write
from app.models.account import User, now
from app.models.monitoring import Notification, NotificationPreference
from app.models.workspace import Invitation, Workspace
from app.schemas.accounts import Payload
from app.services.accounts import DB, Auth

router = APIRouter(prefix="/notifications", tags=["notifications"])
Category = Literal["invitation", "assignment", "approval", "execution", "failure", "security"]
CATEGORIES = Category.__args__


class ReadStatus(Payload):
    read: bool


class Preference(Payload):
    category: Category
    in_app: bool
    email: bool


@router.get("")
async def list_notices(db: DB, auth: Auth, offset: Annotated[int, Query(ge=0, le=1000)] = 0):
    criteria = (Notification.user_id == auth[0].id, Notification.visible.is_(True))
    rows = await db.execute(
        select(Notification, Invitation, Workspace.name, User.name)
        .outerjoin(Invitation, and_(
            Notification.kind == "invitation", Notification.resource_id == Invitation.id,
            (Invitation.recipient_id == auth[0].id) | (Invitation.inviter_id == auth[0].id),
        ))
        .outerjoin(Workspace, Invitation.workspace_id == Workspace.id)
        .outerjoin(User, Invitation.inviter_id == User.id)
        .where(*criteria)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .offset(offset)
        .limit(26)
    )
    page = list(rows)
    unread = await db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(*criteria, Notification.read_at.is_(None))
    )
    return {
        "unread": unread,
        "has_more": len(page) > 25,
        "items": [
            {
                **{key: getattr(row, key) for key in (
                    "id",
                    "kind",
                    "workspace_id",
                    "resource_id",
                    "workflow_id",
                    "created_at",
                    "read_at",
                )},
                "invitation": {
                    "workspace": workspace,
                    "inviter": inviter,
                    "role": invitation.role,
                    "status": invitation.status,
                } if invitation else None,
            }
            for row, invitation, workspace, inviter in page[:25]
        ],
    }


@router.get("/preferences")
async def preferences(db: DB, auth: Auth):
    rows = await db.scalars(
        select(NotificationPreference).where(NotificationPreference.user_id == auth[0].id)
    )
    existing = {row.category: row for row in rows}
    return [
        {
            "category": category,
            "in_app": existing[category].in_app if category in existing else True,
            "email": existing[category].email if category in existing else False,
        }
        for category in CATEGORIES
    ]


@router.put("/preferences", dependencies=write)
async def update_preference(data: Preference, db: DB, auth: Auth):
    values = data.model_dump()
    await db.execute(
        insert(NotificationPreference)
        .values(user_id=auth[0].id, **values)
        .on_conflict_do_update(
            index_elements=["user_id", "category"],
            set_={"email": data.email, "in_app": data.in_app},
        )
    )
    await db.commit()
    return values


@router.post("/read-all", dependencies=write)
async def read_all(db: DB, auth: Auth):
    await db.execute(
        update(Notification)
        .where(
            Notification.user_id == auth[0].id,
            Notification.read_at.is_(None),
            Notification.visible.is_(True),
        )
        .values(read_at=now())
    )
    await db.commit()
    return {"read": True}


@router.patch("/{notification_id}", dependencies=write)
async def mark(notification_id: UUID, data: ReadStatus, db: DB, auth: Auth):
    result = await db.scalar(
        update(Notification)
        .where(
            Notification.id == notification_id,
            Notification.user_id == auth[0].id,
            Notification.visible.is_(True),
        )
        .values(read_at=now() if data.read else None)
        .returning(Notification.id)
    )
    if result is None:
        raise HTTPException(404, "Notification is unavailable")
    await db.commit()
    return {"read": data.read}
