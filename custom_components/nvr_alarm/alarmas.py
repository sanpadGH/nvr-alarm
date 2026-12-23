"""Registro de alarmas: cuando salto, cuanto duro y por donde se movio alguien."""

from __future__ import annotations

import re
import time

from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.storage import Store

from .const import DOMAIN, MAX_ALARMAS

SENSOR = re.compile(r"^binary_sensor\.(cam_\w+|doorbell|indoor_cam)_(person|pet|vehicle)_detection$")
ANTES = 30  # segundos previos que tambien cuentan
DESPUES = 60  # segundos que se sigue apuntando al terminar


class Registro:
    """Se guarda en HA y no depende de los dias de historial."""

    def __init__(self, hass: HomeAssistant, entidad: str) -> None:
        self.hass, self.entidad = hass, entidad
        self.alarmas: list[dict] = []
        self._store: Store[list[dict]] = Store(hass, 1, f"{DOMAIN}.alarmas")
        self._quita: list[CALLBACK_TYPE] = []
        self._sensores: CALLBACK_TYPE | None = None
        self._cierre: CALLBACK_TYPE | None = None

    async def arranca(self) -> None:
        """Lee lo guardado y empieza a vigilar."""
        self.alarmas = await self._store.async_load() or []
        self._quita.append(async_track_state_change_event(self.hass, self.entidad, self._alarma))

    @callback
    def para(self) -> None:
        """Deja de vigilar."""
        for quita in (*self._quita, self._sensores, self._cierre):
            if quita:
                quita()
        self._quita, self._sensores, self._cierre = [], None, None

    @callback
    def _guarda(self) -> None:
        self._store.async_delay_save(lambda: self.alarmas, 1)

    @callback
    def _alarma(self, event: Event[EventStateChangedData]) -> None:
        nuevo, viejo = event.data["new_state"], event.data["old_state"]
        if nuevo is None or viejo is None or nuevo.state == viejo.state:
            return
        if nuevo.state == "on" and viejo.state == "off":
            self._empieza(nuevo.last_changed.timestamp())
        elif nuevo.state == "off" and self.alarmas and self.alarmas[0]["fin"] is None:
            self.alarmas[0]["fin"] = nuevo.last_changed.timestamp()
            self._guarda()
            self._cierre = async_call_later(self.hass, DESPUES, self._termina)

    @callback
    def _empieza(self, t: float) -> None:
        if self._cierre:
            self._cierre()
            self._cierre = None
        if self._sensores:
            self._sensores()
        pasos = []
        sensores = [e for e in self.hass.states.async_entity_ids("binary_sensor") if SENSOR.match(e)]
        for entidad in sensores:
            estado = self.hass.states.get(entidad)
            desde = estado.last_changed.timestamp()
            if estado.state == "on" and desde >= t - ANTES:
                pasos.append(self._paso(entidad, desde))
        pasos.sort(key=lambda p: p["momento"])
        self.alarmas.insert(0, {"t": t, "fin": None, "pasos": pasos})
        del self.alarmas[MAX_ALARMAS:]
        self._sensores = async_track_state_change_event(self.hass, sensores, self._deteccion)
        self._guarda()

    @staticmethod
    def _paso(entidad: str, momento: float) -> dict:
        camara, tipo = SENSOR.match(entidad).groups()
        return {"camara": camara, "tipo": tipo, "momento": momento, "fin": None}

    @callback
    def _deteccion(self, event: Event[EventStateChangedData]) -> None:
        nuevo = event.data["new_state"]
        if nuevo is None or not self.alarmas:
            return
        t = nuevo.last_changed.timestamp()
        pasos = self.alarmas[0]["pasos"]
        paso = self._paso(nuevo.entity_id, t)
        if nuevo.state == "on":
            if len(pasos) < 200:
                pasos.append(paso)
        else:
            for p in reversed(pasos):
                if p["camara"] == paso["camara"] and p["tipo"] == paso["tipo"]:
                    p["fin"] = p["fin"] or t
                    break
        self._guarda()

    @callback
    def _termina(self, _ahora) -> None:
        self._cierre = None
        if self._sensores:
            self._sensores()
            self._sensores = None
        for p in self.alarmas[0]["pasos"]:
            p["fin"] = p["fin"] or time.time()
        self._guarda()
