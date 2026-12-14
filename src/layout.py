"""Fit the board and controls to the available viewport."""

from dataclasses import dataclass

BOARD_ASPECT = 620 / 360
PAGE_PADDING = 8
BOARD_PADDING = 8
PANEL_GAP = 16
ANALYSIS_RAIL_WIDTH = 14
ANALYSIS_LABEL_WIDTH = 32
ANALYSIS_RAIL_GAP = 4
MOBILE_HEADER = 44
MOBILE_STATUS = 36
MOBILE_ACTIONS = 48
MOBILE_ANALYSIS = 18
MOBILE_GAPS = 12
MOBILE_CHROME = MOBILE_HEADER + MOBILE_STATUS + MOBILE_ACTIONS + MOBILE_GAPS


@dataclass(frozen=True)
class GameLayout:
    compact: bool
    board_width: float
    sidebar_width: float
    content_width: float
    main_height: float
    landscape: bool = False
    board_height: float | None = None


def fit_layout(width: float, height: float, *, analysis_slot=False) -> GameLayout:
    rail = ANALYSIS_LABEL_WIDTH + ANALYSIS_RAIL_GAP if analysis_slot else 0
    compact = width < 860 or height < 560 or (width < 1024 and width <= height * 1.25)
    if compact:
        main_height = max(240, height - 2 * PAGE_PADDING)
        above_board = MOBILE_ANALYSIS + 2 if analysis_slot else 0
        if width >= height * 1.55 and height < 560:
            sidebar = min(280, width * 0.38)
            board_width = min((main_height - 2 * BOARD_PADDING - above_board) * BOARD_ASPECT,
                              width - 2 * PAGE_PADDING - sidebar - PANEL_GAP - 2 * BOARD_PADDING)
            return GameLayout(True, board_width, sidebar,
                              board_width + 2 * BOARD_PADDING + PANEL_GAP + sidebar,
                              main_height, landscape=True)
        chrome = MOBILE_CHROME + above_board
        board_height = max(1, main_height - chrome - 2 * BOARD_PADDING)
        content_width = min(720, width - 2 * PAGE_PADDING)
        # Use the column's actual width, including its maximum on tablets/folds.
        board_width = min(content_width - 2 * BOARD_PADDING, 1.12 * board_height / BOARD_ASPECT)
        return GameLayout(True, board_width, content_width, content_width, main_height,
                          board_height=min(board_height, board_width * BOARD_ASPECT))
    sidebar = min(480, max(340, width * 0.33))
    main_height = max(280, height - 2 * PAGE_PADDING)
    board_width = min((main_height - 2 * BOARD_PADDING) / BOARD_ASPECT,
                      width - 2 * PAGE_PADDING - sidebar - PANEL_GAP - 2 * BOARD_PADDING - rail)
    board_width = max(120, board_width)
    return GameLayout(False, board_width, sidebar,
                      board_width + 2 * BOARD_PADDING + rail + PANEL_GAP + sidebar, main_height)
