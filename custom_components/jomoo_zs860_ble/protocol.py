"""九牧 ZS860 私有 BLE 协议（bleProtocol=0，对应 toilet/ToiletController.js）.

帧格式（下行）:
    F3 F4 <LEN> <BLE_ADDR> <TOILET_ADDR> <CMD> [<SUB> <VAL>...] <SUM> FC
    - 第 0/1 字节固定 F3 F4（0xF3 0xF4 帧头）
    - 第 2 字节 = 帧总长 - 4
    - 第 3 字节 = BLE_ADDRESS = 0x92 (146)
    - 第 4 字节 = 目标地址：TOILET_ADDRESS=0x21 (33) 或 BROAD_ADDRESS=0x00
    - 第 5 字节起 = 功能码 + 参数
    - 最后一字节固定 FC（0xFC 帧尾）
    - 倒数第二字节 = 校验和

校验和（BLEController.calculateChecksum）:
    SUM = sum(byte[2 .. len-3]) & 0xFF    # for (n=2; n<byteLength-2; n++) sum+=byte[n]

GATT（BLEController 基类）:
    主控:  Service 0000FFE0-..., Characteristic 0000FFE1-... (Write + Notify)
    通信:  Service 000000F0-..., Write 0000F001-..., Notify 0000F002-...
"""

from __future__ import annotations

from dataclasses import dataclass, replace

SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHARACTERISTIC_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"

BLE_ADDRESS = 0x92  # 146
TOILET_ADDRESS = 0x21  # 33
BROAD_ADDRESS = 0x00

# 19 字节动作/参数帧（_startToiletFunction）的功能码
FUNC_FLUSH_LARGE = 14
FUNC_FLUSH_SMALL = 15
FUNC_STOP = 0
FUNC_COVER_OPEN = 19
FUNC_COVER_CLOSE = 16
FUNC_RING_OPEN = 19
FUNC_RING_CLOSE = 17
FUNC_DEODORIZATION = 18
FUNC_NIGHT_LIGHT = 25
FUNC_REAR_WASH = 8
FUNC_DEFECATION_WASH = 10
FUNC_FRONT_WASH = 11
FUNC_WARM_AIR = 4
FUNC_MOVE = 5
FUNC_AUTO_REAR_WASH = 12
FUNC_AUTO_FRONT_WASH = 7
FUNC_PARA_SETTING = 25  # doParaSetting -> startToiletFunction(25)，参数下发共用

# 0x1F 系列（_set1FAction）的功能码
FUNC_1F = 0x1F


def _checksum(frame: bytearray) -> int:
    """sum(frame[2 .. len-3]) & 0xFF，对应 BLEController.calculateChecksum.

    JS: for (n=2; n < byteLength-2; n++) sum += byte[n]，即不含最后两个字节（校验+帧尾）。
    """
    return sum(frame[2:-2]) & 0xFF


def _build(toilet_addr: int, cmd: int, *values: int) -> bytes:
    """构造指令帧。values 为功能码之后的参数字节。"""
    frame = bytearray((0xF3, 0xF4, 0, BLE_ADDRESS, toilet_addr, cmd, *values))
    total_len = len(frame) + 2
    frame[2] = total_len - 4
    frame.append(0)  # 校验位占位
    frame.append(0xFC)
    frame[-2] = _checksum(frame)
    return bytes(frame)


def _build_cmd(cmd: int, *values: int) -> bytes:
    """下发到马桶（目标地址 = TOILET_ADDRESS）."""
    return _build(TOILET_ADDRESS, cmd, *values)


def _build_1f(sub: int, val: int) -> bytes:
    """0x1F 系列设置命令：_set1FAction(sub, val) -> [F3 F4 .. 1F sub val .. FC]."""
    return _build_cmd(FUNC_1F, sub, val)


BRUSH_FOAM_TEXT = {6: "6档", 9: "9档"}
BRUSH_FOAM_REVERSE = {label: level for level, label in BRUSH_FOAM_TEXT.items()}


def build_brush_foam_setting(level: int) -> bytes:
    """Set brush-ring foam with the dedicated 0x1F command."""
    if level not in BRUSH_FOAM_TEXT:
        raise ValueError(f"Unsupported brush foam level: {level}")
    return _build_cmd(FUNC_1F, 32, 128, level)


# ---- 19 字节完整参数帧（_startToiletFunction）----
def build_toilet_function(
    cmd: int,
    *,
    water_temp: int = 0,
    seat_temp: int = 0,
    air_temp: int = 0,
    wind_speed: int = 1,
    auto_cover: int = 0,
    auto_flush: int = 0,
    night_light: int = 0,
    gesture: int = 0,
    smart_power: int = 0,
    light_sensor: int = 0,
    nozzle_pos: int = 1,
    water_pressure: int = 1,
    wide_wash_level: int = 1,
    woman_mode: bool = False,
    woman_nozzle_pos: int = 1,
    woman_pressure: int = 1,
    clean_mode_id: int = 0,
    user_id: int = 0,
    wash_seconds: int = 0,
    dry_seconds: int = 0,
    custom_preset: bool = False,
) -> bytes:
    """复刻 _startToiletFunction(e) 的 19 字节帧，参数可按需覆盖.

    字段位（与小程序一致）:
      byte[6] = waterTemp<<4 | autoCover<<3 | gesture<<2 | autoFlush<<1 | nightLight
      byte[7] = smartPower<<7 | (woman?womanNozzlePos:nozzlePos)<<4 | seatTemp
      byte[8] = lightSensor<<7 | (woman?womanPressure:waterPressure)<<4 | airTemp
      byte[9] = wideWashLevel<<4
      byte[10]= 0
      byte[11]= windSpeed<<4
      byte[12..15]= 清洗/烘干时长（小端序，一般动作默认为 0）
      byte[16]= cleanModeId | userId<<4
    """
    position = woman_nozzle_pos if woman_mode else nozzle_pos
    pressure = woman_pressure if woman_mode else water_pressure
    fields = (
        ("water_temp", water_temp, 7), ("seat_temp", seat_temp, 7),
        ("air_temp", air_temp, 7), ("wind_speed", wind_speed, 7),
        ("nozzle_position", position, 7), ("water_pressure", pressure, 7),
        ("wide_wash_level", wide_wash_level, 7),
        ("auto_cover", auto_cover, 1), ("auto_flush", auto_flush, 1),
        ("night_light", night_light, 1), ("gesture", gesture, 1),
        ("smart_power", smart_power, 1), ("light_sensor", light_sensor, 1),
    )
    for field, value, maximum in fields:
        if value is None:
            raise ValueError(f"Missing setting: {field}")
        if not isinstance(value, int) or not 0 <= value <= maximum:
            raise ValueError(f"Out-of-range setting: {field}={value}")

    b6 = water_temp << 4 | auto_cover << 3 | gesture << 2 | auto_flush << 1 | night_light
    b7 = smart_power << 7 | position << 4 | seat_temp
    b8 = light_sensor << 7 | pressure << 4 | air_temp
    b9 = wide_wash_level << 4
    b10 = 0
    b11 = wind_speed << 4 | int(custom_preset)
    b16 = (clean_mode_id & 0xF) | ((user_id & 0xF) << 4)
    duration = wash_seconds.to_bytes(2, "little") + dry_seconds.to_bytes(2, "little")
    return _build_cmd(cmd, b6, b7, b8, b9, b10, b11, *duration, b16)


def build_para_setting(
    *,
    water_temp: int = 0,
    seat_temp: int = 0,
    air_temp: int = 0,
    wind_speed: int = 1,
    nozzle_pos: int = 1,
    water_pressure: int = 1,
    wide_wash_level: int = 1,
) -> bytes:
    """参数设置帧：doParaSetting -> startToiletFunction(25).

    用于座温/水温/风温/风速/喷嘴位置/水压等档位调整。
    """
    return build_toilet_function(
        FUNC_PARA_SETTING,
        water_temp=water_temp,
        seat_temp=seat_temp,
        air_temp=air_temp,
        wind_speed=wind_speed,
        nozzle_pos=nozzle_pos,
        water_pressure=water_pressure,
        wide_wash_level=wide_wash_level,
    )


# ---- 语义命令 -> 指令帧 ----
COMMANDS: dict[str, bytes] = {
    "query_countdown": _build_cmd(0xC2, 0, 0, 0, 0),
    # 状态查询（quaryDeviceState：BROAD_ADDRESS=0，功能码 226=E2）
    "query_state": _build(BROAD_ADDRESS, 226, 0, 0, 0, 0),
    # 冲水（19 字节动作帧，参数用默认值）
    "flush_large": build_toilet_function(FUNC_FLUSH_LARGE),
    "flush_small": build_toilet_function(FUNC_FLUSH_SMALL),
    "stop": build_toilet_function(FUNC_STOP),
    # 盖板/座圈（startCover/startRing）
    #  16 = 关盖板；17 = 开盖板(只开盖)；19 = 开盖板+开座圈(全开)
    #  翻盖开=17(不碰圈)，翻盖关=16，翻圈开=19(全开)，翻圈关=17(圈落下)
    "cover_open": build_toilet_function(17),
    "cover_close": build_toilet_function(16),
    "ring_open": build_toilet_function(19),
    "ring_close": build_toilet_function(17),
    # 除臭（动作）
    "deodorization": build_toilet_function(FUNC_DEODORIZATION),
    # 魔力泡（startBubble -> _set1FAction(32,1)）
    "magic_bubble": _build_1f(32, 1),
    # ---- 0x1F 系列开关 ----
    "foot_on": _build_1f(36, 1),       # setAutoFootSensor 开
    "foot_off": _build_1f(36, 2),      # 关
    "close_cover_flush_on": _build_1f(37, 1),   # setAutoCloseCoverWithFlush 开
    "close_cover_flush_off": _build_1f(37, 2),  # 关
    "auto_small_flush_on": _build_1f(37, 4),    # setAutoSmallFlush 开
    "auto_small_flush_off": _build_1f(37, 8),   # 关
    "uv_disinfect_on": _build_1f(33, 64),       # setAutoUvWaterDisinfect 开
    "uv_disinfect_off": _build_1f(33, 32),      # 关
    "atmosphere_light_on": _build_1f(51, 32),   # setAtmosphereLight 开
    "atmosphere_light_off": _build_1f(51, 16),  # 关
    "pre_wetting_on": _build_1f(48, 4),         # setPreWetting 开
    "pre_wetting_off": _build_1f(48, 0),        # 关
    "auto_bubble_on": _build_1f(32, 2),         # setAutoBubble（落座发泡）开
    "auto_bubble_off": _build_1f(32, 4),        # 关
    # ---- 走 19 字节帧的参数开关（功能码 25，通过 byte[6] 位区分）----
    "auto_flush_on": build_toilet_function(FUNC_PARA_SETTING, auto_flush=1),
    "auto_flush_off": build_toilet_function(FUNC_PARA_SETTING, auto_flush=0),
    "auto_cover_on": build_toilet_function(FUNC_PARA_SETTING, auto_cover=1),
    "auto_cover_off": build_toilet_function(FUNC_PARA_SETTING, auto_cover=0),
    "light_sensor_on": build_toilet_function(FUNC_PARA_SETTING, light_sensor=1),
    "light_sensor_off": build_toilet_function(FUNC_PARA_SETTING, light_sensor=0),
    "night_light_on": build_toilet_function(FUNC_PARA_SETTING, night_light=1),
    "night_light_off": build_toilet_function(FUNC_PARA_SETTING, night_light=0),
    # 四季温感（setAutoTemp -> startToiletCleanFunction(2, true)）
    "auto_temp_on": build_toilet_function(2),
    "auto_temp_off": build_toilet_function(2),
    # 自动除臭（setAutoDeodorization -> startToiletCleanFunction(18, true)）
    "auto_deodorization_on": build_toilet_function(18),
    "auto_deodorization_off": build_toilet_function(18),
    # 自清洁（startSelfClean：开=_set1FAction(40,128)，关=startToiletFunction(0)）
    "self_clean_on": _build_1f(40, 128),
    # 喷嘴清洁（startNozzleClean：开=startToiletCleanFunction(9)，关=startToiletFunction(0)）
    "nozzle_clean_on": build_toilet_function(9),
    # 更换喷嘴（startReplaceNozzle：开=startToiletCleanFunction(22)，关=startToiletFunction(0)）
    "replace_nozzle_on": build_toilet_function(22),
}

# 座温档位（seatTempLevel 0~5，共 6 档），与小程序 seatTempLabels / WaterTempValues 一致
SEAT_TEMP_TEXT = {0: "常温", 1: "最低", 2: "偏低", 3: "标准", 4: "偏高", 5: "最高"}
SEAT_TEMP_OPTIONS = [SEAT_TEMP_TEXT[i] for i in range(6)]
SEAT_TEMP_REVERSE = {v: k for k, v in SEAT_TEMP_TEXT.items()}

# 水温档位（waterTempLevel 0~5，共 6 档），与小程序 WaterTempValues 一致
WATER_TEMP_TEXT = {0: "常温", 1: "最低", 2: "偏低", 3: "标准", 4: "偏高", 5: "最高"}
WATER_TEMP_OPTIONS = [WATER_TEMP_TEXT[i] for i in range(6)]
WATER_TEMP_REVERSE = {v: k for k, v in WATER_TEMP_TEXT.items()}

# 风温档位（airTempLevel 0~4，共 5 档；ZS860 maxWindTempLevel=4）
AIR_TEMP_TEXT = {0: "常温", 1: "偏低", 2: "标准", 3: "偏高", 4: "最高"}
AIR_TEMP_OPTIONS = [AIR_TEMP_TEXT[i] for i in range(5)]
AIR_TEMP_REVERSE = {v: k for k, v in AIR_TEMP_TEXT.items()}

# 风速档位（windSpeedLevel 1~5，共 5 档；数值从 1 开始，对应 DataReplacement.js WindSpeedValues[P-1]）
WIND_SPEED_TEXT = {1: "1档", 2: "2档", 3: "3档", 4: "4档", 5: "5档"}
WIND_SPEED_OPTIONS = [WIND_SPEED_TEXT[i] for i in range(1, 6)]
WIND_SPEED_REVERSE = {v: k for k, v in WIND_SPEED_TEXT.items()}

CARE_IDLE = 0
CARE_WARM_AIR = 2
CARE_REAR_WASH = 3
CARE_FRONT_WASH = 4
CARE_DEFECATION_WASH = 5

CARE_MODE_BY_STATE = {
    CARE_REAR_WASH: "rear_wash",
    CARE_FRONT_WASH: "front_wash",
    CARE_DEFECATION_WASH: "defecation_wash",
    CARE_WARM_AIR: "warm_air",
}
AUTOMATIC_CARE_MODES = {"自动臀洗": "auto_rear_wash", "自动妇洗": "auto_front_wash"}

CARE_MOVEMENT_MODES = {
    "wash_move": {
        CARE_REAR_WASH: "rear_wash",
        CARE_FRONT_WASH: "front_wash",
        CARE_DEFECATION_WASH: "defecation_wash",
    },
    "warm_air_move": {CARE_WARM_AIR: "warm_air"},
}

WORK_STATE_TEXT = {
    0: "待机",
    1: "喷嘴清洁中",
    2: "暖风中",
    3: "臀洗中",
    4: "妇洗中",
    5: "助便洗中",
}
MEN_QUICK_WASH_STAGES = {
    CARE_REAR_WASH: "男士快洗 · 臀洗",
    CARE_WARM_AIR: "男士快洗 · 暖风",
}
WORK_STATE_OPTIONS = [*WORK_STATE_TEXT.values(), *MEN_QUICK_WASH_STAGES.values(), "其他"]


@dataclass
class ToiletState:
    """由上行状态帧解析出的马桶状态（E2/E9/EA/FA 等）.

    frame_cmd 标记本帧来源功能码，供合并时判断哪些字段可信。
    """

    brush_foam_level: int | None = None
    valid: bool = False
    frame_cmd: int = 0
    work_state: int = 0
    on_seat: bool = False
    care_work_state: int | None = None
    custom_preset_id: tuple[int, int] | None = None
    automatic_care: bool | None = None
    automatic_mode: str | None = None
    wash_move: bool = False
    warm_air_move: bool = False
    cover_open: bool = False
    ring_open: bool = False
    cover_running: bool = False
    ring_running: bool = False
    flushing_large: bool = False
    flushing_small: bool = False
    seat_temp: int | None = None
    water_temp: int | None = None
    air_temp: int | None = None
    wind_speed: int | None = None
    nozzle_pos: int | None = None
    water_pressure: int | None = None
    woman_nozzle_pos: int | None = None
    woman_pressure: int | None = None
    wide_wash_level: int | None = None
    gesture: bool | None = None
    night_light: bool | None = None
    light_sensor: bool | None = None
    auto_flush: bool | None = None
    auto_cover: bool | None = None
    smart_power: bool | None = None
    foot_sensor: bool = False
    auto_temp: bool = False
    auto_small_flush: bool = False
    close_cover_flush: bool = False
    self_clean: bool = False
    nozzle_clean: bool = False
    replace_nozzle: bool = False
    pre_wetting: bool = False
    open_loop_bubble: bool = False
    bubble: bool = False
    auto_bubble: bool = False
    atmosphere_light: bool = False
    deodorization: bool = False
    uv_disinfect: bool = False
    filter_insufficient: bool = False
    fault: bool = False

    def care_mode_is_on(self, mode: str) -> bool | None:
        if self.care_work_state is None:
            return None
        if not self.automatic_care:
            return CARE_MODE_BY_STATE.get(self.care_work_state) == mode
        if self.custom_preset_id == MEN_QUICK_WASH_PRESET:
            return mode == "men_quick_wash"
        if mode not in AUTOMATIC_CARE_MODES.values():
            return False
        if self.custom_preset_id is None:
            return None
        if self.custom_preset_id != (0, 0):
            return False
        active = AUTOMATIC_CARE_MODES.get(self.automatic_mode)
        return active == mode if active is not None else None

    @property
    def reported_automatic_mode(self) -> str | None:
        if self.automatic_care:
            if self.custom_preset_id == MEN_QUICK_WASH_PRESET:
                return "男士快洗"
            return self.automatic_mode if self.custom_preset_id == (0, 0) else None
        return self.automatic_mode

    @property
    def flushing(self) -> bool:
        return self.flushing_large or self.flushing_small

    @property
    def work_text(self) -> str:
        if self.automatic_care and self.custom_preset_id == MEN_QUICK_WASH_PRESET:
            stage = MEN_QUICK_WASH_STAGES.get(self.care_work_state)
            if stage is not None:
                return stage
        return WORK_STATE_TEXT.get(self.work_state, "其他")

    @property
    def seat_temp_text(self) -> str:
        return SEAT_TEMP_TEXT.get(self.seat_temp, "未知")

    @property
    def water_temp_text(self) -> str:
        return WATER_TEMP_TEXT.get(self.water_temp, "未知")

    @property
    def air_temp_text(self) -> str:
        return AIR_TEMP_TEXT.get(self.air_temp, "未知")

    @property
    def wind_speed_text(self) -> str:
        return WIND_SPEED_TEXT.get(self.wind_speed, "未知")


def _bit(byte: int, shift: int) -> bool:
    return bool((byte >> shift) & 0x01)


# 每个字段由哪些帧上报（功能码），供状态合并时判断新帧是否可信覆盖
# 250=FA, 226=E2, 234=EA, 233=E9
FRAME_FIELDS: dict[str, tuple[int, ...]] = {
    "brush_foam_level": (226,),
    "work_state": (233,),
    "care_work_state": (233,),
    "on_seat": (233,),
    "automatic_care": (233,),
    "wash_move": (233,),
    "warm_air_move": (233,),
    "cover_open": (233, 234, 226),
    "ring_open": (234, 226),
    "cover_running": (234,),
    "ring_running": (234,),
    "flushing_large": (250,),
    "flushing_small": (250,),
    "seat_temp": (250, 226),
    "water_temp": (250, 226),
    "air_temp": (250, 226),
    "wind_speed": (250,),
    "nozzle_pos": (250, 226),
    "water_pressure": (250, 226),
    "woman_nozzle_pos": (250, 226),
    "woman_pressure": (250, 226),
    "wide_wash_level": (250,),
    "gesture": (226,),
    "night_light": (226,),
    "light_sensor": (250, 226),
    "auto_flush": (250, 226),
    "auto_cover": (250, 226),
    "smart_power": (250,),
    "foot_sensor": (250,),
    "auto_temp": (250,),
    "auto_small_flush": (250,),
    "close_cover_flush": (250,),
    "pre_wetting": (250,),
    "open_loop_bubble": (250,),
    "bubble": (250,),
    "auto_bubble": (250,),
    "atmosphere_light": (250,),
    # 除臭：只认 FA(250) 的 autoDeodorization（自动除臭设置），
    # 不再用 E9(233) 的 deodorizationSwitch（正在除臭状态）覆盖它，
    # 否则两帧语义不同、先后到达会互相覆盖导致开关抖动。
    "deodorization": (250,),
    "uv_disinfect": (250,),
    "filter_insufficient": (250,),
    "fault": (233,),
    "self_clean": (233,),
    "nozzle_clean": (233,),
    "replace_nozzle": (233,),
}


def _reported_settings(state: ToiletState) -> dict[str, int | None]:
    return {
        "water_temp": state.water_temp,
        "seat_temp": state.seat_temp,
        "air_temp": state.air_temp,
        "wind_speed": state.wind_speed,
        "auto_cover": state.auto_cover,
        "auto_flush": state.auto_flush,
        "night_light": state.night_light,
        "gesture": state.gesture,
        "smart_power": state.smart_power,
        "light_sensor": state.light_sensor,
        "nozzle_pos": state.nozzle_pos,
        "water_pressure": state.water_pressure,
        "wide_wash_level": state.wide_wash_level,
    }


MEN_QUICK_WASH_PRESET = (4, 1)
MEN_QUICK_WASH_FIELDS = {
    CARE_REAR_WASH: ("water_temp",),
    CARE_WARM_AIR: ("air_temp", "wind_speed"),
}


def build_men_quick_wash_frame(function: int, state: ToiletState, **changes: int) -> bytes:
    params = _reported_settings(state)
    params.update(changes)
    mode, user = MEN_QUICK_WASH_PRESET
    return build_toilet_function(
        function, **params, clean_mode_id=mode, user_id=user,
        wash_seconds=60, dry_seconds=120, custom_preset=True,
    )


def build_personal_care(action: str, state: ToiletState) -> bytes:
    """Build the model 237373's native personal-care command from device settings."""
    if action == "men_quick_wash":
        return build_men_quick_wash_frame(
            FUNC_AUTO_REAR_WASH, state, water_temp=3, air_temp=2,
            nozzle_pos=3, water_pressure=4, wide_wash_level=1,
        )

    commands = {
        "rear_wash": FUNC_REAR_WASH,
        "defecation_wash": FUNC_DEFECATION_WASH,
        "front_wash": FUNC_FRONT_WASH,
        "warm_air": FUNC_WARM_AIR,
        "auto_rear_wash": FUNC_AUTO_REAR_WASH,
        "auto_front_wash": FUNC_AUTO_FRONT_WASH,
        "wash_move": FUNC_MOVE,
        "warm_air_move": FUNC_MOVE,
    }
    params = _reported_settings(state)
    if action in ("front_wash", "auto_front_wash"):
        params.update(
            woman_mode=True, woman_nozzle_pos=state.woman_nozzle_pos,
            woman_pressure=state.woman_pressure,
        )
    elif action == "wash_move" and state.work_state == CARE_FRONT_WASH:
        params.update(
            woman_mode=True, woman_nozzle_pos=state.woman_nozzle_pos,
            woman_pressure=state.woman_pressure,
        )
    elif action in ("warm_air", "warm_air_move"):
        params["water_pressure"] = state.wind_speed
    return build_toilet_function(commands[action], **params)



def build_settings_frame(function: int, state: ToiletState, **changes: int | bool) -> bytes:
    """Preserve reported settings in a full-length action or parameter frame."""
    params = _reported_settings(state)
    params.update(changes)
    if function == FUNC_STOP:
        return build_toilet_function(function, **params)
    if state.work_state == CARE_WARM_AIR:
        params["water_pressure"] = params["wind_speed"]
    elif state.work_state == CARE_FRONT_WASH:
        params.update(
            woman_mode=True,
            woman_nozzle_pos=state.woman_nozzle_pos,
            woman_pressure=state.woman_pressure,
        )
    return build_toilet_function(function, **params)


def build_care_parameter(state: ToiletState, field: str, level: int) -> bytes:
    """Build a parameter setting frame for a nozzle position, pressure or fan speed."""
    updated = replace(state, **{field: level})
    params = _reported_settings(updated)
    if field in ("woman_nozzle_pos", "woman_pressure") or (
        field == "wide_wash_level" and state.work_state == CARE_FRONT_WASH
    ):
        params.update(
            woman_mode=True,
            woman_nozzle_pos=updated.woman_nozzle_pos,
            woman_pressure=updated.woman_pressure,
        )
    elif field == "wind_speed":
        if state.work_state == CARE_WARM_AIR:
            params["water_pressure"] = level
        elif state.work_state == CARE_FRONT_WASH:
            params.update(
                woman_mode=True, woman_nozzle_pos=updated.woman_nozzle_pos,
                woman_pressure=updated.woman_pressure,
            )
    return build_toilet_function(FUNC_PARA_SETTING, **params)


def _parse_fa(state: ToiletState, a: bytes) -> None:
    """解析 FA(250) 帧：主参数上报（dealWithFA）。"""
    b6 = a[6]
    state.water_temp = (b6 >> 4) & 0x07
    state.auto_cover = _bit(b6, 3)
    state.auto_flush = _bit(b6, 1)

    b7 = a[7]
    state.smart_power = _bit(b7, 7)
    state.seat_temp = b7 & 0x07

    b8 = a[8]
    state.light_sensor = _bit(b8, 7)
    state.air_temp = b8 & 0x07

    state.nozzle_pos = (b7 >> 4) & 0x07
    state.water_pressure = (b8 >> 4) & 0x07
    state.woman_nozzle_pos = a[9] & 0x0F
    state.woman_pressure = (a[9] >> 4) & 0x0F

    b10 = a[10]
    state.wind_speed = (b10 >> 4) & 0x07
    state.flushing_large = _bit(b10, 3)
    state.flushing_small = _bit(b10, 2)
    state.close_cover_flush = _bit(b10, 1)
    state.deodorization = _bit(b10, 0)

    b11 = a[11]
    state.uv_disinfect = _bit(b11, 5)
    state.atmosphere_light = _bit(b11, 4)
    state.auto_temp = _bit(b11, 3)

    b12 = a[12]
    state.auto_bubble = _bit(b12, 3)
    state.bubble = _bit(b12, 2)
    state.filter_insufficient = _bit(b12, 1)
    state.open_loop_bubble = _bit(b12, 4)
    state.pre_wetting = _bit(b12, 5)

    b13 = a[13]
    state.wide_wash_level = b13 & 0x07
    state.foot_sensor = _bit(b13, 5)
    state.auto_small_flush = _bit(b13, 4)


def _parse_e2(state: ToiletState, a: bytes) -> None:
    """解析 E2(226) 帧：参数上报（dealWithE2）。"""
    b6 = a[6]
    state.water_temp = (b6 >> 4) & 0x07
    state.auto_cover = _bit(b6, 3)
    state.auto_flush = _bit(b6, 1)
    state.night_light = _bit(b6, 0)
    state.gesture = _bit(b6, 2)

    b7 = a[7]
    state.seat_temp = b7 & 0x07

    b8 = a[8]
    state.light_sensor = _bit(b8, 7)
    state.air_temp = b8 & 0x07
    state.nozzle_pos = (b7 >> 4) & 0x07
    state.water_pressure = (b8 >> 4) & 0x07
    if len(a) >= 12:
        state.woman_nozzle_pos = a[9] & 0x07
        state.woman_pressure = (a[9] >> 4) & 0x07
    if len(a) >= 13:
        state.brush_foam_level = a[10]


def _parse_ea(state: ToiletState, a: bytes) -> None:
    """解析 EA(234) 帧：盖板/座圈状态。"""
    b6 = a[6]
    state.ring_open = _bit(b6, 1)
    state.cover_open = _bit(b6, 3)
    state.cover_running = _bit(b6, 6)
    state.ring_running = _bit(b6, 5)


def _parse_e9(state: ToiletState, a: bytes) -> None:
    """解析 E9(233) 帧：工作状态/着座/故障（dealWithE9）。"""
    b6 = a[6]
    state.on_seat = _bit(b6, 7)
    # E9 byte[6] bit5 = deodorizationSwitch（当前正在除臭），
    # 语义与 FA 帧的 autoDeodorization（自动除臭设置）不同，
    # 不再写入 deodorization，避免与 FA 帧互相覆盖导致开关抖动。
    state.cover_open = _bit(b6, 3)

    # 工作状态字节（映射到简化的 work_state 枚举，见 WORK_STATE_TEXT）
    if len(a) >= 12:
        c = a[9]
        if len(a) >= 13:
            state.automatic_care = _bit(a[10], 3)
        state.nozzle_clean = c == 3
        state.replace_nozzle = c == 131
        if c == 3:
            state.work_state = 1  # 喷嘴清洁
        elif c in (16, 144):
            state.work_state = CARE_WARM_AIR
            state.warm_air_move = c == 144
        elif len(a) >= 13 and _bit(a[10], 5):
            state.work_state = CARE_DEFECATION_WASH
            state.wash_move = _bit(c, 7)
        elif c >> 5 & 1:
            state.work_state = CARE_REAR_WASH
            state.wash_move = _bit(c, 7)
        elif c >> 6 & 1:
            state.work_state = CARE_FRONT_WASH
            state.wash_move = _bit(c, 7)
        # 其余（1/2 停止待机等）保持 0 = 待机

    if len(a) >= 13:
        state.care_work_state = state.work_state

    # 自清洁开关（E9 e[11] bit0，帧足够长时才有）
    if len(a) >= 14:
        state.self_clean = _bit(a[11], 0)

    # 故障字节
    b7 = a[7]
    b8 = a[8]
    state.fault = bool((b7 & 0xFC) | b8)  # 排除着座/盖板位，只看故障位


# Each parsed payload must fit before the checksum and end marker.
_MIN_REPORT_LENGTH = {0xFA: 16, 0xE2: 12, 0xEA: 9, 0xE9: 11, 0xC2: 13}


def parse_frame(frame: bytes) -> ToiletState | None:
    """Validate and parse a complete notification from the toilet."""
    if (
        len(frame) < 8
        or frame[:2] != b"\xf3\xf4"
        or frame[-1] != 0xFC
        or frame[3] != TOILET_ADDRESS
        or frame[2] != len(frame) - 4
        or frame[-2] != _checksum(frame)
    ):
        return None

    cmd = frame[5]
    if len(frame) < _MIN_REPORT_LENGTH.get(cmd, 8):
        return None
    state = ToiletState(valid=True, frame_cmd=cmd)

    if cmd == 250:  # FA
        _parse_fa(state, frame)
    elif cmd == 226:  # E2
        _parse_e2(state, frame)
    elif cmd == 234:  # EA
        _parse_ea(state, frame)
    elif cmd == 233:  # E9
        _parse_e9(state, frame)
    elif cmd == 236:  # EC
        pass
    elif cmd == 194:  # C2 倒计时
        state.custom_preset_id = (frame[10] & 0x0F, (frame[10] >> 4) & 1)
    elif cmd == 231:  # E7 滤芯
        pass
    else:
        return None

    return state
