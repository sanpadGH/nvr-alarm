"""Clips en memoria, servidos como HLS mientras se bajan del NVR."""

from __future__ import annotations

from datetime import UTC, datetime
import logging
import math
import secrets
import threading
import time

from .const import CADUCIDAD, MARGEN, MAX_CLIPS, SEGUNDOS_ANTES, SEGUNDOS_DESPUES
from .mp4 import RELOJ, cabecera, completo, fichero, fragmento
from .nvr import ErrorNvr, ErrorPermiso, Nvr

_LOGGER = logging.getLogger(__name__)


class Clip:
    """Un clip que se va rellenando desde un hilo."""

    def __init__(self, nvr: Nvr, camara: str, momento: float, guarda: bool = False) -> None:
        self.nvr, self.camara, self.momento = nvr, camara, momento
        self.token = secrets.token_urlsafe(24)
        self.creado = time.monotonic()
        self.inicio: bytes | None = None
        self.segmentos: list[tuple[float, bytes]] = []
        self.objetivo = 2
        self.guarda = guarda  # conserva los fotogramas para hacer un MP4
        self._todo: list[tuple[int, bool, bytes]] = []
        self._ps: dict[int, bytes] = {}
        self.terminado = False
        self.cancelado = False
        self.error: str | None = None
        self.cambio = threading.Condition()

    def baja(self) -> None:
        """Baja el clip. Se ejecuta en un hilo propio."""
        try:
            self._baja()
        except ErrorNvr as err:
            _LOGGER.warning("Clip de %s: %s", self.camara, err)
            self.error = str(err)
        except Exception as err:
            _LOGGER.exception("Clip de %s", self.camara)
            self.error = str(err)
        finally:
            with self.cambio:
                self.terminado = True
                self.cambio.notify_all()

    def _baja(self) -> None:
        ident = self.nvr.busca(self.camara)
        desde = float(math.floor(self.momento - SEGUNDOS_ANTES))
        hasta = desde + SEGUNDOS_ANTES + SEGUNDOS_DESPUES
        ps = self._ps
        grupo: list[tuple[int, bool, bytes]] = []
        pendiente: tuple[float, bool, bytes] | None = None
        base = 0

        def vuelca() -> None:
            nonlocal grupo, base
            if not grupo:
                return
            if self.inicio is None:
                if not completo(ps):
                    raise ErrorNvr("el video no trae los datos de formato")
                self.inicio = cabecera(ps)
            dur = sum(f[0] for f in grupo)
            datos = fragmento(len(self.segmentos) + 1, base, grupo)
            with self.cambio:
                if not self.segmentos:
                    self.objetivo = max(2, math.ceil(dur / RELOJ) + 1)
                self.segmentos.append((dur / RELOJ, datos))
                self.cambio.notify_all()
            if self.guarda:
                self._todo += grupo
            base += dur
            grupo = []

        # Si el aviso se abre enseguida, el final aun no esta grabado: se insiste.
        colchon = 0  # si el NVR rechaza lo ultimo, se le pide un poco menos
        while not self.cancelado:
            fallo: ErrorNvr | None = None
            pide = desde if pendiente is None else float(math.floor(pendiente[0]))
            tope = max(pide + 1, min(hasta, float(math.floor(time.time() - colchon))))
            try:
                for foto in self.nvr.video(
                    self.nvr.uri(ident),
                    datetime.fromtimestamp(pide, UTC), datetime.fromtimestamp(tope, UTC), ps,
                ):
                    if self.cancelado:
                        return
                    hora, clave, _ = foto
                    if pendiente is None:
                        if clave:
                            pendiente = foto
                        continue
                    if hora <= pendiente[0]:
                        continue
                    # Un hueco en la grabacion no debe parar el video mas de 1 s
                    dur = max(1, round(min(hora - pendiente[0], 1.0) * RELOJ))
                    grupo.append((dur, pendiente[1], pendiente[2]))
                    pendiente = foto
                    if clave:
                        vuelca()
            except ErrorPermiso:
                raise
            except ErrorNvr as err:
                fallo = err
                colchon = min(colchon + 2, 10)
            if pendiente and pendiente[0] >= hasta - 1:
                break
            if time.time() > hasta + MARGEN:
                if fallo and not pendiente:
                    raise fallo
                break
            time.sleep(1)
        if pendiente:
            grupo.append((RELOJ // 25, pendiente[1], pendiente[2]))
            vuelca()
        if not self.segmentos:
            raise ErrorNvr("no hay video grabado a esa hora")

    def espera(self, n: int, segundos: float) -> bool:
        """Espera a que haya mas de n segmentos o a que termine."""
        with self.cambio:
            self.cambio.wait_for(lambda: len(self.segmentos) > n or self.terminado, segundos)
        return len(self.segmentos) > n

    def mp4(self) -> bytes:
        """Lo baja entero y lo devuelve como MP4. Bloqueante, con guarda=True."""
        self.baja()
        if self.error or not self._todo:
            raise ErrorNvr(self.error or "no hay video grabado a esa hora")
        return fichero(self._ps, self._todo)

    def lista(self) -> str:
        """Lista HLS con lo que haya hasta ahora."""
        with self.cambio:
            segs, fin = list(self.segmentos), self.terminado
        lineas = [
            "#EXTM3U", "#EXT-X-VERSION:7",
            f"#EXT-X-TARGETDURATION:{max([self.objetivo, *(math.ceil(d) for d, _ in segs)])}",
            "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:EVENT",
            "#EXT-X-START:TIME-OFFSET=0,PRECISE=YES", '#EXT-X-MAP:URI="init.mp4"',
        ]
        for i, (dur, _) in enumerate(segs):
            lineas += [f"#EXTINF:{dur:.5f},", f"{i}.m4s"]
        if fin:
            lineas.append("#EXT-X-ENDLIST")
        return "\n".join(lineas) + "\n"


class Clips:
    """Clips abiertos hace poco. Nada se guarda en disco."""

    def __init__(self, nvr: Nvr) -> None:
        self.nvr = nvr
        self._clips: dict[str, Clip] = {}

    def abre(self, camara: str, momento: float) -> Clip:
        """Devuelve el clip, reutilizandolo si ya se pidio."""
        ahora = time.monotonic()
        for tok, clip in list(self._clips.items()):
            if ahora - clip.creado > CADUCIDAD or clip.error:
                self._quita(tok)
        for clip in self._clips.values():
            if clip.camara == camara and clip.momento == momento:
                return clip
        while len(self._clips) >= MAX_CLIPS:
            self._quita(next(iter(self._clips)))
        clip = Clip(self.nvr, camara, momento)
        self._clips[clip.token] = clip
        threading.Thread(target=clip.baja, name="nvr_alarm_clip", daemon=True).start()
        return clip

    def _quita(self, token: str) -> None:
        self._clips.pop(token).cancelado = True

    def busca(self, token: str) -> Clip | None:
        """Clip por su clave temporal."""
        return self._clips.get(token)

    def cierra(self) -> None:
        """Olvida todos los clips."""
        for token in list(self._clips):
            self._quita(token)
