"""Функциональные тесты обработчиков воркера.

HTTP подменён транспортом с контрактом батча 7, БД — настоящая. Так
проверяется логика (рендер, статусы, захват попытки, нарезка), а не
доступность auth-service.
"""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, insert, select

from common import intake
from common.contracts import DeliverTask, FanoutTask
from common.errors import TemplateNotFoundError, TransientError
from db.models import Outbox, Template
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


async def test_crash_after_sending_is_recovered(handlers):
    """Ревью №1: воркер умер после записи 'sending', но до отправки.

    Повтор той же задачи не должен ack'аться молча (письмо потеряется)
    и не должен отправить дважды, пока аренда свежая. После истечения
    аренды захват переоткрывается автоматически, и письмо уходит.
    """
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
        # Имитация падения: захват закоммичен, записи о доставке нет.
        async with session_scope() as session:
            assert await WorkerRepo(session).claim_attempt(notification_id, 1)

        # Свежая аренда: не отправляем дважды и НЕ ack'аем молча —
        # TransientError уводит задачу в retry.
        with pytest.raises(TransientError):
            await deliver(task, attempt=1)
        async with session_scope() as session:
            row = await WorkerRepo(session).get_notification(notification_id)
        assert row.status == 'sending' and row.attempts == 1

        # Аренда истекла — попытка автоматически переоткрывается.
        await deliver(task, attempt=1, claim_stale_seconds=0)
        async with session_scope() as session:
            row = await WorkerRepo(session).get_notification(notification_id)
        assert row.status == 'sent' and row.attempts == 1
    finally:
        await http.aclose()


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


async def test_single_notification_uses_requested_locale(handlers):
    """Ревью №3: одиночное письмо рендерится на языке запроса.

    Один и тот же code существует в ru и en. Если локаль потеряется,
    воркер возьмёт дефолтную ru — тест упадёт на русском тексте.
    """
    audience, deliver, _, http = handlers
    user_id = audience[0]
    code = f'welcome_en_{uuid4().hex[:12]}'
    async with session_scope() as session:
        await session.execute(
            insert(Template).values(
                code=code,
                channel='email',
                locale='ru',
                version=1,
                subject='Привет, {{ first_name }}!',
                body='Здравствуйте, {{ first_name }} {{ last_name }}!',
                is_active=True,
            )
        )
        await session.execute(
            insert(Template).values(
                code=code,
                channel='email',
                locale='en',
                version=1,
                subject='Welcome, {{ first_name }}!',
                body='Hello, {{ first_name }} {{ last_name }}!',
                is_active=True,
            )
        )
    async with session_scope() as session:
        notification_id, _ = await intake.create_notification(
            session,
            user_id=user_id,
            channel='email',
            category='welcome',
            template_code=code,
            locale='en',
            idempotency_key=f'test:{uuid4()}',
        )
    try:
        await deliver(
            DeliverTask(
                notification_id=notification_id,
                user_id=user_id,
                channel='email',
                template_code=code,
                idempotency_key=f'test:{notification_id}',
            ),
            attempt=1,
        )
    finally:
        await http.aclose()
    async with session_scope() as session:
        row = await WorkerRepo(session).get_notification(notification_id)
    assert row.status == 'sent'
    assert row.locale == 'en'
    assert 'Hello,' in row.body
    assert 'Здравствуйте' not in row.body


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


async def test_duplicate_fanout_page_does_not_reenqueue(handlers):
    """Ревью №4: повтор страницы не считает её дважды и не ставит
    следующую задачу в очередь ещё раз."""
    audience, _, fanout, http = handlers
    async with session_scope() as session:
        campaign_id = await intake.create_campaign(
            session,
            name='Дубль',
            template_code='welcome',
            channel='email',
            context={},
            batch_size=2,
        )

    async def _fanout_tasks_count() -> int:
        async with session_scope() as session:
            return int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(Outbox)
                        .where(
                            Outbox.task_type == 'fanout',
                            Outbox.payload['campaign_id'].astext == str(campaign_id),
                        )
                    )
                ).scalar_one()
            )

    first = FanoutTask(campaign_id=campaign_id, batch_size=2)
    try:
        await fanout(first, attempt=1)
        async with session_scope() as session:
            middle = await WorkerRepo(session).get_campaign(campaign_id)
        cursor = middle.cursor_after
        pages_before = middle.pages_done
        recipients_before = middle.recipients_created
        tasks_before = await _fanout_tasks_count()

        # Второй воркер принёс ту же первую страницу после коммита первого.
        await fanout(first, attempt=1)
        async with session_scope() as session:
            after = await WorkerRepo(session).get_campaign(campaign_id)
        assert after.pages_done == pages_before == 1
        assert after.recipients_created == recipients_before == 2
        assert after.cursor_after == cursor
        assert await _fanout_tasks_count() == tasks_before, 'продолжение не задвоено'

        # Легитимная вторая страница добивает кампанию ровно один раз.
        await fanout(
            FanoutTask(campaign_id=campaign_id, audience_after=cursor, batch_size=2),
            attempt=1,
        )
        async with session_scope() as session:
            final = await WorkerRepo(session).get_campaign(campaign_id)
        assert final.status == 'completed'
        assert final.recipients_created == len(audience)
    finally:
        await http.aclose()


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
