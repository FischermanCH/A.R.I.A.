"""Process-local, bounded PTY leases for Vibe:Lab terminal reattachment.

The buffer is deliberately memory-only. Nothing in this module writes terminal
input or output to a database, file, journal, or application log.
"""

from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import secrets
import time
from typing import Any, Awaitable, Callable


@dataclass(slots=True)
class TerminalLease:
    session_id: str
    transport: Any
    created_at: float
    last_seen: float
    chunks: deque[tuple[int, str]] = field(default_factory=lambda: deque(maxlen=2000))
    sequence: int = 0
    reader: asyncio.Task[None] | None = None
    reader_pool: ThreadPoolExecutor | None = None
    output_ready: asyncio.Event = field(default_factory=asyncio.Event)

    def append(self, data: bytes) -> None:
        text = bytes(data).decode("utf-8", "replace")
        if text:
            self.sequence += 1
            self.chunks.append((self.sequence, text))
            self.output_ready.set()

    def replay(self, after: int = 0) -> list[tuple[int, str]]:
        return [(seq, text) for seq, text in self.chunks if seq > int(after)]


class TerminalSessionRegistry:
    def __init__(self, *, grace_seconds: int = 600, max_sessions: int = 12) -> None:
        self.grace_seconds = max(30, min(int(grace_seconds), 3600))
        self.max_sessions = max(1, min(int(max_sessions), 32))
        self._leases: dict[tuple[str, ...], TerminalLease] = {}
        self._lock = asyncio.Lock()
        self._key_locks: dict[tuple[str, ...], asyncio.Lock] = {}

    async def _healthy(self, lease: TerminalLease) -> bool:
        if lease.transport.closed or (lease.reader is not None and lease.reader.done()):
            return False
        probe = getattr(lease.transport, "probe", None)
        if callable(probe):
            result = probe()
            return bool(await result) if hasattr(result, "__await__") else bool(result)
        return True

    async def _pump(self, key: tuple[str, ...], lease: TerminalLease) -> None:
        try:
            while not lease.transport.closed:
                blocking_read = getattr(lease.transport, "read_blocking", None)
                if callable(blocking_read):
                    loop = asyncio.get_running_loop()
                    output = await loop.run_in_executor(lease.reader_pool, blocking_read)
                else:
                    output = await lease.transport.read()
                if output:
                    lease.append(output)
                elif not callable(blocking_read):
                    # Compatibility transports may expose a non-blocking
                    # async read. Real SSH PTYs use read_blocking above.
                    await asyncio.sleep(0.25)
        finally:
            lease.last_seen = time.monotonic()

    async def acquire(
        self, key: tuple[str, ...], opener: Callable[[], Awaitable[Any]],
    ) -> tuple[TerminalLease, bool]:
        async with self._lock:
            key_lock = self._key_locks.setdefault(key, asyncio.Lock())
        async with key_lock:
            async with self._lock:
                await self._prune_locked()
                lease = self._leases.get(key)
            if lease is not None and await self._healthy(lease):
                lease.last_seen = time.monotonic()
                return lease, True
            if lease is not None:
                async with self._lock:
                    await self._close_locked(key)
            # Opening SSH may take seconds.  It must never hold the registry's
            # global lock and block unrelated users or panes.
            transport = await opener()
            now = time.monotonic()
            lease = TerminalLease(
                session_id="term-" + secrets.token_hex(8), transport=transport,
                created_at=now, last_seen=now,
                reader_pool=ThreadPoolExecutor(max_workers=1, thread_name_prefix="vibelab-pty"),
            )
            async with self._lock:
                if len(self._leases) >= self.max_sessions:
                    oldest_key = min(self._leases, key=lambda item: self._leases[item].last_seen)
                    await self._close_locked(oldest_key)
                self._leases[key] = lease
                lease.reader = asyncio.create_task(self._pump(key, lease))
            return lease, False

    async def release(self, key: tuple[str, ...]) -> None:
        async with self._lock:
            lease = self._leases.get(key)
            if lease:
                lease.last_seen = time.monotonic()

    async def close(self, key: tuple[str, ...]) -> None:
        async with self._lock:
            await self._close_locked(key)

    async def _close_locked(self, key: tuple[str, ...]) -> None:
        lease = self._leases.pop(key, None)
        if lease is None:
            return
        if lease.reader and not lease.reader.done():
            lease.reader.cancel()
        await lease.transport.close()
        if lease.reader_pool is not None:
            lease.reader_pool.shutdown(wait=False, cancel_futures=True)
        lease.chunks.clear()

    async def _prune_locked(self) -> int:
        now = time.monotonic()
        expired = [
            key for key, lease in self._leases.items()
            if lease.transport.closed or now - lease.last_seen > self.grace_seconds
        ]
        for key in expired:
            await self._close_locked(key)
        return len(expired)

    async def prune(self) -> int:
        async with self._lock:
            return await self._prune_locked()
