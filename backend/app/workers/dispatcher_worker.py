import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.database import create_async_engine
from app.core.error_monitoring import report_exception
from app.models.content import ContentChannel
from app.models.publication import Publication, PublicationStatus
from app.services.publication_service import PublicationService
from app.services.task_dispatcher_service import TaskDispatcherService
from app.workers.celery_app import celery_app
from app.workers.telegram_worker import publish_telegram_publication
from app.workers.vk_worker import publish_vk_publication


@celery_app.task(name="dispatch_ready_tasks")  # type: ignore[misc]
def dispatch_ready_tasks() -> None:
    asyncio.run(_dispatch())


@celery_app.task(name="dispatch_due_publications")  # type: ignore[misc]
def dispatch_due_publications() -> None:
    asyncio.run(_dispatch_publications())


async def _dispatch() -> None:
    if not settings.ai_automation_enabled:
        return
    # Embedded Celery beat executes each invocation on a fresh asyncio loop.
    # A loop-local NullPool prevents asyncpg connections from crossing loops.
    loop_engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        session_factory = async_sessionmaker(loop_engine, expire_on_commit=False)
        async with session_factory() as session:
            await TaskDispatcherService(session).dispatch_ready_tasks(
                campaign_ids=settings.ai_automation_campaign_ids or None
            )
    except Exception as error:
        report_exception(error, event="dispatcher_failed")
        raise
    finally:
        await loop_engine.dispose()


async def _dispatch_publications() -> None:
    channel_filters = []
    if settings.telegram_publishing_enabled:
        channel_filters.append(Publication.channel == ContentChannel.TELEGRAM)
    if settings.vk_publishing_enabled:
        vk_filter = Publication.channel == ContentChannel.VK
        if settings.vk_canary_publication_id is not None:
            vk_filter = and_(
                vk_filter,
                Publication.id == settings.vk_canary_publication_id,
            )
        channel_filters.append(vk_filter)
    if not channel_filters:
        return
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=settings.publication_auto_dispatch_max_lateness_seconds)
    loop_engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        factory = async_sessionmaker(loop_engine, expire_on_commit=False)
        async with factory() as session:
            rows = list(
                (
                    await session.scalars(
                        select(Publication.id)
                        .where(
                            Publication.status == PublicationStatus.SCHEDULED,
                            Publication.approved_for_publish_at.is_not(None),
                            Publication.approved_for_publish_by.is_not(None),
                            Publication.execution_token.is_(None),
                            Publication.failure_code.is_(None),
                            Publication.scheduled_at <= now,
                            Publication.scheduled_at >= cutoff,
                            or_(*channel_filters),
                        )
                        .with_for_update(skip_locked=True)
                        .limit(20)
                    )
                ).all()
            )
            for publication_id in rows:
                try:
                    await PublicationService(session).claim_for_publish(publication_id)
                    row = await session.get(Publication, publication_id)
                    if row is not None and row.channel.value == "VK":
                        if row.execution_token is None:
                            raise RuntimeError("publication claim did not create execution token")
                        publish_vk_publication.apply_async(
                            args=[str(publication_id), row.execution_token], queue="publication"
                        )
                    else:
                        if row is None or row.execution_token is None:
                            raise RuntimeError("publication claim did not create execution token")
                        publish_telegram_publication.apply_async(
                            args=[str(publication_id), row.execution_token], queue="publication"
                        )
                except Exception:
                    await session.rollback()
    except Exception as error:
        if isinstance(error, ProgrammingError) and "publications" in str(error).lower():
            return
        report_exception(error, event="publication_dispatch_failed")
        raise
    finally:
        await loop_engine.dispose()


@celery_app.task(name="discover_performance_analyses")  # type: ignore[misc]
def discover_performance_analyses() -> None:
    asyncio.run(_discover_performance_analyses())


async def _discover_performance_analyses() -> None:
    if not settings.ai_automation_enabled:
        return
    from app.services.performance_analysis_discovery_service import (
        PerformanceAnalysisDiscoveryService,
    )

    loop_engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        factory = async_sessionmaker(loop_engine, expire_on_commit=False)
        async with factory() as session:
            await PerformanceAnalysisDiscoveryService(session).discover(
                campaign_ids=settings.ai_automation_campaign_ids or None
            )
    finally:
        await loop_engine.dispose()
