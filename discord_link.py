"""Discord Rich Presence for the listen loop. Discord is optional: it may be missing, refuse, quit, or start later.

Nothing here raises, so none of that can stop the listening. ``DiscordLink`` remembers what Discord should show and
sends it whenever there is a connection.
"""
from __future__ import annotations

import asyncio

from pypresence.exceptions import DiscordNotFound, ServerError

RETRY_SEC = 15.0  # Look for Discord this often while there is no connection, and check on an open one.
FIRST_TRY_SEC = 3.0  # Listening waits at most this long for the first try.
ANSWER_SEC = 5.0  # Discord normally answers at once. After this long the connection counts as lost.

NOT_RUNNING = "[Discord] Discord is not running. VinylSpin listens without it, and connects when Discord starts."
REFUSED = (
    "[!] Windows refused the connection to Discord. This happens when only one of the two runs as administrator: "
    "start both normally. VinylSpin listens without it until then."
)
LOST = "[Discord] The connection to Discord was lost. VinylSpin keeps listening, and connects again when it can."


def close_connection(rpc) -> None:
    """Close the pipe to Discord. pypresence's own ``close()`` also closes the event loop, which is still in use."""
    pipe = getattr(rpc, "sock_writer", None)
    if isinstance(pipe, asyncio.BaseTransport):
        pipe.close()


class DiscordLink:
    """The connection to Discord during one listening session. ``connect()`` returns a connected client or raises."""

    def __init__(self, connect, log, on_state) -> None:
        self._connect = connect
        self._log = log
        self._on_state = on_state  # Called with "active" or "error".
        self._rpc = None
        self._wanted: dict | None = None  # What Discord should show now. None = nothing.
        self._why = ""  # Why there is no connection, as last logged: said once, not at every retry.
        self._lock = asyncio.Lock()  # One request at a time, or pypresence mixes up the answers.
        self._tried = asyncio.Event()
        self._look_now = asyncio.Event()  # Set when the connection is lost, to try again without waiting.
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        """Connect, and keep the connection up in the background. Returns after the first try."""
        self._task = asyncio.create_task(self._keep_connected())
        try:
            await asyncio.wait_for(self._tried.wait(), FIRST_TRY_SEC)
        except asyncio.TimeoutError:
            pass  # Discord is there but does not answer. Listening does not wait for it.

    async def update(self, **activity) -> None:
        self._wanted = activity
        await self._send()

    async def clear(self) -> None:
        self._wanted = None
        await self._send()

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._drop()

    async def _keep_connected(self) -> None:
        while True:
            if self._hung_up(self._rpc):
                self._lost(self._rpc)
            if self._rpc is None:
                await self._try_connect()
            self._tried.set()
            self._look_now.clear()
            try:
                await asyncio.wait_for(self._look_now.wait(), RETRY_SEC)
            except asyncio.TimeoutError:
                pass

    async def _try_connect(self) -> None:
        try:
            rpc = await self._connect()
        except PermissionError:
            self._no_connection(REFUSED)
        except DiscordNotFound:
            self._no_connection(NOT_RUNNING)
        except Exception as e:  # noqa: BLE001 - whatever it is, listening goes on.
            self._no_connection(f"[!] Could not connect to Discord ({str(e) or type(e).__name__}). VinylSpin listens without it.")
        else:
            self._rpc, self._why = rpc, ""
            self._on_state("active")
            if self._wanted is not None:
                await self._send()  # What started playing before Discord was there.

    async def _send(self) -> None:
        async with self._lock:
            rpc = self._rpc
            if rpc is None:
                return  # Sent once there is a connection.
            try:
                await asyncio.wait_for(rpc.clear() if self._wanted is None else rpc.update(**self._wanted), ANSWER_SEC)
            except ServerError as e:  # Discord answered, so the connection is fine. It only refused this update.
                self._log(f"[!] Discord did not accept this update: {e}")
            except Exception:  # noqa: BLE001 - closed, or not answering.
                self._lost(rpc)

    @staticmethod
    def _hung_up(rpc) -> bool:
        """Did Discord close the pipe? Without asking, a restarted Discord would stay empty until the next track."""
        reader = getattr(rpc, "sock_reader", None)
        return isinstance(reader, asyncio.StreamReader) and (reader.at_eof() or reader.exception() is not None)

    def _no_connection(self, why: str) -> None:
        if why != self._why:
            self._why = why
            self._log(why)
            self._on_state("error")

    def _lost(self, rpc) -> None:
        if self._rpc is not rpc:
            return  # Already noticed.
        self._drop()
        self._why = NOT_RUNNING  # The usual reason. It needs no second line in the log.
        self._log(LOST)
        self._on_state("error")
        self._look_now.set()

    def _drop(self) -> None:
        rpc, self._rpc = self._rpc, None
        close_connection(rpc)
