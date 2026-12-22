import hashlib
import logging

from app.core.config import settings

logger = logging.getLogger(__name__)

_TTL_SECONDS = 3600


class ContextCache:
    def __init__(self) -> None:
        self._client = None

    def _connect(self):
        if self._client is not None:
            return self._client
        try:
            import redis

            self._client = redis.Redis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                password=settings.REDIS_PASSWORD or None,
                decode_responses=True,
            )
        except Exception as exc:
            logger.warning("Redis unavailable, cache disabled: %s", exc)
            self._client = None
        return self._client

    @staticmethod
    def _field(question: str) -> str:
        normalized = question.strip().lower()
        return hashlib.sha1(normalized.encode()).hexdigest()

    @staticmethod
    def _key(session_id: str) -> str:
        return f"ctx:{session_id}"

    def get(self, session_id: str, question: str) -> str | None:
        client = self._connect()
        if client is None:
            return None
        try:
            return client.hget(self._key(session_id), self._field(question))
        except Exception as exc:
            logger.warning("Cache get error: %s", exc)
            return None

    def set(self, session_id: str, question: str, value: str) -> None:
        client = self._connect()
        if client is None:
            return
        try:
            key = self._key(session_id)
            client.hset(key, self._field(question), value)
            client.expire(key, _TTL_SECONDS)
        except Exception as exc:
            logger.warning("Cache set error: %s", exc)

    def invalidate(self, session_id: str) -> None:
        client = self._connect()
        if client is None:
            return
        try:
            client.delete(self._key(session_id))
        except Exception as exc:
            logger.warning("Cache invalidate error: %s", exc)

    def warm_up(self) -> None:
        client = self._connect()
        if client is None:
            return
        try:
            client.ping()
            logger.info("Redis cache connected (%s:%s)", settings.REDIS_HOST, settings.REDIS_PORT)
        except Exception as exc:
            logger.warning("Redis ping failed: %s", exc)
            self._client = None


context_cache = ContextCache()
