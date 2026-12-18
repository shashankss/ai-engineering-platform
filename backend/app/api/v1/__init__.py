from fastapi import APIRouter

from app.api.v1 import (
    agents,
    approvals,
    artifacts,
    auth,
    development,
    events,
    health,
    internal,
    projects,
    tasks,
    webhooks,
    workflow,
)

api_router = APIRouter(prefix="/api/v1")
for _r in (
    health.router,
    auth.router,
    projects.router,
    tasks.router,
    workflow.router,
    development.router,
    approvals.router,
    agents.router,
    artifacts.router,
    events.router,
    webhooks.router,
    internal.router,
):
    api_router.include_router(_r)
