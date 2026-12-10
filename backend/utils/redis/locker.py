import redis
from django.conf import settings

LOCK_TIMEOUT = 60  # Lock timeout in seconds

_broker_url = getattr(settings, "CELERY_BROKER_URL", None) or ""
if isinstance(_broker_url, str) and _broker_url.startswith(("redis://", "rediss://")):
    redis_client = redis.StrictRedis.from_url(_broker_url)
else:
    redis_client = None  # For non-Redis configurations


def acquire_lock(lock_name, lock_timeout=LOCK_TIMEOUT):
    """Acquire a distributed lock using Redis."""
    if redis_client is None:
        raise RuntimeError("Redis client is not configured.")
    return redis_client.set(lock_name, "locked", ex=lock_timeout, nx=True)


def release_lock(lock_name):
    """Release a distributed lock using Redis."""
    if redis_client is None:
        return
    redis_client.delete(lock_name)
