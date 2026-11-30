"""Preloaded audio for game cues."""

import asyncio
import logging
from pathlib import Path

import flet as ft
from flet_audio import Audio, ReleaseMode

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
SOUND_FILES = {
    "sound_start": "impactBell_heavy_004.ogg",
    "sound_move_bulls": "impactWood_light_000.ogg",
    "sound_move_boys": "impactWood_light_001.ogg",
    "sound_capture": "impactWood_medium_000.ogg",
    "sound_end": "impactBell_heavy_000.ogg",
}
LOGGER = logging.getLogger(__name__)


class GameSounds:
    def __init__(self, app):
        self.app = app
        self.players = {}
        self.generation = 0
        self.enabled = ft.Switch(value=True, on_change=self._toggle)

    async def _toggle(self, event):
        if self.enabled.value:
            self.preload()
        else:
            self.clear_pending()
        self.app.view.update_sound_shortcuts()
        self.app.page.update()
        await self.app.save_preference("sound_enabled", self.enabled.value)

    async def toggle_shortcut(self, event):
        self.enabled.value = not self.enabled.value
        await self._toggle(event)

    def restore(self, settings):
        if type(settings.get("sound_enabled")) is bool:
            self.enabled.value = settings["sound_enabled"]

    def clear_pending(self):
        self.generation += 1

    def preload(self):
        if self.enabled.value:
            for filename in SOUND_FILES.values():
                self._player(filename)

    def _player(self, filename):
        if filename not in self.players:
            ready = asyncio.Event()

            async def loaded(event):
                ready.set()

            audio = Audio(src=f"sounds/{filename}", volume=0.65, release_mode=ReleaseMode.STOP,
                          on_loaded=loaded)
            self.players[filename] = (audio, ready)
        return self.players[filename]

    def play(self, cue):
        if not self.enabled.value:
            return
        session = getattr(self.app.page, "session", None)
        if session is None or session.connection is None:
            return
        self.app.page.run_task(self._play, SOUND_FILES[cue], self.generation)

    async def _play(self, filename, generation):
        try:
            audio, ready = self._player(filename)
            if not ready.is_set():
                await asyncio.wait_for(ready.wait(), timeout=5)
            if generation != self.generation or not self.enabled.value:
                return
            await asyncio.wait_for(audio.play(), timeout=5)
        except (RuntimeError, TimeoutError):
            LOGGER.info("Could not play %s", filename, exc_info=True)
