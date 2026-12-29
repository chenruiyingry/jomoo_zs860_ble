"""将设备档位映射为带 OFF/HEAT 的 Climate 实体，便于 HomeKit 桥接."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import JomooCoordinator
from .entity import JomooEntity
from .protocol import (
    AIR_TEMP_TEXT,
    SEAT_TEMP_TEXT,
    WATER_TEMP_TEXT,
    WIND_SPEED_TEXT,
)


@dataclass(frozen=True, kw_only=True)
class ClimateDesc:
    key: str
    name: str
    icon: str
    attr: str
    frame_field: str
    text_map: dict[int, str]
    min_level: int
    max_level: int


CLIMATES: tuple[ClimateDesc, ...] = (
    ClimateDesc(
        key="seat_temp", name="座温", icon="mdi:seat",
        attr="seat_temp", frame_field="seat_temp", text_map=SEAT_TEMP_TEXT,
        min_level=0, max_level=5,
    ),
    ClimateDesc(
        key="water_temp", name="水温", icon="mdi:water-thermometer",
        attr="water_temp", frame_field="water_temp", text_map=WATER_TEMP_TEXT,
        min_level=0, max_level=5,
    ),
    ClimateDesc(
        key="air_temp", name="风温", icon="mdi:air-conditioner",
        attr="air_temp", frame_field="air_temp", text_map=AIR_TEMP_TEXT,
        min_level=0, max_level=4,
    ),
    ClimateDesc(
        key="wind_speed", name="风速", icon="mdi:fan",
        attr="wind_speed", frame_field="wind_speed", text_map=WIND_SPEED_TEXT,
        min_level=1, max_level=5,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: JomooCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(JomooClimate(coordinator, desc) for desc in CLIMATES)


class JomooClimate(JomooEntity, ClimateEntity):
    """用档位值填充 Climate 当前/目标值，设备没有实际摄氏度读数."""

    _attr_hvac_modes: ClassVar[list[HVACMode]] = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1.0
    _attr_precision = PRECISION_WHOLE

    def __init__(self, coordinator: JomooCoordinator, desc: ClimateDesc) -> None:
        super().__init__(coordinator, desc.key, desc.name, desc.icon)
        self.desc = desc
        self._attr_min_temp = float(desc.min_level)
        self._attr_max_temp = float(desc.max_level)

    def _level(self) -> int | None:
        if self.desc.frame_field in self.coordinator.optimistic:
            return int(self.coordinator.optimistic[self.desc.frame_field])
        state = self.state_obj
        if state is None or not state.valid:
            return None
        value = getattr(state, self.desc.attr, None)
        return value if isinstance(value, int) else None

    @property
    def native_current_temperature(self) -> float | None:
        # HomeKit 温控器需要当前温度；这里回报设备档位以保持滑块一致。
        level = self._level()
        return float(level) if level is not None else None

    @property
    def native_target_temperature(self) -> float | None:
        level = self._level()
        return float(level) if level is not None else None

    @property
    def hvac_mode(self) -> HVACMode:
        level = self._level()
        if level is None or level <= self.desc.min_level:
            return HVACMode.OFF
        return HVACMode.HEAT

    @property
    def extra_state_attributes(self) -> dict[str, str | int | None]:
        level = self._level()
        return {
            "设备档位": level,
            "档位说明": self.desc.text_map.get(level) if level is not None else None,
        }

    async def async_set_temperature(self, **kwargs) -> None:
        value = kwargs.get("temperature")
        if value is None:
            return
        level = round(float(value))
        level = max(self.desc.min_level, min(self.desc.max_level, level))
        await self.coordinator.async_send_temperature(self.desc.frame_field, level)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            level = self.desc.min_level
        elif hvac_mode == HVACMode.HEAT:
            current = self._level()
            level = (
                current
                if current is not None and current > self.desc.min_level
                else min(self.desc.max_level, self.desc.min_level + 1)
            )
        else:
            return
        await self.coordinator.async_send_temperature(self.desc.frame_field, level)

    async def async_turn_on(self, **kwargs) -> None:
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self, **kwargs) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)
