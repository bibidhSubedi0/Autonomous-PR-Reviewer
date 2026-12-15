import json
import os
import time

from redis.asyncio import Redis

_redis_client: Redis | None = None


def get_redis() -> Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = Redis.from_url(
            os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"),
            decode_responses=True,
        )
    return _redis_client


def _key(delivery_id: str) -> str:
    return f"webhook:delivery:{delivery_id}"


def _pending_ttl() -> int:
    return int(os.getenv("WEBHOOK_IDEMPOTENCY_PENDING_TTL_SECONDS", "300"))


def _delivered_ttl() -> int:
    return int(os.getenv("WEBHOOK_IDEMPOTENCY_TTL_SECONDS", "86400"))


def _payload(status: str, meta: dict | None = None) -> str:
    data = {"status": status, "ts": int(time.time())}
    if meta:
        data.update(meta)
    return json.dumps(data, separators=(",", ":"), sort_keys=True)


async def claim_delivery(delivery_id: str, meta: dict | None = None) -> bool:
    """Atomically claim a delivery ID. Returns True only for the first claimant."""
    return bool(
        await get_redis().set(
            _key(delivery_id),
            _payload("pending", meta),
            nx=True,
            ex=_pending_ttl(),
        )
    )


async def mark_enqueued(delivery_id: str, meta: dict | None = None) -> None:
    """Promote a claimed delivery to enqueued with the longer delivered TTL."""
    await get_redis().set(_key(delivery_id), _payload("enqueued", meta), ex=_delivered_ttl())


async def release_delivery(delivery_id: str) -> None:
    """Release a claim so a real redelivery can retry after an enqueue failure."""
    await get_redis().delete(_key(delivery_id))
