"""Real OpenProject round trip. Needs a running instance (see deploy/openproject/README.md).

OPENPROJECT_TEST_URL=http://localhost:8081 OPENPROJECT_TEST_API_KEY=... pytest -m integration -k openproject
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import pytest

from app.integrations.openproject.client import OpenProjectClient
from app.integrations.openproject.mapping import Vocabulary
from app.integrations.openproject.port import WorkPackageDraft, WorkPackagePatch

URL = os.environ.get("OPENPROJECT_TEST_URL")
KEY = os.environ.get("OPENPROJECT_TEST_API_KEY")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (URL and KEY), reason="OPENPROJECT_TEST_URL / OPENPROJECT_TEST_API_KEY not set"),
]


@pytest.fixture
async def op() -> AsyncIterator[OpenProjectClient]:
    assert URL
    assert KEY
    c = OpenProjectClient(URL, KEY)
    yield c
    await c.aclose()


async def test_project_workpackage_relation_status_roundtrip(op: OpenProjectClient) -> None:
    vocab = Vocabulary()
    ident = f"aiep-it-{uuid.uuid4().hex[:8]}"
    project = await op.create_project(identifier=ident, name=f"AIEP integration {ident}", description="test")
    assert (await op.find_project(ident)) == project

    marker = f"aiep-ref:{uuid.uuid4()}"
    epic = await op.create_work_package(
        project.id, WorkPackageDraft("Epic A", vocab.types["epic"], f"x {marker}")
    )
    story = await op.create_work_package(
        project.id,
        WorkPackageDraft("Story B", vocab.types["story"], "y", vocab.priority["high"], parent_id=epic.id),
    )
    assert story.parent_id == epic.id
    assert story.priority_name == "High"

    assert story.type_name == "User story"  # types enabled by deploy/openproject/bootstrap.rb
    sibling = await op.create_work_package(
        project.id, WorkPackageDraft("Story C", vocab.types["story"], "z", parent_id=epic.id)
    )
    rel = await op.create_relation(
        sibling.id, story.id, "blocks"
    )  # siblings; parent<->child is circular in OP
    assert rel > 0

    moved = await op.update_work_package(
        story.id, story.lock_version, WorkPackagePatch(status_name=vocab.status["in_progress"])
    )
    assert moved.status_name == "In progress"
    assert moved.lock_version > story.lock_version

    found = await op.find_work_package_by_marker(project.id, marker)
    assert found is not None
    assert found.id == epic.id

    all_wps = await op.list_work_packages(project.id)
    assert {w.id for w in all_wps} >= {epic.id, story.id, sibling.id}
    assert epic.type_name == "Epic"
    # status names used by the default vocabulary exist on this instance
    for name in vocab.status.values():
        await op._id_for("statuses", "/api/v3/statuses", name)
