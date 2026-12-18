"""Доверенный IP клиента (тот же порядок, что в остальных сервисах проекта)."""

from fastapi import Request


def trusted_client_ip(request: Request) -> str:
    real_ip = request.headers.get('X-Real-IP')
    if real_ip:
        return real_ip.strip()
    forwarded = request.headers.get('X-Forwarded-For')
    if forwarded:
        # Первый элемент XFF подделывается клиентом; последний дописал наш nginx.
        return forwarded.split(',')[-1].strip()
    if request.client:
        return request.client.host
    return 'unknown'
