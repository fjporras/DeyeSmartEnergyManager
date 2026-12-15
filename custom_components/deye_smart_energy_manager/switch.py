"""Price-arbitrage switch for Deye Smart Energy Manager."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import DsemConfigEntry
from .const import (
    DEFAULT_ARBITRAGE_ENABLED,
    DOMAIN,
    MANUFACTURER,
    NAME,
    VERSION,
)
from .targets import KEY_ARBITRAGE, target_store


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DsemConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the arbitrage switch."""
    async_add_entities(
        [DsemArbitrageSwitch(hass, entry)], update_before_add=True
    )


class DsemArbitrageSwitch(RestoreEntity, SwitchEntity):
    """Enable/disable price arbitrage in the cost-based modes.

    OFF maps the cost/economic strategies to pure self-consumption
    planning (solar strategy): the plan stops buying cheap for later
    and simply discharges to cover demand. The flag lives in the
    shared runtime store — no entry reload, so the executor keeps
    running without re-arming its startup grace — and is restored
    across restarts like the SOC-target entities.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "arbitrage"
    _attr_icon = "mdi:swap-horizontal"

    def __init__(self, hass: HomeAssistant, entry: DsemConfigEntry) -> None:
        """Initialize the switch."""
        self.hass = hass
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_arbitrage"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=NAME,
            manufacturer=MANUFACTURER,
            model=NAME,
            sw_version=VERSION,
        )

    @property
    def _store(self) -> dict:
        return target_store(self.hass, self._entry.entry_id)

    @property
    def is_on(self) -> bool:
        """Arbitrage enabled."""
        return bool(
            self._store.get(KEY_ARBITRAGE, DEFAULT_ARBITRAGE_ENABLED)
        )

    async def async_added_to_hass(self) -> None:
        """Restore the last state, if any."""
        await super().async_added_to_hass()
        if (state := await self.async_get_last_state()) is not None:
            self._store[KEY_ARBITRAGE] = state.state == "on"
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs) -> None:
        """Enable price arbitrage."""
        self._store[KEY_ARBITRAGE] = True
        self.async_write_ha_state()
        self._request_replan()

    async def async_turn_off(self, **kwargs) -> None:
        """Disable price arbitrage (self-consumption planning)."""
        self._store[KEY_ARBITRAGE] = False
        self.async_write_ha_state()
        self._request_replan()

    def _request_replan(self) -> None:
        """Re-plan on the next tick so the toggle applies at once."""
        coordinator = getattr(self._entry, "runtime_data", None)
        if coordinator is not None:
            self.hass.async_create_task(coordinator.async_request_refresh())
