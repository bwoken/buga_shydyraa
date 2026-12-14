"""Search snapshots, move ordering and cooperative cancellation."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bot import SmartBot
from logic import BOY, BULL, DRAW_REPETITION, EMPTY, BugaGame, Move


class SearchRegressionTests(unittest.TestCase):
    def test_search_moves_match_checked_moves_and_undo_across_positions(self):
        game = BugaGame()
        for ply in range(40):
            if game.check_winner():
                break
            legal = game.get_all_legal_moves()
            search = game.clone(for_search=True)
            before = search.clone()
            if game.current_turn == BULL:
                self.assertEqual(game.has_bull_capture(),
                                 any(game.capture_node(move) is not None for move in legal))
            for move in legal:
                checked = game.clone(for_search=True)
                self.assertTrue(checked.apply(move))
                search.apply_generated_move(move)
                self.assertEqual(search.__dict__, checked.__dict__)
                self.assertTrue(search.undo_last())
                self.assertEqual(search.__dict__, before.__dict__)
            self.assertTrue(game.apply(legal[ply % len(legal)]))

    def test_copies_isolate_undo_boards_and_keep_repetition_for_search(self):
        game = BugaGame()
        game.make_move(7, 3)
        game.position_history.extend([game.position_key()] * 2)
        full = game.clone()
        search = game.clone(for_search=True)
        self.assertEqual(search.check_winner(), DRAW_REPETITION)
        self.assertEqual(search.history, [])
        search.position_history.clear()
        search.board[3] = EMPTY
        full.history[0][1][0][7] = EMPTY
        self.assertTrue(full.undo_last())
        self.assertEqual(game.check_winner(), DRAW_REPETITION)
        self.assertEqual(game.board[3], BULL)
        self.assertTrue(game.undo_last())
        self.assertEqual(game.board[7], BULL)

    def test_ordering_accounts_for_landing_vacated_by_moving_boy(self):
        game = BugaGame()
        game.current_turn, game.unused_boys = BOY, 0
        game.board[12], game.board[17], game.board[1] = EMPTY, BOY, BOY
        unsafe, safe = Move("MOVE", 17, 12), Move("MOVE", 11, 12)
        bot = SmartBot(game, BOY)
        bot.search_game = game
        self.assertEqual(bot._order_moves([unsafe, safe]), [safe, unsafe])
        self.assertTrue(game.apply(unsafe))
        self.assertEqual(game.capture_node(Move("MOVE", 7, 17)), 12)

    def test_cancelled_search_unwinds_and_returns_no_move(self):
        game = BugaGame()
        bot = SmartBot(game, BULL, depth=8, time_limit=30, cancelled=lambda: bot.nodes >= 5)
        self.assertIsNone(bot.get_move())
        self.assertEqual(bot.nodes, 5)
        self.assertEqual(bot.search_game.__dict__, game.__dict__)
