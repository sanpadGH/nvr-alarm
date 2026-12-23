"""Alta de NVR Alarm desde la interfaz."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig, TextSelector, TextSelectorConfig, TextSelectorType

from .const import CONF_ALARMA, DOMAIN, PUERTO_ONVIF
from .nvr import ErrorConexion, ErrorNvr, ErrorPermiso, Nvr

CLAVE = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
ACCESO = {vol.Required(CONF_USERNAME): str, vol.Required(CONF_PASSWORD): CLAVE}


class FlujoNvrAlarm(ConfigFlow, domain=DOMAIN):
    """Pide IP, usuario y contrasena, y comprueba que se ven las grabaciones."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Opciones."""
        return Opciones()

    async def _prueba(self, datos: Mapping[str, Any]) -> dict[str, str]:
        nvr = Nvr(
            datos[CONF_HOST], datos[CONF_PORT], datos[CONF_USERNAME], datos[CONF_PASSWORD]
        )
        try:
            if not await self.hass.async_add_executor_job(nvr.grabaciones):
                return {"base": "sin_grabaciones"}
        except ErrorPermiso:
            return {"base": "invalid_auth"}
        except ErrorConexion:
            return {"base": "cannot_connect"}
        except ErrorNvr:
            return {"base": "unknown"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Alta."""
        errores: dict[str, str] = {}
        if user_input is not None:
            errores = await self._prueba(user_input)
            if not errores:
                return self.async_create_entry(title="NVR Alarm", data=user_input)
        esquema = vol.Schema(
            {vol.Required(CONF_HOST): str, vol.Required(CONF_PORT, default=PUERTO_ONVIF): int, **ACCESO}
        )
        return self.async_show_form(
            step_id="user", errors=errores,
            data_schema=self.add_suggested_values_to_schema(esquema, user_input or {}),
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """El NVR ha rechazado la contrasena guardada."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pide de nuevo usuario y contrasena."""
        errores: dict[str, str] = {}
        entrada = self._get_reauth_entry()
        if user_input is not None:
            errores = await self._prueba({**entrada.data, **user_input})
            if not errores:
                return self.async_update_reload_and_abort(entrada, data_updates=user_input)
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=vol.Schema(ACCESO), errors=errores
        )


class Opciones(OptionsFlow):
    """Que sensor dice que ha saltado la alarma."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Unica pantalla."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        esquema = vol.Schema(
            {vol.Optional(CONF_ALARMA): EntitySelector(EntitySelectorConfig(domain="binary_sensor"))}
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(esquema, self.config_entry.options),
        )
