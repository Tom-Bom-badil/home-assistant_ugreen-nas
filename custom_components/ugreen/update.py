"""Update platform: native Home Assistant update entity for the UGOS firmware."""

from typing import Any

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .const import DOMAIN, FIRMWARE_STATUS_KEY, FIRMWARE_UPDATE_KEY
from .device_info import build_device_info
from .sensor import (
    _firmware_update_attributes,
    _firmware_update_state,
    _get_entity_prefix,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the UGOS firmware update entity."""
    ctx = hass.data[DOMAIN][entry.entry_id]

    # Reuse whichever coordinator already polls the firmware status.
    for group in ("config", "slow"):
        if any(e.description.key == FIRMWARE_STATUS_KEY for e in ctx[f"{group}_entities"]):
            async_add_entities(
                [UgreenFirmwareUpdate(hass, entry.entry_id, ctx[f"{group}_coordinator"])]
            )
            return


class UgreenFirmwareUpdate(CoordinatorEntity, UpdateEntity):
    """Installed and available UGOS version (read-only, no remote installation)."""

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.RELEASE_NOTES
    _attr_title = "UGOS"

    def __init__(
        self, hass: HomeAssistant, entry_id: str, coordinator: DataUpdateCoordinator
    ) -> None:
        super().__init__(coordinator)
        self._attr_name = f"{_get_entity_prefix(hass, entry_id)} UGOS Firmware"
        self.entity_id = async_generate_entity_id("update.{}", self._attr_name, hass=hass)
        self._attr_unique_id = f"{entry_id}_{FIRMWARE_UPDATE_KEY}"
        self._attr_device_info = build_device_info(hass, entry_id, FIRMWARE_UPDATE_KEY)

    @property
    def _raw(self) -> dict[str, Any]:
        raw = (self.coordinator.data or {}).get(FIRMWARE_STATUS_KEY)
        return raw if isinstance(raw, dict) else {}

    @property
    def installed_version(self) -> str | None:
        """Return the installed UGOS version."""
        return str(self._raw.get("current_version") or "").strip() or None

    @property
    def latest_version(self) -> str | None:
        """Return the offered version, or None if the update check failed."""
        if _firmware_update_state(self._raw) is None:
            return None
        remote = self._raw.get("remote_base") or {}
        # Without an offered version, UGOS is up to date.
        return str(remote.get("versionName") or "").strip() or self.installed_version

    async def async_release_notes(self) -> str | None:
        """Return the localized release notes."""
        notes = _firmware_update_attributes(
            self._raw, self.hass.config.language
        ).get("release_notes")
        return None if notes == "Unavailable" else notes
