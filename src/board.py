"""Persistent board. Only changed properties are sent to the Flet client.

All 26 piece slots stay mounted, including reserve and captured boys. This
lets Flutter animate insertion/removal locally without a timed second patch.
"""

from collections.abc import Callable
from math import hypot

import flet as ft
import flet.canvas as cv

from i18n import translate
from logic import BugaGame, BULL, BOY, EMPTY, BULLS_WIN, BOYS_WIN, Move, infer_move
from topology import NODE_COORDS, BOARD_NEIGHBORS, CAPTURE_PATHS

BOARD_WIDTH, BOARD_HEIGHT = 360, 620
LANDSCAPE_COORDS = {node: (BOARD_HEIGHT - y, x) for node, (x, y) in NODE_COORDS.items()}
INK, MUTED, ACCENT = "#EEE9DC", "#91A69E", "#89D5BB"
SURFACE, BACKGROUND = "#172E28", "#10221D"
LEGAL_STEP, LEGAL_CAPTURE, SELECTED = "#FFD166", "#FF8F75", "#FFFFFF"
LAST_MOVE_COLOR = "#8D819F"
FINAL_MOVE_COLOR = "#B8A7CB"
TRAPPED_BULL, WINNING_BULL, BLOCKING_BOY = "#F39186", "#F2D992", "#B6DE74"
HINT_COLOR = "#7CBFFF"
MOVE_DURATION = 280
MOVE_ANIMATION = ft.Animation(MOVE_DURATION, ft.AnimationCurve.EASE_OUT_CUBIC)
APPEAR_ANIMATION = ft.Animation(220, ft.AnimationCurve.EASE_OUT_CUBIC)
INSTANT = ft.Animation(0)
PIECE_DRAG_GROUP = "board-pieces"


class BoardView:
    def __init__(self, on_node: Callable | None = None, on_move: Callable | None = None,
                 *, on_drag_select: Callable[[int], bool] | None = None):
        self.on_node = on_node
        self.on_move = on_move
        self.on_drag_select = on_drag_select
        self._draggables = {}
        self._hidden_sources = set()
        self._drag_origins = {}
        self._selected_on_press = None
        self._drag_position = None
        self._handlers = {n: self._handler(n) for n in NODE_COORDS}
        self.grid = cv.Points(point_mode=cv.PointMode.LINES, paint=ft.Paint(color="#526C5A", stroke_width=1.3))
        self.lines = cv.Canvas([self.grid])
        self.move_trace = cv.Canvas([])
        self.hint_trace = cv.Canvas([])
        self.nodes, self.numbers = {}, {}
        self._node_discs, self._node_marks, self._piece_marks, self._piece_discs = {}, {}, {}, {}
        for node in NODE_COORDS:
            mark = self._node_marks[node] = ft.Text("·", weight=ft.FontWeight.BOLD)
            disc = self._node_discs[node] = ft.Container(content=mark, alignment=ft.Alignment.CENTER)
            self.nodes[node] = ft.Container(key=f"node-{node}", content=disc, bgcolor=ft.Colors.TRANSPARENT,
                                            alignment=ft.Alignment.CENTER)
            self.numbers[node] = ft.Container(
                key=f"number-{node}", ignore_interactions=True,
                alignment=ft.Alignment.CENTER, visible=False,
                content=ft.Text(str(node), color=INK, weight=ft.FontWeight.BOLD))
        self._pool = []
        for index in range(26):
            mark = self._piece_marks[index] = self._piece_mark(index)
            disc = self._piece_discs[index] = ft.Container(content=mark, alignment=ft.Alignment.CENTER)
            content = disc
            if on_move:
                feedback_mark = self._piece_mark(index)
                feedback = ft.Container(feedback_mark, alignment=ft.Alignment.CENTER)
                content = self._draggables[index] = ft.Draggable(
                    content=disc, content_feedback=feedback, content_when_dragging=ft.Container(width=1, height=1),
                    data=index, group=PIECE_DRAG_GROUP, max_simultaneous_drags=0, on_drag_start=self._begin_drag)
                if on_drag_select:
                    # Listen outside the Draggable so it still owns drag recognition.
                    content = ft.GestureDetector(content=content, data=index, on_pan_down=self._press_piece)
            self._pool.append(ft.Container(
                key=f"piece-{index}", data=index, content=content, left=0, top=0,
                opacity=0, scale=0.65, ignore_interactions=True,
                alignment=ft.Alignment.CENTER, animate_position=MOVE_ANIMATION,
                animate_opacity=APPEAR_ANIMATION, animate_scale=APPEAR_ANIMATION))
        self.control = ft.Stack([self.lines, self.move_trace, self.hint_trace, *self.nodes.values(),
                                 *self._pool, *self.numbers.values()],
                                clip_behavior=ft.ClipBehavior.NONE)
        self.surface = (ft.DragTarget(content=self.control, group=PIECE_DRAG_GROUP,
                                      on_will_accept=self._enter_board, on_leave=self._leave_board,
                                      on_accept=self._drop_piece) if on_move else self.control)
        self.pieces = {}
        self._before = {}
        self._width = None
        self._geometry = None
        self._coords = NODE_COORDS
        self._trace_state = None
        self._hint_state = None
        self._node_styles, self._piece_styles = {}, {}
        self._ever_used = set()
        self._reset = True
        self._slot_states = {}

    @staticmethod
    def _piece_mark(index):
        if index < 2:
            return ft.Text(color=BACKGROUND, weight=ft.FontWeight.BOLD,
                           style=ft.TextStyle(decoration=ft.TextDecoration.NONE))
        return ft.Container(bgcolor=BACKGROUND, shape=ft.BoxShape.CIRCLE)

    def _handler(self, node):
        async def click(event):
            already_selected = self._selected_on_press == node
            self._selected_on_press = None
            if not already_selected:
                await self.on_node(node)
        return click if self.on_node else None

    def _drag_source_node(self, source):
        if source.max_simultaneous_drags:
            for node, slot in self.pieces.items():
                if slot.data == source.data:
                    return node
        return None

    async def _press_piece(self, event):
        node = self._drag_source_node(self._draggables[event.control.data])
        self._selected_on_press = None
        if node is not None and self.on_drag_select(node):
            # The following tap-up must not toggle this new selection off.
            self._selected_on_press = node

    async def _begin_drag(self, event):
        source = event.control
        self._selected_on_press = None
        node = self._drag_source_node(source)
        if node is not None:
            self._drag_origins[source.data] = node, self._game.destinations(node)
            if self.on_drag_select:
                self.on_drag_select(node)

    def _event_source(self, event):
        source = getattr(event, "src", None)
        return source if source is not None and self._draggables.get(source.data) is source else None

    async def _enter_board(self, event):
        source = self._event_source(event)
        if source and source.max_simultaneous_drags:
            # Flutter removes its drag feedback before Python gets the drop.
            # Keep the original hidden through that interval, including on re-entry.
            self._piece_discs[source.data].opacity = 0
            self._hidden_sources.add(source.data)

    async def _leave_board(self, event):
        source = self._event_source(event)
        if source:
            self._piece_discs[source.data].opacity = 1
            self._hidden_sources.discard(source.data)

    async def _drop_piece(self, event):
        source = self._event_source(event)
        if not source:
            return
        origin = self._drag_origins.pop(source.data, None)
        await self._leave_board(event)
        if not origin:
            return
        start, legal = origin
        # Flutter reports the feedback's top-left. Snap its centre to the nearest
        # legal intersection within a fraction of one grid spacing on each axis.
        radius = source.content_feedback.width / 2
        x, y = event.local_position.x + radius, event.local_position.y + radius
        def distance(node):
            cx, cy = self._coords[node]
            return hypot((x - cx * self._scale) / self._step_x, (y - cy * self._scale) / self._step_y)
        end = min(legal, key=distance, default=None)
        if end is not None and distance(end) <= 0.73:
            await self.on_move(start, end)

    def _clear_drags(self):
        for index in self._hidden_sources:
            self._piece_discs[index].opacity = 1
        self._hidden_sources.clear()
        self._drag_origins.clear()
        self._selected_on_press = None

    def reset(self):
        self._clear_drags()
        self.pieces.clear()
        self._before = {}
        self._ever_used.clear()
        self._reset = True

    def _reconcile(self, board, move):
        if move and move.kind == "MOVE" and move.start in self.pieces:
            self.pieces[move.end] = self.pieces.pop(move.start)
        for node in list(self.pieces):
            slot = self.pieces[node]
            slot_side = BULL if slot.data < 2 else BOY
            if board[node] != slot_side:
                del self.pieces[node]
        taken = {slot.data for slot in self.pieces.values()}
        inserted = set()
        for node, piece in board.items():
            if piece == EMPTY or node in self.pieces:
                continue
            candidates = [slot for slot in self._pool if slot.data not in taken
                          and (BULL if slot.data < 2 else BOY) == piece]
            # Use the reserve first; a just-captured piece may still be fading.
            slot = min(candidates, key=lambda s: (s.data in self._ever_used, s.data))
            self.pieces[node] = slot
            taken.add(slot.data)
            self._ever_used.add(slot.data)
            inserted.add(slot.data)
        return inserted

    def _resize(self, width, height, scale):
        hit_size = max(44, 64 * scale)
        points = []
        for start, neighbors in BOARD_NEIGHBORS.items():
            for end in neighbors:
                if end > start:
                    x1, y1 = self._coords[start]
                    x2, y2 = self._coords[end]
                    points.extend(((x1 * scale, y1 * scale), (x2 * scale, y2 * scale)))
        self.grid.points = points
        self.lines.width, self.lines.height = width, height
        self.move_trace.width, self.move_trace.height = self.lines.width, self.lines.height
        self.hint_trace.width, self.hint_trace.height = self.lines.width, self.lines.height
        self.control.width, self.control.height = width, height
        self._trace_state = self._hint_state = None
        for node, (x, y) in self._coords.items():
            dot, number = self.nodes[node], self.numbers[node]
            dot.left, dot.top = x * scale - hit_size / 2, y * scale - hit_size / 2
            dot.width = dot.height = hit_size
            number.left, number.top = (x + 9) * scale, (y + 10) * scale
            number.width, number.height = max(18, 23 * scale), max(14, 16 * scale)
            number.content.size = max(10, 11 * scale)
        self._node_styles.clear()
        self._piece_styles.clear()
        self._slot_states.clear()

    def _update_move_trace(self, game, move, scale, finished):
        endpoints = [node for node in (move.start, move.end) if node is not None] if move else []
        state = (move, scale, finished, tuple(game.board[node] for node in endpoints))
        if self._trace_state == state:
            return
        self._trace_state = state
        shapes = []
        if move:
            paint = ft.Paint(
                color=FINAL_MOVE_COLOR if finished else LAST_MOVE_COLOR,
                stroke_width=3.2,
                stroke_cap=ft.StrokeCap.ROUND,
                style=ft.PaintingStyle.STROKE,
            )
            end_x, end_y = self._coords[move.end]
            if move.start is not None:
                start_x, start_y = self._coords[move.start]
                shapes.append(cv.Line(start_x * scale, start_y * scale,
                                      end_x * scale, end_y * scale, paint))
            for node in endpoints:
                x, y = self._coords[node]
                piece = game.board[node]
                if piece == BULL:
                    radius = max(17, 22 * scale)
                elif piece == BOY:
                    radius = max(14, 18 * scale)
                else:
                    radius = max(13, 17 * scale)
                shapes.append(cv.Circle(x * scale, y * scale, radius + 3, paint))
        self.move_trace.shapes = shapes

    def _update_hint(self, move, scale):
        state = (move, scale)
        if self._hint_state == state:
            return
        self._hint_state = state
        if move is None:
            self.hint_trace.shapes = []
            return

        end_x, end_y = (point * scale for point in self._coords[move.end])
        radius = max(16, 20 * scale)
        paint = ft.Paint(color=HINT_COLOR, stroke_width=3.0, stroke_cap=ft.StrokeCap.ROUND,
                         style=ft.PaintingStyle.STROKE)
        shapes = [cv.Circle(end_x, end_y, radius, paint)]
        if move.start is not None:
            start_x, start_y = (point * scale for point in self._coords[move.start])
            dx, dy = end_x - start_x, end_y - start_y
            distance = hypot(dx, dy)
            if distance > radius:
                ux, uy = dx / distance, dy / distance
                tip_x, tip_y = end_x - ux * radius, end_y - uy * radius
                arrow = min(10, (distance - radius) / 2)
                base_x, base_y = tip_x - ux * arrow, tip_y - uy * arrow
                shapes.extend([cv.Line(start_x, start_y, tip_x, tip_y, paint),
                               cv.Line(tip_x, tip_y, base_x - uy * arrow / 2, base_y + ux * arrow / 2, paint),
                               cv.Line(tip_x, tip_y, base_x + uy * arrow / 2, base_y - ux * arrow / 2, paint)])
        self.hint_trace.shapes = shapes

    def update(self, game: BugaGame, selected=None, legal=(), *, width=360,
               last_move=None, show_numbers=False, language="ru", animations=True,
               drag_enabled=False, drag_position=None, hint=None, landscape=False,
               finished=False, winner=None, dropped_move=None, height=None):
        move = infer_move(self._before, game.board)
        first_paint = self._width is None
        coords = LANDSCAPE_COORDS if landscape else NODE_COORDS
        natural_w, natural_h = (BOARD_HEIGHT, BOARD_WIDTH) if landscape else (BOARD_WIDTH, BOARD_HEIGHT)
        sx = width / natural_w
        height = natural_h * sx if height is None else height
        sy = height / natural_h
        scale = min(sx, sy)
        geometry = (width, height, landscape)
        resizing = self._geometry != geometry
        if resizing or self._drag_position != drag_position or self._before != game.board:
            self._clear_drags()
        self._game = game
        self._drag_position = drag_position
        if resizing:
            self._geometry, self._scale = geometry, scale
            self._step_x, self._step_y = 70 * sx, 70 * sy
            inset = max(17, 22 * scale) + 5
            self._coords = {n: (min(max(x * sx, inset), width - inset) / scale,
                                min(max(y * sy, inset), height - inset) / scale)
                            for n, (x, y) in coords.items()}
            self._resize(width, height, scale)
        result = game.check_winner()
        if not finished:
            winner = {BULLS_WIN: BULL, BOYS_WIN: BOY}.get(result)
        self._update_move_trace(game, game.last_move() or last_move, scale, finished or bool(result))
        bull_color = {BULL: WINNING_BULL, BOY: TRAPPED_BULL}.get(winner, INK)
        blockers = set()
        if result == BOYS_WIN and winner == BOY:
            for bull, piece in game.board.items():
                if piece == BULL:
                    blockers.update(n for n in BOARD_NEIGHBORS[bull] if game.board[n] == BOY)
                    blockers.update(end for mid, end in CAPTURE_PATHS[bull]
                                    if game.board[mid] == BOY and game.board[end] == BOY)
        self._update_hint(hint, scale)
        hit_size = max(44, 64 * scale)
        animate = animations and (first_paint or (not resizing and not self._reset))
        inserted = self._reconcile(game.board, move)
        active = {control.data for control in self.pieces.values()}
        for slot in self._pool:
            if slot.data not in active:
                if slot.data in self._draggables:
                    self._draggables[slot.data].max_simultaneous_drags = 0
                state = ("inactive", animate)
                if self._slot_states.get(slot.data) != state:
                    slot.animate_opacity = slot.animate_scale = APPEAR_ANIMATION if animate else INSTANT
                    slot.opacity, slot.scale = 0, 0.65
                    slot.on_click, slot.tooltip, slot.ignore_interactions = None, None, True
                    self._slot_states[slot.data] = state
        for node, (x, y) in self._coords.items():
            piece = game.board[node]
            target = node in legal
            capture = bool(target and selected is not None and
                           game.capture_node(Move("MOVE", selected, node)) is not None)
            signature = (piece, target, capture, language)
            dot, disc, mark = self.nodes[node], self._node_discs[node], self._node_marks[node]
            if self._node_styles.get(node) != signature:
                name = translate(language, "bull" if piece == BULL else "boy" if piece == BOY else "empty")
                tooltip = translate(language, "node", piece=name, node=node)
                dot.tooltip = tooltip if piece == EMPTY else None
                dot.on_click = self._handlers[node] if piece == EMPTY else None
                disc.visible = piece == EMPTY
                size = max(26, 34 * scale) if target else 20 * scale
                disc.width = disc.height = size
                disc.border_radius = size / 2
                disc.bgcolor = (LEGAL_CAPTURE if capture else LEGAL_STEP) if target else SURFACE
                disc.border = ft.Border.all(2, "#FFF4DB" if target else "#526C5A")
                mark.value = "×" if capture else "•" if target else "·"
                mark.size = max(12, 18 * scale) if target else 12 * scale
                mark.color = BACKGROUND if target else MUTED
                self._node_styles[node] = signature
            if self.numbers[node].visible != show_numbers:
                self.numbers[node].visible = show_numbers
            if piece == EMPTY:
                continue
            slot = self.pieces[node]
            drag = self._draggables.get(slot.data)
            if drag:
                drag.max_simultaneous_drags = int(drag_enabled and bool(game.get_legal_moves_for_node(node)))
            snap = (slot.data in inserted and not first_paint
                    or dropped_move is not None and dropped_move == move and node == move.end)
            state = ("active", node, animate, snap)
            if self._slot_states.get(slot.data) != state:
                slot.animate_position = MOVE_ANIMATION if animate and not state[-1] else INSTANT
                slot.animate_opacity = slot.animate_scale = APPEAR_ANIMATION if animate else INSTANT
                slot.left, slot.top = x * scale - hit_size / 2, y * scale - hit_size / 2
                slot.width = slot.height = hit_size
                slot.opacity, slot.scale, slot.ignore_interactions = 1, 1, False
                slot.on_click = self._handlers[node]
                self._slot_states[slot.data] = state
            fill = bull_color if piece == BULL else BLOCKING_BOY if node in blockers else ACCENT
            signature = (piece, node, selected == node, language, fill)
            if self._piece_styles.get(slot.data) != signature:
                name = translate(language, "bull" if piece == BULL else "boy")
                slot.tooltip = translate(language, "node", piece=name, node=node)
                disc, mark = self._piece_discs[slot.data], self._piece_marks[slot.data]
                size = max(34, 44 * scale) if piece == BULL else max(28, 36 * scale)
                disc.width = disc.height = size
                disc.border_radius = size / 2
                disc.bgcolor = fill
                disc.border = ft.Border.all(3 if selected == node else 1.5,
                                            SELECTED if selected == node else "#526C5A")
                marks = (mark, drag.content_feedback.content) if drag else (mark,)
                for symbol in marks:
                    if piece == BULL:
                        symbol.value = translate(language, "bull_mark")
                        symbol.size = max(12, 16 * scale)
                    else:
                        symbol.width = symbol.height = size * 0.24
                if drag:
                    feedback = drag.content_feedback
                    feedback.width = feedback.height = size
                    feedback.border_radius, feedback.bgcolor = disc.border_radius, disc.bgcolor
                    feedback.border = ft.Border.all(2, SELECTED)
                self._piece_styles[slot.data] = signature
        self._before, self._width, self._reset = game.board.copy(), width, False
        return self.control


def draw_board(game, selected_node=None, legal_moves=(), *, on_node=None, **kwargs):
    return BoardView(on_node).update(game, selected_node, legal_moves, **kwargs)
