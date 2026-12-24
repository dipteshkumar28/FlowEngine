from sqlalchemy import select

from app.engine.values import WorkflowError
from app.models.publication import WorkflowPublication, WorkflowReview
from app.models.workspace import WorkflowVersion


async def production_version(db, workflow_id, requested=None):
    publication = await db.get(WorkflowPublication, workflow_id, with_for_update={"read": True})
    if publication is None or not publication.active:
        raise WorkflowError("Activate an approved workflow version before starting production")
    if requested is not None and requested != publication.version:
        raise WorkflowError("Production requires the active immutable workflow version")
    approved = await db.scalar(
        select(WorkflowReview.id).where(
            WorkflowReview.id == publication.review_id,
            WorkflowReview.workflow_id == workflow_id,
            WorkflowReview.version == publication.version,
            WorkflowReview.state == "APPROVED",
        )
    )
    if approved is None:
        raise WorkflowError("The active workflow version has no valid approval")
    return await db.get(WorkflowVersion, (workflow_id, publication.version))
