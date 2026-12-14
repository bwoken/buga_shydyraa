"""Room ownership and matchmaking at transitions between game modes."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from auth import Identity
from online import RoomError, RoomService
from results import Results


class RoomTransitionTests(unittest.TestCase):
    def setUp(self):
        self.rooms = RoomService()
        self.host, self.friend, self.other = (Identity.as_guest() for _ in range(3))
        self.lobby = self.rooms.create(self.host)
        self.rooms.join(self.lobby.code, self.friend)
        self.rooms.presence(self.lobby.code, self.host, False)

    def test_ticket_cannot_merge_two_seats_or_live_games(self):
        other_room = self.rooms.create(self.other)
        for occupied in (self.friend, self.other):
            with self.assertRaises(RoomError) as error:
                self.rooms.resume(self.lobby.code, self.lobby.ticket, occupied)
            self.assertEqual(error.exception.key, "error_existing_room")
        self.assertEqual(self.rooms.read(self.lobby.code, self.friend).side, -self.lobby.side)
        self.assertEqual(self.rooms.read(other_room.code, self.other).side, other_room.side)
        self.assertIn(self.lobby.side, self.rooms.read(self.lobby.code, self.host).offline)

    def test_successful_return_withdraws_waiting_player(self):
        self.rooms.guest_presence(self.other, True)
        self.rooms.start_search(self.other)
        returned = self.rooms.resume(self.lobby.code, self.lobby.ticket, self.other)
        repeated = self.rooms.resume(self.lobby.code, self.lobby.ticket, self.other)
        self.assertEqual(returned.revision, repeated.revision)
        self.assertEqual(self.rooms.search_status(self.other).searching, 0)
        self.rooms.guest_presence(self.host, True)
        self.assertIsNone(self.rooms.start_search(self.host).match)

    def test_rematch_withdraws_voter_who_entered_queue_between_votes(self):
        self.rooms.presence(self.lobby.code, self.host, True)
        ended = self.rooms.resign(self.lobby.code, self.host)
        offer = self.rooms.rematch(self.lobby.code, self.host, ended.revision)
        self.rooms.guest_presence(self.host, True)
        self.rooms.start_search(self.host)
        self.rooms.rematch(self.lobby.code, self.friend, offer.revision)
        self.rooms.guest_presence(self.other, True)
        self.assertIsNone(self.rooms.start_search(self.other).match)

    def test_same_registered_player_cannot_match_against_itself(self):
        first = replace(self.host, player_id="registered")
        second = replace(self.friend, player_id="registered")
        rooms = RoomService()
        for user in (first, second):
            rooms.guest_presence(user, True)
        rooms.start_search(first)
        with self.assertRaises(RoomError):
            rooms.start_search(second)
        self.assertEqual(rooms.search_status(first).searching, 1)


class BusyResultsTests(unittest.TestCase):
    def test_assigned_match_and_result_survive_sqlite_write_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "games.sqlite3"
            store = Results(path)
            rooms = RoomService(store)
            first, second, third = (Identity.as_guest() for _ in range(3))
            rooms.guest_presence(first, True)
            rooms.guest_presence(second, True)
            rooms.start_search(first)
            match = rooms.start_search(second).match
            with closing(sqlite3.connect(path)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
                with patch("results.sqlite3.connect", wraps=sqlite3.connect) as connect:
                    with self.assertRaises(RoomError):
                        rooms.resign(match.code, second)
                    with self.assertRaises(RoomError):
                        rooms.cancel_search(first)
                    self.assertIsNotNone(rooms.create(third))
                    self.assertTrue(connect.called)
                    self.assertTrue(all(call.kwargs["timeout"] == 0 for call in connect.call_args_list))
                writer.rollback()
            received = rooms.cancel_search(first).match
            self.assertEqual(received.game_id, match.game_id)
            self.assertEqual(received.outcome.winner, received.side)
            self.assertIsNone(rooms.search_status(first).match)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM games").fetchone()[0], 1)
