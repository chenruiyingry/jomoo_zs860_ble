"""协调器：把实体操作翻译成 BLE 指令并刷新状态."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .client import JomooBleClient
from .const import (
    CONF_AIR_TEMP,
    CONF_AUTO_CONNECT,
    CONF_CONN_MODE,
    CONF_DEFAULTS,
    CONF_IDLE_TIMEOUT,
    CONF_SCHEDULES,
    CONF_SEAT_TEMP,
    CONF_SWITCHES,
    CONF_WATER_TEMP,
    CONF_WIND_SPEED,
    CONN_MODE_ALWAYS,
    DEFAULT_IDLE_TIMEOUT,
    SWITCH_VALUE_ON,
    SWITCH_VALUE_OFF,
    LEVEL_KEEP,
    DOMAIN,
    LOGGER,
)
from .protocol import (
    AIR_TEMP_REVERSE,
    COMMANDS,
    FRAME_FIELDS,
    FUNC_PARA_SETTING,
    SEAT_TEMP_REVERSE,
    ToiletState,
    WATER_TEMP_REVERSE,
    WIND_SPEED_REVERSE,
)

class JomooCoordinator(DataUpdateCoordinator[ToiletState]):
    """无轮询：按策略连接，接收通知并在连接后主动刷新状态."""

    def __init__(self, hass: HomeAssistant, client: JomooBleClient, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            LOGGER,
            name=f"{DOMAIN}-{client.address}",
            update_interval=None,
        )
        self.client = client
        self.entry = entry
        # 乐观状态：下发成功但尚未收到上报时，临时用下发值显示，收到上报即被真实值覆盖
        self.optimistic: dict[str, Any] = {}
        self.connected = False
        self._refresh_task: asyncio.Task | None = None
        client.on_state = self._handle_state
        client.on_connectivity = self._handle_connectivity

    @callback
    def save_connection_options(self) -> None:
        """持久化页面上的连接配置，保留选项页中其他设置."""
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={
                **self.entry.options,
                CONF_CONN_MODE: self.client.conn_mode,
                CONF_IDLE_TIMEOUT: self.client.idle_timeout,
                CONF_AUTO_CONNECT: self.client.auto_connect,
            },
        )

    @callback
    def apply_connection_options(self) -> None:
        """应用保存后的连接配置，无需重载或断开现有连接."""
        options = self.entry.options
        mode = options.get(CONF_CONN_MODE, CONN_MODE_ALWAYS)
        idle_timeout = options.get(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT)
        auto_connect = options.get(CONF_AUTO_CONNECT, True)
        schedules = options.get(CONF_SCHEDULES, "")
        if mode != self.client.conn_mode:
            self.client.set_mode(mode)
        if idle_timeout != self.client.idle_timeout:
            self.client.set_idle_timeout(idle_timeout)
        if auto_connect != self.client.auto_connect:
            self.client.set_auto_connect(auto_connect)
        if schedules != self.client.schedules:
            self.client.set_schedules(schedules)
        self.async_update_listeners()

    @callback
    def _handle_connectivity(self, connected: bool) -> None:
        """连接状态变化时刷新实体（不改变马桶状态数据）."""
        self.connected = connected
        self.async_update_listeners()
        if not connected and self._refresh_task is not None:
            if self._refresh_task is not asyncio.current_task():
                self._refresh_task.cancel()
            self._refresh_task = None
        if connected:
            # 连接成功后主动拉状态；带重试，直到拿到真实档位/开关，
            # 避免单次查询超时导致页面长时间停留在空状态。
            if self._refresh_task is None or self._refresh_task.done():
                self._refresh_task = self.hass.async_create_task(self._refresh_with_retry())

    async def _refresh_with_retry(self, attempts: int = 3) -> None:
        """连接后带重试地拉状态，最多 attempts 次，每次间隔 1.5s."""
        for i in range(attempts):
            if not self.client.connected:
                return
            try:
                state = await self.client.async_query_state()
            except HomeAssistantError as err:
                LOGGER.debug("连接后查询状态失败: %s", err)
                return
            if state is not None:
                self._handle_state(state)
                return
            if i < attempts - 1:
                await asyncio.sleep(1.5)
        LOGGER.debug("连接后 %d 次查询仍未拿到状态", attempts)

    async def async_shutdown(self) -> None:
        """卸载集成时停止状态刷新任务并断开 BLE."""
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            await asyncio.gather(self._refresh_task, return_exceptions=True)
            self._refresh_task = None
        await self.client.async_disconnect()

    @callback
    def _handle_state(self, state: ToiletState) -> None:
        """收到真实上报：仅清除该帧真实上报字段的乐观值，避免后到帧误清开关乐观值."""
        cmd = state.frame_cmd
        for field, frame_cmds in FRAME_FIELDS.items():
            if cmd in frame_cmds and field in self.optimistic:
                self.optimistic.pop(field)
        self.async_set_updated_data(state)

    # ---- 已知状态读取（优先真实上报，兜底乐观值）----
    def _known(self, field: str, default: Any = 0) -> Any:
        """读取某个字段的当前值：乐观值 > 最近上报 > 默认值."""
        if field in self.optimistic:
            return self.optimistic[field]
        state = self.data
        if state is not None and state.valid and hasattr(state, field):
            val = getattr(state, field)
            if val is not None:
                return val
        return default

    # ---- 命令下发 ----
    async def async_send(
        self,
        command: str,
        optimistic_key: str | None = None,
        optimistic_value: Any = None,
    ) -> None:
        """下发语义命令，并后台尽力刷新一次真实状态."""
        frame = COMMANDS[command]
        if len(frame) == 19:
            await self.client.async_send_settings(frame[5])
        else:
            await self.client.async_send(frame)

        if optimistic_key is not None:
            self.optimistic[optimistic_key] = optimistic_value
            self.async_update_listeners()
        self.hass.async_create_task(self.async_refresh_state())

    async def async_start_personal_care(self, action: str) -> None:
        """Start only after the toilet freshly reports settings and an occupied seat."""
        await self.client.async_start_personal_care(action)
        self.hass.async_create_task(self.async_refresh_state())

    async def async_stop_personal_care(self, action: str) -> None:
        await self.client.async_stop_personal_care(action)
        self.hass.async_create_task(self.async_refresh_state())

    async def async_set_care_movement(self, movement: str, enabled: bool) -> None:
        await self.client.async_set_care_movement(movement, enabled)
        await self.async_refresh_state()

    async def async_set_care_parameter(self, field: str, level: int) -> None:
        await self.client.async_set_care_parameter(field, level)
        self.hass.async_create_task(self.async_refresh_state())

    async def async_send_temperature(self, frame_field: str, level: int) -> None:
        """下发单项档位，同时保留马桶上报的其他设置。"""
        if frame_field == "wind_speed":
            await self.async_set_care_parameter(frame_field, level)
            return

        if frame_field in ("water_temp", "air_temp"):
            await self.client.async_set_care_parameter(frame_field, level)
        else:
            await self.client.async_send_settings(FUNC_PARA_SETTING, **{frame_field: level})
        self.optimistic[frame_field] = level
        self.async_update_listeners()
        self.hass.async_create_task(self.async_refresh_state())

    async def async_send_para_switch(
        self, switch_field: str, value: bool, optimistic_key: str
    ) -> None:
        """下发走 19 字节参数帧的开关，带上当前已知状态避免重置其他设置."""
        if switch_field == "auto_temp":
            await self.client.async_send_settings(2, toggle=("auto_temp", value))
        elif switch_field == "auto_deodorization":
            # 铂金除臭：开关共用功能码 18。
            await self.client.async_send_settings(18, toggle=("deodorization", value))
        else:
            await self.client.async_send_settings(FUNC_PARA_SETTING, **{switch_field: value})
        self.optimistic[optimistic_key] = value
        self.async_update_listeners()
        self.hass.async_create_task(self.async_refresh_state())

    async def async_refresh_state(self) -> None:
        state = await self.client.async_query_state()
        if state is not None:
            self._handle_state(state)

    async def async_apply_defaults(self) -> None:
        """断电重启后手动恢复默认档位 + 开关：把“选项”页配置的默认值一次性下发.

        只下发用户配置过的项：
        - 档位：仅在配置为具体档位（非「不修改」）时下发
        - 开关：仅在配置为「开」或「关」时下发，「不修改」则跳过
        避免覆盖用户未配置的档位/开关。
        """
        saved = self.entry.options.get(CONF_DEFAULTS, {})

        # 档位文本 -> 数值；「不修改」/缺失 -> None（跳过该项）
        def _level(key: str, reverse: dict[str, int]) -> int | None:
            text = saved.get(key)
            if text is None or text == LEVEL_KEEP:
                return None
            return reverse.get(text)

        # 逐项解析：配置了具体档位的覆盖，未配置（「不修改」）的项稍后用真实状态补齐
        level_map = (
            (CONF_SEAT_TEMP, SEAT_TEMP_REVERSE, "seat_temp"),
            (CONF_WATER_TEMP, WATER_TEMP_REVERSE, "water_temp"),
            (CONF_AIR_TEMP, AIR_TEMP_REVERSE, "air_temp"),
            (CONF_WIND_SPEED, WIND_SPEED_REVERSE, "wind_speed"),
        )
        params: dict[str, int] = {}
        for conf_key, reverse, field in level_map:
            lv = _level(conf_key, reverse)
            if lv is not None:
                params[field] = lv

        if params:
            await self.client.async_send_settings(FUNC_PARA_SETTING, **params)
            # 乐观更新，让页面立即反映恢复后的档位
            self.optimistic.update(params)
            self.async_update_listeners()

        # 恢复开关默认值（仅在用户显式配置开/关时）
        saved_switches = self.entry.options.get(CONF_SWITCHES, {})
        for key in saved_switches:
            val = saved_switches[key]
            if val == SWITCH_VALUE_ON:
                await self.async_send_para_switch_or_cmd(key, True)
            elif val == SWITCH_VALUE_OFF:
                await self.async_send_para_switch_or_cmd(key, False)

        self.hass.async_create_task(self.async_refresh_state())

    async def async_send_para_switch_or_cmd(self, switch_key: str, value: bool) -> None:
        """按开关 key 下发开/关，自动区分 19 字节参数帧开关与 0x1F 短帧开关.

        与 switch.py 的 SwitchDesc 定义保持一致：
        - para_field 非 None 的走 async_send_para_switch
        - 其余走 async_send 对应的 on/off 命令
        """
        # 走 19 字节参数帧的开关（key -> para_field）
        para_map = {
            "auto_flush": "auto_flush",
            "auto_cover": "auto_cover",
            "auto_temp": "auto_temp",
            "light_sensor": "light_sensor",
            "auto_deodorization": "auto_deodorization",
        }
        # 走 0x1F 短帧的开关（key -> 乐观状态字段）
        cmd_map = {
            "auto_small_flush": ("auto_small_flush_on", "auto_small_flush_off"),
            "close_cover_flush": ("close_cover_flush_on", "close_cover_flush_off"),
            "foot": ("foot_on", "foot_off"),
            "atmosphere_light": ("atmosphere_light_on", "atmosphere_light_off"),
            "uv_disinfect": ("uv_disinfect_on", "uv_disinfect_off"),
            "pre_wetting": ("pre_wetting_on", "pre_wetting_off"),
            "auto_bubble": ("auto_bubble_on", "auto_bubble_off"),
        }

        if switch_key in para_map:
            await self.async_send_para_switch(para_map[switch_key], value, switch_key)
        elif switch_key in cmd_map:
            on_cmd, off_cmd = cmd_map[switch_key]
            await self.async_send(on_cmd if value else off_cmd, switch_key, value)
