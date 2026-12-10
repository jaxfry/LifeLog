"""Remove disposable pre-remediation AI cache entries; fail visibly if unavailable."""

import asyncio

import redis.asyncio as redis

from app.core.config import settings


async def purge() -> int:
    client = redis.from_url(settings.REDIS_URL, socket_connect_timeout=5)
    removed = 0
    try:
        await client.ping()
        async for key in client.scan_iter(match="llm:*", count=100):
            removed += await client.delete(key)
        async for _ in client.scan_iter(match="llm:*", count=100):
            raise RuntimeError("AI cache still has entries; stop all old writers before retrying")
    finally:
        await client.aclose()
    return removed


if __name__ == "__main__":
    print(f"Removed {asyncio.run(purge())} disposable legacy AI cache entries")
