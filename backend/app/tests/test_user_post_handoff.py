"""Explicit human post commands produce durable, source-bound worker intent."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.security import encode_access_token
from app.models.activity import ActivityLog
from app.models.content import ContentChannel
from app.models.publication_plan import (
    PublicationPlan,
    PublicationPlanItem,
    PublicationPlanItemStatus,
    PublicationPlanStatus,
)
from app.models.task import Task
from app.models.user import User
from app.schemas.task import TaskCreate
from app.services.activity_log_service import ActivityLogService
from app.services.task_service import TaskService
from app.tests.test_smm_integration import smm_fixture


async def handoff_fixture(session: AsyncSession):
    source_task, campaign, version = await smm_fixture(session)
    owner = await session.get(User, campaign.created_by)
    assert owner is not None
    now = datetime.now(UTC)
    plan = PublicationPlan(
        campaign_id=campaign.id,
        status=PublicationPlanStatus.APPROVED,
        planning_horizon_start=now,
        planning_horizon_end=now + timedelta(days=1),
        created_by_user_id=owner.id,
        approved_by_user_id=owner.id,
        approved_at=now,
    )
    session.add(plan)
    await session.flush()
    item = PublicationPlanItem(
        publication_plan_id=plan.id,
        position=1,
        scheduled_at=now + timedelta(hours=1),
        channel=ContentChannel.TELEGRAM,
        source_content_item_id=version.content_item_id,
        source_content_version_id=version.id,
        topic="Review completed work",
        angle="Choose the next step from evidence",
        purpose="Help managers plan",
        format="post",
        message_brief="Create one grounded draft from the approved source.",
        source_claim_ids=["review-claim"],
        source_support_summary="The approved article provides the evidence.",
        status=PublicationPlanItemStatus.PLANNED,
    )
    session.add(item)
    await session.commit()
    return SimpleNamespace(
        owner=owner,
        campaign=campaign,
        version=version,
        plan=plan,
        item=item,
        payload={
            "campaign_id": str(campaign.id),
            "task_type": "CREATE_SOCIAL_POSTS",
            "title": "Create post " + uuid4().hex,
            "assigned_agent_id": str(source_task.assigned_agent_id),
            "requires_approval": True,
            "input_data": {
                "publication_plan_id": str(plan.id),
                "publication_plan_item_id": str(item.id),
                # Canonical source ids must be supplied by PlanItemSmmService.
            },
        },
    )


def authenticate(client: AsyncClient, owner: User):
    client.cookies.set(settings.auth_cookie_name, encode_access_token(owner.id, owner.auth_version))


async def intent_events(session: AsyncSession, task_id: UUID):
    return list(
        (
            await session.scalars(
                select(ActivityLog).where(
                    ActivityLog.task_id == task_id,
                    ActivityLog.event_type == "USER_POST_COMMAND_REQUESTED",
                )
            )
        ).all()
    )


async def test_task_api_records_authenticated_source_bound_intent(client, db_session):
    fixture = await handoff_fixture(db_session)
    authenticate(client, fixture.owner)
    response = await client.post("/api/v1/tasks", json=fixture.payload)
    assert response.status_code == 201
    task_id = UUID(response.json()["id"])
    task = await db_session.get(Task, task_id)
    assert task is not None and task.is_internal is False
    events = await intent_events(db_session, task_id)
    assert len(events) == 1
    event = events[0]
    assert event.operation_key == f"user-post-command:{task_id}"
    assert event.user_id == fixture.owner.id
    assert event.campaign_id == fixture.campaign.id
    assert event.metadata_ == {
        "command": "CREATE_SOCIAL_POSTS",
        "publication_plan_id": str(fixture.plan.id),
        "publication_plan_item_id": str(fixture.item.id),
        "source_content_version_id": str(fixture.version.id),
    }
    assert task.input_data["source_content_version_id"] == str(fixture.version.id)
    assert task.requires_approval is True
    assert event.created_at.tzinfo is not None


async def test_unauthenticated_post_command_cannot_create_task_or_intent(client, db_session):
    fixture = await handoff_fixture(db_session)
    response = await client.post("/api/v1/tasks", json=fixture.payload)
    assert response.status_code == 401
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                Task.title == fixture.payload["title"],
            )
        )
        == 0
    )


async def test_post_without_approval_requirement_has_no_worker_intent(client, db_session):
    fixture = await handoff_fixture(db_session)
    authenticate(client, fixture.owner)
    response = await client.post(
        "/api/v1/tasks",
        json={
            **fixture.payload,
            "requires_approval": False,
        },
    )
    assert response.status_code == 201
    assert await intent_events(db_session, UUID(response.json()["id"])) == []


async def test_internal_service_task_is_not_authorized_by_later_api_reuse(client, db_session):
    fixture = await handoff_fixture(db_session)
    old = await TaskService(db_session).create_task(TaskCreate.model_validate(fixture.payload))
    old_id = old.id
    assert await intent_events(db_session, old_id) == []
    authenticate(client, fixture.owner)
    response = await client.post("/api/v1/tasks", json=fixture.payload)
    assert response.status_code == 201 and response.json()["id"] == str(old_id)
    assert await intent_events(db_session, old_id) == []


async def test_repeated_human_command_preserves_one_original_intent(client, db_session):
    fixture = await handoff_fixture(db_session)
    authenticate(client, fixture.owner)
    first = await client.post("/api/v1/tasks", json=fixture.payload)
    second = await client.post("/api/v1/tasks", json=fixture.payload)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert len(await intent_events(db_session, UUID(first.json()["id"]))) == 1


async def test_invalid_source_command_produces_no_task_or_intent(client, db_session):
    fixture = await handoff_fixture(db_session)
    authenticate(client, fixture.owner)
    response = await client.post(
        "/api/v1/tasks",
        json={
            **fixture.payload,
            "input_data": {
                **fixture.payload["input_data"],
                "source_content_version_id": str(uuid4()),
            },
        },
    )
    assert response.status_code == 409
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                Task.title == fixture.payload["title"],
            )
        )
        == 0
    )
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(ActivityLog)
            .where(
                ActivityLog.campaign_id == fixture.campaign.id,
                ActivityLog.event_type == "USER_POST_COMMAND_REQUESTED",
            )
        )
        == 0
    )


async def test_audit_failure_does_not_commit_an_orphan_task(db_session, monkeypatch):
    fixture = await handoff_fixture(db_session)

    async def fail_record(*args, **kwargs):
        raise RuntimeError("injected intent failure")

    monkeypatch.setattr(ActivityLogService, "record", fail_record)
    with pytest.raises(RuntimeError, match="injected intent failure"):
        await TaskService(db_session).create_task(
            TaskCreate.model_validate(fixture.payload),
            requested_by_user_id=fixture.owner.id,
        )
    async with async_session_factory() as observer:
        assert (
            await observer.scalar(
                select(func.count())
                .select_from(Task)
                .where(
                    Task.title == fixture.payload["title"],
                )
            )
            == 0
        )
    await db_session.rollback()
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                Task.title == fixture.payload["title"],
            )
        )
        == 0
    )


async def test_caller_rollback_removes_new_task_and_intent_together(db_session):
    fixture = await handoff_fixture(db_session)
    task = await TaskService(db_session).create_task(
        TaskCreate.model_validate(fixture.payload),
        requested_by_user_id=fixture.owner.id,
        commit=False,
    )
    task_id = task.id
    assert len(await intent_events(db_session, task_id)) == 1
    async with async_session_factory() as observer:
        assert await observer.get(Task, task_id) is None
    await db_session.rollback()
    assert await db_session.get(Task, task_id) is None
    assert await intent_events(db_session, task_id) == []


@pytest.mark.parametrize("guard", ["is_internal", "retry_count", "parent_task_id"])
async def test_non_root_or_retry_task_cannot_gain_user_post_intent(db_session, monkeypatch, guard):
    fixture = await handoff_fixture(db_session)
    service = TaskService(db_session)
    original = service.repository.create
    parent_id = await db_session.scalar(
        select(Task.id).where(
            Task.campaign_id == fixture.campaign.id,
        )
    )

    async def guarded_create(values):
        task = await original(values)
        value = True if guard == "is_internal" else 1 if guard == "retry_count" else parent_id
        setattr(task, guard, value)
        return task

    monkeypatch.setattr(service.repository, "create", guarded_create)
    task = await service.create_task(
        TaskCreate.model_validate(fixture.payload),
        requested_by_user_id=fixture.owner.id,
    )
    assert await intent_events(db_session, task.id) == []
