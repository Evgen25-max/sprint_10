"""Сверка реплики с каталогом — второй эшелон защиты от потерянных событий.

Ремонт ТОЛЬКО аддитивный: недостающие фильмы добавляются. Лишние (есть в
реплике, нет в каталоге) лишь репортятся метрикой: их удаление каскадом
снесёт пользовательские данные, поэтому деструктив — под контролем человека.
"""

import logging
import uuid

import httpx
from config import config
from metrics import EXTRA, MISSING, RECONCILE_OK, REPAIRED
from store import FilmStore

logger = logging.getLogger(__name__)


async def _fetch_catalog_ids(client: httpx.AsyncClient) -> set[uuid.UUID]:
    ids: set[uuid.UUID] = set()
    after: str | None = None
    while True:
        params: dict[str, str | int] = {'limit': config.RECONCILE_PAGE_SIZE}
        if after:
            params['after'] = after
        response = await client.get(
            f'{config.CATALOG_SERVICE_URL}/api/v1/internal/films/ids',
            params=params,
            headers={'X-Internal-Key': config.INTERNAL_API_KEY},
        )
        response.raise_for_status()
        data = response.json()
        page = data['ids']
        ids.update(uuid.UUID(v) for v in page)
        after = data.get('next_after')
        if not after:
            break
    return ids


async def reconcile_once(store: FilmStore) -> None:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            catalog_ids = await _fetch_catalog_ids(client)
        replica_ids = await store.all_ids()

        missing = catalog_ids - replica_ids
        extra = replica_ids - catalog_ids
        MISSING.set(len(missing))
        EXTRA.set(len(extra))

        if missing:
            added = await store.upsert_many(sorted(missing))
            REPAIRED.inc(added)
            logger.warning('Сверка: добавлено %s недостающих фильмов', added)
        if extra:
            logger.error(
                'Сверка: %s фильмов есть в реплике, но нет в каталоге. '
                'Требуется ручная проверка (удаление каскадно затронет UGC)',
                len(extra),
            )
        if not missing and not extra:
            logger.info('Сверка: расхождений нет (%s фильмов)', len(replica_ids))
        RECONCILE_OK.set(1)
    except Exception:
        RECONCILE_OK.set(0)
        logger.exception('Сверка не удалась')
