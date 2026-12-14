"""Stable play surface, compact essentials and on-demand secondary panels.

Desktop keeps the board beside a bounded information column. A phone gets
a header, a turn/statistics strip, the board and a bottom action bar. Forms
open in dialogs or bottom sheets instead of lengthening the play screen.
"""

import math
import time

import flet as ft

from board import BoardView, INK, MUTED, ACCENT, SURFACE, BACKGROUND, LEGAL_STEP, LEGAL_CAPTURE
from bot import BOT_LEVELS, evaluate_position
from i18n import LANGUAGES
from layout import (fit_layout, BOARD_PADDING, ANALYSIS_RAIL_WIDTH, ANALYSIS_LABEL_WIDTH, ANALYSIS_RAIL_GAP,
                    MOBILE_HEADER, MOBILE_STATUS, MOBILE_ACTIONS, MOBILE_ANALYSIS)
from online import DEFAULT_TIME_CONTROL, GRACE, TIME_CONTROLS
from logic import BULL, BOY, BULLS_WIN, BOYS_WIN, MOVES_WITHOUT_CAPTURE_LIMIT
from sounds import GameSounds


def has_winning_move(game):
    """Look exactly one turn ahead on a private copy for the evaluation bar."""
    winning_result = BULLS_WIN if game.current_turn == BULL else BOYS_WIN
    preview = game.clone(for_search=True)
    for move in game.get_all_legal_moves():
        preview.apply_generated_move(move)
        if preview.check_winner() == winning_result:
            return True
        preview.undo_last()
    return False


class PlayerClocks:
    def __init__(self, compact=False):
        self.cards = []
        self.labels = []
        self.digits = []
        self.states = [None, None]
        for _ in range(2):
            label = ft.Text(size=11, max_lines=1, no_wrap=True, style=ft.TextStyle(height=1))
            digits = ft.Text(size=24 if compact else 33, font_family="Roboto Mono",
                             weight=ft.FontWeight.BOLD, style=ft.TextStyle(height=1))
            card = ft.Container(ft.Column([label, digits], spacing=1,
                                          alignment=ft.MainAxisAlignment.CENTER,
                                          horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                                expand=True, border_radius=7, alignment=ft.Alignment.CENTER)
            self.cards.append(card)
            self.labels.append(label)
            self.digits.append(digits)
        self.control = ft.Row(self.cards, spacing=5, height=42 if compact else 58,
                              expand=compact, visible=False)

    def refresh(self, app, now):
        room = app.room
        changed = False
        for i, side in enumerate((-room.side, room.side)):
            active = room.turn_started is not None and room.game.current_turn == side
            remaining = room.seconds[side] - (now - room.turn_started if active else 0)
            seconds = max(0, math.ceil(remaining))
            label = app.side_name(side)
            if side == room.side:
                label = app.t("you", side=label)
            state = (label, seconds, active, room.names[side])
            if self.states[i] == state:
                continue
            self.states[i] = state
            changed = True
            background, ink = "#30423C", "#C1CFC8"
            if active:
                background, ink = ("#A53436", "#FFFFFF") if seconds <= 10 else ("#EBF1DE", "#17271A")
            self.cards[i].bgcolor, self.cards[i].tooltip = background, room.names[side]
            self.labels[i].value, self.labels[i].color = label, ink
            self.digits[i].value, self.digits[i].color = f"{seconds // 60}:{seconds % 60:02d}", ink
        return changed


class AnalysisScale:
    def __init__(self, *, horizontal=False):
        self.horizontal = horizontal
        self.fill = ft.Container(left=0, bottom=0, bgcolor=INK)
        self.track = ft.Container(ft.Stack([self.fill]), bgcolor=ACCENT,
                                  border_radius=4, clip_behavior=ft.ClipBehavior.HARD_EDGE)
        self.value = ft.Text(size=10, weight=ft.FontWeight.BOLD, font_family="Roboto Mono", no_wrap=True)
        self.marker = ft.Container(self.value, height=MOBILE_ANALYSIS, bgcolor=BACKGROUND, border_radius=5,
                                   alignment=ft.Alignment.CENTER)
        self.control = ft.Container(ft.Stack([self.track, self.marker]), visible=False)
        if horizontal:
            self.fill.top = self.track.left = self.track.right = self.marker.top = 0
            self.track.top = self.track.bottom = 5
            self.marker.width = ANALYSIS_LABEL_WIDTH
            self.control.height = MOBILE_ANALYSIS
        else:
            self.fill.right = self.track.top = self.track.bottom = self.marker.left = self.marker.right = 0
            self.track.width = ANALYSIS_RAIL_WIDTH
            self.track.left = (ANALYSIS_LABEL_WIDTH - ANALYSIS_RAIL_WIDTH) / 2
            self.control.width = ANALYSIS_LABEL_WIDTH

    def refresh(self, length, share, number, description):
        if self.horizontal:
            self.control.width = length
            self.fill.width = length * share
            self.marker.left = max(0, min(length - self.marker.width, self.fill.width - self.marker.width / 2))
        else:
            self.control.height = length
            self.fill.height = length * share
            self.marker.top = max(0, min(length - self.marker.height, length - self.fill.height - self.marker.height / 2))
        self.value.value = number
        self.value.color = INK if share >= 0.5 else ACCENT
        self.control.tooltip = f"{description} · {number}"


class GameView:
    def __init__(self, app):
        self.app = app
        self.board = BoardView(app.on_node, app.on_drag_move, on_drag_select=app.select_drag_source)
        self.sounds = GameSounds(app)
        self.title = self.text("", 24, weight=ft.FontWeight.BOLD)
        self.subtitle = self.text("", 12, MUTED)
        self.guest_name = ft.TextButton("", on_click=app.show_guest_name, expand=True)
        self.language_label = self.text("", 13)
        self.language_shortcut = self._language_menu(
            content=ft.Row([ft.Icon(ft.Icons.LANGUAGE, size=19), self.language_label,
                            ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=16)], spacing=4, tight=True),
        )
        self.mute_button = self._sound_button()
        self.analysis_toggle = self._analysis_button()
        self.settings_button = ft.IconButton(ft.Icons.SETTINGS, on_click=self.open_settings)
        self.header_actions = ft.Row([self.guest_name, self.language_shortcut, self.mute_button,
                                      self.analysis_toggle, self.settings_button], spacing=2)
        self.header = self.card([self.title, self.subtitle, self.header_actions])
        self.status_text = self.text("", 16, weight=ft.FontWeight.BOLD, height=44,
                                      max_lines=2, expand=True)
        self.mode_tag = self.text("", 10, ACCENT)
        self.status = ft.Row([self.status_text, self.mode_tag])
        self.progress = ft.ProgressBar(color=ACCENT, bar_height=3, visible=False)
        self.notice = self.text("", 12, LEGAL_STEP, visible=False, max_lines=2)
        self.undo = ft.OutlinedButton("", on_click=app.undo, expand=True)
        self.watch_toggle = ft.OutlinedButton("", on_click=app.toggle_watching, expand=True, visible=False)
        self.new_game = ft.FilledButton("", on_click=self.open_new_game, expand=True, height=44)
        self.online_button = ft.OutlinedButton("", on_click=self.open_online, expand=True, height=44)
        self.footer = ft.Row([self.new_game, self.online_button], spacing=8)
        self.legend_labels = [self.text("", 11, MUTED), self.text("", 11, MUTED)]
        self.legend = ft.Row([ft.Row([
            ft.Container(width=9, height=9, bgcolor=color, border_radius=5), label], spacing=5)
            for label, color in zip(self.legend_labels, (LEGAL_STEP, LEGAL_CAPTURE))], spacing=16)
        self.desktop_clocks = PlayerClocks()
        self.analysis_scale = AnalysisScale()
        self.mobile_scale = AnalysisScale(horizontal=True)
        self._evaluated_position = None
        self._win_in_one = False
        self.hint_button = ft.OutlinedButton("", icon=ft.Icons.LIGHTBULB_OUTLINE, on_click=app.request_hint)
        self.game_card = self.card([self.status, self.desktop_clocks.control, ft.Container(self.progress, height=3),
                                    self.notice, self.hint_button, self.footer, self.legend])
        self.stats_label = self.text("", 11, MUTED)
        self.reserve, self.captured = self.text("", 16), self.text("", 16, ACCENT)
        self.quiet, self.search = self.text("", 12, MUTED), self.text("", 12, MUTED, visible=False)
        self.stats_card = self.card([self.stats_label, ft.Row([self.reserve, self.captured], wrap=True),
                                     self.quiet, self.search])
        self.hint = self.text("", 13, MUTED, height=40, max_lines=3)
        self.rules = ft.TextButton("", on_click=app.show_rules, expand=True)
        self.help_card = self.card([self.hint, ft.Row([self.undo, self.watch_toggle, self.rules])])
        self.sidebar_column = ft.Column([self.header, self.game_card, self.stats_card, self.help_card], spacing=10)
        self.sidebar = ft.Container(self.sidebar_column)

        # Secondary controls remain in memory and are mounted only in a panel.
        self.start = ft.FilledButton("", on_click=app.start_game)
        app.mode_picker.on_select = self.change_game_setup
        app.mode_picker.expanded_insets = app.side_picker.expanded_insets = 0
        self.watch_pickers = {side: ft.Dropdown(value="smart", text_size=13, content_padding=10, expanded_insets=0)
                              for side in (BULL, BOY)}
        self.watch_options = ft.Column(list(self.watch_pickers.values()), spacing=8, visible=False,
                                       horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.settings_card = self.card([app.mode_picker, app.side_picker, self.watch_options, self.start])
        self.settings_card.content.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
        self.find_match = ft.FilledButton("", on_click=app.toggle_match_search)
        self.match_status = self.text("", 14)
        self.match_counts = self.text("", 13, MUTED)
        self.match_details = ft.Column([self.match_status, self.match_counts], spacing=4, visible=False)
        self.play_friend_label = self.text("", 13, MUTED)
        self.create = ft.OutlinedButton("", on_click=app.create_room)
        self.time_control = ft.Dropdown(value=DEFAULT_TIME_CONTROL, width=160, text_size=13,
                                        options=[ft.DropdownOption(control) for control in TIME_CONTROLS])
        self.room_side_picker = ft.Dropdown(value=str(BULL), width=160, text_size=13)
        self.join = ft.FilledButton("", on_click=app.join_room)
        app.code_field.expand = True
        self.online_hint = self.text("", 12, MUTED)
        self.private_room_form = ft.Column([self.play_friend_label,
                                           ft.Row([self.room_side_picker, self.time_control, self.create], wrap=True),
                                           ft.Row([app.code_field, self.join]), self.online_hint], spacing=8)
        self.online_card = self.card([self.find_match, self.match_details, self.private_room_form])
        self.invite = ft.TextField(read_only=True)
        self.link = ft.TextField(read_only=True)
        self.copy_link = ft.TextButton("", on_click=app.copy_invite)
        self.rematch = ft.OutlinedButton("", on_click=app.rematch)
        self.sandbox = ft.FilledButton("", on_click=app.sandbox)
        self.your_side = self.text("", 16)
        self.seats = {side: self.text("", 13, MUTED) for side in (BULL, BOY)}
        self.leave = ft.OutlinedButton("", on_click=app.room_action)
        self.leave_hint = self.text("", 12, MUTED)
        self.room_card = self.card([self.invite, self.link, self.copy_link, self.your_side,
                                    *self.seats.values(), self.sandbox, self.rematch, self.leave, self.leave_hint], visible=False)
        self.online_panel = ft.Column([self.online_card, self.room_card], spacing=0)
        self.draft = self.text("", 11, LEGAL_STEP, visible=False)
        self.settings_info = ft.TextButton("", icon=ft.Icons.INFO_OUTLINE, on_click=self.open_information)
        self.settings_rules = ft.TextButton("", icon=ft.Icons.MENU_BOOK, on_click=app.show_rules)
        self.preferences = self.card([app.language_picker, self.draft, self.sounds.enabled,
                                     app.reduce_motion_switch, app.analysis_switch, app.number_switch,
                                     self.settings_info, self.settings_rules])
        self.detail_stats = self.text("", 15)
        self.detail_hint = self.text("", 13, MUTED)
        self.information = self.card([self.detail_stats, self.detail_hint])

        # Mobile controls have fixed heights; variable labels cannot move the board.
        self.mobile_title = self.text("", 15, weight=ft.FontWeight.BOLD, expand=True, max_lines=2)
        self.landscape_title = self.text("", 15, weight=ft.FontWeight.BOLD)
        self.mobile_guest = ft.IconButton(ft.Icons.PERSON_OUTLINE, width=44, on_click=app.show_guest_name)
        self.mobile_language = self._language_menu(icon=ft.Icons.LANGUAGE, width=44)
        self.mobile_analysis_toggle = self._analysis_button()
        self.mobile_analysis_toggle.width = 80
        self.mobile_settings = ft.IconButton(ft.Icons.SETTINGS, width=44, on_click=self.open_settings)
        self.mobile_clocks = PlayerClocks(compact=True)
        self.mobile_header = ft.Row([self.mobile_title, self.mobile_clocks.control, self.mobile_guest,
                                     self.mobile_language, self.mobile_analysis_toggle, self.mobile_settings],
                                    height=MOBILE_HEADER, spacing=0)
        self.mobile_turn = self.text("", 12, weight=ft.FontWeight.BOLD, expand=True, max_lines=2)
        self.mobile_counts = self.text("", 11, MUTED, max_lines=2, no_wrap=True, text_align=ft.TextAlign.RIGHT)
        self.mobile_hint_button = ft.FilledTonalButton("", icon=ft.Icons.LIGHTBULB_OUTLINE, height=44,
            style=ft.ButtonStyle(icon_size=16, padding=ft.Padding.symmetric(horizontal=8),
                                 text_style=ft.TextStyle(size=12)), on_click=app.request_hint, visible=False)
        self.mobile_progress = ft.ProgressBar(color=ACCENT, bar_height=3, visible=False)
        self.mobile_status = ft.Column([
            ft.Row([self.mobile_turn, self.mobile_counts], height=MOBILE_STATUS - 3, spacing=6),
            ft.Container(self.mobile_progress, height=3),
        ], height=MOBILE_STATUS, spacing=0, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.mobile_undo = ft.IconButton(ft.Icons.UNDO, on_click=app.undo, width=44, height=44)
        self.mobile_watch_toggle = ft.IconButton(ft.Icons.PAUSE, on_click=app.toggle_watching,
                                                 width=44, height=44, visible=False)
        mobile_play_style = ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=5),
                                           text_style=ft.TextStyle(size=12))
        self.mobile_new = ft.FilledButton("", on_click=self.open_new_game, expand=True, height=44,
                                          style=mobile_play_style)
        self.mobile_online = ft.OutlinedButton("", on_click=self.open_online, expand=True, height=44,
                                               style=mobile_play_style)
        self.mobile_mute = self._sound_button()
        self.mobile_actions = ft.Row([self.mobile_undo, self.mobile_watch_toggle, self.mobile_new,
                                      self.mobile_online, self.mobile_mute], height=MOBILE_ACTIONS, spacing=4)
        self.board_card = ft.Container(self.board.surface, padding=BOARD_PADDING,
                                        bgcolor=SURFACE, border_radius=18)
        self.analysis_slot = ft.Container(self.analysis_scale.control, width=ANALYSIS_LABEL_WIDTH, visible=False)
        self.board_group = ft.Row([self.analysis_slot, self.board_card], spacing=ANALYSIS_RAIL_GAP, tight=True,
                                  vertical_alignment=ft.CrossAxisAlignment.CENTER)
        self.mobile_scale_slot = ft.Container(self.mobile_scale.control, height=MOBILE_ANALYSIS)
        self.hint_corner = ft.Container(right=3, top=3)
        self.mobile_board_stack = ft.Stack([self.board_card, self.hint_corner])
        self.mobile_board = ft.Column([self.mobile_scale_slot, self.mobile_board_stack], tight=True, spacing=2,
                                      horizontal_alignment=ft.CrossAxisAlignment.CENTER)
        self.mobile_board_holder = ft.Container(self.mobile_board, expand=True, alignment=ft.Alignment.CENTER)
        self.landscape_hint = ft.Container()
        self.mobile_side = ft.Container(ft.Column([
            self.landscape_title, self.mobile_header, self.mobile_status,
            self.landscape_hint, ft.Container(expand=True), self.mobile_actions], spacing=4))
        self.body_slot = ft.Container()
        self.root = ft.Container(self.body_slot)
        self.body, self.compact, self.layout = None, None, None
        self._body_mode = None
        self._language = None
        self._panel = self._panel_key = self._panel_title = self._panel_close = None
        self._panel_notice = None
        self._pending_panel = None
        self._offer_dialog = self._offer_key = None

    @staticmethod
    def text(value, size=14, color=INK, **kwargs):
        return ft.Text(value, size=size, color=color, **kwargs)

    @staticmethod
    def card(controls, **kwargs):
        return ft.Container(ft.Column(controls, spacing=8), bgcolor=SURFACE,
                            border_radius=18, padding=14, **kwargs)

    def _language_menu(self, **kwargs):
        return ft.PopupMenuButton(
            height=44, menu_position=ft.PopupMenuPosition.UNDER,
            items=[ft.PopupMenuItem(content=name, data=code, on_click=self.app.select_language)
                   for code, name in LANGUAGES.items()],
            **kwargs,
        )

    def _sound_button(self):
        return ft.IconButton(width=44, height=44, on_click=self.sounds.toggle_shortcut,
                             enable_feedback=False)

    def _analysis_button(self):
        return ft.Switch(value=False, label_text_style=ft.TextStyle(size=12),
                         on_change=self.app.toggle_analysis)

    def update_sound_shortcuts(self):
        enabled = self.sounds.enabled.value
        for button in (self.mute_button, self.mobile_mute):
            button.icon = ft.Icons.VOLUME_UP if enabled else ft.Icons.VOLUME_OFF
            button.tooltip = self.app.t("mute_sound" if enabled else "unmute_sound")

    def _localize(self):
        a, t = self.app, self.app.t
        if self._language == a.language:
            return
        for control, key in ((self.title, "title"), (self.mobile_title, "title"), (self.landscape_title, "title"),
                             (self.subtitle, "subtitle"), (self.draft, "draft"),
                             (self.play_friend_label, "play_friend"),
                             (self.leave_hint, "leave_hint"),
                             (self.stats_label, "statistics")):
            control.value = t(key)
        for control, key in ((self.undo, "undo"), (self.start, "start"),
                             (self.create, "create_room"), (self.join, "join"),
                             (self.leave, "leave"), (self.rules, "rules"), (self.settings_rules, "rules"),
                             (self.settings_info, "statistics")):
            control.content = t(key)
        for control, key in ((a.mode_picker, "mode"), (a.side_picker, "your_side"),
                             (self.room_side_picker, "your_side"),
                             (a.code_field, "room_code"), (a.number_switch, "node_numbers"),
                             (a.reduce_motion_switch, "reduce_motion"),
                             (a.analysis_switch, "analysis_scale"),
                             (self.time_control, "time_control"), (self.sounds.enabled, "sound_enabled"),
                             (self.invite, "invite_code")):
            control.label = t(key)
        for control, key in ((self.settings_button, "settings"), (self.mobile_settings, "settings"),
                             (self.mobile_undo, "undo"), (self.mobile_online, "online_action")):
            control.tooltip = t(key)
        a.mode_picker.options = [ft.DropdownOption(mode, t(f"mode_{mode}"))
                                 for mode in ("local", *BOT_LEVELS, "spectate")]
        for picker in (a.side_picker, self.room_side_picker):
            picker.options = [ft.DropdownOption(str(side), a.side_name(side)) for side in (BULL, BOY)]
        for side, picker in self.watch_pickers.items():
            picker.label = a.side_name(side)
            picker.options = [ft.DropdownOption(level, t(f"level_{level}")) for level in BOT_LEVELS]
        a.language_picker.options = [ft.DropdownOption(code, name) for code, name in LANGUAGES.items()]
        language_label = t("language") if a.language == "en" else f'{t("language")} / Language'
        a.language_picker.label = language_label
        self.language_label.value = LANGUAGES[a.language]
        for menu in (self.language_shortcut, self.mobile_language):
            menu.tooltip = language_label
            for item in menu.items:
                item.checked = item.data == a.language
        self.legend_labels[0].value, self.legend_labels[1].value = t("legal_step"), t("legal_capture")
        self.draft.visible = a.language == "tyv"
        self._language = a.language

    def _update_board(self, dropped_move=None):
        a = self.app
        legal = a.game.get_legal_moves_for_node(a.selected) if a.selected else []
        placing = a.game.current_turn == BOY and a.game.unused_boys > 0
        position = (a.generation, a.room.revision if a.room else len(a.game.history))
        outcome = a.room.outcome if a.room else None
        self.board.update(a.game, a.selected, legal, width=self.layout.board_width,
                          height=self.layout.board_height,
                          finished=outcome is not None, winner=outcome.winner if outcome else None,
                          dropped_move=dropped_move,
                          landscape=self.layout.landscape, show_numbers=a.number_switch.value,
                          language=a.language, animations=not a.reduce_motion_switch.value,
                          drag_enabled=a.can_play() and not placing, drag_position=position, hint=a.hint_move)

    def update_selection(self):
        ft.context.disable_auto_update()
        self._update_board()
        # The web client can hold an outdated Stack after scoped node updates.
        # A page diff keeps additions, removals and the selected outline together.
        self.app.page.update()

    def dismiss_panel(self):
        self._pending_panel = None
        if self._panel and self._panel.open:
            # Close our panel, even if a rules dialog is above it.
            self._panel.open = False
            self.app.page.update(self._panel)

    def dismiss_room_panel(self):
        room_keys = ("room", "online_action")
        if self._pending_panel and self._pending_panel[0] in room_keys:
            self._pending_panel = None
        if self._panel_key in room_keys and self._panel and self._panel.open:
            self.dismiss_panel()

    async def _panel_dismissed(self, event):
        # Flet has now unmounted the previous dialog and its controls. Reusing
        # those controls before this acknowledgement lets its late unmount
        # remove event handlers belonging to the newly opened panel.
        if event.control is not self._panel:
            return
        self._panel = None
        pending, self._pending_panel = self._pending_panel, None
        if self._panel_key == "online_action" and self.app.match_search:
            await self.app.cancel_match_search()
            if self.app.room:
                return
        if pending:
            self._show_panel(*pending)

    async def reconnect(self):
        if self._panel is not None and not self._panel.open:
            # A refreshed client cannot acknowledge an old closing animation.
            # Finish Flet's wrapped dismissal before reusing the form controls.
            panel = self._panel
            await panel.on_dismiss(ft.ControlEvent(control=panel, name="dismiss", data=None))

    async def open_new_game(self, e=None):
        if self.app.mode == "room_closed" or self.app.room and self.app.room.outcome:
            await self.app.sandbox()
        elif not self.app.room:
            if self.app.mode_picker.value == "local":
                self.app.mode_picker.value = "smart"
            await self.change_game_setup()
            self._show_panel("new_game", self.settings_card, 305)

    async def change_game_setup(self, e=None):
        watching = self.app.mode_picker.value == "spectate"
        self.app.side_picker.visible = self.app.mode_picker.value in BOT_LEVELS
        self.watch_options.visible = watching

    async def open_online(self, e=None):
        self._show_panel("room" if self.app.room else "online_action", self.online_panel, 365)

    async def open_settings(self, e=None):
        self._show_panel("settings", self.preferences, 325)

    async def open_information(self, e=None):
        self._show_panel("statistics", self.information, 300)

    def _show_panel(self, key, content, desired_height):
        if self._panel is not None:
            if self._panel.open and self._panel_key == key:
                return
            self.dismiss_panel()
            self._pending_panel = (key, content, desired_height)
            return
        page, t = self.app.page, self.app.t
        self._panel_key = key
        self._panel_title = self.text(t(key), 20, weight=ft.FontWeight.BOLD)
        self._panel_close = ft.TextButton(t("close"), on_click=lambda e: self.dismiss_panel())
        self._panel_notice = self.text(t(self.app.notice) if self.app.notice else "", 13, LEGAL_STEP,
                                       visible=bool(self.app.notice))
        panel_content = ft.Column([content, self._panel_notice], spacing=8,
                                  horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        height = min(desired_height, self.layout.main_height * 0.7)
        if self.layout.compact:
            panel_body = ft.Container(ft.Column([
                ft.Row([self._panel_title, self._panel_close], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Container(ft.Column([panel_content], scroll=ft.ScrollMode.AUTO,
                                       horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                             height=height, expand_loose=True, expand=True),
            ], tight=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                padding=16, width=self.layout.content_width)
            safe_body = ft.SafeArea(content=panel_body, avoid_intrusions_top=False)
            self._panel = ft.BottomSheet(safe_body, scrollable=True, show_drag_handle=True,
                                         use_safe_area=True, bgcolor=SURFACE, on_dismiss=self._panel_dismissed)
        else:
            self._panel = ft.AlertDialog(title=self._panel_title,
                content=ft.Column([panel_content], width=440, height=height, scroll=ft.ScrollMode.AUTO,
                                  horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                actions=[self._panel_close], bgcolor=SURFACE, on_dismiss=self._panel_dismissed)
        page.show_dialog(self._panel)

    def sync_rematch_dialog(self):
        a = self.app
        room = a.room
        key = (room.game_id, room.revision) if room and room.incoming_rematch else None
        if self._offer_dialog and self._offer_key != key:
            self._offer_dialog.open = False
            a.page.update(self._offer_dialog)
            self._offer_dialog = self._offer_key = None
        if key is None:
            return
        title = a.t("rematch_title")
        body = a.t("rematch_offer", name=room.names[-room.side], side=a.side_name(-room.side))
        if self._offer_dialog:
            dialog = self._offer_dialog
            dialog.title.value, dialog.content.value = title, body
            dialog.actions[0].content, dialog.actions[1].content = a.t("decline"), a.t("accept")
            return

        async def accept(e):
            a.answer_rematch(key, True)

        async def decline(e):
            a.answer_rematch(key, False)

        async def dismissed(e):
            if self._offer_dialog is e.control:
                self._offer_dialog = self._offer_key = None
                a.answer_rematch(key, False)

        self._offer_key = key
        self._offer_dialog = ft.AlertDialog(
            modal=True, title=self.text(title, 22), content=self.text(body, 16),
            actions=[ft.TextButton(a.t("decline"), on_click=decline),
                     ft.FilledButton(a.t("accept"), on_click=accept)], on_dismiss=dismissed)
        a.page.show_dialog(self._offer_dialog)

    def _reconnect_status(self, now):
        room = self.app.room
        if room.offline and not room.outcome:
            remaining = max(0, math.ceil(min(room.offline.values()) + GRACE - now))
            return self.app.t("reconnecting", seconds=remaining)
        return ""

    def update_clock(self):
        a = self.app
        now = time.monotonic()
        clocks = self.mobile_clocks if self.layout.compact else self.desktop_clocks
        waiting = self._reconnect_status(now)
        status = self.mobile_turn if self.layout.compact else self.status_text
        changed = []
        if clocks.refresh(a, now):
            changed.append(clocks.control)
        if waiting and status.value != waiting:
            status.value = waiting
            changed.append(status)
        if changed:
            a.page.update(*changed)

    def _render_match_search(self):
        a, t = self.app, self.app.t
        search = a.match_search
        self.find_match.visible = a.page.web
        self.find_match.content = a.t("cancel_search" if search else "find_match")
        self.match_details.visible = search is not None
        self.private_room_form.visible = search is None
        if search:
            self.match_status.value = t("searching_match", control=DEFAULT_TIME_CONTROL)
            self.match_counts.value = "\n".join((t("online_guests", count=search.guests),
                                                t("online_searching", count=search.searching)))

    def update_match_search(self):
        self._render_match_search()
        if self._panel and self._panel.open and self._panel_key == "online_action":
            self.app.page.update(self.match_details)

    def _update_analysis(self, available, show_scale, result):
        a, t = self.app, self.app.t
        a.analysis_switch.visible = available
        self.analysis_slot.visible = available
        self.analysis_slot.height = self.board.control.height
        for toggle in (self.analysis_toggle, self.mobile_analysis_toggle):
            toggle.visible = available
            toggle.label = t("analysis_shortcut")
            toggle.value = show_scale
            toggle.tooltip = t("analysis_hide" if show_scale else "analysis_show")
        hint_label = t("hint_busy" if a.hint_pending else "hint_hide" if a.hint_move else "hint_request")
        self.hint_button.content = hint_label
        self.mobile_hint_button.content = t("hint_short")
        self.mobile_hint_button.icon = ft.Icons.LIGHTBULB if a.hint_move else ft.Icons.LIGHTBULB_OUTLINE
        for button in (self.hint_button, self.mobile_hint_button):
            button.visible = a.playing_bot
            button.disabled = a.hint_pending or not a.playing_bot or not a.can_play()
            button.tooltip = t("hint_destination", node=a.hint_move.end) if a.hint_move else hint_label
        self.mobile_hint_button.visible = a.playing_bot and not result
        self.analysis_scale.control.visible = show_scale and not self.layout.compact
        self.mobile_scale_slot.visible = available
        self.mobile_scale.control.visible = show_scale and self.layout.compact
        if show_scale:
            side = a.game.current_turn
            position = a.game.position_key()
            if not result and position != self._evaluated_position:
                self._win_in_one = has_winning_move(a.game)
                self._evaluated_position = position
            if result:
                share, number = {BULLS_WIN: (1.0, "+∞"), BOYS_WIN: (0.0, "−∞")}.get(result, (0.5, "0.0"))
            elif self._win_in_one:
                share, number = (0.96 if side == BULL else 0.04), "#1"
            else:
                score = evaluate_position(a.game)
                share = 0.5 + 0.5 * score / (abs(score) + 600)
                rounded = round(score / 100, 1)
                number = f"{rounded:+.1f}" if rounded else "0.0"
            description = (t("analysis_win_in_one", side=a.side_name(side)) if not result and self._win_in_one else
                           t("analysis_even") if number == "0.0" else
                           t("analysis_advantage", side=a.side_name(BULL if share > 0.5 else BOY)))
            if self.layout.compact:
                self.mobile_scale.refresh(self.board.control.width, share, number, description)
            else:
                self.analysis_scale.refresh(self.board.control.height, share, number, description)

    def render(self, *, flush=True, dropped_move=None):
        ft.context.disable_auto_update()
        a, t, page = self.app, self.app.t, self.app.page
        page.title = t("window_title")
        width, height = a.viewport_size or (page.width or 1000, page.height or 800)
        analysis_available = a.analysis_available
        show_scale = a.analysis_switch.value and analysis_available
        self.layout = layout = fit_layout(width, height, analysis_slot=analysis_available)
        self.root.width, self.root.height = layout.content_width, layout.main_height
        self.body_slot.height = layout.main_height
        self.board_card.width = layout.board_width + 2 * BOARD_PADDING
        self.sidebar.width, self.sidebar.height = layout.sidebar_width, layout.main_height
        self.mobile_side.width, self.mobile_side.height = layout.sidebar_width, layout.main_height
        self._localize()
        self.update_sound_shortcuts()
        self._update_board(dropped_move)
        result = a.game.check_winner()
        self._update_analysis(analysis_available, show_scale, result)
        if a.room and a.room.outcome:
            outcome = a.room.outcome
            if outcome.reason in a.RESULT_KEYS:
                status = t(a.RESULT_KEYS[outcome.reason], limit=MOVES_WITHOUT_CAPTURE_LIMIT)
            elif outcome.winner is None:
                status = t("abandoned")
            else:
                status = t(outcome.reason, side=a.side_name(outcome.winner))
        elif result:
            status = t(a.RESULT_KEYS[result], limit=MOVES_WITHOUT_CAPTURE_LIMIT)
        elif a.room and not a.room.ready:
            status = t("waiting")
        elif a.watching:
            level = a.watch_levels[a.game.current_turn]
            status = (t("watch_paused") if a.watch_paused else
                      t("watch_turn", side=a.side_name(a.game.current_turn), level=t(f"level_{level}")))
        elif a.thinking:
            status = t("thinking")
        else:
            status = t("turn", side=a.side_name(a.game.current_turn))
        if a.mode == "sandbox" and not a.room:
            status = t("sandbox") + " · " + status
        timed = bool(a.room and a.room.ready)
        clocks = self.mobile_clocks if layout.compact else self.desktop_clocks
        self.mobile_clocks.control.visible = self.desktop_clocks.control.visible = timed
        self.mobile_guest.visible = not timed
        self.mobile_title.visible = not timed and not layout.landscape
        self.landscape_title.visible = not timed
        header_width = layout.sidebar_width if layout.landscape else layout.content_width
        self.mobile_language.visible = header_width >= (400 if timed else 344)
        self.new_game.visible = not timed or bool(a.room.outcome)
        self.legend.visible = not timed
        if timed:
            now = time.monotonic()
            clocks.refresh(a, now)
            status = self._reconnect_status(now) or status
        self.status_text.value = status
        self.mobile_turn.value = t(a.notice) if a.notice else status
        self.mobile_turn.tooltip = self.mobile_turn.value if len(self.mobile_turn.value) > 40 else None
        if a.watching:
            self.mode_tag.value = t("mode_spectate")
        else:
            self.mode_tag.value = t("online" if a.room or a.mode == "room_closed" else
                                    "sandbox" if a.mode == "sandbox" else "local" if a.mode == "local" else "against_ai")
        thinking = a.thinking and not result and not a.room
        for progress in (self.progress, self.mobile_progress):
            progress.visible = thinking
            progress.value = None if thinking and not a.reduce_motion_switch.value else 1
        self.notice.visible, self.notice.value = bool(a.notice), t(a.notice) if a.notice else ""
        self.undo.disabled = self.mobile_undo.disabled = bool(a.room) or a.mode == "room_closed" or not a.game.history
        self.undo.visible = self.mobile_undo.visible = not a.watching
        self.watch_toggle.visible = self.mobile_watch_toggle.visible = a.watching and not result
        self.watch_toggle.content = self.mobile_watch_toggle.tooltip = t("watch_resume" if a.watch_paused else "watch_pause")
        self.mobile_watch_toggle.icon = ft.Icons.PLAY_ARROW if a.watch_paused else ft.Icons.PAUSE
        finished = bool(a.room and a.room.outcome)
        self.new_game.disabled = self.mobile_new.disabled = bool(a.room and not finished)
        self.new_game.content = self.mobile_new.content = t("sandbox" if finished or a.mode == "room_closed" else "play_ai")
        self.start.width = layout.sidebar_width
        self._render_match_search()
        self.create.disabled = self.join.disabled = not page.web
        self.time_control.disabled = not page.web
        self.online_hint.value = t("guests_online" if page.web else "web_only")
        if a.invitation and not a.room:
            host, side, control = a.invitation
            self.online_hint.value = t("invited", host=host, side=a.side_name(side), control=control)
        self.online_card.visible, self.room_card.visible = a.room is None, a.room is not None
        self.online_button.content = self.mobile_online.content = t("room" if a.room else "play_online")
        self.mobile_online.tooltip = self.mobile_online.content
        self.guest_name.content = f"{a.identity.name} · {t('guest')}"
        self.guest_name.disabled = self.mobile_guest.disabled = bool(a.room or a.match_search)
        self.mobile_guest.tooltip = self.guest_name.content
        if a.room:
            self.invite.value = a.room.code
            self.link.label = t("invite_link")
            self.link.value = a.invite_url()
            self.copy_link.content = t("copy_link")
            self.copy_link.visible = self.link.visible = bool(self.link.value) and not a.room.ready
            self.sandbox.visible = self.rematch.visible = finished
            self.sandbox.content = t("continue_sandbox")
            self.rematch.content = t("rematch_wait" if a.room.voted else "rematch")
            self.rematch.disabled = a.room.voted or not a.room.can_rematch or bool(a.room.offline)
            self.leave.content = t("resign" if a.room.ready and not finished else "leave")
            self.leave_hint.value = t("clock_info", control=a.room.time_control, seconds=GRACE)
            self.leave_hint.visible = not finished
            self.your_side.value = t("you", side=a.side_name(a.room.side))
            for side, label in self.seats.items():
                label.value = t("seat", side=a.side_name(side), name=a.room.names.get(side, t("waiting_name")))
        remaining = sum(p == BOY for p in a.game.board.values()) + a.game.unused_boys
        self.reserve.value, self.captured.value = t("reserve", count=a.game.unused_boys), t("captured", count=24 - remaining)
        self.quiet.value = t("quiet", count=a.game.moves_without_capture, limit=MOVES_WITHOUT_CAPTURE_LIMIT)
        self.mobile_counts.value = "\n".join((t("reserve_short", count=a.game.unused_boys),
                                              t("captured_short", count=24 - remaining)))
        self.search.visible = bool(a.search_stats)
        if a.search_stats:
            self.search.value = t("search", depth=a.search_stats[0], nodes=a.search_stats[1])
        if a.watching:
            hint = t("watch_levels_info", bulls=t(f"level_{a.watch_levels[BULL]}"),
                     boys=t(f"level_{a.watch_levels[BOY]}"))
        else:
            hint = t("hint_over" if result else "hint_place" if
                     a.game.current_turn == BOY and a.game.unused_boys else "hint_move")
        self.hint.value = self.detail_hint.value = hint
        self.detail_stats.value = "\n".join([self.reserve.value, self.captured.value, self.quiet.value,
                                            self.search.value if a.search_stats else "", self.notice.value]).strip()
        # Reduce secondary decoration in unusually short desktop windows.
        self.subtitle.visible = self.hint.visible = height >= 620
        body_mode = (layout.compact, layout.landscape)
        if self._body_mode != body_mode:
            self._body_mode = body_mode
            self.compact = layout.compact
            self.hint_corner.content = self.mobile_hint_button if layout.compact and not layout.landscape else None
            self.landscape_hint.content = self.mobile_hint_button if layout.landscape else None
            self.body = (ft.Row([self.mobile_board, self.mobile_side], spacing=16,
                               vertical_alignment=ft.CrossAxisAlignment.CENTER) if layout.landscape else
                         ft.Column([self.mobile_header, self.mobile_status,
                                    self.mobile_board_holder, self.mobile_actions],
                                   spacing=4, height=layout.main_height,
                                   horizontal_alignment=ft.CrossAxisAlignment.CENTER) if layout.compact else
                         ft.Row([self.board_group, self.sidebar], spacing=16,
                                vertical_alignment=ft.CrossAxisAlignment.START))
            self.body_slot.content = self.body
        self.body.height = layout.main_height if layout.compact else None
        if self._panel and self._panel.open:
            if self._panel_key in ("room", "online_action"):
                self._panel_key = "room" if a.room else "online_action"
            self._panel_title.value = t(self._panel_key)
            self._panel_close.content = t("close")
            self._panel_notice.visible = bool(a.notice)
            self._panel_notice.value = t(a.notice) if a.notice else ""
        if flush:
            self.sync_rematch_dialog()
            # Send the board, turn status and open room panel in one patch.
            # Separate patches for piece controls can leave Flutter's stack stale.
            page.update()
