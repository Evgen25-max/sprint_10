"""Функциональные тесты обработчиков воркера.

HTTP подменён транспортом с контрактом батча 7, БД — настоящая. Так
проверяется логика (рендер, статусы, захват попытки, нарезка), а не
доступность auth-service.
"""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from common import intake
from common.contracts import DeliverTask, FanoutTask
from common.errors import TemplateNotFoundError
from db.postgres import session_scope
from worker.clients import AuthClient, CatalogClient
from worker.deliver import DeliverHandler
from worker.fanout import FanoutHandler
from worker.repo import WorkerRepo
from worker.senders import build_senders

pytestmark = pytest.mark.usefixtures('database')


@pytest.fixture
def handlers(settings, stub_transport_factory):
    audience, transport = stub_transport_factory
    http = httpx.AsyncClient(transport=transport)
    auth = AuthClient(http, settings)
    catalog = CatalogClient(http, settings)
    senders = build_senders(settings)
    return (
        audience,
        DeliverHandler(auth, catalog, senders, settings.DEFAULT_LOCALE),
        FanoutHandler(auth),
        http,
    )


async def test_deliver_renders_and_marks_sent(handlers):
    audience, deliver, _, http = handlers
    user_id = audience[0]
    async with session_scope() as session:
        notification_id, _ = await intake.create_notification(
            session,
            user_id=user_id,
            channel='email',
            category='welcome',
            template_code='welcome',
            idempotency_key=f'test:{uuid4()}',
        )
    task = DeliverTask(
        notification_id=notification_id,
        user_id=user_id,
        channel='email',
        template_code='welcome',
        idempotency_key=f'test:{notification_id}',
    )
    try:
        await deliver(task, attempt=1)
    finally:
        await http.aclose()

    async with session_scope() as session:
        row = await WorkerRepo(session).get_notification(notification_id)
    assert row.status == 'sent'
    assert row.sent_at is not None
    assert 'Иван' in row.subject or 'Иван' in row.body


async def test_same_attempt_does_not_send_twice(handlers):
    audience, deliver, _, http = handlers
    user_id = audience[0]
    async with session_scope() as session:
        notification_id, _ = await intake.create_notification(
            session,
            user_id=user_id,
            channel='email',
            category='welcome',
            template_code='welcome',
            idempotency_key=f'test:{uuid4()}',
        )
    task = DeliverTask(
        notification_id=notification_id,
        user_id=user_id,
        channel='email',
        template_code='welcome',
        idempotency_key=f'test:{notification_id}',
    )
    try:
        await deliver(task, attempt=1)
        await deliver(task, attempt=1)
    finally:
        await http.aclose()

    async with session_scope() as session:
        row = await WorkerRepo(session).get_notification(notification_id)
    assert row.status == 'sent' and row.attempts == 1


async def test_deleted_user_fails_without_retry(handlers):
    _, deliver, _, http = handlers
    async with session_scope() as session:
        notification_id, _ = await intake.create_notification(
            session,
            user_id=uuid4(),
            channel='email',
            category='welcome',
            template_code='welcome',
            idempotency_key=f'test:{uuid4()}',
        )
    try:
        await deliver(
            DeliverTask(
                notification_id=notification_id,
                user_id=uuid4(),
                channel='email',
                template_code='welcome',
                idempotency_key=f'test:{notification_id}',
            ),
            attempt=1,
        )
    finally:
        await http.aclose()

    async with session_scope() as session:
        row = await WorkerRepo(session).get_notification(notification_id)
    assert row.status == 'failed'
    assert row.last_error


async def test_channel_without_contact_is_skipped(handlers):
    audience, deliver, _, http = handlers
    user_id = audience[0]
    async with session_scope() as session:
        notification_id, _ = await intake.create_notification(
            session,
            user_id=user_id,
            channel='sms',
            category='custom',
            idempotency_key=f'test:{uuid4()}',
            subject_override='Привет, {{ first_name }}',
            body_override='Текст',
        )
    try:
        await deliver(
            DeliverTask(
                notification_id=notification_id,
                user_id=user_id,
                channel='sms',
                subject_override='Привет, {{ first_name }}',
                body_override='Текст',
                idempotency_key=f'test:{notification_id}',
            ),
            attempt=1,
        )
    finally:
        await http.aclose()

    async with session_scope() as session:
        row = await WorkerRepo(session).get_notification(notification_id)
    assert row.status == 'skipped_no_contact', 'отсутствие телефона — не ошибка доставки'


async def test_fanout_pages_and_completes(handlers):
    audience, _, fanout, http = handlers
    async with session_scope() as session:
        campaign_id = await intake.create_campaign(
            session,
            name='Тест',
            template_code='welcome',
            channel='email',
            context={},
            batch_size=2,
        )
    try:
        await fanout(FanoutTask(campaign_id=campaign_id, batch_size=2), attempt=1)
        async with session_scope() as session:
            middle = await WorkerRepo(session).get_campaign(campaign_id)
        assert middle.pages_done == 1 and middle.recipients_created == 2
        assert middle.cursor_after is not None

        await fanout(
            FanoutTask(campaign_id=campaign_id, audience_after=middle.cursor_after, batch_size=2),
            attempt=1,
        )
        async with session_scope() as session:
            final = await WorkerRepo(session).get_campaign(campaign_id)
    finally:
        await http.aclose()

    assert final.status == 'completed'
    assert final.recipients_created == len(audience)


async def test_missing_template_fails_campaign(handlers):
    _, _, fanout, http = handlers
    async with session_scope() as session:
        campaign_id = await intake.create_campaign(
            session,
            name='Битая',
            template_code='no_such_template',
            channel='email',
            context={},
            batch_size=2,
        )
    try:
        with pytest.raises(TemplateNotFoundError):
            await fanout(FanoutTask(campaign_id=campaign_id, batch_size=2), attempt=1)
    finally:
        await http.aclose()

    async with session_scope() as session:
        campaign = await WorkerRepo(session).get_campaign(campaign_id)
    assert campaign.status == 'failed' and campaign.last_error
