"""Window budgets, translation completeness and animated-control lifecycle."""

import json
from pathlib import Path
from string import Formatter
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from board import BoardView, infer_move, LEGAL_STEP, LEGAL_CAPTURE, ACCENT
from i18n import MESSAGES, translate
from layout import (fit_layout, BOARD_ASPECT, BOARD_PADDING, PAGE_PADDING, MOBILE_CHROME, MOBILE_ANALYSIS,
                    ANALYSIS_LABEL_WIDTH, ANALYSIS_RAIL_GAP)
from logic import BugaGame, BULL, BOY, Move
from test_game import FakePage


class LayoutTests(unittest.TestCase):
    def test_board_fits_actual_viewport_including_windows_scaling(self):
        # Physical 1920x1080, 125%/150% OS scaling, and browser chrome.
        for width, height in ((1920, 1000), (1536, 800), (1280, 650), (1100, 720)):
            with self.subTest(size=(width, height)):
                layout = fit_layout(width, height)
                self.assertFalse(layout.compact)
                self.assertLessEqual(layout.content_width + PAGE_PADDING * 2, width)
                total = layout.board_width * BOARD_ASPECT + 2 * (BOARD_PADDING + PAGE_PADDING)
                self.assertLessEqual(total, height + 0.01)
                self.assertGreater(total, height - 1)

    def test_phone_board_and_essential_controls_fit_the_viewport(self):
        for width, height in ((320, 568), (360, 640), (390, 844), (430, 932), (714, 700),
                              (853, 1280), (768, 1024), (540, 720), (859, 1280)):
            layout = fit_layout(width, height)
            self.assertTrue(layout.compact)
            self.assertLessEqual(layout.content_width + PAGE_PADDING * 2, width)
            total = layout.board_height + 2 * BOARD_PADDING + MOBILE_CHROME
            self.assertLessEqual(layout.board_width * BOARD_ASPECT, layout.board_height * 1.12 + 0.01)
            self.assertLessEqual(total, layout.main_height + 0.01)
            self.assertLessEqual(layout.board_width + BOARD_PADDING * 2, layout.content_width)

    def test_landscape_phone_puts_controls_beside_the_board(self):
        for width, height in ((844, 390), (932, 430), (568, 320), (1100, 500)):
            layout = fit_layout(width, height)
            self.assertTrue(layout.landscape)
            self.assertLessEqual(layout.content_width + 2 * PAGE_PADDING, width)
            self.assertLessEqual(layout.board_width / BOARD_ASPECT + 2 * BOARD_PADDING,
                                 layout.main_height + 0.01)

    def test_square_fold_keeps_the_compact_upright_board(self):
        for width, height in ((900, 830), (830, 900), (550, 500), (500, 550)):
            layout = fit_layout(width, height)
            self.assertTrue(layout.compact)
            self.assertFalse(layout.landscape)

    def test_viewport_matrix_keeps_board_inside_both_axes(self):
        for width in (320, 360, 390, 430, 540, 568, 720, 768, 853, 859, 860, 932, 1280, 1920):
            for height in (320, 390, 500, 559, 560, 640, 844, 1024, 1280):
                for analysis_slot in (False, True):
                    with self.subTest(size=(width, height), analysis_slot=analysis_slot):
                        layout = fit_layout(width, height, analysis_slot=analysis_slot)
                        self.assertGreater(layout.board_width, 0)
                        self.assertLessEqual(layout.content_width + 2 * PAGE_PADDING, width + 0.01)
                        rail = ANALYSIS_LABEL_WIDTH + ANALYSIS_RAIL_GAP if analysis_slot and not layout.compact else 0
                        self.assertLessEqual(layout.board_width + 2 * BOARD_PADDING + rail, layout.content_width)
                        board_height = (layout.board_width / BOARD_ASPECT if layout.landscape
                                        else layout.board_height or layout.board_width * BOARD_ASPECT)
                        required = board_height + 2 * BOARD_PADDING
                        if layout.compact and not layout.landscape:
                            required += MOBILE_CHROME
                        if layout.compact and analysis_slot:
                            required += MOBILE_ANALYSIS + 2
                        self.assertLessEqual(required, layout.main_height + 0.01)


class TranslationTests(unittest.TestCase):
    def test_translation_does_not_read_files_on_each_request(self):
        with patch("i18n.files", side_effect=AssertionError("catalog reread")):
            for _ in range(100):
                self.assertEqual(translate("en", "bulls"), "Bulls")

    def test_all_languages_have_same_keys_and_format_fields(self):
        def fields(text):
            return {name for _, name, _, _ in Formatter().parse(text) if name}
        base = MESSAGES["ru"]
        for language, catalog in MESSAGES.items():
            self.assertEqual(set(catalog), set(base), language)
            for key, value in catalog.items():
                self.assertTrue(value.strip(), (language, key))
                self.assertEqual(fields(value), fields(base[key]), (language, key))
                self.assertTrue(translate(language, key, **{f: 1 for f in fields(value)}))

    def test_service_error_is_localised_by_receiving_session(self):
        from online import RoomService, RoomError
        from auth import Identity, AuthError
        with self.assertRaises(RoomError) as error:
            RoomService().read("missing", Identity.as_guest())
        self.assertEqual(error.exception.key, "error_room_missing")
        self.assertIn("room", translate("en", error.exception.key))
        with self.assertRaises(AuthError) as error:
            Identity.as_guest("a" * 25)
        self.assertIn("Guest", translate("en", error.exception.key))


class BoardTests(unittest.TestCase):
    def test_terminal_highlights_blockers_and_returns_to_normal_after_undo(self):
        from board import BLOCKING_BOY, TRAPPED_BULL, FINAL_MOVE_COLOR, INK
        game, board = BugaGame(), BoardView()
        game.board = dict.fromkeys(game.board, 0)
        game.board[1] = game.board[33] = BULL
        blockers = {2, 3, 4, 7, 27, 30, 34, 35}
        for node in (blockers - {35}) | {18}:
            game.board[node] = BOY
        game.current_turn = BOY
        self.assertTrue(game.place_boy(35))
        board.update(game)
        for node in blockers:
            self.assertEqual(board.pieces[node].content.bgcolor, BLOCKING_BOY)
        self.assertEqual(board.pieces[18].content.bgcolor, ACCENT)
        for node in (1, 33):
            self.assertEqual(board.pieces[node].content.bgcolor, TRAPPED_BULL)
        self.assertEqual(board.move_trace.shapes[0].paint.color, FINAL_MOVE_COLOR)
        game.undo_last()
        board.update(game)
        self.assertEqual(board.pieces[7].content.bgcolor, ACCENT)
        self.assertEqual(board.pieces[1].content.bgcolor, INK)

    def test_online_result_updates_unchanged_board_and_last_move(self):
        from board import FINAL_MOVE_COLOR, LAST_MOVE_COLOR, INK, WINNING_BULL
        game, board = BugaGame(), BoardView()
        game.make_move(7, 3)
        board.update(game)
        self.assertEqual(board.move_trace.shapes[0].paint.color, LAST_MOVE_COLOR)
        board.update(game, finished=True, winner=BULL)
        self.assertEqual(board.pieces[3].content.bgcolor, WINNING_BULL)
        self.assertEqual(board.move_trace.shapes[0].paint.color, FINAL_MOVE_COLOR)
        board.update(game, finished=True)
        self.assertEqual(board.pieces[3].content.bgcolor, INK)
        self.assertEqual(board.move_trace.shapes[0].paint.color, FINAL_MOVE_COLOR)

    def test_placement_hint_marks_destination_separately_from_last_move(self):
        game = BugaGame()
        self.assertTrue(game.make_move(7, 3))
        board = BoardView()
        board.update(game, hint=Move("PLACE", None, 7))
        self.assertEqual(len(board.hint_trace.shapes), 1)
        self.assertEqual(len(board.move_trace.shapes), 3)
        board.update(game)
        self.assertFalse(board.hint_trace.shapes)
        self.assertEqual(len(board.move_trace.shapes), 3)

    def test_only_latest_move_is_marked_and_undo_restores_the_previous_mark(self):
        from topology import NODE_COORDS
        game = BugaGame()
        self.assertTrue(game.make_move(7, 17))
        board = BoardView()
        board.update(game)
        self.assertEqual(len(board.move_trace.shapes), 3)
        self.assertTrue(game.place_boy(1))
        board.update(game.clone())
        self.assertEqual(game.last_move(), Move("PLACE", None, 1))
        mark, = board.move_trace.shapes
        target = board.nodes[1]
        self.assertEqual((mark.x, mark.y), (target.left + target.width / 2, target.top + target.height / 2))
        self.assertGreaterEqual(mark.y, mark.radius + mark.paint.stroke_width / 2)

        game.undo_last()
        board.update(game, animations=False)
        _, start, end = board.move_trace.shapes
        self.assertEqual((start.x, start.y), NODE_COORDS[7])
        self.assertEqual((end.x, end.y), NODE_COORDS[17])
        board.update(BugaGame())
        self.assertFalse(board.move_trace.shapes)

    def test_static_geometry_and_control_tree_are_reused_on_selection(self):
        game, board = BugaGame(), BoardView()
        board.update(game)
        tree, lines = tuple(board.control.controls), board.lines.shapes
        node_disc, piece_disc = board.nodes[3].content, board.pieces[7].content
        for selected in (7, None, 27, None):
            board.update(game, selected=selected, legal=game.destinations(selected) if selected else [])
            self.assertIs(board.lines.shapes, lines)
            self.assertEqual(tuple(board.control.controls), tree)
            self.assertIs(board.nodes[3].content, node_disc)
            self.assertIs(board.pieces[7].content, piece_disc)

    def test_placement_and_capture_use_mounted_slots_without_delayed_flush(self):
        game, board = BugaGame(), BoardView()
        board.update(game)
        tree = tuple(board.control.controls)
        captured = board.pieces[12]
        self.assertTrue(game.make_move(7, 17))
        board.update(game)
        self.assertIn(captured, board.control.controls)
        self.assertEqual(captured.opacity, 0)
        self.assertGreater(captured.animate_opacity.duration, 0)
        inactive = {id(c) for c in board.control.controls if isinstance(c.data, int) and c.opacity == 0}
        self.assertTrue(game.place_boy(7))
        board.update(game)
        boy = board.pieces[7]
        self.assertIn(id(boy), inactive)
        self.assertEqual(boy.opacity, 1)
        self.assertGreater(boy.animate_opacity.duration, 0)
        self.assertEqual(tuple(board.control.controls), tree)

    def test_moving_piece_keeps_its_control_and_animates_position(self):
        game, board = BugaGame(), BoardView()
        tree = board.update(game)
        bull = board.pieces[7]
        old_top = bull.top
        self.assertTrue(game.make_move(7, 17))
        self.assertIs(board.update(game), tree)
        self.assertIs(board.pieces[17], bull)
        self.assertNotEqual(bull.top, old_top)
        self.assertGreater(bull.animate_position.duration, 0)
        self.assertNotIn(12, board.pieces)
        self.assertEqual(infer_move(BugaGame().board, game.board), Move("MOVE", 7, 17))

    def test_resize_and_disabled_animations_snap_to_target(self):
        game, board = BugaGame(), BoardView()
        board.update(game)
        game.make_move(7, 3)
        board.update(game, width=300)
        self.assertEqual(board.pieces[3].animate_position.duration, 0)
        game.place_boy(1)
        board.update(game, width=300, animations=False)
        self.assertEqual(board.pieces[1].animate_opacity.duration, 0)

    def test_number_labels_are_offset_without_replacing_piece_mark(self):
        from topology import NODE_COORDS
        board = BoardView()
        board.update(BugaGame(), show_numbers=True)
        x, y = NODE_COORDS[7]
        label = board.numbers[7]
        self.assertGreater(label.left, x)
        self.assertGreater(label.top, y)
        self.assertEqual(board.pieces[7].content.content.value, "Б")
        self.assertTrue(label.ignore_interactions)
        self.assertIsNone(label.bgcolor)

    def test_small_phone_keeps_touch_targets_and_labels_readable(self):
        layout = fit_layout(320, 568)
        board = BoardView()
        board.update(BugaGame(), width=layout.board_width, show_numbers=True)
        for node in board.nodes.values():
            self.assertGreaterEqual(node.width, 44)
            self.assertGreaterEqual(node.height, 44)
        for label in board.numbers.values():
            self.assertIsNone(label.bgcolor)
            self.assertGreaterEqual(label.content.size, 10)

    def test_highlights_differ_from_pieces_and_distinguish_captures(self):
        game, board = BugaGame(), BoardView()
        board.update(game, selected=7, legal=game.destinations(7))
        self.assertEqual(board.nodes[3].content.bgcolor, LEGAL_STEP)
        self.assertEqual(board.nodes[17].content.bgcolor, LEGAL_CAPTURE)
        self.assertNotEqual(LEGAL_STEP, ACCENT)
        self.assertNotEqual(LEGAL_CAPTURE, ACCENT)


class LocalizedAppTests(unittest.IsolatedAsyncioTestCase):
    async def test_phone_has_only_essential_controls_without_a_scrolling_page(self):
        from app import GameApp
        from types import SimpleNamespace
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        await app.resize(SimpleNamespace(width=390, height=844))
        self.assertIsNone(page.scroll)
        self.assertIsNone(app.view.body.scroll)
        self.assertEqual([control for control in app.view.body.controls if control.visible],
                         [app.view.mobile_header, app.view.mobile_status,
                          app.view.mobile_board_holder, app.view.mobile_actions])
        self.assertNotIn(app.view.settings_card, app.view.body.controls)
        self.assertIs(app.view.mobile_board_holder.content, app.view.mobile_board)
        self.assertEqual(app.view.mobile_board.controls, [app.view.mobile_scale_slot, app.view.mobile_board_stack])
        self.assertIs(app.view.mobile_board_stack.controls[0], app.view.board_card)
        self.assertIs(app.view.hint_corner.content, app.view.mobile_hint_button)
        self.assertEqual(app.view.mobile_hint_button.content, "Совет")
        for language in ("ru", "en", "tyv"):
            app.language = language
            app.render()
            self.assertEqual(app.view.mobile_counts.value.splitlines(), [
                app.t("reserve_short", count=16), app.t("captured_short", count=0)])
        app.language = "ru"
        app.render()
        self.assertLessEqual(app.root.height + PAGE_PADDING * 2, 844)

        scale = app.view.mobile_scale
        self.assertFalse(app.analysis_switch.value)
        self.assertFalse(scale.control.visible)
        self.assertIn(app.view.mobile_analysis_toggle, app.view.mobile_header.controls)
        self.assertTrue(app.view.mobile_analysis_toggle.visible)
        self.assertEqual(app.view.mobile_analysis_toggle.label, "Оценка")
        height = app.view.board.control.height
        app.view.mobile_analysis_toggle.value = True
        await app.view.mobile_analysis_toggle.on_change(SimpleNamespace(control=app.view.mobile_analysis_toggle))
        self.assertTrue(app.analysis_switch.value)
        self.assertTrue(scale.control.visible)
        self.assertEqual(scale.control.width, app.view.board.control.width)
        self.assertEqual(scale.control.height, MOBILE_ANALYSIS)
        self.assertAlmostEqual(scale.marker.left + scale.marker.width / 2, scale.fill.width)
        self.assertRegex(scale.value.value, r"^[+-]?\d+\.\d$")
        app.mode_picker.value = "easy"
        await app.start_game()
        self.assertTrue(app.view.mobile_hint_button.visible)
        height = app.view.board.control.height
        app.analysis_switch.value = False
        await app.change_analysis(None)
        self.assertFalse(scale.control.visible)
        self.assertTrue(app.view.mobile_hint_button.visible)
        self.assertEqual(app.view.board.control.height, height)
        await app.resize(SimpleNamespace(width=1280, height=844))
        self.assertIn(app.view.analysis_toggle, app.view.header_actions.controls)
        app.view.analysis_toggle.value = True
        await app.view.analysis_toggle.on_change(SimpleNamespace(control=app.view.analysis_toggle))
        self.assertTrue(app.view.analysis_scale.control.visible)
        await app.close()

    async def test_evaluation_bar_marks_only_actual_wins_in_one_for_the_mover(self):
        from app import GameApp
        app = GameApp(FakePage())
        await app.mount()
        app.analysis_switch.value = True
        game = app.game
        game.unused_boys = 1  # A single capture takes the boys below nine.
        bar = app.view.analysis_scale
        for side in (BULL, BOY):
            if side == BOY:
                # The reported +0.6 position: placing a boy on 21 traps both bulls.
                game.board = dict.fromkeys(game.board, 0)
                game.board[8] = game.board[25] = BULL
                for node in (6, 7, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 22, 23, 26, 27):
                    game.board[node] = BOY
                game.unused_boys = 3
                game.current_turn = BOY
            before = game.clone().__dict__
            app.render()
            self.assertEqual(bar.value.value, "#1")
            self.assertAlmostEqual(bar.fill.height / bar.control.height, 0.96 if side == BULL else 0.04)
            self.assertEqual(game.__dict__, before)
            self.assertIn(app.side_name(side), bar.control.tooltip)
        game.current_turn = BULL
        app.render()
        self.assertNotEqual(bar.value.value, "#1")
        game.current_turn = BOY
        self.assertTrue(game.place_boy(21))
        app.render()
        self.assertEqual(bar.value.value, "−∞")
        await app.close()

    async def test_secondary_panels_use_a_sheet_on_phone_and_do_not_reset_game(self):
        import flet as ft
        from app import GameApp
        from types import SimpleNamespace
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        await app.resize(SimpleNamespace(width=360, height=640))
        await app.on_node(7)
        await app.on_node(3)
        before = app.game.clone().__dict__
        for opener in (app.view.open_settings, app.view.open_information, app.view.open_online):
            await opener()
            self.assertIsInstance(page.dialogs[-1], ft.BottomSheet)
            self.assertIsInstance(page.dialogs[-1].content, ft.SafeArea)
            self.assertTrue(page.dialogs[-1].content.avoid_intrusions_bottom)
            sheet_column = page.dialogs[-1].content.content.content
            self.assertEqual(sheet_column.horizontal_alignment, ft.CrossAxisAlignment.STRETCH)
            self.assertEqual(app.game.__dict__, before)
            app.view.dismiss_panel()
            await page.finish_dismissal()
        app.mode_picker.value = "local"
        await app.view.open_new_game()
        panel = page.dialogs[-1]
        self.assertEqual(app.view.settings_card.content.horizontal_alignment, ft.CrossAxisAlignment.STRETCH)
        self.assertIn(app.mode_picker, app.view.settings_card.content.controls)
        self.assertIn(app.side_picker, app.view.settings_card.content.controls)
        self.assertEqual(app.view.watch_options.horizontal_alignment, ft.CrossAxisAlignment.STRETCH)
        await app.start_game()
        self.assertFalse(panel.open)
        self.assertEqual(len(app.game.history), 0)
        await app.close()

    async def test_phone_height_updates_when_growing_without_crossing_breakpoint(self):
        from app import GameApp
        from types import SimpleNamespace
        app = GameApp(FakePage())
        await app.mount()
        for width, height in ((320, 568), (390, 844), (360, 640)):
            await app.resize(SimpleNamespace(width=width, height=height))
            self.assertEqual(app.view.body.height, height - 2 * PAGE_PADDING)
            required = app.view.board.control.height + 2 * BOARD_PADDING + MOBILE_CHROME
            self.assertLessEqual(required, app.view.body.height + 0.01)
        await app.close()

    async def test_desktop_keeps_forms_outside_the_main_sidebar(self):
        import flet as ft
        from app import GameApp
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        self.assertEqual(app.view.sidebar_column.controls,
                         [app.view.header, app.view.game_card, app.view.stats_card, app.view.help_card])
        self.assertIsNone(app.view.sidebar_column.scroll)
        await app.view.open_new_game()
        self.assertIsInstance(page.dialogs[-1], ft.AlertDialog)
        await app.close()

    async def test_changing_status_cannot_move_or_resize_the_board(self):
        from app import GameApp
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        original = (app.view.board.control.width, app.view.board.control.height,
                    app.view.board_card.padding, app.view.body.controls[0])
        for language, thinking, notice in (("en", True, ""), ("tyv", False, "error_ai"), ("ru", False, "")):
            app.language = language
            app.thinking, app.notice = thinking, notice
            app.render()
            self.assertEqual((app.view.board.control.width, app.view.board.control.height,
                              app.view.board_card.padding, app.view.body.controls[0]), original)
            self.assertIs(app.view.board_card.content, app.view.board.surface)
            self.assertIs(app.view.board.surface.content, app.view.board.control)
        await app.close()

    async def test_mobile_thinking_animation_keeps_its_space_and_can_be_disabled(self):
        from app import GameApp
        from types import SimpleNamespace
        app = GameApp(FakePage())
        await app.mount()
        await app.resize(SimpleNamespace(width=390, height=694))
        view = app.view
        board_height, status_height = view.board.control.height, view.mobile_status.height
        for thinking, animations, value in ((False, True, 1), (True, True, None),
                                            (True, False, 1), (False, False, 1)):
            app.thinking = thinking
            app.reduce_motion_switch.value = not animations
            app.render()
            self.assertEqual(view.mobile_progress.visible, thinking)
            self.assertEqual(view.mobile_progress.value, value)
            self.assertEqual((view.board.control.height, view.mobile_status.height),
                             (board_height, status_height))
        await app.close()

    async def test_quick_controls_share_settings_and_persist_across_sessions(self):
        import flet as ft
        from types import SimpleNamespace
        from app import GameApp, PREFERENCES_KEY
        from sounds import ASSETS_DIR, SOUND_FILES

        saved = {PREFERENCES_KEY: json.dumps({"sound_end": "impactBell_heavy_003.ogg"})}

        async def read(key):
            return saved.get(key)

        async def write(key, value):
            saved[key] = value
            return True

        storage = SimpleNamespace(get=read, set=write)
        app = GameApp(FakePage())
        await app.mount()
        app.preferences = storage
        features = SimpleNamespace(disable_animations=True, reduce_motion=False)
        with patch("app.ft.SemanticsService") as semantics:
            semantics.return_value.get_accessibility_features = AsyncMock(return_value=features)
            await app.restore_settings()
            self.assertTrue(app.reduce_motion_switch.value)

        view = app.view
        self.assertEqual({file.name for file in (ASSETS_DIR / "sounds").glob("*.ogg")}, set(SOUND_FILES.values()))
        self.assertIn(view.sounds.enabled, view.preferences.content.controls)
        self.assertNotIn("sound_end", json.loads(saved[PREFERENCES_KEY]))
        await app.resize(SimpleNamespace(width=320, height=568))
        self.assertFalse(view.mobile_language.visible)
        self.assertIs(view.preferences.content.controls[0], app.language_picker)
        self.assertIn(view.mobile_mute, view.mobile_actions.controls)
        await app.resize(SimpleNamespace(width=390, height=844))
        self.assertTrue(view.mobile_language.visible)
        self.assertTrue(view.settings_info.visible)
        await view.mobile_mute.on_click(None)
        self.assertFalse(view.sounds.enabled.value)
        self.assertEqual(view.mute_button.icon, ft.Icons.VOLUME_OFF)
        self.assertEqual(view.mobile_mute.tooltip, app.t("unmute_sound"))

        english = next(item for item in view.mobile_language.items if item.data == "en")
        await english.on_click(SimpleNamespace(control=english))
        self.assertEqual(view.language_label.value, "English")
        self.assertEqual(app.language_picker.value, "en")
        app.reduce_motion_switch.value = False
        await app.change_motion(None)
        app.analysis_switch.value = False
        await app.change_analysis(None)
        self.assertEqual(json.loads(saved[PREFERENCES_KEY]), {
            "language": "en", "sound_enabled": False, "reduce_motion": False, "analysis_enabled": False,
        })

        reloaded = GameApp(FakePage())
        await reloaded.mount()
        reloaded.preferences = storage
        with patch("app.ft.SemanticsService") as semantics:
            await reloaded.restore_settings()
            semantics.assert_not_called()
        self.assertEqual(reloaded.language, "en")
        self.assertFalse(reloaded.reduce_motion_switch.value)
        self.assertFalse(reloaded.analysis_switch.value)
        self.assertFalse(reloaded.view.sounds.enabled.value)
        await app.close()
        await reloaded.close()

    async def test_resize_uses_latest_event_dimensions(self):
        from types import SimpleNamespace
        from app import GameApp
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        await app.resize(SimpleNamespace(width=1536, height=800))
        expected = fit_layout(1536, 800, analysis_slot=True)
        self.assertEqual(app.view.board.control.width, expected.board_width)
        self.assertEqual(app.root.width, expected.content_width)
        await app.close()

    async def test_invalid_resize_does_not_replace_last_valid_viewport(self):
        from types import SimpleNamespace
        from app import GameApp
        app = GameApp(FakePage())
        await app.mount()
        await app.resize(SimpleNamespace(width=853, height=1280))
        before = app.view.layout
        for width, height in ((0, 0), (-1, 844), (390, None), (float('nan'), 844)):
            await app.resize(SimpleNamespace(width=width, height=height))
            self.assertEqual(app.view.layout, before)
        await app.close()

    async def test_rotation_keeps_piece_targets_and_selection_aligned(self):
        from types import SimpleNamespace
        from app import GameApp
        app = GameApp(FakePage())
        await app.mount()
        try:
            await app.on_node(7)
            board = app.view.board
            for width, height in ((390, 844), (844, 390), (900, 830), (390, 844)):
                await app.resize(SimpleNamespace(width=width, height=height))
                self.assertEqual(board.control.width > board.control.height, width == 844)
                self.assertEqual(app.selected, 7)
                self.assertEqual((board.pieces[7].left, board.pieces[7].top),
                                 (board.nodes[7].left, board.nodes[7].top))
                if width == 844:
                    self.assertGreater(board.control.width, 420)
                    self.assertAlmostEqual(board.nodes[7].top, board.nodes[3].top)
                    self.assertGreater(board.nodes[3].left, board.nodes[7].left)
                else:
                    self.assertAlmostEqual(board.nodes[7].left, board.nodes[3].left)
                    self.assertLess(board.nodes[3].top, board.nodes[7].top)
            await board.nodes[3].on_click(None)
            self.assertEqual(app.game.board[3], BULL)
        finally:
            await app.close()

    async def test_web_layout_uses_measured_space_when_page_reports_a_tiny_viewport(self):
        from types import SimpleNamespace
        from app import GameApp
        page = FakePage()
        page.width, page.height = 128, 220
        app = GameApp(page)
        await app.mount()
        try:
            canvas = page.controls[0]
            for width, height in ((390, 694), (844, 390), (390, 694)):
                await canvas.on_resize(SimpleNamespace(width=width - 2 * PAGE_PADDING,
                                                       height=height - 2 * PAGE_PADDING))
                expected = fit_layout(width, height, analysis_slot=True)
                self.assertEqual(app.view.layout, expected)
                self.assertEqual(app.view.board.control.width, expected.board_width)
                await app.resize(SimpleNamespace(width=128, height=220))
                self.assertEqual(app.view.layout, expected)
        finally:
            await app.close()

    async def test_android_sizes_board_inside_system_bars(self):
        import flet as ft
        from types import SimpleNamespace
        from app import GameApp
        page = FakePage()
        page.web, page.platform = False, ft.PagePlatform.ANDROID
        app = GameApp(page)
        await app.mount()
        try:
            area = page.controls[0]
            self.assertIsInstance(area, ft.SafeArea)
            for width, height in ((380, 724), (740, 330)):
                await area.content.on_resize(SimpleNamespace(width=width, height=height))
                self.assertLessEqual(app.root.height, height)
                self.assertLessEqual(app.root.width, width)
        finally:
            await app.close()

    async def test_fast_reopen_waits_for_old_panel_unmount(self):
        from app import GameApp
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        await app.view.open_online()
        first = app.view._panel
        app.view.dismiss_panel()
        await app.view.open_online()
        await app.view.open_online()
        self.assertEqual(len(page.dialogs), 1)
        await page.finish_dismissal(first)
        second = app.view._panel
        self.assertIsNot(first, second)
        self.assertTrue(second.open)
        await page.finish_dismissal(first)  # A late event cannot close the new panel.
        self.assertIs(app.view._panel, second)
        await app.view.open_settings()
        app.view.dismiss_panel()  # Cancels a pending panel switch, e.g. start/leave.
        await page.finish_dismissal(second)
        self.assertIsNone(app.view._panel)
        await app.close()

    async def test_reconnect_finishes_a_dismissal_lost_during_refresh(self):
        from app import GameApp
        app = GameApp(FakePage())
        await app.mount()
        await app.view.open_online()
        app.view.dismiss_panel()
        await app.view.open_online()
        old = app.view._panel
        await app.reconnect()
        self.assertIsNot(app.view._panel, old)
        self.assertTrue(app.view._panel.open)
        await app.close()


class WireUpdateTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def capture_session():
        import asyncio
        import msgpack
        from types import SimpleNamespace
        from flet.messaging.connection import Connection
        from flet.messaging.session import Session
        from flet.messaging.protocol import configure_encode_object_for_msgpack
        from flet.controls.base_control import BaseControl
        encode = configure_encode_object_for_msgpack(BaseControl)

        class Capture(Connection):
            pubsubhub = SimpleNamespace()

            def __init__(self):
                super().__init__()
                self.loop = asyncio.get_running_loop()
                self.messages, self.payloads = [], []

            def send_message(self, message):
                self.messages.append(message)
                self.payloads.append(msgpack.packb(message, default=encode))

        connection = Capture()
        session = Session(connection)
        # Serialising the handshake initializes Flet's property snapshots.
        msgpack.packb(session.get_page_patch(), default=encode)
        return session, connection

    async def test_repeated_room_panels_keep_buttons_registered_after_dismissal(self):
        from types import SimpleNamespace
        from app import GameApp
        from online import RoomService
        rooms_patch = patch("app.ROOMS", RoomService())
        rooms_patch.start()
        self.addCleanup(rooms_patch.stop)
        session, _ = self.capture_session()
        page = session.page
        page.width, page.height, page.web = 1100, 800, True
        app = GameApp(page)
        await app.mount()
        try:
            await app.view.open_online()
            panel = app.view._panel
            await app.create_room()
            code = app.room.code
            self.assertIs(app.view._panel, panel)
            self.assertTrue(panel.open)
            self.assertEqual(app.view.invite.value, code)
            self.assertTrue(app.view.room_card.visible)
            self.assertFalse(app.view.online_card.visible)
            app.view.dismiss_panel()
            await session.dispatch_event(panel._i, "dismiss", None)
            for width, height in ((1100, 800), (853, 1280), (390, 844), (844, 390), (1100, 800)):
                await app.resize(SimpleNamespace(width=width, height=height))
                for _ in range(3):
                    await app.view.open_online()
                    panel = app.view._panel
                    self.assertTrue(panel.open)
                    self.assertIn(app.view.leave._i, session.index)
                    self.assertEqual(app.view.invite.value, code)
                    app.view.dismiss_panel()
                    await app.view.open_online()  # Reopen while dismissal is still in flight.
                    await session.dispatch_event(panel._i, "dismiss", None)
                    self.assertIsNot(panel, app.view._panel)
                    self.assertIn(app.view.leave._i, session.index)
                    app.view.dismiss_panel()
                    await session.dispatch_event(app.view._panel._i, "dismiss", None)
                    self.assertIsNone(app.view._panel)
                    self.assertIn(app.view.board.pieces[7]._i, session.index)
        finally:
            await app.close()

    async def test_mobile_room_catches_up_in_one_patch_after_screen_wakes(self):
        import asyncio
        import flet as ft
        from types import SimpleNamespace
        from app import GameApp
        from online import RoomService
        from auth import Identity
        rooms = RoomService()
        rooms_patch = patch("app.ROOMS", rooms)
        rooms_patch.start()
        self.addCleanup(rooms_patch.stop)
        session, connection = self.capture_session()
        page = session.page
        page.width, page.height, page.web = 390, 844, True
        app = GameApp(page)
        await app.mount()
        # The capture connection has no media client to acknowledge audio loading.
        app.view.sounds.enabled.value = False
        host = Identity.as_guest()
        room = rooms.create(host)
        app.enter_room(rooms.join(room.code, app.identity))
        try:
            await page.on_app_lifecycle_state_change(SimpleNamespace(state=ft.AppLifecycleState.HIDE))
            position = app.view.board.pieces[7].top
            connection.messages.clear()
            connection.payloads.clear()
            rooms.play(room.code, host, Move("MOVE", 7, 3), app.room.revision)
            await asyncio.sleep(0.75)  # One room poll while the phone screen is off.
            self.assertEqual(app.game.board[7], BULL)
            self.assertFalse(connection.messages)
            await page.on_app_lifecycle_state_change(SimpleNamespace(state=ft.AppLifecycleState.RESUME))

            async def wait_for_update():
                while app.game.board[3] != BULL:
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(wait_for_update(), 2)
            self.assertIsNone(app.view._panel)
            self.assertNotEqual(app.view.board.pieces[3].top, position)
            self.assertEqual(len(connection.messages), 1)
            self.assertEqual(connection.messages[0].body.id, page._i)
            payload = connection.payloads[0]
            self.assertIn(app.view.mobile_turn.value.encode(), payload)
            self.assertIn(app.view.board.pieces[3].tooltip.encode(), payload)
        finally:
            await app.close()

    async def test_switching_bulls_sends_one_small_patch_with_current_hints(self):
        from app import GameApp
        session, connection = self.capture_session()
        page = session.page
        page.width, page.height, page.web = 1536, 800, True
        app = GameApp(page)
        app.game.board[27] = BOY
        app.game.board[25] = BULL
        app.game.board[17] = BOY
        app.game.board[21] = app.game.board[22] = 0
        app.view.render(flush=False)
        page.add(app.root)
        registered = set(session.index)
        for selected, steps, captures in (
            (7, {2, 3, 4, 6, 8}, {15, 19}),
            (25, {20, 21, 26}, set()),
            (None, set(), set()),
            (7, {2, 3, 4, 6, 8}, {15, 19}),
            (None, set(), set()),
        ):
            connection.messages.clear()
            connection.payloads.clear()
            app.selected = selected
            app.view.update_selection()
            self.assertEqual(set(session.index), registered)
            self.assertEqual(len(connection.messages), 1)
            self.assertLess(sum(map(len, connection.payloads)), 12_000)
            self.assertEqual(connection.messages[0].body.id, page._i)
            marks = app.view.board._node_marks
            self.assertEqual({n for n, mark in marks.items() if mark.value == "•"}, steps)
            self.assertEqual({n for n, mark in marks.items() if mark.value == "×"}, captures)

    async def test_language_changes_preserve_game_choices_and_board_ancestry(self):
        from app import GameApp
        page = FakePage()
        app = GameApp(page)
        await app.mount()
        await app.on_node(7)
        await app.on_node(3)
        before = app.game.clone().__dict__
        root, body, card, stack = app.root.content, app.view.body, app.view.board_card, app.view.board.control
        bull = app.view.board.pieces[3]
        for language in ("en", "tyv", "ru"):
            app.language_picker.value = language
            await app.change_language()
            self.assertEqual(app.game.__dict__, before)
            self.assertIs(app.root.content, root)
            self.assertIs(app.view.body, body)
            self.assertIs(app.view.board_card, card)
            self.assertIs(app.view.board.control, stack)
            self.assertIs(app.view.board.pieces[3], bull)
            self.assertEqual(app.number_switch.label, translate(language, "node_numbers"))
            await app.show_rules()
            self.assertEqual(page.dialogs[-1].title.value, translate(language, "how_to_play"))
        await app.close()


if __name__ == "__main__":
    unittest.main()
