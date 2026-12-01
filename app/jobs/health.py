"""Bounded, non-executing executor readiness probe shared by worker and Docker."""

import asyncio
import sys

import httpx
from sqlalchemy import text

from app.config import get_settings
from app.db.session import get_session_factory


async def executor_is_ready(url: str) -> bool:
    if not url:
        return False
    try:
        if url.startswith("unix://"):
            socket = url.removeprefix("unix://")
            if not socket.startswith("/"):
                return False
            transport = httpx.AsyncHTTPTransport(uds=socket)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://executor", timeout=2
            ) as client:
                response = await client.get("/health")
        else:
            async with httpx.AsyncClient(timeout=2) as client:
                response = await client.get(f"{url.rstrip('/')}/health")
        return response.status_code == 200
    except (httpx.HTTPError, ValueError, OSError, NotImplementedError, AttributeError):
        return False


async def worker_is_ready() -> bool:
    if not await executor_is_ready(get_settings().codex_executor_url):
        return False
    try:
        async with get_session_factory()() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        # Health checks must fail closed without emitting DB URLs or secrets.
        return False


def main() -> None:
    ready = asyncio.run(worker_is_ready())
    sys.exit(0 if ready else 1)


if __name__ == "__main__":
    main()
