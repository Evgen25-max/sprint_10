
"""Служебный API каталога для сервисов-потребителей справочника."""

import os

from django.http import JsonResponse
from django.views import View

from movies.models import FilmWork

MAX_PAGE = 5000


class FilmIdsView(View):
    """Постраничная выгрузка идентификаторов фильмов (keyset по id).

    Нужна ugc-content-sync для периодической сверки локальной реплики.
    Отдаёт только id: остальные поля принадлежат каталогу и не реплицируются.
    """

    def get(self, request):
        expected = os.environ.get('INTERNAL_API_KEY')
        if not expected or request.headers.get('X-Internal-Key') != expected:
            return JsonResponse({'detail': 'Invalid or missing internal API key'}, status=403)

        try:
            limit = min(int(request.GET.get('limit', 1000)), MAX_PAGE)
            if limit < 1:
                raise ValueError
        except ValueError:
            return JsonResponse({'detail': 'limit must be a positive integer'}, status=422)

        queryset = FilmWork.objects.order_by('id')
        after = request.GET.get('after')
        if after:
            queryset = queryset.filter(id__gt=after)

        ids = [str(value) for value in queryset.values_list('id', flat=True)[:limit]]
        return JsonResponse(
            {'ids': ids, 'next_after': ids[-1] if len(ids) == limit else None}
        )