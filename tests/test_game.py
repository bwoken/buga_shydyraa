"""Regression coverage for rules, search, authentication and online authority."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import inspect
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from auth import Identity, AuthError
from bot import SmartBot, EasyBot
from logic import (BugaGame, Move, BULL, BOY, EMPTY, BULLS_WIN, BOYS_WIN,
                   DRAW_NO_CAPTURE, DRAW_REPETITION)
from online import RoomService, RoomError
from topology import BOARD_NEIGHBORS, CAPTURE_PATHS, NODE_COORDS


class RulesTests(unittest.TestCase):
    def setUp(self):
        self.game = BugaGame()

    def test_initial_state_and_topology(self):
        self.assertEqual(sum(p == BULL for p in self.game.board.values()), 2)
        self.assertEqual(sum(p == BOY for p in self.game.board.values()), 8)
        self.assertEqual(self.game.unused_boys, 16)
        self.assertIsNone(self.game.check_winner())
        for start, neighbors in BOARD_NEIGHBORS.items():
            for end in neighbors:
                self.assertIn(start, BOARD_NEIGHBORS[end])
            for middle, end in CAPTURE_PATHS[start]:
                self.assertIn(middle, neighbors)
                self.assertIn(end, BOARD_NEIGHBORS[middle])
                self.assertIn((middle, start), CAPTURE_PATHS[end])
                x, y = NODE_COORDS[start]
                mx, my = NODE_COORDS[middle]
                ex, ey = NODE_COORDS[end]
                self.assertEqual((mx - x) * (ey - my), (my - y) * (ex - mx))

    def test_wrong_side_and_bad_moves_do_not_change_state(self):
        before = self.game.clone().__dict__
        for move in (Move("MOVE", 11, 10), Move("PLACE", None, 1),
                     Move("MOVE", 7, 999), Move("MOVE", 999, 1),
                     ("UNKNOWN", 7, 1), ("PLACE", 7, 1)):
            self.assertFalse(self.game.apply(move))
        self.assertEqual(self.game.__dict__, before)

    def test_capture_resets_counter_to_zero(self):
        self.game.moves_without_capture = 17
        self.assertTrue(self.game.make_move(7, 17))  # over boy on 12
        self.assertEqual(self.game.board[12], EMPTY)
        self.assertEqual(self.game.board[17], BULL)
        self.assertEqual(self.game.moves_without_capture, 0)
        self.assertEqual(self.game.current_turn, BOY)

    def test_placement_consumes_turn_and_counts_quiet_ply(self):
        self.game.make_move(7, 3)
        self.assertFalse(self.game.make_move(11, 10))
        self.assertTrue(self.game.place_boy(7))
        self.assertEqual(self.game.unused_boys, 15)
        self.assertEqual(self.game.moves_without_capture, 2)
        self.assertEqual(self.game.current_turn, BULL)

    def test_boys_move_after_reserve_is_empty(self):
        self.game.current_turn = BOY
        self.game.unused_boys = 0
        self.game.board[1] = BOY  # nine boys remain, so the match is still live
        self.assertTrue(self.game.make_move(11, 10))
        self.assertEqual(self.game.board[10], BOY)

    def test_undo_restores_all_history_and_draw_state(self):
        before = self.game.clone().__dict__
        self.game.make_move(7, 17)
        self.game.place_boy(7)
        self.assertTrue(self.game.undo_player_move(BULL))
        self.assertEqual(self.game.__dict__, before)

    def test_repetition_and_no_capture_draws(self):
        self.game.position_history = [self.game.position_key()] * 3
        self.assertEqual(self.game.check_winner(), DRAW_REPETITION)
        self.game.position_history = [self.game.position_key()]
        self.game.moves_without_capture = 79
        self.assertIsNone(self.game.check_winner())
        self.assertTrue(self.game.make_move(7, 3))
        self.assertEqual(self.game.moves_without_capture, 80)
        self.assertEqual(self.game.check_winner(), DRAW_NO_CAPTURE)
        self.assertFalse(self.game.place_boy(7))

    def test_wins(self):
        self.game.unused_boys = 0
        self.assertEqual(self.game.check_winner(), BULLS_WIN)
        self.game = BugaGame()
        self.game.board = dict.fromkeys(range(1, 36), BOY)
        self.game.board[1] = self.game.board[33] = BULL
        self.assertEqual(self.game.check_winner(), BOYS_WIN)


class BotTests(unittest.TestCase):
    def test_search_does_not_mutate_caller(self):
        for side in (BULL, BOY):
            game = BugaGame()
            if side == BOY:
                game.make_move(7, 3)
            before = game.clone().__dict__
            bot = SmartBot(game, side, depth=3, time_limit=0.08)
            move = bot.get_move()
            self.assertIn(move, game.get_all_legal_moves())
            self.assertEqual(game.__dict__, before)

    def test_immediate_winning_capture(self):
        game = BugaGame()
        game.unused_boys = 1  # nine remaining: a capture wins
        bot = SmartBot(game, BULL, depth=2, time_limit=0.2)
        self.assertTrue(game.apply(bot.get_move()))
        self.assertEqual(game.check_winner(), BULLS_WIN)

    def test_boys_find_winning_blockade(self):
        game = BugaGame()
        game.board = dict.fromkeys(range(1, 36), EMPTY)
        game.board[1] = game.board[33] = BULL
        for node in (2, 3, 4, 7, 27, 30, 34):
            game.board[node] = BOY
        game.current_turn = BOY
        game.unused_boys = 17
        game.position_history = [game.position_key()]
        bot = SmartBot(game, BOY, depth=2, time_limit=0.4)
        self.assertEqual(bot.get_move(), Move("PLACE", None, 35))
        self.assertTrue(game.place_boy(35))
        self.assertEqual(game.check_winner(), BOYS_WIN)

    def test_terminal_scores_and_draws_from_both_sides(self):
        for side in (BULL, BOY):
            bot = SmartBot(BugaGame(), side)
            self.assertEqual(bot._terminal_score(DRAW_NO_CAPTURE, 1), 0)
            self.assertEqual(bot._terminal_score(DRAW_REPETITION, 1), 0)
            self.assertGreater(bot._terminal_score(BULLS_WIN if side == BULL else BOYS_WIN, 1), 0)
            self.assertLess(bot._terminal_score(BOYS_WIN if side == BULL else BULLS_WIN, 1), 0)

    def test_zero_budget_has_legal_fallback(self):
        game = BugaGame()
        bot = SmartBot(game, BULL, depth=20, time_limit=0)
        start = time.monotonic()
        self.assertIn(bot.get_move(), game.get_all_legal_moves())
        self.assertLess(time.monotonic() - start, 0.5)

    def test_finished_game_and_wrong_turn_have_no_bot_move(self):
        game = BugaGame()
        self.assertIsNone(SmartBot(game, BOY).get_move())
        game.unused_boys = 0
        self.assertIsNone(EasyBot(game, BULL).get_move())


class OnlineTests(unittest.TestCase):
    def setUp(self):
        self.service = RoomService()
        self.host = Identity.as_guest("Игрок")
        self.guest = Identity.as_guest("Игрок")  # equal names grant no privileges
        self.view = self.service.create(self.host)

    def test_waiting_room_and_membership(self):
        with self.assertRaises(RoomError):
            self.service.play(self.view.code, self.host, Move("MOVE", 7, 3), 0)
        with self.assertRaises(RoomError):
            self.service.read(self.view.code, self.guest)
        with self.assertRaises(RoomError):
            self.service.leave(self.view.code, self.guest)

    def test_authoritative_turn_revision_and_private_snapshots(self):
        joined = self.service.join(self.view.code.lower(), self.guest)
        self.assertEqual(joined.side, BOY)
        self.assertTrue(joined.ready)
        with self.assertRaises(RoomError):
            self.service.play(joined.code, self.guest, Move("PLACE", None, 1), joined.revision)
        with self.assertRaises(RoomError):
            self.service.play(joined.code, self.host, Move("MOVE", 11, 10), joined.revision)
        view = self.service.play(joined.code, self.host, Move("MOVE", 7, 3), joined.revision)
        with self.assertRaises(RoomError):
            self.service.play(joined.code, self.guest, Move("PLACE", None, 1), joined.revision)
        view.game.board[3] = EMPTY
        self.assertEqual(self.service.read(view.code, self.host).game.board[3], BULL)
        self.service.play(view.code, self.guest, Move("PLACE", None, 1), view.revision)

    def test_only_one_joiner_can_claim_last_seat(self):
        def join(index):
            try:
                return self.service.join(self.view.code, Identity.as_guest(f"Гость{index}"))
            except RoomError:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(join, range(6)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_leaving_records_resignation_for_opponent(self):
        self.service.join(self.view.code, self.guest)
        self.service.leave(self.view.code, self.host)
        outcome = self.service.read(self.view.code, self.guest).outcome
        self.assertEqual((outcome.reason, outcome.winner), ("resigned", BOY))

    def test_one_room_per_session(self):
        with self.assertRaises(RoomError):
            self.service.create(self.host)

    def test_duplicate_session_join_does_not_take_opponents_seat(self):
        duplicate = self.service.join(self.view.code, self.host)
        self.assertEqual(duplicate.side, BULL)
        self.assertFalse(duplicate.ready)
        self.assertEqual(duplicate.revision, self.view.revision)
        joined = self.service.join("  " + self.view.code.lower() + "  ", self.guest)
        self.assertTrue(joined.ready)
        with self.assertRaises(RoomError) as error:
            self.service.join(self.view.code, Identity.as_guest())
        self.assertEqual(error.exception.key, "error_room_full")

    def test_expired_room_and_server_capacity(self):
        from unittest.mock import patch
        from online import ROOM_TTL
        touched = self.service._rooms[self.view.code].touched
        with patch("online.time.monotonic", return_value=touched + ROOM_TTL + 1):
            with self.assertRaises(RoomError) as error:
                self.service.read(self.view.code, self.host)
            self.assertEqual(error.exception.key, "error_room_missing")
            self.assertIsNotNone(self.service.create(self.host))
        with patch("online.MAX_ROOMS", 1):
            with self.assertRaises(RoomError) as error:
                self.service.create(self.guest)
            self.assertEqual(error.exception.key, "error_server_full")

    def test_idle_poll_does_not_copy_history_but_still_checks_membership(self):
        from unittest.mock import patch
        with patch.object(BugaGame, "clone", side_effect=AssertionError("idle clone")):
            self.assertIsNone(self.service.read_if_changed(self.view.code, self.host, self.view.revision))
            with self.assertRaises(RoomError):
                self.service.read_if_changed(self.view.code, self.guest, self.view.revision)


class AuthTests(unittest.TestCase):
    def test_google_profile_is_stable_across_logins_and_name_changes(self):
        first = Identity.from_google({"sub": "abc", "name": "Alex"})
        again = Identity.from_google({"sub": "abc", "name": "Sasha"})
        other = Identity.from_google({"sub": "def", "name": "Alex"})
        self.assertEqual(first.player_id, again.player_id)
        self.assertNotEqual(first.session_id, again.session_id)
        self.assertNotEqual(first.player_id, other.player_id)
        self.assertIsNone(Identity.as_guest("Alex").player_id)

    def test_google_identity_requires_subject(self):
        with self.assertRaises(AuthError):
            Identity.from_google({"email": "foo@example.com"})


class FakePage:
    width = 1100
    height = 800
    web = True

    def __init__(self):
        self.controls = []
        self.dialogs = []
        self.tasks = []

    def add(self, control):
        self.controls.append(control)

    def update(self, *controls):
        pass

    def show_dialog(self, dialog):
        dialog.open = True
        self.dialogs.append(dialog)

    def pop_dialog(self):
        for dialog in reversed(self.dialogs):
            if dialog.open:
                dialog.open = False
                return dialog

    async def finish_dismissal(self, dialog=None):
        from types import SimpleNamespace
        dialog = dialog or self.dialogs[-1]
        dialog.open = False
        if dialog.on_dismiss:
            await dialog.on_dismiss(SimpleNamespace(control=dialog, data=None))

    def run_task(self, handler, *args):
        task = asyncio.create_task(handler(*args))
        self.tasks.append(task)
        return task


class AppTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_games_restore_moves_and_spectators_wait_for_resume(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        import flet as ft
        from app import GameApp

        for mode in ("local", "smart", "spectate"):
            page = FakePage()
            page.web, page.platform = False, ft.PagePlatform.ANDROID
            app = GameApp(page)
            await app.mount()
            app.preferences = AsyncMock()
            app.mode_picker.value = mode
            await page.on_app_lifecycle_state_change(SimpleNamespace(state=ft.AppLifecycleState.HIDE))
            await app.start_game()
            self.assertFalse(app.thinking)
            await app.play_move(Move("MOVE", 7, 3))
            self.assertFalse(page.tasks)
            saved = app.preferences.set.await_args.args[1]
            restored = GameApp(page)
            restored.preferences = AsyncMock()
            restored.preferences.get.return_value = saved
            await restored.restore_local_game()
            self.assertEqual(restored.mode, mode)
            self.assertEqual(restored.game.__dict__, app.game.__dict__)
            self.assertEqual(restored.bot_side, app.bot_side)
            self.assertEqual(restored.watch_levels, app.watch_levels)
            if mode == "spectate":
                self.assertTrue(restored.watch_paused)
                self.assertFalse(restored.thinking)
                await page.on_app_lifecycle_state_change(SimpleNamespace(state=ft.AppLifecycleState.RESUME))
                self.assertTrue(app.thinking)
                await page.on_app_lifecycle_state_change(SimpleNamespace(state=ft.AppLifecycleState.PAUSE))
                self.assertFalse(app.thinking)
            await app.close()
            await restored.close()

    async def test_bot_hint_never_plays_a_move_and_stale_search_is_discarded(self):
        from unittest.mock import patch
        from app import GameApp

        page = FakePage()
        app = GameApp(page)
        await app.mount()
        self.addAsyncCleanup(app.close)
        await app.request_hint()
        self.assertFalse(page.tasks)
        app.mode_picker.value = "easy"
        await app.start_game()

        suggested = Move("MOVE", 7, 17)
        with patch("app.asyncio.to_thread", return_value=suggested):
            await app.request_hint()
            await asyncio.wait_for(page.tasks[-1], 2)
        self.assertEqual(app.hint_move, suggested)
        self.assertEqual(len(app.view.board.hint_trace.shapes), 4)
        self.assertFalse(app.game.history)
        await app.request_hint()
        self.assertIsNone(app.hint_move)
        self.assertFalse(app.view.board.hint_trace.shapes)

        started, finish = asyncio.Event(), asyncio.Event()

        async def calculate(get_move):
            started.set()
            await finish.wait()
            return suggested

        with patch("app.asyncio.to_thread", calculate):
            await app.request_hint()
            pending = page.tasks[-1]
            await asyncio.wait_for(started.wait(), 2)
            self.assertTrue(app.apply_local_move(Move("MOVE", 7, 3)))
            finish.set()
            await asyncio.wait_for(pending, 2)
        self.assertIsNone(app.hint_move)
        self.assertFalse(app.hint_pending)
        self.assertEqual(app.game.board[3], BULL)

    async def test_ai_watch_alternates_levels_and_discards_a_paused_search(self):
        from unittest.mock import patch
        from app import GameApp

        page = FakePage()
        app = GameApp(page)
        await app.mount()
        self.addAsyncCleanup(app.close)
        app.mode_picker.value = "spectate"
        await app.view.change_game_setup()
        self.assertFalse(app.side_picker.visible)
        self.assertTrue(app.view.watch_options.visible)
        app.view.watch_pickers[BULL].value = "easy"
        app.view.watch_pickers[BOY].value = "expert"
        expert_started, finish_expert = asyncio.Event(), asyncio.Event()
        turns = []

        async def calculate(get_move):
            bot = get_move.__self__
            turns.append((bot.bot_side, getattr(bot, "depth", None)))
            if bot.bot_side == BOY:
                expert_started.set()
                await finish_expert.wait()
                return Move("PLACE", None, 7)
            return Move("MOVE", 7, 3)

        with patch("app.WATCH_MOVE_DELAY", 0), patch("app.asyncio.to_thread", calculate):
            await app.start_game()
            await asyncio.wait_for(expert_started.wait(), 2)
            self.assertEqual(turns, [(BULL, None), (BOY, 8)])
            self.assertEqual(len(app.game.history), 1)

            pending = page.tasks[-1]
            await app.toggle_watching()
            finish_expert.set()
            await asyncio.wait_for(pending, 2)
            await app.on_node(7)
            self.assertEqual(len(app.game.history), 1)
            self.assertTrue(app.watch_paused)
            self.assertFalse(app.thinking)

            await app.toggle_watching()
            await asyncio.wait_for(page.tasks[-1], 2)
            self.assertEqual(turns[:3], [(BULL, None), (BOY, 8), (BOY, 8)])
            self.assertEqual(len(app.game.history), 2)
            await app.disconnect()
            self.assertTrue(app.watch_paused)

    async def test_ai_watch_stops_at_game_over(self):
        from unittest.mock import patch
        from app import GameApp

        page = FakePage()
        app = GameApp(page)
        await app.mount()
        self.addAsyncCleanup(app.close)
        app.mode_picker.value = "spectate"
        app.view.watch_pickers[BULL].value = "easy"
        position = BugaGame()
        position.unused_boys = 1
        with patch("app.BugaGame", return_value=position), patch("app.WATCH_MOVE_DELAY", 0):
            await app.start_game()
            await asyncio.wait_for(page.tasks[-1], 2)
        self.assertEqual(app.game.check_winner(), BULLS_WIN)
        self.assertFalse(app.thinking)
        self.assertFalse(app.view.watch_toggle.visible)
        self.assertEqual(len(page.tasks), 1)

    async def test_drag_uses_legal_move_path_and_discards_an_old_gesture(self):
        from types import SimpleNamespace
        from app import GameApp

        app = GameApp(FakePage())
        await app.mount()
        self.addAsyncCleanup(app.close)
        board = app.view.board
        detector = board.pieces[7].content
        source = detector.content
        self.assertEqual(source.max_simultaneous_drags, 1)

        async def start_drag():
            await board.surface.on_will_accept(SimpleNamespace(src=source))
            await source.on_drag_start(SimpleNamespace(control=source))
            self.assertEqual(source.content.opacity, 0)

        async def drop(node, offset=0):
            target = board.nodes[node]
            radius = source.content_feedback.width / 2
            position = SimpleNamespace(x=target.left + target.width / 2 + offset - radius,
                                       y=target.top + target.height / 2 - radius)
            await board.surface.on_accept(SimpleNamespace(src=source, local_position=position))
            self.assertEqual(source.content.opacity, 1)

        await app.on_node(27)
        self.assertEqual(board._node_marks[31].value, "•")
        await detector.on_pan_down(SimpleNamespace(control=detector))
        self.assertEqual(app.selected, 7)
        self.assertEqual(board._node_marks[31].value, "·")
        self.assertEqual(board._node_marks[3].value, "•")
        self.assertEqual(board._node_marks[17].value, "×")
        # A tap selects on press, stays selected on release, and toggles on a second tap.
        await board.pieces[7].on_click(None)
        self.assertEqual(app.selected, 7)
        await detector.on_pan_down(SimpleNamespace(control=detector))
        await board.pieces[7].on_click(None)
        self.assertIsNone(app.selected)
        await detector.on_pan_down(SimpleNamespace(control=detector))
        await start_drag()
        await drop(1)
        self.assertFalse(app.game.history)

        await start_drag()
        await board.surface.on_leave(SimpleNamespace(src=source))
        self.assertEqual(source.content.opacity, 1)

        await start_drag()
        app.mode_picker.value = "local"
        await app.start_game()
        await drop(17)
        self.assertFalse(app.game.history)

        source = board.pieces[7].content.content
        await start_drag()
        await drop(17, offset=board._step_x * 0.48)
        self.assertEqual(app.game.board[17], BULL)
        self.assertEqual(board.pieces[17].animate_position.duration, 0)
        self.assertEqual(app.game.board[12], EMPTY)
        self.assertIsNone(app.selected)
        self.assertEqual(board._node_marks[3].value, "·")
        self.assertEqual(board.pieces[11].content.content.max_simultaneous_drags, 0)
        await app.on_drag_move(11, 10)
        self.assertEqual(len(app.game.history), 1)
        await app.on_node(7)
        self.assertEqual(app.game.board[7], BOY)

    async def test_game_sounds_follow_start_player_bot_and_finishing_capture(self):
        from app import GameApp
        app = GameApp(FakePage())
        sounds = app.view.sounds
        sounds.play = Mock()
        await app.mount()
        app.mode_picker.value = "local"
        await app.start_game()
        await app.on_node(7)
        self.assertEqual(sounds.play.call_args_list, [call("sound_start")])
        await app.on_node(3)

        with patch.object(EasyBot, "get_move", return_value=Move("PLACE", None, 1)):
            await app.bot_move(app.generation, app.game.clone(), "easy")
        self.assertEqual(sounds.play.call_args_list,
                         [call("sound_start"), call("sound_move_bulls"), call("sound_move_boys")])

        await app.start_game()
        sounds.play.reset_mock()
        app.game.unused_boys = 1  # A single capture now wins for the bulls.
        await app.on_node(7)
        await app.on_node(17)
        await app.undo()
        self.assertEqual(sounds.play.call_args_list, [call("sound_capture"), call("sound_end")])

    async def test_online_sounds_only_follow_new_match_events(self):
        from app import GameApp
        rooms = RoomService()
        host, guest = GameApp(FakePage()), GameApp(FakePage())
        for app in (host, guest):
            app.view.sounds.play = Mock()
            await app.mount()
        waiting = rooms.create(host.identity)
        host.apply_room(waiting)
        host.view.sounds.play.assert_not_called()
        guest.apply_room(rooms.join(waiting.code, guest.identity))
        guest.view.sounds.play.assert_called_once_with("sound_start")
        host.apply_room(rooms.read(waiting.code, host.identity))
        with patch("app.ROOMS", rooms):
            await host.on_node(7)
            await host.on_node(17)
            guest.apply_room(rooms.read(waiting.code, guest.identity))
            await guest.on_node(7)
            host.apply_room(rooms.read(waiting.code, host.identity))
            await host.room_action()
        finished = rooms.read(waiting.code, guest.identity)
        guest.apply_room(finished)
        guest.apply_room(finished)
        expected = [call("sound_start"), call("sound_capture"), call("sound_move_boys"),
                    call("sound_end")]
        self.assertEqual(host.view.sounds.play.call_args_list, expected)
        self.assertEqual(guest.view.sounds.play.call_args_list, expected)

    async def test_both_layouts_dialogs_and_real_async_node_handler(self):
        from app import GameApp
        from board import BoardView
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        for width in (360, 1100):
            page.width = width
            app.render()
        await app.show_rules()
        await app.show_guest_name()
        board = BoardView(on_node=app.on_node)
        board.update(app.game)
        handler = board.pieces[7].on_click
        self.assertTrue(inspect.iscoroutinefunction(handler))
        await handler(None)
        self.assertEqual(app.selected, 7)
        await app.on_node(3)
        self.assertEqual(app.game.board[3], BULL)
        await app.undo()
        self.assertEqual(app.game.board[7], BULL)
        await app.close()

    async def test_stale_ai_cannot_move_in_new_game(self):
        from app import GameApp
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        app.mode_picker.value = "smart"
        app.side_picker.value = str(BOY)
        await app.start_game()
        self.assertTrue(app.thinking)
        app.mode_picker.value = "local"
        await app.start_game()
        before = app.game.clone().__dict__
        await asyncio.gather(*page.tasks)
        self.assertEqual(app.game.__dict__, before)
        self.assertFalse(app.thinking)


if __name__ == "__main__":
    unittest.main()
