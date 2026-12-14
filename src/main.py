"""Desktop or dynamic-web entry point."""

import os

import flet as ft

from app import GameApp
from sounds import ASSETS_DIR


async def main(page: ft.Page):
    app = GameApp(page)
    await app.mount()
    await app.restore_client_state()


if __name__ == "__main__":
    if os.environ.get("FLET_FORCE_WEB_SERVER", "").lower() in ("true", "1"):
        from server import run_server
        run_server(main)
    else:
        ft.run(main, assets_dir=str(ASSETS_DIR))
