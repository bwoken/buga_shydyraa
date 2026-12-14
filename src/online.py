"""Authoritative online rooms, seat ownership and server-side clocks."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import secrets
import sqlite3
import threading
import time
import uuid

from auth import Identity
from i18n import LocalizedError
from logic import BugaGame, BULL, BOY, BULLS_WIN, BOYS_WIN

ROOM_TTL = 6 * 60 * 60
MAX_ROOMS = 200
GRACE = 30
TIME_CONTROLS = {"3+2": (3 * 60, 2), "5+3": (5 * 60, 3), "10+5": (10 * 60, 5)}
DEFAULT_TIME_CONTROL = "5+3"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class RoomError(LocalizedError):
    pass


@dataclass(frozen=True)
class Outcome:
    reason: str
    winner: int | None
    finished_at: str


@dataclass
class Seat:
    player: Identity
    owner: str
    ticket: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    offline_since: float | None = None
    left: bool = False


@dataclass
class _Room:
    code: str
    seats: dict[int, Seat]
    touched: float
    time_control: str
    game: BugaGame = field(default_factory=BugaGame)
    game_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    revision: int = 0
    seconds: dict[int, float] = field(init=False)
    turn_started: float | None = None
    outcome: Outcome | None = None
    saved: bool = False
    rematch_votes: dict[int, Identity] = field(default_factory=dict)
    declined_for: int | None = None

    def __post_init__(self):
        initial, _ = TIME_CONTROLS[self.time_control]
        self.seconds = {BULL: initial, BOY: initial}


@dataclass(frozen=True)
class RoomView:
    code: str
    game_id: str
    side: int
    names: dict
    game: BugaGame
    revision: int
    ticket: str = field(repr=False)
    time_control: str
    seconds: dict
    turn_started: float | None
    offline: dict
    outcome: Outcome | None
    can_rematch: bool
    voted: bool
    incoming_rematch: bool
    rematch_declined: bool

    @property
    def ready(self):
        return len(self.names) == 2


@dataclass(frozen=True)
class MatchSearch:
    guests: int
    searching: int
    match: RoomView | None = None


class RoomService:
    def __init__(self, results=None, clock=None):
        self.results = results
        self._clock = clock or (lambda: time.monotonic())
        self._rooms: dict[str, _Room] = {}
        self._guests: set[str] = set()
        self._waiting: dict[str, Identity] = {}
        self._assigned: dict[str, str] = {}
        self._lock = threading.RLock()

    def _finish(self, room, reason, winner, when):
        turn = room.game.current_turn
        if room.turn_started is not None:
            room.seconds[turn] = max(0, room.seconds[turn] - (when - room.turn_started))
        room.turn_started = None
        room.outcome = Outcome(reason, winner, datetime.now(timezone.utc).isoformat())
        room.touched = when
        room.revision += 1

    def _settle(self, room, now):
        if room.turn_started is not None:
            turn = room.game.current_turn
            flag = room.turn_started + room.seconds[turn]
            offline = [(seat.offline_since + GRACE, side) for side, seat in room.seats.items()
                       if seat.offline_since is not None]
            grace, missing = min(offline, default=(float("inf"), None))
            if len(offline) == 2:
                if now >= grace:
                    self._finish(room, "abandoned", None, grace)
            elif flag <= now and flag <= grace:
                self._finish(room, "timeout", -turn, flag)
            elif grace <= now:
                self._finish(room, "disconnect", -missing, grace)
        if room.outcome and not room.saved:
            if self.results is not None:
                try:
                    self.results.record(room.game_id, {s: v.player for s, v in room.seats.items()},
                                        room.outcome, time_control=room.time_control)
                except (sqlite3.Error, OSError):
                    raise RoomError("error_storage") from None
            room.saved = True

    def tick(self):
        """Runs even with no browser connected. Failed writes stay pending for retry."""
        with self._lock:
            now = self._clock()
            for code, room in list(self._rooms.items()):
                try:
                    self._settle(room, now)
                except RoomError:
                    continue
                if room.turn_started is None and now - room.touched >= ROOM_TTL:
                    del self._rooms[code]
                    for seat in room.seats.values():
                        if self._assigned.get(seat.owner) == code:
                            del self._assigned[seat.owner]

    def _get(self, code, now):
        room = self._rooms.get(code.strip().upper())
        if room is None or (room.turn_started is None and (not room.outcome or room.saved)
                            and now - room.touched >= ROOM_TTL):
            raise RoomError("error_room_missing")
        self._settle(room, now)
        return room

    @staticmethod
    def _side(room, identity):
        for side, seat in room.seats.items():
            if not seat.left and secrets.compare_digest(seat.owner, identity.session_id):
                return side
        raise RoomError("error_membership")

    @staticmethod
    def _view(room, side, now):
        room.touched = now
        return RoomView(room.code, room.game_id, side, {s: v.player.name for s, v in room.seats.items()},
                        room.game.clone(), room.revision, room.seats[side].ticket,
                        room.time_control, room.seconds.copy(), room.turn_started,
                        {s: v.offline_since for s, v in room.seats.items() if v.offline_since is not None},
                        room.outcome, all(not v.left for v in room.seats.values()),
                        side in room.rematch_votes, -side in room.rematch_votes,
                        side == room.declined_for)

    def _ensure_available(self, identity, *, resume_room=None, resume_side=None):
        for room in self._rooms.values():
            if room.outcome and room is not resume_room:
                continue
            for side, seat in room.seats.items():
                if room is resume_room and side == resume_side:
                    continue
                if not seat.left and (
                    seat.owner == identity.session_id or
                    identity.player_id and seat.player.player_id == identity.player_id
                ):
                    raise RoomError("error_existing_room")

    def _exit_search(self, owner):
        self._waiting.pop(owner, None)
        self._assigned.pop(owner, None)

    def _assigned_room(self, identity, now):
        code = self._assigned.get(identity.session_id)
        if code is not None:
            try:
                room = self._get(code, now)
                return room, self._side(room, identity)
            except RoomError as error:
                if error.key not in ("error_room_missing", "error_membership"):
                    raise
                del self._assigned[identity.session_id]
        return None

    def _new_room(self, guests, now, time_control):
        if len(self._rooms) >= MAX_ROOMS:
            raise RoomError("error_server_full")
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
            if code not in self._rooms:
                break
        seats = {side: Seat(guest, guest.session_id) for side, guest in guests.items()}
        ready = len(seats) == 2
        room = _Room(code, seats, now, time_control, revision=int(ready), turn_started=now if ready else None)
        self._rooms[code] = room
        return room

    def guest_presence(self, identity, connected):
        owner = identity.session_id
        with self._lock:
            if connected:
                self._guests.add(owner)
            else:
                self._guests.discard(owner)
                self._waiting.pop(owner, None)
            now = self._clock()
            if assigned := self._assigned_room(identity, now):
                room, side = assigned
                self._set_presence(room, side, connected, now)

    def start_search(self, identity):
        owner = identity.session_id
        with self._lock:
            if owner not in self._guests:
                raise RoomError("error_search_offline")
            if owner in self._assigned:
                status = self.search_status(identity)
                if status.match:
                    return status
            self.tick()
            self._ensure_available(identity)
            if owner in self._waiting:
                return self.search_status(identity)
            if len(self._rooms) >= MAX_ROOMS:
                raise RoomError("error_server_full")
            if self._waiting:
                first, opponent = next(iter(self._waiting.items()))
                if identity.player_id and identity.player_id == opponent.player_id:
                    raise RoomError("error_existing_room")
                side = secrets.choice((BULL, BOY))
                room = self._new_room({side: opponent, -side: identity}, self._clock(), DEFAULT_TIME_CONTROL)
                del self._waiting[first]
                self._assigned[first] = self._assigned[owner] = room.code
            else:
                self._waiting[owner] = identity
            return self.search_status(identity)

    def search_status(self, identity):
        with self._lock:
            match = None
            now = self._clock()
            if assigned := self._assigned_room(identity, now):
                room, side = assigned
                match = self._view(room, side, now)
                del self._assigned[identity.session_id]
            return MatchSearch(len(self._guests), len(self._waiting), match)

    def cancel_search(self, identity):
        with self._lock:
            self._waiting.pop(identity.session_id, None)
            # If matching won the race, deliver that room just as a status check would.
            return self.search_status(identity)

    def create(self, identity, side=BULL, *, time_control=DEFAULT_TIME_CONTROL):
        if side not in (BULL, BOY):
            raise RoomError("error_side")
        if not isinstance(time_control, str) or time_control not in TIME_CONTROLS:
            raise RoomError("error_time_control")
        with self._lock:
            self.tick()
            now = self._clock()
            self._ensure_available(identity)
            room = self._new_room({side: identity}, now, time_control)
            self._exit_search(identity.session_id)
            return self._view(room, side, now)

    def preview(self, code):
        with self._lock:
            room = self._get(code, self._clock())
            if len(room.seats) == 2:
                raise RoomError("error_room_full")
            side, seat = next(iter(room.seats.items()))
            if seat.offline_since is not None:
                raise RoomError("host_offline")
            return seat.player.name, -side, room.time_control

    def join(self, code, identity):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            for side, seat in room.seats.items():
                if not seat.left and seat.owner == identity.session_id:
                    self._ensure_available(identity, resume_room=room, resume_side=side)
                    self._exit_search(identity.session_id)
                    return self._view(room, side, now)
            _, side, _ = self.preview(code)
            self._ensure_available(identity)
            room.seats[side] = Seat(identity, identity.session_id)
            room.turn_started = now
            room.revision += 1
            self._exit_search(identity.session_id)
            return self._view(room, side, now)

    def _set_presence(self, room, side, connected, now):
        seat = room.seats[side]
        if connected == (seat.offline_since is None):
            return
        room.rematch_votes.clear()
        seat.offline_since = None if connected else now
        room.revision += 1
        self._settle(room, now)

    def presence(self, code, identity, connected):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            side = self._side(room, identity)
            self._set_presence(room, side, connected, now)

    def resume(self, code, ticket, identity):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            for side, seat in room.seats.items():
                if not seat.left and secrets.compare_digest(seat.ticket, ticket):
                    if seat.offline_since is None and seat.owner != identity.session_id:
                        raise RoomError("seat_active")
                    self._ensure_available(identity, resume_room=room, resume_side=side)
                    if self._assigned.get(seat.owner) == room.code:
                        del self._assigned[seat.owner]
                    self._exit_search(identity.session_id)
                    seat.owner = identity.session_id
                    self._set_presence(room, side, True, now)
                    return self._view(room, side, now)
            raise RoomError("error_membership")

    def read(self, code, identity):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            return self._view(room, self._side(room, identity), now)

    def read_if_changed(self, code, identity, revision):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            side = self._side(room, identity)
            room.touched = now
            if room.revision != revision:
                return self._view(room, side, now)

    def play(self, code, identity, move, revision):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            side = self._side(room, identity)
            if room.outcome:
                raise RoomError("game_finished")
            if room.turn_started is None or room.seats[side].offline_since is not None:
                raise RoomError("error_wait")
            if revision != room.revision:
                raise RoomError("error_revision")
            if side != room.game.current_turn:
                raise RoomError("error_turn")
            if not room.game.apply(move):
                raise RoomError("error_move")
            _, increment = TIME_CONTROLS[room.time_control]
            room.seconds[side] += increment - (now - room.turn_started)
            room.turn_started = now
            room.revision += 1
            reason = room.game.check_winner()
            if reason:
                winner = {BULLS_WIN: BULL, BOYS_WIN: BOY}.get(reason)
                self._finish(room, reason, winner, now)
                self._settle(room, now)
            return self._view(room, side, now)

    def resign(self, code, identity, game_id=None):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            side = self._side(room, identity)
            if game_id is not None and room.game_id != game_id:
                raise RoomError("error_revision")
            if not room.outcome and room.turn_started is not None:
                self._finish(room, "resigned", -side, now)
                self._settle(room, now)
            return self._view(room, side, now)

    def rematch(self, code, identity, revision):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            side = self._side(room, identity)
            if room.revision != revision or not room.outcome or any(
                s.left or s.offline_since is not None for s in room.seats.values()
            ):
                raise RoomError("error_revision")
            if side in room.rematch_votes:
                return self._view(room, side, now)
            if identity.player_id and any(v.player_id == identity.player_id
                                          for s, v in room.rematch_votes.items() if s != side):
                raise RoomError("error_existing_room")
            self._ensure_available(identity)
            for voter in room.rematch_votes.values():
                self._ensure_available(voter)
            room.rematch_votes[side] = identity
            room.declined_for = None
            room.revision += 1
            if len(room.rematch_votes) == 2:
                for old_side, voter in room.rematch_votes.items():
                    self._exit_search(voter.session_id)
                    room.seats[old_side].player = voter
                room = _Room(code, {-s: seat for s, seat in room.seats.items()}, now, room.time_control,
                             revision=room.revision, turn_started=now)
                self._rooms[code] = room
                side = -side
            return self._view(room, side, now)

    def decline_rematch(self, code, identity, revision):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            side = self._side(room, identity)
            if revision != room.revision or -side not in room.rematch_votes:
                raise RoomError("error_revision")
            room.rematch_votes.clear()
            room.declined_for = -side
            room.revision += 1
            return self._view(room, side, now)

    def leave(self, code, identity, game_id=None):
        with self._lock:
            now = self._clock()
            room = self._get(code, now)
            side = self._side(room, identity)
            if game_id is not None and room.game_id != game_id:
                raise RoomError("error_revision")
            if self._assigned.get(identity.session_id) == room.code:
                del self._assigned[identity.session_id]
            if len(room.seats) == 1:
                del self._rooms[room.code]
                return
            if not room.outcome:
                self.resign(code, identity)
            room.seats[side].left = True
            room.rematch_votes.clear()
            room.revision += 1
            if all(seat.left for seat in room.seats.values()):
                del self._rooms[room.code]
