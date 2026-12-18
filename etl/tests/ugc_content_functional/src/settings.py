import os

SERVICE_URL = os.getenv('SERVICE_URL', 'http://ugc-content:8004')
JWT_SECRET_KEY = os.environ['JWT_SECRET_KEY']
API = f'{SERVICE_URL}/api/v1/ugc-content'

PG_HOST = os.getenv('TEST_PG_HOST', 'postgres')
PG_PORT = int(os.getenv('TEST_PG_PORT', '5432'))
PG_USER = os.getenv('TEST_PG_USER', 'ugc_content_admin')
PG_PASSWORD = os.getenv('TEST_PG_PASSWORD', 'secret_ugc_admin')
PG_DB = os.getenv('TEST_PG_DB', 'ugc_content_db')
PG_SCHEMA = os.getenv('TEST_PG_SCHEMA', 'ugc_content')

REDIS_HOST = os.getenv('TEST_REDIS_HOST', 'auth-redis')
REDIS_PORT = int(os.getenv('TEST_REDIS_PORT', '6379'))
REDIS_PASSW = os.getenv('TEST_REDIS_PASSW', 'test-auth-redis-pass')
REDIS_DB = int(os.getenv('TEST_REDIS_DB', '1'))

AUTH_STUB_URL = os.getenv('AUTH_STUB_URL', 'http://auth-stub:8000')
