from fastapi import APIRouter

from app.api.v1 import auth, events, health, projects, tasks, webhooks

api_router = APIRouter(prefix="/api/v1")
for _r in (health.router, auth.router, projects.router, tasks.router, events.router, webhooks.router):
    api_router.include_router(_r)
