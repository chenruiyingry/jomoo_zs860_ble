"""九牧 ZS860 马桶 BLE 集成入口."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .client import JomooBleClient
from .const import CONF_ADDRESS, DOMAIN
from .coordinator import JomooCoordinator


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """选项更新后立即应用新连接配置，无需重载集成."""
    coordinator: JomooCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.apply_connection_options()


PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


def _remove_old_level_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """清理已由 Climate 实体替代的温度 select/fan 注册记录."""
    registry = er.async_get(hass)
    address = entry.data[CONF_ADDRESS]
    for platform in ("select", "fan"):
        for key in ("seat_temp", "water_temp", "air_temp", "wind_speed"):
            entity_id = registry.async_get_entity_id(
                platform, DOMAIN, f"{address}_{key}"
            )
            if entity_id is not None:
                registry.async_remove(entity_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    _remove_old_level_entities(hass, entry)
    client = JomooBleClient(hass, entry.data[CONF_ADDRESS], entry.options)
    coordinator = JomooCoordinator(hass, client, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # 按已保存的连接策略启动；默认保持常连，并立即启动首轮连接尝试。
    client.start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: JomooCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_shutdown()
    return unload_ok
