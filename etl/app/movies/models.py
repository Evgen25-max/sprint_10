
from __future__ import annotations

import uuid

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _


class TimeStampedMixin(models.Model):
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class UUIDMixin(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class Genre(UUIDMixin, TimeStampedMixin):
    name = models.CharField(_('genre'), max_length=255)
    description = models.TextField(_('description'), blank=True)

    def __str__(self):
        return self.name

    class Meta:
        db_table = 'content"."genre'
        verbose_name = _('genre')
        verbose_name_plural = _('genres')
        ordering = ('name',)
        indexes = [
            models.Index(
                fields=['modified', 'id'],
                name='idx_genre_modified_id',
            ),
        ]


class Person(UUIDMixin, TimeStampedMixin):
    full_name = models.CharField(_('name'), max_length=255)

    def __str__(self):
        return self.full_name

    class Meta:
        db_table = 'content"."person'
        verbose_name = _('person')
        verbose_name_plural = _('persons')
        indexes = [
            models.Index(
                fields=['modified', 'id'],
                name='idx_person_modified_id',
            ),
        ]


class FilmTypes(models.TextChoices):
    MOVIE = 'movie', _('movie')
    TV_SHOW = 'tv show', _('tv show')


class FilmWork(UUIDMixin, TimeStampedMixin):
    title = models.CharField(_('title'), max_length=255)
    description = models.TextField(_('description'), blank=True)
    creation_date = models.DateField(_('creation date'), blank=True)
    rating = models.FloatField(
        _('rating'),
        blank=True,
        validators=[
            MinValueValidator(1.0),
            MaxValueValidator(10.0),
        ],
    )
    type = models.CharField(
        _('type'),
        max_length=7,
        choices=FilmTypes.choices,
        default=FilmTypes.MOVIE,
    )
    genres = models.ManyToManyField(
        Genre,
        through='GenreFilmWork',
        verbose_name=_('genres'),
    )
    persons = models.ManyToManyField(Person, through='PersonFilmWork')

    def __str__(self):
        return self.title

    class Meta:
        db_table = 'content"."film_work'
        verbose_name = _('film')
        verbose_name_plural = _('films')
        ordering = ['-creation_date']
        indexes = [
            models.Index(
                fields=['creation_date', 'rating'],
                name='film_work_creation_rating_idx',
            ),
            models.Index(
                fields=['modified', 'id'],
                name='idx_film_work_modified_id',
            ),
        ]


class GenreFilmWork(UUIDMixin):
    genre = models.ForeignKey(
        'Genre',
        on_delete=models.CASCADE,
        verbose_name=_('genre'),
    )
    film_work = models.ForeignKey(FilmWork, on_delete=models.CASCADE)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.genre.name

    class Meta:
        db_table = 'content"."genre_film_work'
        verbose_name = _('genre')
        verbose_name_plural = _('film genres')
        constraints = [
            models.UniqueConstraint(
                fields=['film_work', 'genre'],
                name='film_work_genre_idx',
            ),
        ]
        indexes = [
            models.Index(
                fields=['created', 'id'],
                name='idx_gfw_created_id',
            ),
            models.Index(
                fields=['genre', 'film_work'],
                name='idx_gfw_genre_id_film_work_id',
            ),
        ]


class Roles(models.TextChoices):
    ACTOR = 'actor', _('actor')
    DIRECTOR = 'director', _('director')
    WRITER = 'writer', _('writer')


class PersonFilmWork(UUIDMixin):
    person = models.ForeignKey(
        'Person',
        on_delete=models.CASCADE,
        verbose_name=_('person'),
    )
    film_work = models.ForeignKey(FilmWork, on_delete=models.CASCADE)
    role = models.CharField(
        _('role'),
        max_length=10,
        choices=Roles.choices,
        default=Roles.ACTOR,
    )
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.person.full_name

    class Meta:
        db_table = 'content"."person_film_work'
        verbose_name = _('person')
        verbose_name_plural = _('film persons')
        constraints = [
            models.UniqueConstraint(
                fields=['film_work', 'person', 'role'],
                name='film_work_person_role_idx',
            ),
        ]
        indexes = [
            models.Index(
                fields=['created', 'id'],
                name='idx_pfw_created_id',
            ),
            models.Index(
                fields=['person', 'film_work'],
                name='idx_pfw_person_id_film_work_id',
            ),
        ]


class FilmOutboxEvent(models.TextChoices):
    """Тип события справочника фильмов для внешних потребителей."""

    UPSERT = 'upsert', 'film created or updated'
    DELETED = 'deleted', 'film deleted'


class FilmOutbox(models.Model):
    """Transactional outbox справочника фильмов.

    Строку пишет ТРИГГЕР content.film_outbox_capture() в той же транзакции,
    что и изменение film_work. Это даёт атомарность «изменение + событие»
    без распределённой транзакции и без двойной записи.

    Почему триггер, а не сигналы Django: post_save/post_delete не срабатывают
    на QuerySet.update(), bulk_create(), bulk_update() и сырой SQL.
    Триггер ловит любой путь записи, включая внешнего писателя в БД.

    Релей (management-команда relay_film_outbox) вычитывает строки с
    published_at IS NULL и публикует их в Kafka. До успешной публикации
    строка остаётся в очереди и переживает падение процесса и недоступность
    брокера. После отправки строка НЕ удаляется: published_at служит журналом.

    Модель техническая, в админке не регистрируется — поэтому verbose_name
    без gettext: значения не попадают в пользовательский интерфейс.
    """

    id = models.BigAutoField(primary_key=True)
    film_id = models.UUIDField('film id')
    event_type = models.CharField(
        'event type',
        max_length=16,
        choices=FilmOutboxEvent.choices,
    )
    created_at = models.DateTimeField('created at', auto_now_add=True)
    published_at = models.DateTimeField('published at', null=True, blank=True)

    class Meta:
        db_table = 'content"."film_outbox'
        verbose_name = 'film outbox event'
        verbose_name_plural = 'film outbox events'
        indexes = [
            # Частичный индекс: в очереди только неотправленные.
            # Размер индекса не растёт вместе с журналом отправленных.
            models.Index(
                fields=['id'],
                name='idx_film_outbox_pending',
                condition=Q(published_at__isnull=True),
            ),
        ]

    def __str__(self):
        return f'{self.event_type}:{self.film_id}'