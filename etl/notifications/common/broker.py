"""Одно robust-соединение с RabbitMQ на процесс."""

from __future__ import annotations

import aio_pika
from aio_pika import ExchangeType
from aio_pika.abc import AbstractRobustConnection

from common.topology import TASKS_EXCHANGE, declare_topology

_connection: AbstractRobustConnection | None = None


async def connect(url: str) -> AbstractRobustConnection:
    global _connection
    if _connection is None or _connection.is_closed:
        _connection = await aio_pika.connect_robust(url, timeout=10)
        channel = await _connection.channel()
        try:
            await declare_topology(channel)
        finally:
            await channel.close()
    return _connection


def get_connection() -> AbstractRobustConnection:
    if _connection is None or _connection.is_closed:
        raise RuntimeError('RabbitMQ не инициализирован: вызовите connect() при старте')
    return _connection


async def check() -> None:
    channel = await get_connection().channel()
    try:
        await channel.declare_exchange(TASKS_EXCHANGE, ExchangeType.TOPIC, passive=True)
    finally:
        await channel.close()


async def close() -> None:
    global _connection
    if _connection is not None and not _connection.is_closed:
        await _connection.close()
    _connection = None
