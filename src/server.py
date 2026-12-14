"""Headless dynamic-web server; all players connect to this same process."""

import asyncio
from contextlib import asynccontextmanager, suppress
import os

import flet as ft
import uvicorn

from sounds import ASSETS_DIR


WEB_CLIENT_SCRIPTS = {
    "/flutter.js", "/flutter_bootstrap.js", "/flutter_service_worker.js",
    "/main.dart.js", "/main.dart.mjs", "/main.dart.wasm",
    "/python.js", "/python-worker.js",
}


def create_server(main=None, *, startup_message=None):
    if main is None:
        from main import main
    # Use the same web renderer across browsers by default. Flet still
    # honours FLET_WEB_RENDERER for browser-specific diagnosis.
    app = ft.run(main, export_asgi_app=True, assets_dir=str(ASSETS_DIR),
                 web_renderer=ft.WebRenderer.CANVAS_KIT, no_cdn=True)

    @app.middleware("http")
    async def revalidate_web_client(request, call_next):
        response = await call_next(request)
        # Reuse cached bytes only after checking that the client matches the server.
        if (request.url.path in WEB_CLIENT_SCRIPTS
                or response.headers.get("content-type", "").startswith("text/html")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    from app import ROOMS
    flet_lifespan = app.router.lifespan_context

    async def run_clocks():
        while True:
            ROOMS.tick()
            await asyncio.sleep(0.25)

    @asynccontextmanager
    async def lifespan(application):
        async with flet_lifespan(application) as state:
            if startup_message:
                print(startup_message, flush=True)
            timer = asyncio.create_task(run_clocks())
            try:
                yield state
            finally:
                timer.cancel()
                with suppress(asyncio.CancelledError):
                    await timer

    app.router.lifespan_context = lifespan
    return app


def run_server(main=None):
    host = os.environ.get("BUGA_HOST") or os.environ.get("FLET_SERVER_IP") or "127.0.0.1"
    port = int(os.environ.get("BUGA_PORT") or os.environ.get("FLET_SERVER_PORT") or "8550")
    prefix = os.environ.get("FLET_DISPLAY_URL_PREFIX")
    message = f"{prefix} http://{host}:{port}" if prefix else None
    app = create_server(main, startup_message=message)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    run_server()
