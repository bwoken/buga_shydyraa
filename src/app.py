"""Flet presentation and session controller.

All UI changes run on the page's event loop. CPU work uses private game
copies in a worker; generation numbers discard results after restart/undo.
"""

import asyncio
from dataclasses import replace
import json
import logging
import math
import os
from threading import Event
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import flet as ft
import flet.canvas as cv

from auth import Identity, AuthError
from board import INK, MUTED, ACCENT, BACKGROUND
from i18n import LANGUAGES, translate
from ui import GameView
from layout import PAGE_PADDING
from bot import BOT_LEVELS, EasyBot, SmartBot
from logic import (BugaGame, Move, infer_move, BULL, BOY, EMPTY, BULLS_WIN, BOYS_WIN, MOVES_WITHOUT_CAPTURE_LIMIT,
                   DRAW_REPETITION, DRAW_NO_CAPTURE)
from online import RoomService, RoomError

ROOMS = RoomService()
LOGGER = logging.getLogger(__name__)
PREFERENCES_KEY = "buga.ui.preferences"
GAME_KEY = "buga.local.game.v1"
PREFERENCE_FIELDS = ("language", "reduce_motion", "sound_enabled", "analysis_enabled")
RESULT_KEYS = {BULLS_WIN: "win_bulls", BOYS_WIN: "win_boys",
               DRAW_REPETITION: "draw_repeat", DRAW_NO_CAPTURE: "draw_quiet"}
WATCH_MOVE_DELAY = 0.65


class GameApp:
    RESULT_KEYS = RESULT_KEYS

    def __init__(self, page: ft.Page):
        self.page = page
        self.language = "ru"
        self.viewport_size = None
        self.has_measured_viewport = False
        self.identity = Identity.as_guest()
        self.preferences = None
        self._settings = {}
        self._settings_ready = False
        self._settings_lock = asyncio.Lock()
        self._game_lock = asyncio.Lock()
        self._game_changed = False
        self._background = False
        self.web_url = None
        self._route_revision = 0
        self.invitation = None
        self.match_search = None
        self.game = BugaGame()
        self.mode = "local"
        self.bot_side = None
        self.watch_levels = {}
        self.watch_paused = False
        self._bot_lock = asyncio.Lock()
        self.selected = None
        self.room = None
        self.generation = 0
        self._bot_cancelled = Event()
        self.thinking = False
        self.hint_move = None
        self._hint_request = None
        self.search_stats = None
        self.notice = ""
        self.poll_task = None
        self._room_view_visible = asyncio.Event()
        self._room_view_visible.set()
        self.mode_picker = ft.Dropdown(value="smart", text_size=13, content_padding=10)
        self.side_picker = ft.Dropdown(value=str(BULL), text_size=13, content_padding=10)
        self.code_field = ft.TextField(max_length=8, text_size=13,
                                       capitalization=ft.TextCapitalization.CHARACTERS)
        self.number_switch = ft.Switch(value=False,
                                       on_change=self.refresh_event)
        self.language_picker = ft.Dropdown(value="ru", width=155, text_size=13,
                                            content_padding=10, on_select=self.change_language)
        self.reduce_motion_switch = ft.Switch(value=False, on_change=self.change_motion)
        self.analysis_switch = ft.Switch(value=False, on_change=self.change_analysis)
        self.view = GameView(self)
        self.root = self.view.root

    async def mount(self):
        page = self.page
        page.title = self.t("window_title")
        page.bgcolor = BACKGROUND
        page.theme_mode = ft.ThemeMode.DARK
        page.theme = ft.Theme(color_scheme_seed=ACCENT, surfaces=ft.ThemeSurfaces.TONAL,
                              font_family="Segoe UI")
        page.padding = PAGE_PADDING
        page.scroll = None
        page.horizontal_alignment = ft.CrossAxisAlignment.CENTER
        page.on_resize = self.resize
        page.on_close = self.close
        page.on_connect = self.reconnect
        page.on_disconnect = self.disconnect
        page.on_route_change = self.route_changed
        self.view.render(flush=False)
        native_mobile = not page.web and getattr(page, "platform", None) in (
            ft.PagePlatform.ANDROID, ft.PagePlatform.IOS)
        if page.web or native_mobile:
            page.on_app_lifecycle_state_change = self.lifecycle_changed
            # Measure inside the system insets, independently of the game root.
            viewport = cv.Canvas(
                content=ft.Container(self.root, alignment=ft.Alignment.TOP_CENTER),
                expand=True,
                on_resize=self.resize_viewport,
            )
            page.add(ft.SafeArea(content=viewport, expand=True) if native_mobile else viewport)
        else:
            page.add(self.root)
        if page.web:
            self.web_url = getattr(page, "url", None)
            ROOMS.guest_presence(self.identity, True)

    async def restore_client_state(self):
        self.preferences = ft.SharedPreferences()
        if self.web_url and not self.room:
            await asyncio.gather(self.restore_settings(),
                                 self.open_web_route(getattr(self.page, "route", "/"), restore=True))
        elif not self.page.web:
            await asyncio.gather(self.restore_settings(), self.restore_local_game())
        else:
            await self.restore_settings()
        self.view.sounds.preload()

    async def restore_local_game(self):
        try:
            raw = await asyncio.wait_for(self.preferences.get(GAME_KEY), 3)
            if not raw or self._game_changed:
                return
            data = json.loads(raw)
            mode = data["mode"]
            if mode not in ("local", "spectate", *BOT_LEVELS):
                raise ValueError("Invalid game mode")
            bot_side = data["bot_side"] if mode in BOT_LEVELS else None
            if mode in BOT_LEVELS and bot_side not in (BULL, BOY):
                raise ValueError("Invalid bot side")
            levels = {}
            if mode == "spectate":
                levels = {side: data["levels"][str(side)] for side in (BULL, BOY)}
                if any(level not in BOT_LEVELS for level in levels.values()):
                    raise ValueError("Invalid bot level")
            game = BugaGame()
            for move in data["moves"]:
                if not game.apply(move):
                    raise ValueError("Invalid saved move")
        except (ValueError, KeyError, TypeError, RuntimeError, TimeoutError):
            LOGGER.info("Could not restore local game", exc_info=True)
            return
        self.game, self.mode, self.bot_side = game, mode, bot_side
        self.mode_picker.value = mode
        if bot_side:
            self.side_picker.value = str(-bot_side)
        self.watch_levels, self.watch_paused = levels, mode == "spectate"
        for side, level in levels.items():
            self.view.watch_pickers[side].value = level
        self.schedule_bot(render=False)
        self.render()

    async def save_local_game(self):
        if self.page.web:
            return
        self._game_changed = True
        if not self.preferences:
            return
        async with self._game_lock:
            # Replaying moves also restores undo, repetition and draw counters.
            boards = [snapshot[0] for _, snapshot in self.game.history] + [self.game.board]
            moves = [infer_move(before, after) for before, after in zip(boards, boards[1:])]
            data = dict(mode=self.mode, bot_side=self.bot_side, levels=self.watch_levels, moves=moves)
            try:
                await asyncio.wait_for(self.preferences.set(GAME_KEY, json.dumps(data)), 3)
            except (RuntimeError, TimeoutError):
                LOGGER.warning("Could not save local game", exc_info=True)

    async def restore_settings(self):
        try:
            raw = await asyncio.wait_for(self.preferences.get(PREFERENCES_KEY), 2)
            stored = json.loads(raw) if isinstance(raw, str) else {}
        except (RuntimeError, asyncio.TimeoutError, TimeoutError, ValueError):
            LOGGER.info("Could not read local UI preferences")
            stored = {}
        if isinstance(stored, dict):
            self._settings = {key: stored[key] for key in PREFERENCE_FIELDS if key in stored} | self._settings

        if not isinstance(self._settings.get("reduce_motion"), bool):
            try:
                features = await asyncio.wait_for(ft.SemanticsService().get_accessibility_features(), 2)
                self.reduce_motion_switch.value = features.disable_animations or features.reduce_motion
            except (RuntimeError, asyncio.TimeoutError, TimeoutError, TypeError, ValueError):
                LOGGER.debug("Platform motion preference unavailable")

        # A click during restoration takes precedence over the saved value.
        if isinstance(self._settings.get("reduce_motion"), bool):
            self.reduce_motion_switch.value = self._settings["reduce_motion"]
        if isinstance(self._settings.get("analysis_enabled"), bool):
            self.analysis_switch.value = self._settings["analysis_enabled"]
        language = self._settings.get("language")
        if isinstance(language, str) and language in LANGUAGES:
            self.set_language(language)
        self.view.sounds.restore(self._settings)
        self._settings_ready = True
        self.render()
        if self._settings != stored:
            await self._save_settings()

    async def save_preference(self, key, value):
        self._settings[key] = value
        if self._settings_ready:
            await self._save_settings()

    async def _save_settings(self):
        async with self._settings_lock:
            try:
                await asyncio.wait_for(self.preferences.set(PREFERENCES_KEY, json.dumps(self._settings)), 2)
            except (RuntimeError, asyncio.TimeoutError, TimeoutError):
                LOGGER.info("Could not save local UI preferences")

    @staticmethod
    def text(value, size=14, color=INK, **kwargs):
        return ft.Text(value, size=size, color=color, **kwargs)

    def t(self, key, **values):
        return translate(self.language, key, **values)

    def side_name(self, side):
        return self.t("bulls" if side == BULL else "boys")

    async def change_language(self, e=None):
        await self.choose_language(self.language_picker.value)

    async def select_language(self, event):
        await self.choose_language(event.control.data)

    async def choose_language(self, language):
        if language not in LANGUAGES:
            return
        self.set_language(language)
        self.render()
        await self.save_preference("language", language)

    def set_language(self, language):
        self.language = self.language_picker.value = language
        # Flutter does not provide a built-in Tuvan Material locale. App
        # strings are Tuvan; framework widgets use Russian as their fallback.
        self.page.locale_configuration = ft.LocaleConfiguration(
            supported_locales=[ft.Locale("ru"), ft.Locale("en")],
            current_locale=ft.Locale("en" if self.language == "en" else "ru"))

    async def change_motion(self, event):
        self.render()
        await self.save_preference("reduce_motion", self.reduce_motion_switch.value)

    async def change_analysis(self, event):
        self.render()
        await self.save_preference("analysis_enabled", self.analysis_switch.value)

    async def toggle_analysis(self, e=None):
        if not self.analysis_available:
            return
        self.analysis_switch.value = e.control.value if e else not self.analysis_switch.value
        await self.change_analysis(e)

    async def refresh_event(self, e):
        self.render()

    async def reconnect(self, e=None):
        # A returning client may have missed the matching "show" event.
        self._room_view_visible.set()
        try:
            if self.page.web:
                ROOMS.guest_presence(self.identity, True)
            if self.room:
                ROOMS.presence(self.room.code, self.identity, True)
                self.apply_room(ROOMS.read(self.room.code, self.identity), announce=False)
                self.start_poll()
            elif self.page.web:
                if match := ROOMS.search_status(self.identity).match:
                    await self.accept_match(match, announce=False)
        except RoomError as error:
            self.room_error(error)
        await self.view.reconnect()
        if self.playing_bot:
            self.schedule_bot(render=False)
        self.render()

    async def lifecycle_changed(self, event):
        ft.context.disable_auto_update()
        if event.state in (ft.AppLifecycleState.HIDE, ft.AppLifecycleState.PAUSE, ft.AppLifecycleState.DETACH):
            self._room_view_visible.clear()
            self._background = True
            if self.thinking:
                self.cancel_bot()
            self.clear_hint()
            self.view.sounds.clear_pending()
        elif event.state in (ft.AppLifecycleState.SHOW, ft.AppLifecycleState.RESUME):
            self._room_view_visible.set()
            if self._background:
                self._background = False
                if self.playing_bot or self.watching:
                    self.schedule_bot(render=False)
                    self.render()

    async def disconnect(self, e=None):
        self._route_revision += 1
        if self.watching and not self.watch_paused:
            self.pause_watching()
        elif self.playing_bot and self.thinking:
            self.cancel_bot()
        self.view.sounds.clear_pending()
        self.clear_hint()
        self.stop_poll()
        self.match_search = None
        if self.page.web:
            ROOMS.guest_presence(self.identity, False)
        if self.room:
            try:
                ROOMS.presence(self.room.code, self.identity, False)
            except RoomError as error:
                self.room_error(error)

    def room_error(self, error):
        self.notice = error.key
        if error.key in ("error_membership", "error_room_missing"):
            self.room = None
            self.selected = None
            self.mode = "room_closed"

    def invite_url(self):
        base = os.getenv("BUGA_PUBLIC_URL") or self.web_url
        if not base or not self.room:
            return ""
        url = urlsplit(base)
        scheme = {"ws": "http", "wss": "https"}.get(url.scheme, url.scheme)
        return urlunsplit((scheme, url.netloc, url.path.rstrip("/") + "/",
                           urlencode({"room": self.room.code}), ""))

    async def copy_invite(self, e=None):
        try:
            await ft.Clipboard().set(self.invite_url())
            self.notice = "link_copied"
        except (RuntimeError, TimeoutError):
            self.notice = "copy_manually"
        self.render()

    async def route_changed(self, event):
        if self.page.web and not self.room and not self.match_search:
            await self.open_web_route(event.route)

    async def _restore_seat(self, code, revision):
        for key in await self.preferences.get_keys("buga.seat."):
            if revision != self._route_revision:
                return
            parts = key.split(".", 3)
            if len(parts) != 4 or code and code != parts[2]:
                continue
            ticket = await self.preferences.get(key)
            if revision != self._route_revision or self.room or self.match_search:
                return
            if not isinstance(ticket, str) or not ticket.isascii():
                continue
            try:
                view = ROOMS.resume(parts[2], ticket, self.identity)
            except RoomError as error:
                if error.key in ("error_membership", "error_room_missing"):
                    await self.preferences.remove(key)
                continue
            self.enter_room(view, announce=False)
            return

    async def open_web_route(self, route, restore=False):
        self._route_revision += 1
        revision = self._route_revision
        code = parse_qs(urlsplit(route or "/").query).get("room", [""])[0].upper()
        if restore and self.preferences:
            try:
                # One startup budget across all saved tickets, including stale entries.
                await asyncio.wait_for(self._restore_seat(code, revision), 3)
            except (RuntimeError, asyncio.TimeoutError, TimeoutError):
                LOGGER.info("Browser storage unavailable")
        if code and revision == self._route_revision and not self.room and not self.match_search:
            self.code_field.value = code
            try:
                self.invitation = ROOMS.preview(code)
                self.notice = ""
            except RoomError as error:
                self.invitation = None
                self.notice = error.key
            self.render()
            await self.view.open_online()

    async def remember(self, view, remove=False):
        if self.preferences:
            # Independent tabs on a shared browser can have a ticket each.
            key = f"buga.seat.{view.code}.{view.ticket[:10]}"
            try:
                if remove:
                    await asyncio.wait_for(self.preferences.remove(key), 3)
                else:
                    saved = await asyncio.wait_for(self.preferences.set(key, view.ticket), 3)
                    if saved is False:
                        raise RuntimeError("Seat ticket was not saved")
            except (RuntimeError, asyncio.TimeoutError, TimeoutError):
                if remove:
                    LOGGER.info("Could not remove the former room ticket")
                elif self.room and self.room.code == view.code and self.room.ticket == view.ticket:
                    self.notice = "storage_unavailable"
                    self.render()

    async def resize(self, e):
        if not self.has_measured_viewport and self.valid_viewport(e.width, e.height):
            self.update_viewport(e.width, e.height)

    async def resize_viewport(self, e):
        if self.valid_viewport(e.width, e.height):
            self.has_measured_viewport = True
            # The canvas is measured inside the padding. fit_layout expects
            # the whole window and subtracts the padding itself.
            self.update_viewport(e.width + 2 * PAGE_PADDING, e.height + 2 * PAGE_PADDING)

    @staticmethod
    def valid_viewport(width, height):
        # Hidden browser surfaces can report zero dimensions.
        return all(isinstance(value, (int, float)) and math.isfinite(value) and value > 0
                   for value in (width, height))

    def update_viewport(self, width, height):
        if self.viewport_size != (width, height):
            self.viewport_size = (width, height)
            self.render()

    def render(self):
        self.view.render()

    def cancel_bot(self):
        self.generation += 1
        self._bot_cancelled.set()
        self._bot_cancelled = Event()
        self.thinking = False

    def invalidate(self):
        self._route_revision += 1
        self.cancel_bot()
        self.view.sounds.clear_pending()
        self.view.board.reset()
        self.clear_hint()
        self.selected = None
        self.search_stats = None
        self.notice = ""

    async def start_game(self, e=None):
        if self.room:
            return
        self.view.dismiss_panel()
        self.invalidate()
        self.game = BugaGame()
        self.mode = self.mode_picker.value
        self.bot_side = -int(self.side_picker.value) if self.mode in BOT_LEVELS else None
        self.watch_paused = False
        self.watch_levels = ({side: picker.value for side, picker in self.view.watch_pickers.items()}
                             if self.watching else {})
        self.schedule_bot(render=False)
        self.render()
        self.view.sounds.play("sound_start")
        await self.save_local_game()

    def announce_move(self):
        side, _ = self.game.history[-1]
        if self.game.moves_without_capture == 0:
            cue = "sound_capture"
        else:
            cue = "sound_move_bulls" if side == BULL else "sound_move_boys"
        self.view.sounds.play(cue)

    def apply_local_move(self, move):
        if not self.game.apply(move):
            return False
        self._route_revision += 1
        self.clear_hint()
        self.announce_move()
        if self.game.check_winner():
            self.view.sounds.play("sound_end")
        return True

    @property
    def watching(self):
        return self.mode == "spectate"

    @property
    def playing_bot(self):
        return self.room is None and self.bot_side is not None

    @property
    def analysis_available(self):
        return self.room is None and self.mode != "room_closed"

    @property
    def hint_pending(self):
        return self._hint_request is not None

    def clear_hint(self):
        if self._hint_request is not None:
            self._hint_request.set()
        self._hint_request = self.hint_move = None

    async def request_hint(self, e=None):
        if self._background or not self.playing_bot or not self.can_play() or self.hint_pending:
            return
        if self.hint_move:
            self.clear_hint()
            self.render()
            return
        request = self._hint_request = Event()
        self.notice = ""
        self.render()
        self.page.run_task(self.find_hint, request, self.game.clone(for_search=True))

    async def find_hint(self, request, snapshot):
        try:
            async with self._bot_lock:
                if self._hint_request is not request:
                    return
                bot = SmartBot(snapshot, snapshot.current_turn, depth=6, time_limit=0.65,
                               cancelled=request.is_set)
                move = await asyncio.to_thread(bot.get_move)
        except Exception:
            LOGGER.exception("Hint search failed")
            move = None
        if self._hint_request is request:
            self._hint_request = None
            self.hint_move = move
            self.notice = "" if move else "hint_unavailable"
            self.render()

    def pause_watching(self):
        self.watch_paused = True
        self.cancel_bot()

    async def toggle_watching(self, e=None):
        if not self.watching or self.game.check_winner():
            return
        if self.watch_paused:
            self.watch_paused = False
            self.notice = ""
            self.schedule_bot(render=False)
        else:
            self.pause_watching()
        self.render()

    def can_play(self):
        if self.watching or self.mode == "room_closed" or self.thinking or self.game.check_winner():
            return False
        if self.room:
            return self.room.outcome is None and self.room.ready and self.room.side == self.game.current_turn
        return self.bot_side != self.game.current_turn

    async def on_node(self, node):
        if not self.can_play():
            return
        move = None
        if self.game.current_turn == BOY and self.game.unused_boys:
            if self.game.board[node] == EMPTY:
                move = Move("PLACE", None, node)
        elif self.selected is not None and self.game.is_valid_move(self.selected, node):
            move = Move("MOVE", self.selected, node)
        elif self.game.board[node] == self.game.current_turn:
            self.selected = None if self.selected == node else node
        else:
            self.selected = None
        if move:
            await self.play_move(move)
        else:
            self.view.update_selection()

    def select_drag_source(self, node):
        if self.selected != node and self.can_play() and self.game.get_legal_moves_for_node(node):
            self.selected = node
            self.view.update_selection()
            return True
        return False

    async def on_drag_move(self, start, end):
        if (self.can_play() and not (self.game.current_turn == BOY and self.game.unused_boys)
                and self.game.is_valid_move(start, end)):
            await self.play_move(Move("MOVE", start, end), dragged=True)

    async def play_move(self, move, *, dragged=False):
        try:
            if self.room:
                self.apply_room(ROOMS.play(self.room.code, self.identity, move, self.room.revision))
            else:
                self.apply_local_move(move)
            self.selected = None
            self.notice = ""
        except RoomError as error:
            self.notice = error.key
            dragged = False
        self.schedule_bot(render=False)
        self.view.render(dropped_move=move if dragged else None)
        if not self.room:
            await self.save_local_game()

    def schedule_bot(self, *, render=True):
        if self._background or self.room or self.thinking or self.game.check_winner():
            return
        turn = self.game.current_turn
        if self.watching:
            level = None if self.watch_paused else self.watch_levels.get(turn)
        else:
            level = self.mode if self.bot_side == turn else None
        if level is None:
            return
        self.thinking = True
        if render:
            self.render()
        self.page.run_task(self.bot_move, self.generation, self.game.clone(for_search=True), level)

    async def bot_move(self, generation, snapshot, level):
        played = False
        try:
            if self.watching:
                await asyncio.sleep(WATCH_MOVE_DELAY)
            async with self._bot_lock:
                if generation != self.generation:
                    return
                bot = (EasyBot(snapshot, snapshot.current_turn) if level == "easy" else
                       SmartBot(snapshot, snapshot.current_turn, depth=8 if level == "expert" else 6,
                                time_limit=3.0 if level == "expert" else 1.0,
                                cancelled=self._bot_cancelled.is_set))
                move = await asyncio.to_thread(bot.get_move)
            if generation != self.generation:
                return
            if move:
                played = self.apply_local_move(move)
                if played:
                    await self.save_local_game()
                if generation != self.generation:
                    return
            self.search_stats = (bot.completed_depth, bot.nodes) if isinstance(bot, SmartBot) else None
        except Exception:
            LOGGER.exception("AI search failed")
            if generation == self.generation:
                self.notice = "error_ai"
        finally:
            if generation == self.generation:
                self.thinking = False
                if self.watching:
                    if played:
                        self.schedule_bot(render=False)
                    elif not self.game.check_winner():
                        self.watch_paused = True
                        self.notice = "error_ai"
                self.render()

    async def undo(self, e=None):
        if self.room or self.mode == "room_closed" or self.watching:
            return
        self.invalidate()
        if self.bot_side is None:
            self.game.undo_last()
        else:
            self.game.undo_player_move(-self.bot_side)
        self.schedule_bot(render=False)
        self.render()
        await self.save_local_game()

    async def create_room(self, e=None):
        if not self.page.web or self.room or self.match_search:
            return
        try:
            view = ROOMS.create(self.identity, int(self.view.room_side_picker.value),
                                time_control=self.view.time_control.value)
            self.enter_room(view)
            await self.remember(view)
        except RoomError as error:
            self.notice = error.key
            self.render()

    async def join_room(self, e=None):
        if not self.page.web or self.room or self.match_search:
            return
        try:
            view = ROOMS.join(self.code_field.value or "", self.identity)
            self.view.dismiss_panel()
            self.enter_room(view)
            await self.remember(view)
        except RoomError as error:
            self.notice = error.key
            self.render()

    async def toggle_match_search(self, e=None):
        if not self.page.web or self.room:
            return
        self._route_revision += 1
        if self.match_search:
            await self.cancel_match_search()
            return
        try:
            status = ROOMS.start_search(self.identity)
        except RoomError as error:
            self.notice = error.key
            self.render()
            return
        if status.match:
            await self.accept_match(status.match)
        else:
            self.match_search = status
            self.notice = ""
            self.start_poll()
            self.render()

    async def cancel_match_search(self):
        if self.match_search is None:
            return
        try:
            status = ROOMS.cancel_search(self.identity)
        except RoomError as error:
            self.notice = error.key
            self.render()
            return
        self.match_search = None
        if status.match:
            await self.accept_match(status.match)
        else:
            self.stop_poll()
            self.render()

    async def accept_match(self, view, *, announce=True):
        self.view.dismiss_room_panel()
        self.enter_room(view, announce=announce)
        await self.remember(view)

    def enter_room(self, view, *, announce=True):
        self.match_search = None
        self.invitation = None
        self.invalidate()
        self.mode = "online"
        self.apply_room(view, announce=announce)
        self.bot_side = None
        self.render()
        if self.poll_task is None or self.poll_task.done():
            self.start_poll()

    def apply_room(self, view, *, announce=True):
        previous = self.room
        self.room, self.game = view, view.game
        self.selected = None
        self.notice = "rematch_declined" if view.rematch_declined else ""
        if previous and view.ready and (not previous.ready or previous.game_id != view.game_id):
            self.view.dismiss_room_panel()
        if not announce:
            return
        same_game = previous is not None and previous.game_id == view.game_id
        if view.ready and not view.outcome and (not same_game or not previous.ready):
            self.view.sounds.play("sound_start")
        if same_game and len(view.game.history) > len(previous.game.history):
            self.announce_move()
        if view.outcome and same_game and not previous.outcome:
            self.view.sounds.play("sound_end")

    def stop_poll(self):
        if self.poll_task:
            self.poll_task.cancel()
            self.poll_task = None

    def start_poll(self):
        self.stop_poll()
        self.poll_task = self.page.run_task(self.poll_room)

    async def poll_room(self):
        try:
            while self.room or self.match_search:
                await asyncio.sleep(0.6)
                if self.match_search:
                    try:
                        status = ROOMS.search_status(self.identity)
                    except RoomError as error:
                        if self.notice != error.key:
                            self.notice = error.key
                            self.render()
                        continue
                    if status.match:
                        await self.accept_match(status.match)
                    elif status != self.match_search:
                        self.match_search = status
                        self.view.update_match_search()
                    continue
                if not self.room:
                    break
                # The server clock keeps running. On wake read the latest revision
                # once instead of sending clock and board patches to a frozen tab.
                await self._room_view_visible.wait()
                try:
                    view = ROOMS.read_if_changed(self.room.code, self.identity, self.room.revision)
                except RoomError as error:
                    self.room_error(error)
                    self.render()
                    continue
                if view is not None:
                    self.apply_room(view)
                    self.render()
                elif self.room.ready and not self.room.outcome:
                    self.view.update_clock()
        except asyncio.CancelledError:
            pass

    async def room_action(self, event=None):
        if not self.room:
            return
        try:
            if not self.room.ready or self.room.outcome:
                await self.leave_room()
                return
            self.apply_room(ROOMS.resign(self.room.code, self.identity, self.room.game_id))
        except RoomError as error:
            self.room_error(error)
        self.render()

    async def rematch(self, event=None):
        if self.room:
            try:
                self.apply_room(ROOMS.rematch(self.room.code, self.identity, self.room.revision))
            except RoomError as error:
                self.notice = error.key
            self.render()

    def answer_rematch(self, offer, accept):
        if (not self.room or not self.room.incoming_rematch or
                offer != (self.room.game_id, self.room.revision)):
            return
        respond = ROOMS.rematch if accept else ROOMS.decline_rematch
        try:
            self.apply_room(respond(self.room.code, self.identity, self.room.revision))
        except RoomError as error:
            self.room_error(error)
        self.render()

    async def sandbox(self, event=None):
        if self.room and self.room.outcome:
            await self.leave_room(sandbox=True)
        elif self.mode == "room_closed" and not self.room:
            self.mode = "sandbox"
            self.notice = ""
            self.render()

    async def leave_room(self, e=None, *, sandbox=False):
        old = self.room
        if not old:
            return
        try:
            ROOMS.leave(old.code, self.identity, old.game_id)
        except RoomError as error:
            if error.key not in ("error_membership", "error_room_missing"):
                self.notice = error.key
                self.render()
                return
        self.stop_poll()
        self.room = None
        self.view.dismiss_panel()
        self.invalidate()
        self.mode, self.bot_side = ("sandbox" if sandbox else "local"), None
        self.game = old.game.clone() if sandbox else BugaGame()
        self.invitation = None
        self.render()
        await self.remember(old, remove=True)

    async def close(self, e=None):
        self.cancel_bot()
        await self.disconnect()

    async def show_guest_name(self, e=None):
        if self.room or self.match_search:
            return
        message = self.text("", 13, MUTED)

        async def save(event):
            try:
                guest_name = Identity.as_guest(name.value or "").name
            except AuthError as error:
                message.value = self.t(error.key)
                self.page.update()
                return
            self.identity = replace(self.identity, name=guest_name)
            self.page.pop_dialog()
            self.render()

        name = ft.TextField(label=self.t("username"), max_length=24,
                            value=self.identity.name, on_submit=save)
        self.page.show_dialog(ft.AlertDialog(
            title=self.text(self.t("player"), 24),
            content=ft.Column([name, message], tight=True, width=330),
            actions=[ft.TextButton(self.t("close"), on_click=lambda e: self.page.pop_dialog()),
                     ft.FilledButton(self.t("save_name"), on_click=save)]))

    async def show_rules(self, e=None):
        self.page.show_dialog(ft.AlertDialog(
            title=self.text(self.t("how_to_play"), 24),
            content=ft.Column([
                *[self.text(self.t(f"rule_{number}", limit=MOVES_WITHOUT_CAPTURE_LIMIT))
                  for number in range(1, 6)],
                self.text(self.t("rule_variant"), 12, MUTED),
            ], tight=True, width=420, scroll=ft.ScrollMode.AUTO),
            actions=[ft.TextButton(self.t("understood"), on_click=lambda e: self.page.pop_dialog())],
        ))
