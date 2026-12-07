"""
scheduler.py – Hintergrund-Aktualisierung der Charakter-Snapshots

Eine einzige asyncio-Loop, die alle SCHEDULER_TICK_SECONDS prüft, welche
verknüpften Charaktere älter als `refresh_hours` sind, und diese nachlädt.

Rate-Limit-Schutz:
  • Der eigentliche Netzwerkzugriff läuft über HttpClient, der pro Host bereits
    ≤1 Request/HOST_MIN_INTERVAL erzwingt. Der Scheduler arbeitet die fällige
    Queue daher einfach seriell ab – nie mehr als ein Char gleichzeitig.
  • Pro Tick wird nur eine begrenzte Anzahl Chars aktualisiert, der Rest kommt
    beim nächsten Tick. So bleibt die Last gleichmäßig verteilt.
  • Fehler bei einzelnen Chars werden geloggt, brechen aber die Loop nicht ab.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from . import constants as C

if TYPE_CHECKING:
    from .cog import Herdenprofil

log = logging.getLogger("red.dark-cogs.herdenprofil.scheduler")

# Höchstens so viele Chars pro Tick aktualisieren (hält die Queue am Laufen,
# ohne bei großen Gilden den Host zu fluten).
_MAX_PER_TICK = 20


class RefreshScheduler:
    def __init__(self, cog: "Herdenprofil") -> None:
        self.cog = cog
        self._task: asyncio.Task = None  # type: ignore[assignment]
        self._lb_task: asyncio.Task = None  # type: ignore[assignment]
        self._bday_task: asyncio.Task = None  # type: ignore[assignment]
        self._stop = asyncio.Event()

    def start(self) -> None:
        self._stop.clear()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="herdenprofil-refresh")
        if self._lb_task is None or self._lb_task.done():
            self._lb_task = asyncio.create_task(self._run_leaderboards(), name="herdenprofil-lb")
        if self._bday_task is None or self._bday_task.done():
            self._bday_task = asyncio.create_task(self._run_birthdays(), name="herdenprofil-bday")

    def stop(self) -> None:
        self._stop.set()
        for task in (self._task, self._lb_task, self._bday_task):
            if task is not None:
                task.cancel()

    async def _run_leaderboards(self) -> None:
        await self.cog.bot.wait_until_red_ready()
        log.info("Herdenprofil-Leaderboard-Loop gestartet (Tick alle %ss).",
                 C.LEADERBOARD_TICK_SECONDS)
        try:
            while not self._stop.is_set():
                try:
                    await self.cog._post_due_leaderboards()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 – Loop darf nie sterben
                    log.exception("Fehler im Leaderboard-Tick")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=C.LEADERBOARD_TICK_SECONDS)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass

    async def _run_birthdays(self) -> None:
        await self.cog.bot.wait_until_red_ready()
        log.info("Herdenprofil-Geburtstags-Loop gestartet (Tick alle %ss).",
                 C.BIRTHDAY_TICK_SECONDS)
        try:
            while not self._stop.is_set():
                try:
                    await self.cog._post_due_birthdays()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 – Loop darf nie sterben
                    log.exception("Fehler im Geburtstags-Tick")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=C.BIRTHDAY_TICK_SECONDS)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass

    async def _run(self) -> None:
        await self.cog.bot.wait_until_red_ready()
        log.info("Herdenprofil-Scheduler gestartet (Tick alle %ss).", C.SCHEDULER_TICK_SECONDS)
        try:
            while not self._stop.is_set():
                try:
                    await self._tick()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 – Loop darf nie sterben
                    log.exception("Fehler im Refresh-Tick")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=C.SCHEDULER_TICK_SECONDS)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            log.info("Herdenprofil-Scheduler gestoppt.")

    async def _tick(self) -> None:
        refs = await self.cog.store.all_linked_refs()
        if not refs:
            return

        # Standard-Refresh-Intervall (globaler Default; Guild-Overrides sind
        # möglich, hier reicht der Default als obere Schranke).
        max_age = C.DEFAULT_REFRESH_HOURS * 3600
        now = time.time()

        due = []
        snapshots = await self.cog.store.all_snapshots()
        for ref in refs:
            snap = snapshots.get(ref.key())
            fetched_at = float(snap.get("fetched_at", 0.0)) if snap else 0.0
            if (now - fetched_at) >= max_age:
                due.append((fetched_at, ref))

        # Älteste zuerst.
        due.sort(key=lambda t: t[0])
        updated = 0
        for _age, ref in due[:_MAX_PER_TICK]:
            if self._stop.is_set():
                break
            provider = self.cog.providers.get(ref.provider)
            if provider is None:
                continue
            try:
                await self.cog._fetch_and_store(
                    provider, ref, locale=self.cog.default_locale)
                updated += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("Refresh fehlgeschlagen für %s: %s", ref.key(), exc)

        if updated:
            log.info("Refresh-Tick: %s/%s fällige Charaktere aktualisiert.", updated, len(due))
