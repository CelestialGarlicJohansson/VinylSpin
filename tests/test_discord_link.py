import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="vinylspin_discord_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import offline  # noqa: E402,F401 - before vinyl_gui
from pypresence.exceptions import DiscordNotFound, InvalidPipe, PipeClosed, ServerError  # noqa: E402

import discord_link  # noqa: E402
import vinyl_gui as vg  # noqa: E402
from engine_helpers import classify_log  # noqa: E402


class LinkTests(unittest.IsolatedAsyncioTestCase):
    """DiscordLink against a stand-in for Discord. ``self.discord`` is what connecting gives: a client or an error."""

    async def asyncSetUp(self):
        for name, seconds in {"RETRY_SEC": 0.01, "FIRST_TRY_SEC": 0.05, "ANSWER_SEC": 0.05}.items():
            patcher = mock.patch.object(discord_link, name, seconds)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.discord = DiscordNotFound()
        self.tries = 0
        self.logged: list[str] = []
        self.states: list[str] = []
        self.link = discord_link.DiscordLink(self.connect, self.logged.append, self.states.append)
        self.addAsyncCleanup(self.link.close)

    async def connect(self):
        self.tries += 1
        if isinstance(self.discord, Exception):
            raise self.discord
        return self.discord

    async def until(self, condition):
        async with asyncio.timeout(3):
            while not condition():
                await asyncio.sleep(0.005)

    async def test_without_discord_nothing_fails_and_it_is_said_once(self):
        await self.link.start()
        await self.link.update(details="A")
        await self.link.clear()
        await self.until(lambda: self.tries >= 5)
        self.assertEqual(self.logged, [discord_link.NOT_RUNNING])
        self.assertEqual(self.states, ["error"])

    async def test_discord_started_later_shows_what_is_playing_now(self):
        await self.link.start()
        await self.link.update(details="A")
        await self.link.update(details="B")
        client = self.discord = mock.AsyncMock()
        await self.until(lambda: client.update.await_count)
        client.update.assert_awaited_once_with(details="B")
        self.assertEqual(self.states, ["error", "active"])

    async def test_a_cleared_activity_is_not_sent_on_connect(self):
        await self.link.start()
        await self.link.update(details="A")
        await self.link.clear()
        client = self.discord = mock.AsyncMock()
        await self.until(lambda: "active" in self.states)
        client.update.assert_not_awaited()

    async def test_discord_quitting_is_survived_and_the_activity_comes_back(self):
        first = self.discord = mock.AsyncMock()
        await self.link.start()
        first.update.side_effect = PipeClosed()
        second = self.discord = mock.AsyncMock()
        await self.link.update(details="A")  # Must not raise.
        await self.until(lambda: second.update.await_count)
        second.update.assert_awaited_once_with(details="A")
        self.assertEqual(self.logged, [discord_link.LOST])
        self.assertEqual(self.states, ["active", "error", "active"])

    async def test_after_a_loss_it_connects_again_without_waiting_for_the_next_retry(self):
        first = self.discord = mock.AsyncMock()
        with mock.patch.object(discord_link, "RETRY_SEC", 60):
            await self.link.start()
            first.update.side_effect = PipeClosed()
            second = self.discord = mock.AsyncMock()
            await self.link.update(details="A")
            await self.until(lambda: second.update.await_count)

    async def test_a_connection_that_fails_at_once_is_not_retried_in_a_rush(self):
        client = self.discord = mock.AsyncMock()
        client.update.side_effect = PipeClosed()
        with mock.patch.object(discord_link, "RETRY_SEC", 60):
            await self.link.start()
            await self.link.update(details="A")
            await asyncio.sleep(0.1)
        self.assertEqual(self.tries, 2)

    async def test_a_restart_between_two_tracks_is_noticed(self):
        first = self.discord = mock.AsyncMock(sock_reader=asyncio.StreamReader())
        await self.link.start()
        await self.link.update(details="A")
        second = self.discord = mock.AsyncMock()
        first.sock_reader.feed_eof()  # Discord closed its end. Nothing is sent meanwhile.
        await self.until(lambda: second.update.await_count)
        second.update.assert_awaited_once_with(details="A")

    async def test_quitting_for_good_is_one_log_line(self):
        first = self.discord = mock.AsyncMock()
        await self.link.start()
        first.update.side_effect = PipeClosed()
        self.discord = DiscordNotFound()
        await self.link.update(details="A")
        tries = self.tries
        await self.until(lambda: self.tries >= tries + 5)
        self.assertEqual(self.logged, [discord_link.LOST])

    async def test_a_refused_update_keeps_the_connection(self):
        client = self.discord = mock.AsyncMock()
        client.update.side_effect = [ServerError("large_text is too short"), None]
        await self.link.start()
        await self.link.update(details="A")
        await self.link.update(details="B")
        self.assertEqual(client.update.await_count, 2)
        self.assertEqual(self.tries, 1)
        self.assertEqual(self.states, ["active"])
        self.assertIn("did not accept", self.logged[0])

    async def test_a_hanging_discord_does_not_hold_up_listening(self):
        async def hang():
            await asyncio.sleep(60)

        link = discord_link.DiscordLink(hang, self.logged.append, self.states.append)
        async with asyncio.timeout(2):
            await link.start()
            await link.update(details="A")
            await link.close()

    async def test_no_answer_counts_as_lost(self):
        async def hang(**_):
            await asyncio.sleep(60)

        client = self.discord = mock.AsyncMock()
        client.update = hang
        await self.link.start()
        self.discord = DiscordNotFound()
        async with asyncio.timeout(2):
            await self.link.update(details="A")
        self.assertEqual(self.logged, [discord_link.LOST])

    async def test_a_new_reason_is_said(self):
        await self.link.start()
        self.discord = PermissionError(13, "Access is denied")  # Discord was started as administrator.
        await self.until(lambda: len(self.logged) == 2)
        self.assertEqual(self.logged, [discord_link.NOT_RUNNING, discord_link.REFUSED])

    async def test_an_unknown_problem_is_named(self):
        self.discord = TimeoutError()  # Its text is empty.
        await self.link.start()
        self.assertIn("(TimeoutError)", self.logged[0])

    def test_no_discord_is_not_shown_as_an_error(self):
        self.assertEqual(classify_log(discord_link.NOT_RUNNING), "info")
        self.assertEqual(classify_log(discord_link.LOST), "info")
        self.assertEqual(classify_log(discord_link.REFUSED), "warn")


class ConnectTests(unittest.IsolatedAsyncioTestCase):
    """``vg.connect_discord_rpc`` with the outcomes per pipe that exists, one per try. None connects."""

    async def connect(self, pipes: dict):
        def client(_app_id, pipe):
            outcome = pipes[pipe].pop(0) if isinstance(pipes[pipe], list) else pipes[pipe]
            made = mock.Mock(pipe=pipe)
            made.connect = mock.AsyncMock(side_effect=outcome)
            return made

        with mock.patch.object(vg, "AioPresence", client), mock.patch.object(vg, "discord_pipes", lambda: list(pipes)), \
                mock.patch.object(vg, "DISCORD_BUSY_WAITS", (0, 0)):
            return await vg.connect_discord_rpc("1", log_fn=lambda *_: None)

    async def test_missing_discord_is_not_called_access_denied(self):
        with self.assertRaises(DiscordNotFound):
            await self.connect({})

    async def test_refused(self):
        with self.assertRaises(PermissionError):
            await self.connect({0: PermissionError(13, "Access is denied")})

    async def test_a_later_pipe_is_used(self):
        self.assertEqual((await self.connect({2: None})).pipe, 2)
        self.assertEqual((await self.connect({0: PermissionError(13, "Access is denied"), 1: None})).pipe, 1)

    async def test_a_pipe_that_is_busy_for_a_moment_is_tried_again(self):
        busy = OSError(22, "Invalid argument")
        self.assertEqual((await self.connect({0: [DiscordNotFound(), busy, None]})).pipe, 0)
        self.assertEqual((await self.connect({0: [InvalidPipe(), None]})).pipe, 0)

    async def test_a_discord_that_stays_busy_is_not_called_missing(self):
        with self.assertRaises(ConnectionError):
            await self.connect({0: DiscordNotFound()})

    def test_only_discords_own_pipes_count(self):
        names = ["discord-ipc-3", "discord-ipc-0", "discord-ipc-10", "my-discord-ipc-1", "discord-ipc-", "chrome"]
        with mock.patch.object(vg.os, "listdir", lambda _path: names):
            self.assertEqual(vg.discord_pipes(), [0, 3])

    async def test_a_handshake_without_an_answer_is_given_up(self):
        async def hang():
            await asyncio.sleep(60)

        with mock.patch.object(vg, "DISCORD_CONNECT_SEC", 0.02):
            async with asyncio.timeout(2):
                with self.assertRaises(asyncio.TimeoutError):
                    await self.connect({0: hang})


if __name__ == "__main__":
    unittest.main()
