"""Online match boundaries, durable results, invitations and private continuations."""

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from test_game import FakePage
from app import GameApp
from auth import Identity
from logic import BOY, BULL, EMPTY, Move
from online import RoomError, RoomService
from results import Results


class TimedMatchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Results(Path(directory.name) / "games.sqlite3")
        self.now = 0
        self.rooms = RoomService(self.db, lambda: self.now)
        self.host = Identity.from_google({"sub": "host", "name": "A"})
        self.friend = Identity.from_google({"sub": "friend", "name": "B"})
        self.host_view = self.rooms.create(self.host)
        self.code = self.host_view.code
        self.now = 500
        self.joined = self.rooms.join(self.code, self.friend)

    def outcome(self):
        return self.rooms.read(self.code, self.host).outcome

    def test_starts_on_join_and_only_accepted_moves_get_increment(self):
        self.assertEqual(self.host_view.time_control, "5+3")
        self.assertEqual(self.joined.seconds, {BULL: 300, BOY: 300})
        self.now += 9
        with self.assertRaises(RoomError):
            self.rooms.play(self.code, self.host, Move("MOVE", 11, 10), self.joined.revision)
        view = self.rooms.play(self.code, self.host, Move("MOVE", 7, 3), self.joined.revision)
        self.assertEqual(view.seconds, {BULL: 294, BOY: 300})
        self.assertEqual(view.turn_started, self.now)
        self.now += 300
        with self.assertRaises(RoomError):
            self.rooms.play(self.code, self.friend, Move("PLACE", None, 7), view.revision)
        self.assertEqual((self.outcome().reason, self.outcome().winner), ("timeout", BULL))

    def test_flag_with_eight_seconds_left_precedes_grace_even_with_a_late_tick(self):
        self.now += 292
        self.rooms.presence(self.code, self.host, False)
        self.now += 40
        self.rooms.tick()
        self.assertEqual((self.outcome().reason, self.outcome().winner), ("timeout", BOY))

    def test_non_default_control_is_applied_saved_and_kept_for_rematch(self):
        host, friend = Identity.as_guest(), Identity.as_guest()
        with self.assertRaises(RoomError) as invalid:
            self.rooms.create(host, time_control="90+60")
        self.assertEqual(invalid.exception.key, "error_time_control")
        lobby = self.rooms.create(host, time_control="10+5")
        self.assertEqual(self.rooms.preview(lobby.code), (host.name, BOY, "10+5"))
        joined = self.rooms.join(lobby.code, friend)
        self.assertEqual(joined.seconds, {BULL: 600, BOY: 600})
        self.now += 8
        moved = self.rooms.play(lobby.code, host, Move("MOVE", 7, 3), joined.revision)
        self.assertEqual(moved.seconds, {BULL: 597, BOY: 600})
        ended = self.rooms.resign(lobby.code, friend)
        with closing(sqlite3.connect(self.db.path)) as db:
            control, rules = db.execute("SELECT control, rules FROM games WHERE game_id = ?",
                                        (ended.game_id,)).fetchone()
        self.assertEqual((control, rules), ("10+5", "buga-0.3"))
        vote = self.rooms.rematch(lobby.code, friend, ended.revision)
        fresh = self.rooms.rematch(lobby.code, host, vote.revision)
        self.assertEqual(fresh.time_control, "10+5")
        self.assertEqual(fresh.seconds, {BULL: 600, BOY: 600})

    def test_disconnect_at_30_does_not_need_connected_reader_and_result_is_idempotent(self):
        self.rooms.presence(self.code, self.host, False)
        self.now += 29.9
        self.assertIsNone(self.outcome())
        self.now += 0.1
        self.rooms.tick()
        # Open a new storage object and check before any room read.
        self.assertEqual(Results(self.db.path).statistics(self.friend.player_id)[BOY], (1, 1, 0, 0))
        self.rooms.presence(self.code, self.host, True)
        self.rooms.resign(self.code, self.host)
        self.rooms.tick()
        self.assertEqual(self.outcome().reason, "disconnect")
        self.assertEqual(self.db.statistics(self.host.player_id)[BULL], (1, 0, 0, 1))

    def test_both_disconnected_interrupt_without_scoring(self):
        self.rooms.presence(self.code, self.friend, False)
        self.now += 12
        self.rooms.presence(self.code, self.host, False)
        self.now += 18
        self.rooms.tick()
        self.assertEqual((self.outcome().reason, self.outcome().winner), ("abandoned", None))
        self.assertEqual(self.db.statistics(self.host.player_id)[BULL], (0, 0, 0, 0))

    def test_fresh_session_returns_using_own_ticket_and_stale_close_is_harmless(self):
        other = Identity.as_guest()
        with self.assertRaises(RoomError):
            self.rooms.resume(self.code, self.host_view.ticket, other)
        self.rooms.presence(self.code, self.host, False)
        with self.assertRaises(RoomError):
            self.rooms.resume(self.code, self.code, other)
        self.now += 29
        view = self.rooms.resume(self.code, self.host_view.ticket, other)
        self.assertEqual((view.side, view.offline), (BULL, {}))
        with self.assertRaises(RoomError):
            self.rooms.presence(self.code, self.host, False)
        self.now += 5
        self.rooms.tick()
        self.assertIsNone(self.rooms.read(self.code, other).outcome)

    def test_one_player_returns_while_both_are_offline(self):
        self.rooms.presence(self.code, self.friend, False)
        self.rooms.presence(self.code, self.host, False)
        self.now += 28
        self.rooms.presence(self.code, self.friend, True)
        self.now += 2
        self.assertEqual((self.outcome().reason, self.outcome().winner), ("disconnect", BOY))

    def test_failed_save_retries_original_outcome_before_rematch(self):
        with patch.object(self.db, "record", side_effect=sqlite3.OperationalError("busy")):
            with self.assertRaises(RoomError):
                self.rooms.resign(self.code, self.host)
            self.rooms.tick()
        self.rooms.tick()
        self.assertEqual(self.outcome().reason, "resigned")
        first_vote = self.rooms.rematch(self.code, self.host, self.rooms.read(self.code, self.host).revision)
        self.assertIsNotNone(first_vote.outcome)
        second = self.rooms.rematch(self.code, self.friend, first_vote.revision)
        self.assertEqual(second.side, BULL)
        self.assertIsNone(second.outcome)
        self.assertEqual(second.seconds[BULL], 300)
        self.rooms.resign(self.code, self.friend)
        self.assertEqual(self.db.statistics(self.host.player_id), {BULL: (1, 0, 0, 1), BOY: (1, 1, 0, 0)})

    def test_delayed_leave_from_previous_game_cannot_resign_rematch(self):
        old = self.rooms.resign(self.code, self.host)
        vote = self.rooms.rematch(self.code, self.host, old.revision)
        fresh = self.rooms.rematch(self.code, self.friend, vote.revision)
        with self.assertRaises(RoomError):
            self.rooms.leave(self.code, self.host, old.game_id)
        self.assertNotEqual(old.game_id, fresh.game_id)
        self.assertIsNone(self.outcome())

    def test_seat_ticket_does_not_sign_in_to_profile_for_future_games(self):
        self.rooms.presence(self.code, self.host, False)
        guest = Identity.as_guest("New guest")
        self.rooms.resume(self.code, self.host_view.ticket, guest)
        ended = self.rooms.resign(self.code, guest)
        vote = self.rooms.rematch(self.code, guest, ended.revision)
        self.rooms.rematch(self.code, self.friend, vote.revision)
        self.rooms.resign(self.code, self.friend)
        self.assertEqual(self.db.statistics(self.host.player_id)[BOY], (0, 0, 0, 0))

    def test_board_victory_and_draw_are_recorded(self):
        game = self.rooms._rooms[self.code].game
        game.unused_boys = 1
        won = self.rooms.play(self.code, self.host, Move("MOVE", 7, 17), self.joined.revision)
        self.assertEqual(won.outcome.winner, BULL)
        first = self.rooms.rematch(self.code, self.host, won.revision)
        fresh = self.rooms.rematch(self.code, self.friend, first.revision)
        self.rooms._rooms[self.code].game.moves_without_capture = 79
        drawn = self.rooms.play(self.code, self.friend, Move("MOVE", 7, 3), fresh.revision)
        self.assertIsNone(drawn.outcome.winner)
        self.assertEqual(self.db.statistics(self.host.player_id)[BOY], (1, 0, 1, 0))


class MatchSearchTests(unittest.TestCase):
    def test_match_assignment_survives_cancel_and_reconnect(self):
        rooms = RoomService()
        first, second = Identity.as_guest(), Identity.as_guest()
        rooms.guest_presence(first, True)
        rooms.guest_presence(second, True)
        self.assertEqual(rooms.start_search(first).searching, 1)
        self.assertEqual(rooms.start_search(first).searching, 1)
        matched = rooms.start_search(second).match
        rooms.guest_presence(first, False)
        self.assertIn(-matched.side, rooms.read(matched.code, second).offline)
        rooms.guest_presence(first, True)
        received = rooms.cancel_search(first)
        self.assertEqual((received.guests, received.searching), (2, 0))
        self.assertEqual(received.match.code, matched.code)
        self.assertFalse(received.match.offline)
        self.assertIsNone(rooms.search_status(first).match)


class OnlineFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_return_ticket_warning_only_applies_to_the_current_seat(self):
        rooms = RoomService()
        app = GameApp(FakePage())
        with patch("app.ROOMS", rooms):
            await app.mount()
            app.preferences = AsyncMock()
            app.preferences.set.return_value = False
            await app.create_room()
            self.assertEqual(app.notice, "storage_unavailable")
            old = app.room
            app.preferences.remove.side_effect = TimeoutError
            await app.leave_room(sandbox=True)
            self.assertEqual(app.mode, "sandbox")
            self.assertEqual(app.notice, "")
            await app.remember(old)
            self.assertEqual(app.notice, "")
            await app.close()

    async def test_late_ticket_read_preserves_a_local_move(self):
        rooms = RoomService()
        owner = Identity.as_guest()
        old = rooms.create(owner)
        rooms.presence(old.code, owner, False)
        app = GameApp(FakePage())
        reading, release = asyncio.Event(), asyncio.Event()

        async def read_ticket(key):
            reading.set()
            await release.wait()
            return old.ticket

        with patch("app.ROOMS", rooms):
            await app.mount()
            app.preferences = AsyncMock()
            app.preferences.get_keys.return_value = [f"buga.seat.{old.code}.test"]
            app.preferences.get.side_effect = read_ticket
            task = asyncio.create_task(app.open_web_route("/", restore=True))
            await asyncio.wait_for(reading.wait(), 2)
            await app.on_node(7)
            await app.on_node(3)
            release.set()
            await asyncio.wait_for(task, 2)
            self.assertIsNone(app.room)
            self.assertEqual(app.game.board[3], BULL)
            self.assertIn(old.side, rooms.read(old.code, owner).offline)
            await app.close()

    async def test_failed_cancel_and_poll_retry_the_assigned_match(self):
        rooms = RoomService()
        first, second = GameApp(FakePage()), GameApp(FakePage())
        with patch("app.ROOMS", rooms):
            await first.mount()
            await second.mount()
            try:
                await first.toggle_match_search()
                await second.toggle_match_search()
                failed = asyncio.Event()
                def unavailable(identity):
                    failed.set()
                    raise RoomError("error_storage")
                with patch.object(rooms, "search_status", side_effect=unavailable):
                    await first.cancel_match_search()
                    self.assertIsNotNone(first.match_search)
                    failed.clear()
                    await asyncio.wait_for(failed.wait(), 2)
                async def delivered():
                    while first.room is None:
                        await asyncio.sleep(.01)
                await asyncio.wait_for(delivered(), 2)
                self.assertEqual(first.room.game_id, second.room.game_id)
            finally:
                await first.close()
                await second.close()

    async def test_guest_search_counters_cancel_on_close_and_enter_same_match(self):
        rooms = RoomService()
        first, second, visitor = (GameApp(FakePage()) for _ in range(3))

        async def until(predicate):
            async def poll():
                while not predicate():
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(poll(), 2)

        with patch("app.ROOMS", rooms):
            await first.mount()
            await second.mount()
            try:
                await first.toggle_analysis()
                await second.toggle_analysis()
                await first.view.open_online()
                await first.view.find_match.on_click(None)
                self.assertTrue(first.view.match_details.visible)
                self.assertEqual(first.view.match_counts.value, "Гостей на сайте: 2\nИщут партию: 1")
                await visitor.mount()
                await until(lambda: first.match_search.guests == 3)
                self.assertIn("Гостей на сайте: 3", first.view.match_counts.value)
                await visitor.disconnect()
                await until(lambda: first.match_search.guests == 2)

                await first.page.finish_dismissal()
                self.assertIsNone(first.match_search)
                self.assertEqual(rooms.search_status(first.identity).searching, 0)

                await first.view.open_online()
                await second.view.open_online()
                await first.view.find_match.on_click(None)
                await second.view.find_match.on_click(None)
                await until(lambda: first.room is not None)
                self.assertEqual(first.room.code, second.room.code)
                self.assertEqual(first.room.side, -second.room.side)
                self.assertEqual(first.room.time_control, "5+3")
                self.assertEqual(first.room.seconds, {BULL: 300, BOY: 300})
                self.assertFalse(first.view._panel.open)
                self.assertFalse(second.view._panel.open)
                for player in (first, second):
                    self.assertFalse(player.analysis_available)
                    self.assertFalse(player.analysis_switch.visible)
                    self.assertFalse(player.view.analysis_toggle.visible)
                    self.assertFalse(player.view.mobile_analysis_toggle.visible)
                    self.assertFalse(player.view.analysis_scale.control.visible)
                    await player.toggle_analysis()
                    self.assertTrue(player.analysis_switch.value)
            finally:
                await visitor.close()
                await second.close()
                await first.close()

    async def test_room_start_and_rematch_dialog_for_both_players(self):
        from test_presentation import WireUpdateTests

        async def until(predicate):
            async def poll():
                while not predicate():
                    await asyncio.sleep(0.02)
            await asyncio.wait_for(poll(), 3)

        sessions = [WireUpdateTests.capture_session()[0] for _ in range(2)]
        host, guest = (GameApp(session.page) for session in sessions)
        with patch("app.ROOMS", RoomService()):
            for player, width in ((host, 390), (guest, 1200)):
                player.page.width, player.page.height, player.page.web = width, 800, True
                await player.mount()
                await player.view.open_online()
            try:
                lobby = host.view._panel
                self.assertEqual(host.view.time_control.value, "5+3")
                self.assertEqual([choice.key for choice in host.view.time_control.options], ["3+2", "5+3", "10+5"])
                host.view.time_control.value = "3+2"
                await host.create_room()
                self.assertTrue(lobby.open)
                self.assertEqual(host.room.time_control, "3+2")
                self.assertIn("3+2", host.view.leave_hint.value)
                guest.code_field.value = host.room.code
                await guest.join_room()
                await until(lambda: host.room.ready)
                self.assertFalse(lobby.open)
                self.assertFalse(guest.view._panel.open)
                for player, session in zip((host, guest), sessions):
                    await session.dispatch_event(player.view._panel._i, "dismiss", None)
                clock = host.view.mobile_clocks
                self.assertTrue(clock.control.visible)
                self.assertTrue(guest.view.desktop_clocks.control.visible)
                with patch("ui.time") as timer:
                    timer.monotonic.return_value = host.room.turn_started
                    host.view.update_clock()
                    self.assertEqual(clock.digits[1].value, "3:00")
                    timer.monotonic.return_value += 171
                    host.view.update_clock()
                self.assertEqual(clock.digits[1].value, "0:09")
                self.assertEqual(clock.cards[1].bgcolor, "#A53436")
                self.assertEqual(clock.digits[0].value, "3:00")

                await guest.view.open_online()
                await guest.room_action()
                await guest.rematch()
                await until(lambda: host.view._offer_dialog)
                first = host.view._offer_dialog
                host.render()
                self.assertIs(host.view._offer_dialog, first)
                await sessions[0].dispatch_event(first.actions[0]._i, "click", None)
                await until(lambda: guest.room.rematch_declined)
                self.assertFalse(first.open)
                self.assertIsNotNone(guest.room.outcome)
                await guest.rematch()
                await until(lambda: host.view._offer_dialog)
                second = host.view._offer_dialog
                await sessions[0].dispatch_event(first._i, "dismiss", None)
                self.assertIs(host.view._offer_dialog, second)
                await sessions[0].dispatch_event(second.actions[1]._i, "click", None)
                await until(lambda: guest.room.outcome is None)
                self.assertFalse(second.open)
                self.assertFalse(guest.view._panel.open)
                self.assertEqual(host.room.game_id, guest.room.game_id)
                self.assertEqual((host.room.side, guest.room.side), (BOY, BULL))
                self.assertEqual(host.room.seconds, {BULL: 180, BOY: 180})
            finally:
                await host.close()
                await guest.close()

    async def test_guest_name_dialog_keeps_the_online_session(self):
        rooms = RoomService()
        app = GameApp(FakePage())
        with patch("app.ROOMS", rooms):
            await app.mount()
            try:
                owner = app.identity.session_id
                await app.show_guest_name()
                dialog = app.page.dialogs[-1]
                self.assertEqual([button.content for button in dialog.actions], ["Закрыть", "Сохранить имя"])
                dialog.content.controls[0].value = "Анна"
                await dialog.actions[-1].on_click(None)
                self.assertEqual((app.identity.name, app.identity.session_id), ("Анна", owner))
                self.assertTrue(app.identity.guest)
                self.assertEqual(rooms.start_search(app.identity).guests, 1)
            finally:
                await app.close()

    async def test_invite_preview_copy_return_and_sandbox_are_separate(self):
        rooms = RoomService()
        host, friend = GameApp(FakePage()), GameApp(FakePage())
        with patch("app.ROOMS", rooms):
            await host.mount()
            await friend.mount()
            host.web_url = "wss://chess.example"
            await host.toggle_analysis()
            await host.create_room()
            self.assertFalse(host.analysis_available)
            self.assertFalse(host.view.analysis_scale.control.visible)
            code = host.room.code
            self.assertEqual(host.invite_url(), f"https://chess.example/?room={code}")
            self.assertNotIn(host.room.ticket, host.invite_url())
            await friend.open_web_route(f"/?room={code}")
            self.assertEqual(friend.invitation, (host.identity.name, BOY, "5+3"))
            self.assertIsNone(friend.room)
            await friend.join_room()
            host.room = rooms.read(code, host.identity)
            await host.on_node(7)
            await host.on_node(3)
            await friend.disconnect()
            restored = GameApp(FakePage())
            await restored.mount()
            restored.preferences = AsyncMock()
            restored.preferences.get_keys.return_value = [f"buga.seat.{code}.test"]
            restored.preferences.get.return_value = friend.room.ticket
            await restored.open_web_route("/", restore=True)
            self.assertEqual(restored.room.side, BOY)
            self.assertEqual(restored.game.board[3], BULL)
            await restored.room_action()
            self.assertEqual(restored.room.outcome.reason, "resigned")
            await restored.sandbox()
            self.assertEqual(restored.mode, "sandbox")
            await restored.on_node(7)
            self.assertEqual(restored.game.board[7], BOY)
            official = rooms.read(code, host.identity)
            self.assertEqual(official.game.board[7], EMPTY)
            self.assertEqual(official.outcome.winner, BULL)
            await host.close()
            await restored.close()
            await friend.close()
            await asyncio.sleep(0)
