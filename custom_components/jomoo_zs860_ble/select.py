"""选择器实体：座温/水温/风温/风速档位调整.

这些档位下发都走 doParaSetting -> startToiletFunction(25) 的 19 字节参数帧，
需要带上当前所有档位值（否则会把其他档位一起重置为默认值）。
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONN_MODE_BY_LABEL,
    CONN_MODE_LABEL_BY_MODE,
    CONN_MODE_LABELS,
    DOMAIN,
)
from .coordinator import JomooCoordinator
from .entity import JomooEntity
from .protocol import (
    AIR_TEMP_OPTIONS,
    AIR_TEMP_REVERSE,
    AIR_TEMP_TEXT,
    BRUSH_FOAM_REVERSE,
    BRUSH_FOAM_TEXT,
    SEAT_TEMP_OPTIONS,
    SEAT_TEMP_REVERSE,
    SEAT_TEMP_TEXT,
    WATER_TEMP_OPTIONS,
    WATER_TEMP_REVERSE,
    WATER_TEMP_TEXT,
    WIND_SPEED_OPTIONS,
    WIND_SPEED_REVERSE,
    WIND_SPEED_TEXT,
    ToiletState,
)


@dataclass(frozen=True, kw_only=True)
class SelectDesc:
    key: str
    name: str
    icon: str
    options: tuple[str, ...]
    reverse: dict[str, int]
    # 数值 -> 文字映射（风速档位数值非 0 起，不能用 options[value] 直接索引）
    text_map: dict[int, str]
    # ToiletState 上的档位属性名（数值）
    attr: str
    # 该档位在参数帧里的字段名
    frame_field: str
    care_parameter: bool = False


CARE_LEVEL_TEXT = {level: f"{level}档" for level in range(1, 6)}
CARE_LEVEL_OPTIONS = tuple(CARE_LEVEL_TEXT.values())
CARE_LEVEL_REVERSE = {name: level for level, name in CARE_LEVEL_TEXT.items()}

SELECTS: tuple[SelectDesc, ...] = (
    SelectDesc(key="seat_temp", name="sel01-座温", icon="mdi:seat",
               options=SEAT_TEMP_OPTIONS, reverse=SEAT_TEMP_REVERSE, text_map=SEAT_TEMP_TEXT,
               attr="seat_temp", frame_field="seat_temp"),
    SelectDesc(key="water_temp", name="sel02-水温", icon="mdi:water-thermometer",
               options=WATER_TEMP_OPTIONS, reverse=WATER_TEMP_REVERSE, text_map=WATER_TEMP_TEXT,
               attr="water_temp", frame_field="water_temp"),
    SelectDesc(key="air_temp", name="sel03-风温", icon="mdi:air-conditioner",
               options=AIR_TEMP_OPTIONS, reverse=AIR_TEMP_REVERSE, text_map=AIR_TEMP_TEXT,
               attr="air_temp", frame_field="air_temp"),
    SelectDesc(key="wind_speed", name="sel04-风速", icon="mdi:fan",
               options=WIND_SPEED_OPTIONS, reverse=WIND_SPEED_REVERSE, text_map=WIND_SPEED_TEXT,
               attr="wind_speed", frame_field="wind_speed"),
    SelectDesc(key="rear_nozzle_pos", name="sel06-臀洗喷嘴位置", icon="mdi:arrow-expand-horizontal",
               options=CARE_LEVEL_OPTIONS, reverse=CARE_LEVEL_REVERSE, text_map=CARE_LEVEL_TEXT,
               attr="nozzle_pos", frame_field="nozzle_pos", care_parameter=True),
    SelectDesc(key="rear_water_pressure", name="sel07-臀洗水压", icon="mdi:gauge",
               options=CARE_LEVEL_OPTIONS, reverse=CARE_LEVEL_REVERSE, text_map=CARE_LEVEL_TEXT,
               attr="water_pressure", frame_field="water_pressure", care_parameter=True),
    SelectDesc(key="front_nozzle_pos", name="sel08-妇洗喷嘴位置", icon="mdi:arrow-expand-horizontal",
               options=CARE_LEVEL_OPTIONS, reverse=CARE_LEVEL_REVERSE, text_map=CARE_LEVEL_TEXT,
               attr="woman_nozzle_pos", frame_field="woman_nozzle_pos", care_parameter=True),
    SelectDesc(key="front_water_pressure", name="sel09-妇洗水压", icon="mdi:gauge",
               options=CARE_LEVEL_OPTIONS, reverse=CARE_LEVEL_REVERSE, text_map=CARE_LEVEL_TEXT,
               attr="woman_pressure", frame_field="woman_pressure", care_parameter=True),
    SelectDesc(key="wide_wash_level", name="sel11-清洗幅度", icon="mdi:arrow-expand-horizontal",
               options=CARE_LEVEL_OPTIONS, reverse=CARE_LEVEL_REVERSE, text_map=CARE_LEVEL_TEXT,
               attr="wide_wash_level", frame_field="wide_wash_level", care_parameter=True),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: JomooCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(JomooSelect(coordinator, desc) for desc in SELECTS)
    async_add_entities([JomooConnModeSelect(coordinator), JomooBrushFoamSelect(coordinator)])


class JomooSelect(JomooEntity, SelectEntity):
    def __init__(self, coordinator: JomooCoordinator, desc: SelectDesc) -> None:
        super().__init__(coordinator, desc.key, desc.name, desc.icon)
        self.desc = desc
        self._attr_options = list(desc.options)

    @property
    def current_option(self) -> str | None:
        state = self.state_obj
        if state is None or not state.valid:
            return None
        value = getattr(state, self.desc.attr, None)
        if value is None:
            return None
        return self.desc.text_map.get(value)

    async def async_select_option(self, option: str) -> None:
        level = self.desc.reverse[option]
        if self.desc.care_parameter:
            await self.coordinator.async_set_care_parameter(self.desc.frame_field, level)
        else:
            await self.coordinator.async_send_temperature(self.desc.frame_field, level)


class JomooBrushFoamSelect(JomooEntity, SelectEntity):
    """Display the brush foam level reported by the device."""

    def __init__(self, coordinator: JomooCoordinator) -> None:
        super().__init__(coordinator, "brush_foam", "sel10-刷圈发泡档位", "mdi:chart-bubble")
        self._attr_options = list(BRUSH_FOAM_REVERSE)

    @property
    def current_option(self) -> str | None:
        state = self.state_obj
        if state is None or not state.valid or state.brush_foam_level is None:
            return None
        return BRUSH_FOAM_TEXT.get(state.brush_foam_level)

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.client.async_set_brush_foam_level(BRUSH_FOAM_REVERSE[option])


class JomooConnModeSelect(JomooEntity, SelectEntity):
    """连接模式选择：空闲自动断开 / 保持常连 / 定时连接（三选一，即时生效）."""

    def __init__(self, coordinator: JomooCoordinator) -> None:
        super().__init__(
            coordinator, "conn_mode", "sel05-连接模式", "mdi:bluetooth-sync"
        )
        self._attr_options = list(CONN_MODE_LABELS)

    @property
    def current_option(self) -> str | None:
        return CONN_MODE_LABEL_BY_MODE.get(self.coordinator.client.conn_mode)

    async def async_select_option(self, option: str) -> None:
        mode = CONN_MODE_BY_LABEL.get(option)
        if mode is None:
            return
        self.coordinator.client.set_mode(mode)
        self.coordinator.save_connection_options()
        self.async_write_ha_state()
