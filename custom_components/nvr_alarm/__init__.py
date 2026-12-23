"""NVR Alarm: detecciones de las camaras y su momento en las grabaciones del NVR."""

from __future__ import annotations

from pathlib import Path
import time

from aiohttp import web
import voluptuous as vol

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .alarmas import Registro
from .clips import Clip, Clips
from .const import CARPETA, CONF_ALARMA, DIAS_CLIPS, DOMAIN, EVENTO_SILENCIAR, PANEL_URL
from .nvr import ErrorNvr, ErrorPermiso, Nvr

REGISTRO = f"{DOMAIN}_registro"
CAMARA = vol.Match(r"^[a-z0-9_]{1,64}$")
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Registra la pagina y las direcciones del video."""
    hass.http.register_view(VistaClip())
    websocket_api.async_register_command(hass, ws_clip)
    websocket_api.async_register_command(hass, ws_silenciar)
    websocket_api.async_register_command(hass, ws_alarmas)
    hass.services.async_register(
        DOMAIN, "guardar_clip", _guardar_clip,
        vol.Schema({vol.Required("camara"): CAMARA, vol.Required("momento"): vol.All(vol.Coerce(float), vol.Range(min=1))}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    await hass.http.async_register_static_paths(
        [StaticPathConfig("/nvr_alarm_static", str(Path(__file__).parent / "frontend"), True)]
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Conecta con el NVR."""
    nvr = Nvr(
        entry.data[CONF_HOST], entry.data[CONF_PORT],
        entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD],
    )
    try:
        await hass.async_add_executor_job(nvr.grabaciones)
    except ErrorPermiso as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except ErrorNvr as err:
        raise ConfigEntryNotReady(str(err)) from err
    hass.data[DOMAIN] = Clips(nvr)
    if entidad := entry.options.get(CONF_ALARMA):
        registro = hass.data[REGISTRO] = Registro(hass, entidad)
        await registro.arranca()
    entry.async_on_unload(entry.add_update_listener(_recarga))
    # La fecha del fichero en la direccion evita que el movil use una pagina antigua
    pagina = Path(__file__).parent / "frontend" / "panel.js"
    marca = int((await hass.async_add_executor_job(pagina.stat)).st_mtime)
    await panel_custom.async_register_panel(
        hass, frontend_url_path=PANEL_URL, webcomponent_name="nvr-alarm-panel",
        sidebar_title="Detecciones", sidebar_icon="mdi:cctv",
        module_url=f"/nvr_alarm_static/panel.js?v={marca}",
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Quita la pagina y olvida los clips."""
    frontend.async_remove_panel(hass, PANEL_URL)
    hass.data.pop(DOMAIN).cierra()
    if registro := hass.data.pop(REGISTRO, None):
        registro.para()
    return True


async def _recarga(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def _guardar_clip(call: ServiceCall) -> ServiceResponse:
    """Guarda un clip en la carpeta de medios, por ejemplo para enviarlo fuera."""
    hass = call.hass
    clips: Clips | None = hass.data.get(DOMAIN)
    medios = hass.config.media_dirs.get("local")
    if clips is None or medios is None:
        raise HomeAssistantError("El NVR no está conectado o no hay carpeta de medios")
    camara, momento = call.data["camara"], call.data["momento"]
    if momento > time.time() + 60:
        raise HomeAssistantError("Esa hora aún no ha llegado")

    def guarda() -> tuple[str, int]:
        datos = Clip(clips.nvr, camara, momento, guarda=True).mp4()
        carpeta = Path(medios) / CARPETA
        carpeta.mkdir(parents=True, exist_ok=True)
        for viejo in carpeta.glob("*.mp4"):
            if time.time() - viejo.stat().st_mtime > DIAS_CLIPS * 86400:
                viejo.unlink(missing_ok=True)
        nombre = f"{time.strftime('%Y%m%d_%H%M%S', time.localtime(momento))}_{camara}.mp4"
        (carpeta / nombre).write_bytes(datos)
        return nombre, len(datos)

    try:
        nombre, tamano = await hass.async_add_executor_job(guarda)
    except (ErrorNvr, OSError) as err:
        raise HomeAssistantError(f"No se ha guardado el clip de {camara}: {err}") from err
    return {
        "media_content_id": f"media-source://media_source/local/{CARPETA}/{nombre}",
        "media_content_type": "video/mp4", "nombre": nombre, "bytes": tamano,
    }


@websocket_api.websocket_command(
    {
        vol.Required("type"): "nvr_alarm/clip",
        vol.Required("camara"): CAMARA,
        vol.Required("momento"): vol.All(vol.Coerce(float), vol.Range(min=1)),
    }
)
@callback
def ws_clip(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Abre un clip y devuelve su direccion temporal."""
    clips: Clips | None = hass.data.get(DOMAIN)
    if clips is None:
        connection.send_error(msg["id"], "no_disponible", "El NVR no está conectado")
        return
    if msg["momento"] > time.time() + 60:
        connection.send_error(msg["id"], "futuro", "Esa hora aún no ha llegado")
        return
    clip = clips.abre(msg["camara"], msg["momento"])
    connection.send_result(msg["id"], {"url": f"/api/nvr_alarm/{clip.token}/clip.m3u8"})


@websocket_api.websocket_command({vol.Required("type"): "nvr_alarm/alarmas"})
@callback
def ws_alarmas(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Ultimas alarmas, la mas reciente primero."""
    registro: Registro | None = hass.data.get(REGISTRO)
    connection.send_result(msg["id"], {"alarmas": registro.alarmas if registro else []})


@websocket_api.websocket_command({vol.Required("type"): "nvr_alarm/silenciar"})
@callback
def ws_silenciar(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Boton de la pantalla de alarma. Cada casa decide que hacer con el evento."""
    hass.bus.async_fire(EVENTO_SILENCIAR, context=connection.context(msg))
    connection.send_result(msg["id"])


class VistaClip(HomeAssistantView):
    """Sirve el HLS. La clave temporal de la direccion hace de permiso, como en `stream`."""

    url = "/api/nvr_alarm/{token}/{fichero}"
    name = "api:nvr_alarm:clip"
    requires_auth = False

    async def get(self, request: web.Request, token: str, fichero: str) -> web.Response:
        """Lista, cabecera o segmento."""
        hass = request.app["hass"]
        clips: Clips | None = hass.data.get(DOMAIN)
        clip = clips.busca(token) if clips else None
        if clip is None:
            return web.Response(status=404)
        sin_cache = {"Cache-Control": "no-store"}
        if fichero == "clip.m3u8":
            if not await hass.async_add_executor_job(clip.espera, 0, 25):
                return web.Response(status=404, text=clip.error or "sin video", headers=sin_cache)
            return web.Response(
                text=clip.lista(), content_type="application/vnd.apple.mpegurl", headers=sin_cache
            )
        if fichero == "init.mp4" and clip.inicio:
            return web.Response(body=clip.inicio, content_type="video/mp4", headers=sin_cache)
        numero = fichero.removesuffix(".m4s")
        if fichero.endswith(".m4s") and numero.isdecimal() and int(numero) < len(clip.segmentos):
            return web.Response(
                body=clip.segmentos[int(numero)][1], content_type="video/mp4", headers=sin_cache
            )
        return web.Response(status=404)
