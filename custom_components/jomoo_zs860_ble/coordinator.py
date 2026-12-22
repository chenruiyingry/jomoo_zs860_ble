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
    CONF_BRUSH_FOAM_LEVEL,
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
    FUNC_MOVING_WASH,
    FUNC_STOP,
    FRAME_FIELDS,
    SEAT_TEMP_REVERSE,
    ToiletState,
    WASH_MODE_FUNCTIONS,
    WATER_TEMP_REVERSE,
    WIND_SPEED_REVERSE,
    build_brush_foam_setting,
    build_para_setting,
    build_toilet_function,
)

# 走 19 字节参数帧的开关/档位字段，供下发时从已知状态里取值
_PARA_FIELDS = (
    "water_temp",
    "seat_temp",
    "air_temp",
    "wind_speed",
    "auto_cover",
    "auto_flush",
    "night_light",
    "light_sensor",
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
        self.brush_foam_level = int(entry.options.get(CONF_BRUSH_FOAM_LEVEL, 6))
        self._wash_settings: dict[str, int] = {
            "water_temp": 0,
            "seat_temp": 0,
            "air_temp": 0,
            "wind_speed": 1,
            "auto_cover": 0,
            "auto_flush": 0,
            "night_light": 0,
            "light_sensor": 0,
            "nozzle_pos": 1,
            "water_pressure": 1,
            "woman_nozzle_pos": 1,
            "woman_pressure": 1,
            "wide_wash_level": 1,
        }
        self._last_auto_wash_mode: str | None = None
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

    @property
    def active_work_mode(self) -> str | None:
        """当前清洗模式；优先采用刚下发但尚未回报的命令."""
        if "work_mode" in self.optimistic:
            return self.optimistic["work_mode"]
        state = self.data
        if state is None or not state.valid or not state.work_mode_known:
            return None
        return state.work_mode

    @property
    def wash_moving(self) -> bool | None:
        if "moving" in self.optimistic:
            return bool(self.optimistic["moving"])
        state = self.data
        if state is None or not state.valid or not state.work_mode_known:
            return None
        return state.moving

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
        if state.frame_cmd == 233 and state.work_mode_known:
            if state.is_auto:
                if state.work_mode in ("auto_hip_wash", "auto_woman_wash"):
                    self._last_auto_wash_mode = state.work_mode
                elif state.work_mode in (None, "dry"):
                    # 自动模式进入暖风阶段时，E9 不再带臀洗/妇洗位；沿用上一阶段。
                    state.work_mode = self._last_auto_wash_mode or "auto_hip_wash"
            else:
                self._last_auto_wash_mode = None
        cmd = state.frame_cmd
        if cmd in (226, 250):
            fields = {
                "water_temp": "water_temp",
                "seat_temp": "seat_temp",
                "air_temp": "air_temp",
                "auto_cover": "auto_cover",
                "auto_flush": "auto_flush",
                "night_light": "night_light",
                "light_sensor": "light_sensor",
                "nozzle_pos": "hip_nozzle_position",
                "water_pressure": "hip_water_pressure",
                "woman_nozzle_pos": "woman_nozzle_position",
                "woman_pressure": "woman_water_pressure",
            }
            if cmd == 250:
                fields["wind_speed"] = "wind_speed"
                fields["wide_wash_level"] = "wide_wash_level"
            for target, source in fields.items():
                self._wash_settings[target] = int(getattr(state, source))
        for field, frame_cmds in FRAME_FIELDS.items():
            if cmd in frame_cmds and field in self.optimistic:
                self.optimistic.pop(field)
        if cmd == 226 and state.brush_foam_level is not None:
            self.optimistic.pop("brush_foam_level", None)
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

    def _known_int(self, field: str, default: int = 0) -> int:
        val = self._known(field, default)
        # 注意：布尔转 0/1，其余（含整数档位 2~5）保留原值。
        # 之前的三元表达式 `1 if val else 0 if isinstance(val,bool) else int(val)`
        # 会把所有非零整数（档位 2/3/4/5）误判为真并返回 1，导致调节某个档位时
        # 把其他档位重置成「低温(1)」、风速重置成 1 档。
        if isinstance(val, bool):
            return 1 if val else 0
        return int(val)

    # ---- 命令下发 ----
    async def async_send(
        self,
        command: str,
        optimistic_key: str | None = None,
        optimistic_value: Any = None,
    ) -> None:
        """下发语义命令，并后台尽力刷新一次真实状态."""
        if optimistic_key is not None:
            self.optimistic[optimistic_key] = optimistic_value
            self.async_update_listeners()

        await self.client.async_send(COMMANDS[command])
        self.hass.async_create_task(self.async_refresh_state())

    async def async_send_temperature(self, frame_field: str, level: int) -> None:
        """下发档位调整（座温/水温/风温/风速），带上当前其他档位避免被重置.

        关键：发帧前必须确保读到真实状态（其他档位的真实值），
        否则 fallback 默认值会把其他档位重置成常温/1档。
        与小程序一致——小程序内存里始终维护所有档位最新值，发帧时全量带上。
        """
        # 若尚未读到真实状态，先查一次，确保其他档位取的是真实值而非默认值
        if self.data is None or not self.data.valid:
            await self.async_refresh_state()

        # 从「真实上报」里取其他档位；若仍无有效状态，则只用乐观值兜底，
        # 绝不写入会误重置其他档位的默认值。
        params: dict[str, Any] = {
            "water_temp": self._known_int("water_temp", 0),
            "seat_temp": self._known_int("seat_temp", 0),
            "air_temp": self._known_int("air_temp", 0),
            "wind_speed": self._known_int("wind_speed", 1),
        }
        params[frame_field] = level

        frame = build_para_setting(**params)
        await self.client.async_send(frame)
        self._wash_settings[frame_field] = level
        self.optimistic[frame_field] = level
        self.async_update_listeners()
        self.hass.async_create_task(self.async_refresh_state())

    def _wash_parameters(self) -> dict[str, int]:
        """动作帧带上当前已知档位/开关，避免启动清洗时重置用户设置."""
        return self._wash_settings.copy()

    async def async_set_wash_mode(self, mode: str, enabled: bool) -> None:
        """启动指定清洗模式，关闭时只停止当前匹配的模式."""
        if mode not in WASH_MODE_FUNCTIONS:
            return
        if enabled and (self.data is None or not self.data.valid):
            await self.async_refresh_state()
        if enabled:
            function, woman_mode = WASH_MODE_FUNCTIONS[mode]
        else:
            if self.active_work_mode != mode:
                return
            function, woman_mode = FUNC_STOP, False

        frame = build_toilet_function(
            function, woman_mode=woman_mode, **self._wash_parameters()
        )
        await self.client.async_send(frame)
        self.optimistic["work_mode"] = mode if enabled else None
        self.optimistic["moving"] = False
        self.async_update_listeners()
        self.hass.async_create_task(self.async_refresh_state())

    async def async_set_wash_moving(self, mode: str, enabled: bool) -> None:
        """在当前清洗/暖风模式间切换移动状态."""
        if mode not in WASH_MODE_FUNCTIONS:
            return
        if self.active_work_mode != mode:
            return
        if enabled:
            function = FUNC_MOVING_WASH
            woman_mode = WASH_MODE_FUNCTIONS[mode][1]
        else:
            function, woman_mode = WASH_MODE_FUNCTIONS[mode]
        frame = build_toilet_function(
            function, woman_mode=woman_mode, **self._wash_parameters()
        )
        await self.client.async_send(frame)
        self.optimistic["moving"] = enabled
        self.async_update_listeners()
        self.hass.async_create_task(self.async_refresh_state())

    async def async_set_brush_foam_level(self, level: int) -> None:
        """下发刷圈发泡档位，并保存最近选择以供 E2 回报前显示."""
        frame = build_brush_foam_setting(level)
        await self.client.async_send(frame)
        self.brush_foam_level = level
        self.optimistic["brush_foam_level"] = level
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={**self.entry.options, CONF_BRUSH_FOAM_LEVEL: level},
        )
        self.async_update_listeners()

    async def async_send_para_switch(
        self, switch_field: str, value: bool, optimistic_key: str
    ) -> None:
        """下发走 19 字节参数帧的开关，带上当前已知状态避免重置其他设置."""
        kw: dict[str, Any] = {f: self._known_int(f, 0) for f in _PARA_FIELDS}

        if switch_field in ("auto_temp", "auto_deodorization"):
            # 四季温感/铂金除臭：开/关都发同一功能码（2 / 18），参数帧不含这两个开关位
            func = 2 if switch_field == "auto_temp" else 18
            frame = build_toilet_function(func, **kw)
        else:
            kw[switch_field] = 1 if value else 0
            frame = build_toilet_function(25, **kw)

        await self.client.async_send(frame)
        if switch_field in self._wash_settings:
            self._wash_settings[switch_field] = int(value)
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

        # 若存在「不修改」的档位，发帧前必须先读到真实状态，用真实值补齐，
        # 否则 build_para_setting 会用默认值(0/1)把「不修改」的档位重置掉。
        if params and len(params) < len(level_map):
            if self.data is None or not self.data.valid:
                await self.async_refresh_state()
            for _conf_key, _reverse, field in level_map:
                if field not in params:
                    params[field] = self._known_int(field, 0 if field != "wind_speed" else 1)

        if params:
            frame = build_para_setting(**params)
            await self.client.async_send(frame)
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
