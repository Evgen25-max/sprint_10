"""Нарезка кампании: одна страница аудитории за одну задачу."""

from __future__ import annotations

import logging

from common import intake
from common.contracts import FanoutTask, as_channel, campaign_key
from common.errors import CampaignNotFoundError, TemplateNotFoundError
from db.postgres import session_scope
from worker import metrics
from worker.clients import AuthClient
from worker.repo import WorkerRepo

logger = logging.getLogger(__name__)


class FanoutHandler:
    def __init__(self, auth: AuthClient) -> None:
        self._auth = auth

    async def __call__(self, task: FanoutTask, attempt: int) -> None:
        # --- TX1: читаем кампанию и курсор без блокировки ------------------
        async with session_scope() as session:
            repo = WorkerRepo(session)
            campaign = await repo.get_campaign(task.campaign_id)
            if campaign is None:
                raise CampaignNotFoundError(str(task.campaign_id))
            if campaign.status in ('completed', 'cancelled', 'failed'):
                metrics.DUPLICATES.labels('campaign').inc()
                return
            cursor = campaign.cursor_after
            template_code = campaign.template_code
            channel = as_channel(campaign.channel)
            locale = campaign.locale
            context = dict(campaign.context)
            batch_size = min(task.batch_size, campaign.batch_size)
            await repo.start_campaign(task.campaign_id)
            # Повторная доставка старой страницы: курсор уже ушёл вперёд.
            if (
                task.audience_after is not None
                and cursor is not None
                and task.audience_after < cursor
            ):
                metrics.DUPLICATES.labels('fanout_page').inc()
                return
        # --- Сеть вне транзакции -------------------------------------------
        user_ids, next_after = await self._auth.audience(cursor, batch_size)
        missing_template = False
        created = 0
        completed = False
        # --- TX2: страница и следующая задача в одной транзакции -----------
        async with session_scope() as session:
            repo = WorkerRepo(session)
            locked = await repo.lock_campaign(task.campaign_id)
            if locked is None:
                raise CampaignNotFoundError(str(task.campaign_id))
            if locked.status in ('completed', 'cancelled', 'failed'):
                metrics.DUPLICATES.labels('campaign').inc()
                return
            # Ревью №4: пока мы ходили в auth-service, курсор мог уйти вперёд.
            # Второй воркер с той же страницей не должен ни считать её повторно,
            # ни ставить продолжение в очередь ещё раз. Проверка ПОД блокировкой:
            # - audience_after=None — первая страница: любой прогресс = дубль;
            # - audience_after < cursor_after — страница уже обработана;
            # - audience_after == cursor_after — легитимное продолжение.
            if locked.cursor_after is not None and (
                task.audience_after is None or task.audience_after < locked.cursor_after
            ):
                metrics.DUPLICATES.labels('fanout_page').inc()
                return
            if not user_ids:
                await repo.advance_campaign(
                    task.campaign_id,
                    last_id=None,
                    created=0,
                    completed=True,
                )
                completed = True
            elif await repo.get_template(template_code, channel, locale) is None:
                # Не бросаем здесь: исключение откатит фиксацию отказа.
                missing_template = True
            else:
                for user_id in user_ids:
                    _, duplicated = await intake.create_notification(
                        session,
                        user_id=user_id,
                        channel=channel,
                        category='campaign',
                        locale=locale,
                        template_code=template_code,
                        idempotency_key=campaign_key(task.campaign_id, user_id, channel),
                        context=context,
                        campaign_id=task.campaign_id,
                    )
                    if not duplicated:
                        created += 1
                last_id = user_ids[-1]
                completed = next_after is None
                await repo.advance_campaign(
                    task.campaign_id,
                    last_id=last_id,
                    created=created,
                    completed=completed,
                )
                if not completed:
                    # Продолжение — тоже через outbox: переживёт падение воркера.
                    await intake.enqueue_task(
                        session,
                        FanoutTask(
                            campaign_id=task.campaign_id,
                            audience_after=last_id,
                            batch_size=batch_size,
                        ),
                    )
        # --- Отказ фиксируем в отдельной транзакции, затем бросаем ---------
        if missing_template:
            error = f'Шаблон {template_code}/{channel}/{locale} не найден'
            async with session_scope() as session:
                await WorkerRepo(session).fail_campaign(task.campaign_id, error)
            logger.error('Кампания %s остановлена: %s', task.campaign_id, error)
            raise TemplateNotFoundError(template_code)
        metrics.CAMPAIGN_PAGES.inc()
        metrics.CAMPAIGN_RECIPIENTS.inc(created)
        logger.info(
            'Кампания %s: страница +%s получателей, completed=%s',
            task.campaign_id,
            created,
            completed,
        )
