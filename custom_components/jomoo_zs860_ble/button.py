"""按钮实体（一次性动作）."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import JomooCoordinator
from .entity import JomooEntity


@dataclass(frozen=True, kw_only=True)
class ButtonDesc:
    key: str
    name: str
    icon: str
    command: str | None = None  # None = 仅刷新状态
    action: str | None = None  # "connect" / "disconnect" / "apply_defaults"
    personal_care: str | None = None


BUTTONS: tuple[ButtonDesc, ...] = (
    ButtonDesc(key="connect", name="bt01-连接", icon="mdi:bluetooth-connect", action="connect"),
    ButtonDesc(key="disconnect", name="bt02-断开连接", icon="mdi:bluetooth-off", action="disconnect"),
    ButtonDesc(key="flush_small", name="bt03-小冲", icon="mdi:water-outline", command="flush_small"),
    ButtonDesc(key="flush_large", name="bt04-大冲", icon="mdi:water", command="flush_large"),
    ButtonDesc(key="cover_open", name="bt05-翻盖开", icon="mdi:arrow-up-bold-box", command="cover_open"),
    ButtonDesc(key="cover_close", name="bt06-翻盖关", icon="mdi:arrow-down-bold-box", command="cover_close"),
    ButtonDesc(key="ring_open", name="bt07-翻圈开", icon="mdi:arrow-up-bold", command="ring_open"),
    ButtonDesc(key="ring_close", name="bt08-翻圈关", icon="mdi:arrow-down-bold", command="ring_close"),
    ButtonDesc(key="magic_bubble", name="bt09-魔力泡", icon="mdi:chart-bubble", command="magic_bubble"),
    ButtonDesc(key="deodorization", name="bt10-除臭", icon="mdi:air-filter", command="deodorization"),
    ButtonDesc(key="stop", name="bt11-停止", icon="mdi:stop", command="stop"),
    ButtonDesc(key="refresh", name="bt12-刷新状态", icon="mdi:refresh", command=None),
    ButtonDesc(key="apply_defaults", name="bt13-恢复默认值", icon="mdi:restore", action="apply_defaults"),
    ButtonDesc(key="rear_wash", name="bt14-臀洗", icon="mdi:water", personal_care="rear_wash"),
    ButtonDesc(key="front_wash", name="bt15-妇洗", icon="mdi:water-outline", personal_care="front_wash"),
    ButtonDesc(key="warm_air", name="bt16-暖风", icon="mdi:weather-windy", personal_care="warm_air"),
    ButtonDesc(key="defecation_wash", name="bt17-助便畅洗", icon="mdi:water-sync",
               personal_care="defecation_wash"),
    ButtonDesc(key="wash_move", name="bt18-移动喷洗", icon="mdi:swap-horizontal",
               personal_care="wash_move"),
    ButtonDesc(key="warm_air_move", name="bt19-暖风移动", icon="mdi:weather-windy",
               personal_care="warm_air_move"),
    ButtonDesc(key="auto_rear_wash", name="bt20-自动臀洗", icon="mdi:water",
               personal_care="auto_rear_wash"),
    ButtonDesc(key="auto_front_wash", name="bt21-自动妇洗", icon="mdi:water-outline",
               personal_care="auto_front_wash"),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: JomooCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(JomooButton(coordinator, desc) for desc in BUTTONS)


class JomooButton(JomooEntity, ButtonEntity):
    def __init__(self, coordinator: JomooCoordinator, desc: ButtonDesc) -> None:
        super().__init__(coordinator, desc.key, desc.name, desc.icon)
        self.desc = desc

    async def async_press(self) -> None:
        if self.desc.action == "connect":
            await self.coordinator.client.async_connect_now()
        elif self.desc.action == "disconnect":
            await self.coordinator.client.async_disconnect()
        elif self.desc.action == "apply_defaults":
            await self.coordinator.async_apply_defaults()
        elif self.desc.personal_care is not None:
            await self.coordinator.async_start_personal_care(self.desc.personal_care)
        elif self.desc.command is None:
            await self.coordinator.async_refresh_state()
        else:
            await self.coordinator.async_send(self.desc.command)
