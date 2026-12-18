from fastapi import Request


def trusted_client_ip(request: Request) -> str:
    """IP клиента из доверенных заголовков nginx (первый XFF можно подделать)."""
    real_ip = request.headers.get('X-Real-IP')
    if real_ip:
        return real_ip.strip()
    xff = request.headers.get('X-Forwarded-For')
    if xff:
        return xff.split(',')[-1].strip()
    if request.client:
        return request.client.host
    return 'unknown'
