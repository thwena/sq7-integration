"""Config flow for the SQ7 integration."""

from __future__ import annotations

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DEFAULT_MIDI_CHANNEL, DOMAIN


class Sq7ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for SQ7."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        """Add a mixer by host/IP and MIDI channel."""
        errors = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            midi_channel = int(user_input["midi_channel"])
            await self.async_set_unique_id(host.casefold())
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=user_input.get("name", "").strip() or f"SQ7 ({host})",
                data={
                    CONF_HOST: host,
                    "midi_channel": midi_channel,
                    "name": user_input.get("name", "").strip() or "SQ7",
                },
            )

        data_schema = vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Optional("name", default="SQ7"): str,
                vol.Required("midi_channel", default=DEFAULT_MIDI_CHANNEL): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=16,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Return the options flow."""
        return Sq7OptionsFlow(config_entry)


class Sq7OptionsFlow(config_entries.OptionsFlow):
    """Options flow for SQ7."""

    def __init__(self, config_entry):
        self.config_entry = config_entry

    async def async_step_init(self, user_input=None):
        """Update the configured MIDI channel."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        schema = vol.Schema(
            {
                vol.Required(
                    "midi_channel",
                    default=self.config_entry.options.get(
                        "midi_channel",
                        self.config_entry.data.get("midi_channel", DEFAULT_MIDI_CHANNEL),
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=16,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
