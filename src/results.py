"""Completed online games. The immutable game ID makes a repeated write harmless."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from logic import BULL, BOY


class Results:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def _connect(self, *, timeout=2):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=timeout)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS games (
                game_id TEXT PRIMARY KEY, rules TEXT NOT NULL, control TEXT NOT NULL,
                bulls_id TEXT, bulls_name TEXT NOT NULL, boys_id TEXT, boys_name TEXT NOT NULL,
                winner INTEGER, reason TEXT NOT NULL, finished_at TEXT NOT NULL
            )""")
            yield db

    def record(self, game_id, players, outcome, *, time_control):
        bull, boy = players[BULL], players[BOY]
        # RoomService already retries busy writes on its timer. Waiting for a
        # database lock here would stall every room sharing the service lock.
        with self._connect(timeout=0) as db:
            db.execute("""INSERT INTO games VALUES (?, 'buga-0.3', ?, ?, ?, ?, ?, ?, ?, ?)
                          ON CONFLICT(game_id) DO NOTHING""",
                       (game_id, time_control, bull.player_id, bull.name, boy.player_id, boy.name,
                        outcome.winner, outcome.reason, outcome.finished_at))

    def statistics(self, player_id):
        if not player_id:
            return {}
        with self._connect() as db:
            totals = {}
            for side, column in ((BULL, "bulls_id"), (BOY, "boys_id")):
                totals[side] = db.execute(f"""
                    SELECT count(*), count(CASE WHEN winner=? THEN 1 END),
                           count(CASE WHEN winner IS NULL THEN 1 END),
                           count(CASE WHEN winner=? THEN 1 END)
                    FROM games WHERE {column}=? AND reason != 'abandoned'
                """, (side, -side, player_id)).fetchone()
        return totals
