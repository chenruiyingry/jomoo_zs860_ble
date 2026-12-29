"""Offline BLE regressions. Run this file in a standalone Python process."""

import asyncio
import functools
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "jomoo_zs860_ble"
def module(name, **attrs):
    result = ModuleType(name)
    result.__dict__.update(attrs)
    sys.modules[name] = result
    return result

class HomeAssistantError(Exception):
    pass
class BleakError(Exception):
    pass

for name in ("homeassistant", "homeassistant.components", "homeassistant.helpers", "homeassistant.util"):
    module(name, __path__=[])
module("homeassistant.components.bluetooth", __path__=[], BluetoothScanningMode=SimpleNamespace(ACTIVE=1),
       async_process_advertisements=AsyncMock(), async_ble_device_from_address=lambda *a, **k: None,
       async_discovered_service_info=lambda *a, **k: [])
module("homeassistant.components.bluetooth.match", BluetoothCallbackMatcher=lambda **kw: kw)
module("homeassistant.config_entries", ConfigEntry=object)
module("homeassistant.core", HomeAssistant=object, callback=lambda f: f)
module("homeassistant.exceptions", HomeAssistantError=HomeAssistantError)
module("homeassistant.helpers.event", async_call_later=lambda *a: lambda: None)
module("homeassistant.util.dt")
module("bleak", __path__=[], BleakClient=object)
module("bleak.exc", BleakError=BleakError)
module("bleak_retry_connector", close_stale_connections_by_address=AsyncMock(), wait_for_disconnect=AsyncMock())
module("integration_under_test", __path__=[str(ROOT)])
ble=importlib.import_module("integration_under_test.client")
p=importlib.import_module("integration_under_test.protocol")

def report(code,*data):
    body=bytes([len(data)+4,0x21,0x92,code,*data])
    return b"\xf3\xf4"+body+bytes([sum(body)&255,0xfc])

E2=report(0xe2,0x4f,0x32,0xd3,0x24,9)
FA_ON=report(0xfa,0x4a,0xb2,0xd3,0x24,0x42,8,0,0x35)
FA_OFF=report(0xfa,0x4a,0xb2,0xd3,0x24,0x42,0,0,0x35)
E9_SEATED=report(0xe9,0x80,0,0,1,0,0)
E9_EMPTY=report(0xe9,0,0,0,1,0,0)
QUERY=p.COMMANDS["query_state"]
COUNTDOWN_QUERY = p.COMMANDS["query_countdown"]

class Tests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.background=[]
        def background(hass,coro,name,*,eager_start):
            self.assertFalse(eager_start)
            task=asyncio.create_task(coro,name=name)
            self.background.append(task)
            return task
        self.c=ble.JomooBleClient(SimpleNamespace(), "AA:BB:CC:DD:EE:FF",
                                 entry=SimpleNamespace(async_create_background_task=background))
        self.c._query_locked = functools.partial(self.c._query_locked, timeout=.015)
        self.c.async_query_state = functools.partial(self.c.async_query_state, timeout=.015)
        self.writes=[]
        self.responses=[]
        self.c._client=SimpleNamespace(is_connected=True, write_gatt_char=self.write)
    async def write(self, uuid, frame, *, response):
        self.writes.append(frame)
        if frame in (QUERY, COUNTDOWN_QUERY) and self.responses:
            reports=self.responses.pop(0)
            for item in reports:
                if item is None:
                    self.c._handle_disconnect(self.c._client)
                else:
                    self.c._handle_notify(None,bytearray(item))
    async def asyncTearDown(self):
        for task in self.background:
            task.cancel()
        await asyncio.gather(*self.background, return_exceptions=True)
    def test_valid_and_invalid_reports(self):
        for f in (E2,FA_ON,E9_SEATED):
            self.assertIsNotNone(p.parse_frame(f))
        bad_checksum=bytearray(E2)
        bad_checksum[6]^=1
        wrong_length=bytearray(FA_ON)
        wrong_length[2]-=1
        wrong_length[-2]=sum(wrong_length[2:-2])&255
        for f in (bad_checksum,wrong_length,report(0xfa,*bytes(7)),report(0xe2,*bytes(3)),QUERY,E9_SEATED[:9],b""):
            self.assertIsNone(p.parse_frame(f),f.hex())
    async def test_same_attempt_complete_in_either_order(self):
        for reports in ((E2,FA_ON),(FA_ON,E2)):
            self.responses=[reports]
            state=await self.c.async_query_state(settings=True)
            self.assertTrue(state.auto_flush and state.light_sensor and state.auto_temp)
    async def test_partial_attempts_cannot_be_combined(self):
        self.responses=[(E2,),(FA_ON,)]
        with self.assertRaises(HomeAssistantError):
            await self.c.async_send_settings(25,seat_temp=3)
        self.assertEqual(self.writes,[QUERY,QUERY])
    async def test_ignored_corruption_does_not_satisfy_query(self):
        broken=bytearray(FA_ON)
        broken[-2]^=1
        self.responses=[(E2,broken),()]
        self.assertIsNone(await self.c.async_query_state(settings=True))
    async def test_disconnect_aborts_instead_of_reconnecting_to_send(self):
        self.responses=[(E2,None)]
        with self.assertRaises(HomeAssistantError):
            await self.c.async_send_settings(25,seat_temp=3)
        self.assertEqual(self.writes,[QUERY])
    async def test_temperature_preserves_auto_flush_and_night_light(self):
        self.responses=[(FA_ON,E2)]
        await self.c.async_send_settings(25,seat_temp=3)
        changed=self.writes[-1]
        self.assertEqual(changed[5],25)
        self.assertEqual(changed[6]&3,3)
        self.assertEqual(changed[8]&0x80,0x80)
    async def test_write_preserves_reported_zero_in_either_order(self):
        e2 = report(0xe2, 0x4f, 0x32, 0xd3, 0x24, 9)
        fa = report(0xfa, 0, 0, 0, 0, 0, 0, 0, 0)
        for reports in ((e2, fa), (fa, e2)):
            self.responses = [reports]
            await self.c.async_send_settings(25, water_temp=1)
            self.assertEqual(self.writes[-1][6:12], bytes([0x15, 0, 0, 0, 0, 0]))

    async def test_full_write_does_not_fill_missing_fields_from_cache(self):
        for raw in (E2, FA_ON):
            self.c._handle_notify(None, bytearray(raw))
        self.assertEqual(self.c.state.wind_speed, 4)

        parse = p.parse_frame
        def incomplete_fa(raw):
            state = parse(raw)
            if state is not None and state.frame_cmd == 250:
                state.wind_speed = None
            return state

        self.responses = [(E2, FA_ON)]
        with patch.object(ble, "parse_frame", incomplete_fa):
            with self.assertRaisesRegex(HomeAssistantError, "Missing setting: wind_speed"):
                await self.c.async_send_settings(25, seat_temp=3)
        self.assertEqual(self.writes, [QUERY])
        self.assertEqual(self.c.state.wind_speed, 4)

    async def test_out_of_range_womens_nozzle_is_not_masked_by_later_e2(self):
        invalid_fa = report(0xfa, 0x4a, 0xb2, 0xd3, 0x2c, 0x42, 0, 0, 0x35)
        self.responses = [(invalid_fa, E2, E9_SEATED)]
        with self.assertRaisesRegex(HomeAssistantError, "Out-of-range setting: nozzle_position"):
            await self.c.async_start_personal_care("front_wash")
        self.assertEqual(self.writes, [QUERY])

    async def test_out_of_range_requested_setting_is_not_written(self):
        self.responses = [(E2, FA_ON)]
        with self.assertRaisesRegex(HomeAssistantError, "Out-of-range setting: seat_temp"):
            await self.c.async_send_settings(25, seat_temp=8)
        self.assertEqual(self.writes, [QUERY])

    async def test_stop_falls_back_if_cached_settings_fail_validation(self):
        for raw in (E2, FA_ON):
            self.c._handle_notify(None, bytearray(raw))
        self.c.state.nozzle_pos = 8
        await self.c.async_send_settings(p.FUNC_STOP)
        self.assertEqual(self.writes, [p.COMMANDS["stop"]])

    async def test_toggle_idempotent(self):
        self.responses=[(E2,FA_ON),(E2,FA_OFF)]
        await self.c.async_send_settings(2,toggle=("auto_temp",True))
        await self.c.async_send_settings(2,toggle=("auto_temp",False))
        self.assertEqual(self.writes,[QUERY,QUERY])
    async def test_toggle_changes_once(self):
        self.responses=[(E2,FA_ON),(E2,FA_OFF)]
        await self.c.async_send_settings(2,toggle=("auto_temp",False))
        await self.c.async_send_settings(2,toggle=("auto_temp",False))
        self.assertEqual([frame[5] for frame in self.writes],[0xe2,2,0xe2])
    async def test_settings_read_write_serializes_other_commands(self):
        query_written = asyncio.Event()
        finish_query = asyncio.Event()
        raw_frame = p.COMMANDS["stop"]

        async def delayed_write(uuid, frame, *, response):
            if frame == QUERY:
                query_written.set()
                await finish_query.wait()
            await self.write(uuid, frame, response=response)

        self.c._client.write_gatt_char = delayed_write
        self.responses = [(E2, FA_ON)]
        setting = asyncio.create_task(self.c.async_send_settings(25, seat_temp=3))
        await asyncio.wait_for(query_written.wait(), 1)
        other = asyncio.create_task(self.c.async_send(raw_frame))
        await asyncio.sleep(0)
        self.assertFalse(other.done())
        finish_query.set()
        await asyncio.wait_for(asyncio.gather(setting, other), 1)
        self.assertEqual([frame[5] for frame in self.writes], [0xe2, 25, raw_frame[5]])

    async def test_deodorization_toggles_only_when_fa_differs(self):
        deodorization_on = report(0xfa, 0x4a, 0xb2, 0xd3, 0x24, 0x43, 8, 0, 0x35)
        self.responses = [(E2, FA_ON), (E2, deodorization_on),
                          (E2, deodorization_on), (E2, FA_ON)]
        for enabled in (True, True, False, False):
            await self.c.async_send_settings(18, toggle=("deodorization", enabled))
        self.assertEqual([frame[5] for frame in self.writes], [0xe2, 18, 0xe2, 0xe2, 18, 0xe2])

    async def test_missing_advertisement_includes_ha_diagnostics(self):
        self.c._client = None
        intent = SimpleNamespace(CONNECTION=object())
        diagnostics = lambda hass, address, purpose: "proxy unavailable"
        with (
            patch.object(ble, "BluetoothReachabilityIntent", intent),
            patch.object(ble, "async_address_reachability_diagnostics", diagnostics),
            patch.object(self.c, "_wait_for_advertisement", AsyncMock(return_value=[])),
        ):
            with self.assertRaisesRegex(HomeAssistantError, "HA 蓝牙诊断：proxy unavailable"):
                await self.c.async_connect()

    async def test_stop_without_settings(self):
        await self.c.async_send_settings(p.FUNC_STOP)
        self.assertEqual(self.writes,[p.COMMANDS["stop"]])
    async def test_unoccupied_or_missing_occupancy_does_not_start(self):
        for responses in ([(E2,FA_ON,E9_EMPTY)],[(E2,FA_ON),(E2,FA_ON)]):
            self.responses=responses
            with self.assertRaises(HomeAssistantError):
                await self.c.async_start_personal_care("auto_rear_wash")
        self.assertTrue(all(f==QUERY for f in self.writes))
    async def test_brush_foam_write_reads_actual_e2_level(self):
        for level in (6, 9):
            self.writes.clear()
            self.responses = [(FA_ON, report(0xe2, 0x4f, 0x32, 0xd3, 0x24, level))]
            await self.c.async_set_brush_foam_level(level)
            command, query = self.writes
            self.assertEqual(command[5:-2], bytes([0x1f, 32, 128, level]))
            self.assertEqual(query, QUERY)
            self.assertEqual(self.c.state.brush_foam_level, level)

    async def test_brush_foam_mismatched_report_keeps_actual_level(self):
        self.responses = [(E2,)]
        with self.assertRaisesRegex(HomeAssistantError, "与所选档位不一致"):
            await self.c.async_set_brush_foam_level(6)
        self.assertEqual(self.c.state.brush_foam_level, 9)

    async def test_brush_foam_missing_field_cannot_confirm_cached_level(self):
        self.c._handle_notify(None, bytearray(E2))
        short_e2 = report(0xe2, 0x4f, 0x32, 0xd3, 0x24)
        self.assertIsNone(p.parse_frame(short_e2).brush_foam_level)
        self.responses = [(FA_ON, short_e2), (short_e2,)]
        with self.assertRaisesRegex(HomeAssistantError, "未收到刷圈发泡档位回报"):
            await self.c.async_set_brush_foam_level(9)
        self.assertEqual(self.c.state.brush_foam_level, 9)
        self.assertEqual(self.writes[1:], [QUERY, QUERY])

    async def test_brush_foam_rejects_unsupported_level_before_writing(self):
        with self.assertRaises(ValueError):
            await self.c.async_set_brush_foam_level(7)
        self.assertEqual(self.writes, [])

    async def test_movement_switch_uses_current_mode_to_return_to_fixed(self):
        for movement, fixed, moving, function in (
            ("wash_move", 0x20, 0xa0, 0x08),
            ("wash_move", 0x40, 0xc0, 0x0b),
            ("warm_air_move", 0x10, 0x90, 0x04),
        ):
            with self.subTest(movement=movement, function=function):
                self.writes.clear()
                def status(code):
                    return (E2, FA_ON, report(0xe9, 0x80, 0, 0, code, 0, 0))

                self.responses = [status(fixed), status(moving), status(moving), status(fixed)]
                for enabled in (True, True, False, False):
                    await self.c.async_set_care_movement(movement, enabled)
                self.assertEqual(
                    [frame[5] for frame in self.writes],
                    [0xe2, 0x05, 0xe2, 0xe2, function, 0xe2],
                )

    async def test_movement_switch_rejects_idle_automatic_and_unoccupied(self):
        for occupancy, mode, flags in (
            (0x80, 1, 0), (0x80, 0xa0, 8), (0, 0xa0, 0), (0x80, 0x90, 0),
        ):
            self.responses = [(E2, FA_ON, report(0xe9, occupancy, 0, 0, mode, flags, 0))]
            with self.assertRaises(HomeAssistantError):
                await self.c.async_set_care_movement("wash_move", False)
        self.assertEqual(self.writes, [QUERY] * 4)

    async def test_defecation_wash_movement_returns_to_fixed_mode(self):
        fixed = report(0xe9, 0x80, 0, 0, 0x20, 0x20, 0)
        moving = report(0xe9, 0x80, 0, 0, 0xa0, 0x20, 0)
        self.responses = [(E2, FA_ON, status) for status in (fixed, moving, moving, fixed)]

        for enabled, reported in ((True, False), (True, True), (False, True), (False, False)):
            await self.c.async_set_care_movement("wash_move", enabled)
            self.assertEqual(self.c.state.work_state, p.CARE_DEFECATION_WASH)
            self.assertIs(self.c.state.wash_move, reported)

        self.assertEqual([frame[5] for frame in self.writes], [0xe2, 0x05, 0xe2, 0xe2, 0x0a, 0xe2])

    async def test_defecation_wash_requires_occupied_seat(self):
        self.responses = [(E2, FA_ON, E9_EMPTY), (E2, FA_ON, E9_SEATED)]
        with self.assertRaisesRegex(HomeAssistantError, "未报告着座"):
            await self.c.async_start_personal_care("defecation_wash")
        self.assertEqual(self.writes, [QUERY])
        await self.c.async_start_personal_care("defecation_wash")
        self.assertEqual([frame[5] for frame in self.writes], [0xe2, 0xe2, 0x0a])

    def test_defecation_wash_status_takes_precedence_over_rear_wash(self):
        state = p.parse_frame(report(0xe9, 0x80, 0, 0, 0x20, 0x20, 0))
        self.assertEqual(state.work_text, "助便洗中")

    async def test_men_quick_wash_requires_fresh_occupancy_and_full_settings(self):
        self.responses = [(E2, FA_ON, E9_EMPTY), (E2, FA_ON), (E2, FA_ON)]
        for _ in range(2):
            with self.assertRaises(HomeAssistantError):
                await self.c.async_start_personal_care("men_quick_wash")
        self.assertEqual(self.writes, [QUERY, QUERY, QUERY])

    async def test_men_quick_wash_uses_custom_preset_and_existing_stop(self):
        self.responses = [(E2, FA_ON, E9_SEATED), (E2, FA_ON, E9_SEATED)]
        await self.c.async_start_personal_care("men_quick_wash")
        await self.c.async_start_personal_care("auto_rear_wash")
        custom, ordinary = self.writes[1], self.writes[3]
        self.assertEqual(custom[5:17], bytes.fromhex("0c 3f b2 c2 10 00 41 3c 00 78 00 14"))
        self.assertEqual(ordinary[11:17], bytes.fromhex("40 00 00 00 00 00"))
        await self.c.async_send_settings(p.FUNC_STOP)
        self.assertEqual(self.writes[-1][5], p.FUNC_STOP)
        self.assertEqual(self.writes[-1][11:17], bytes.fromhex("40 00 00 00 00 00"))

    async def test_men_quick_wash_live_adjustments_preserve_preset_without_restarting(self):
        preset = report(0xc2, 0, 0, 30, 0, 0x14)
        for field, level, stage, byte_index, expected in (
            ("water_temp", 2, 0x20, 6, 0x2f),
            ("air_temp", 3, 0x10, 8, 0xd3),
            ("wind_speed", 5, 0x10, 11, 0x51),
        ):
            with self.subTest(field=field):
                status = report(0xe9, 0x80, 0, 0, stage, 8, 0)
                self.responses = [(E2, FA_ON, status), (preset,)]
                self.writes.clear()
                await self.c.async_set_care_parameter(field, level)
                query, countdown_query, frame = self.writes
                self.assertEqual((query, countdown_query), (QUERY, COUNTDOWN_QUERY))
                self.assertEqual(frame[5], 0x19)
                self.assertEqual(frame[byte_index], expected)
                self.assertEqual(frame[11] & 1, 1)
                self.assertEqual(frame[12:17], bytes.fromhex("3c 00 78 00 14"))
                self.assertEqual(frame[17], sum(frame[2:17]) & 0xff)

    async def test_men_quick_wash_rejects_wrong_phase_and_phase_change(self):
        wash = report(0xe9, 0x80, 0, 0, 0x20, 8, 0)
        dry = report(0xe9, 0x80, 0, 0, 0x10, 8, 0)
        preset = report(0xc2, 0, 0, 30, 0, 0x14)
        for field, initial, countdown, message in (
            ("air_temp", wash, (preset,), "男士快洗 · 臀洗」，可调水温"),
            ("nozzle_pos", wash, (preset,), "男士快洗 · 臀洗」，可调水温"),
            ("water_temp", dry, (preset,), "男士快洗 · 暖风」，可调风温、风速"),
            ("wind_speed", dry, (E9_EMPTY, preset), "状态已变化"),
            ("water_temp", wash, (dry, preset), "阶段已切换.*男士快洗 · 暖风」，可调风温、风速，请重新操作"),
            ("wind_speed", dry, (report(0xe9, 0x80, 0, 0, 1, 8, 0), preset),
             "正在切换阶段.*重新操作"),
            ("wind_speed", dry, (report(0xe9, 0, 0, 0, 0x10, 8, 0), preset),
             "可调风温、风速。着座状态已变化.*重新操作"),
        ):
            self.writes.clear()
            self.responses = [(E2, FA_ON, initial), countdown]
            with self.assertRaisesRegex(HomeAssistantError, message):
                await self.c.async_set_care_parameter(field, 2)
            self.assertEqual(self.writes, [QUERY, COUNTDOWN_QUERY])

    async def test_native_automatic_mode_does_not_get_mens_preset_frame(self):
        wash = report(0xe9, 0x80, 0, 0, 0x20, 8, 0)
        self.responses = [(E2, FA_ON, wash), (report(0xc2, 0, 0, 30, 0, 0),)]
        await self.c.async_set_care_parameter("water_temp", 2)
        self.assertEqual(self.writes[-1][5], 0x19)
        self.assertEqual(self.writes[-1][11:17], bytes.fromhex("40 00 00 00 00 00"))

    async def test_men_quick_wash_adjustment_requires_fresh_valid_preset(self):
        dry = report(0xe9, 0x80, 0, 0, 0x10, 8, 0)
        self.c._handle_notify(None, bytearray(report(0xc2, 0, 0, 30, 0, 0x14)))
        self.responses = [(E2, FA_ON, dry), (report(0xc2, 0, 0, 30, 0, 0x15),)]
        with self.assertRaisesRegex(HomeAssistantError, "组合预设结束"):
            await self.c.async_set_care_parameter("wind_speed", 2)
        self.assertEqual(self.writes, [QUERY, COUNTDOWN_QUERY])
        self.assertIsNone(p.parse_frame(report(0xc2, 0, 0, 30, 0)))

    async def test_occupied_auto_wash(self):
        self.responses=[(E2,FA_ON,E9_SEATED)]
        await self.c.async_start_personal_care("auto_rear_wash")
        self.assertEqual(self.writes[-1][5],12)
    def test_automatic_wash_mode_persists_into_dry_and_clears_on_end(self):
        for wash_code, mode in ((32, "自动臀洗"), (64, "自动妇洗")):
            with self.subTest(mode=mode):
                self.c._state = None
                for code, flags, expected in (
                    (wash_code, 8, mode),
                    (1, 8, mode),
                    (16, 8, mode),
                    (1, 0, "未运行"),
                ):
                    self.c._handle_notify(None, bytearray(report(0xe9, 0x80, 0, 0, code, flags, 0)))
                    self.c._handle_notify(None, bytearray(FA_ON))
                    self.assertEqual(self.c._state.automatic_mode, expected)
                    if code == 16:
                        self.assertEqual(self.c._state.work_text, "暖风中")

    def test_joining_during_warm_air_does_not_guess_automatic_wash_mode(self):
        self.c._handle_notify(None, bytearray(E9_EMPTY))
        self.c._handle_notify(None, bytearray(report(0xe9, 0x80, 0, 0, 16, 8, 0)))
        self.assertIsNone(self.c._state.automatic_mode)
        self.assertEqual(self.c._state.work_text, "暖风中")

    async def test_each_care_mode_starts_only_after_a_seated_report(self):
        for mode, function in (
            ("rear_wash", 8), ("front_wash", 11), ("defecation_wash", 10),
            ("warm_air", 4), ("auto_rear_wash", 12), ("auto_front_wash", 7),
        ):
            with self.subTest(mode=mode):
                self.responses = [(E2, FA_ON, E9_EMPTY), (E2, FA_ON, E9_SEATED)]
                self.writes.clear()
                with self.assertRaisesRegex(HomeAssistantError, "未报告着座"):
                    await self.c.async_start_personal_care(mode)
                await self.c.async_start_personal_care(mode)
                self.assertEqual([frame[5] for frame in self.writes], [0xe2, 0xe2, function])
                self.assertFalse(self.c.state.care_mode_is_on(mode))

    async def test_care_modes_follow_device_and_repeated_on_does_not_restart(self):
        for mode, code, flags in (
            ("rear_wash", 0x20, 0), ("front_wash", 0x40, 0),
            ("defecation_wash", 0x20, 0x20), ("warm_air", 16, 0),
        ):
            with self.subTest(mode=mode):
                self.writes.clear()
                active = report(0xe9, 0x80, 0, 0, code, flags, 0)
                self.responses = [(E2, FA_ON, active), (active,)]
                await self.c.async_start_personal_care(mode)
                self.assertEqual(self.writes, [QUERY])
                self.assertTrue(self.c.state.care_mode_is_on(mode))
                await self.c.async_stop_personal_care(mode)
                self.assertEqual([frame[5] for frame in self.writes], [0xe2, 0xe2, 0])
                self.assertTrue(self.c.state.care_mode_is_on(mode))
                self.c._handle_notify(None, bytearray(E9_SEATED))
                self.assertFalse(self.c.state.care_mode_is_on(mode))

    async def test_automatic_modes_stay_on_through_drying_and_stop_with_fallback(self):
        for mode, wash in (("auto_rear_wash", 32), ("auto_front_wash", 64)):
            with self.subTest(mode=mode):
                self.c._state = None
                self.writes.clear()
                self.c._handle_notify(None, bytearray(report(0xe9, 0x80, 0, 0, wash, 8, 0)))
                self.c._handle_notify(None, bytearray(report(0xc2, 0, 0, 30, 0, 0)))
                drying = report(0xe9, 0x80, 0, 0, 16, 8, 0)
                self.c._handle_notify(None, bytearray(drying))
                self.assertTrue(self.c.state.care_mode_is_on(mode))
                self.assertFalse(self.c.state.care_mode_is_on("warm_air"))
                self.responses = [(drying,), (drying,)]
                await self.c.async_stop_personal_care("warm_air")
                self.assertEqual(self.writes, [QUERY])
                await self.c.async_stop_personal_care(mode)
                self.assertEqual(self.writes, [QUERY, QUERY, p.COMMANDS["stop"]])
                self.c._handle_notify(None, bytearray(E9_SEATED))
                self.assertFalse(self.c.state.care_mode_is_on(mode))

    async def test_untagged_automatic_drying_does_not_stop_an_unconfirmed_mode(self):
        drying = report(0xe9, 0x80, 0, 0, 16, 8, 0)
        self.responses = [(drying,)]
        with self.assertRaisesRegex(HomeAssistantError, "bt11"):
            await self.c.async_stop_personal_care("auto_rear_wash")
        self.assertIsNone(self.c.state.care_mode_is_on("auto_rear_wash"))
        self.assertIsNone(self.c.state.care_mode_is_on("auto_front_wash"))
        self.assertEqual(self.writes, [QUERY])

    async def test_c2_identifies_men_quick_wash_without_lighting_native_switch(self):
        published = []
        self.c.on_state = published.append
        wash = report(0xe9, 0x80, 0, 0, 0x20, 8, 0)
        dry = report(0xe9, 0x80, 0, 0, 0x10, 8, 0)
        preset = report(0xc2, 0, 0, 30, 0, 0x14)
        self.responses = [(preset,)]
        self.c._handle_notify(None, bytearray(wash))
        self.assertIsNone(self.c.state.care_mode_is_on("auto_rear_wash"))
        await asyncio.wait_for(self.c._preset_probe_task, 1)
        self.assertEqual(self.writes, [COUNTDOWN_QUERY])
        for status, label in (
            (wash, "男士快洗 · 臀洗"),
            (dry, "男士快洗 · 暖风"),
        ):
            self.c._handle_notify(None, bytearray(status))
            self.assertEqual(published[-1].work_text, label)
            self.assertEqual(published[-1].reported_automatic_mode, "男士快洗")
            self.assertFalse(published[-1].care_mode_is_on("auto_rear_wash"))
            self.assertIn(label, p.WORK_STATE_OPTIONS)

        self.c._handle_notify(None, bytearray(E9_SEATED))
        self.c._handle_notify(None, bytearray(preset))  # Late response from the ended cycle.
        self.assertEqual(published[-1].work_text, "待机")
        self.assertIsNone(published[-1].custom_preset_id)

        self.responses = [(report(0xc2, 0, 0, 30, 0, 0),)]
        self.c._handle_notify(None, bytearray(wash))
        await asyncio.wait_for(self.c._preset_probe_task, 1)
        self.assertTrue(published[-1].care_mode_is_on("auto_rear_wash"))
        self.assertEqual(published[-1].reported_automatic_mode, "自动臀洗")

    async def test_c2_identifies_men_quick_wash_when_first_report_is_drying(self):
        published = []
        self.c.on_state = published.append
        dry = report(0xe9, 0x80, 0, 0, 0x10, 8, 0)
        self.responses = [(report(0xc2, 0, 0, 30, 0, 0x14),)]
        self.c._handle_notify(None, bytearray(dry))
        await asyncio.wait_for(self.c._preset_probe_task, 1)
        self.assertEqual(published[-1].work_text, "男士快洗 · 暖风")
        self.assertFalse(published[-1].care_mode_is_on("auto_rear_wash"))

    async def test_wait_for_fresh_connectable_advertisement(self):
        peer=object()
        info=SimpleNamespace(device=peer,source="proxy",rssi=-60,connectable=True)
        mock=AsyncMock(return_value=info)
        with patch.object(ble,"async_process_advertisements",mock):
            self.assertEqual(await self.c._wait_for_advertisement(),[(peer,"proxy",-60)])
        matcher=mock.await_args.args[2]
        self.assertEqual(matcher,{"address":self.c.address})
        accepts=mock.await_args.args[1]
        self.assertTrue(accepts(info))
        self.assertFalse(accepts(SimpleNamespace(connectable=False)))
    async def test_connect_attempts_are_serialized(self):
        self.c._client=None
        started=asyncio.Event()
        release=asyncio.Event()
        async def connect():
            if self.c.connected:
                return
            started.set()
            await release.wait()
            self.c._client=SimpleNamespace(is_connected=True)
        with patch.object(self.c,"_async_connect",side_effect=connect) as mock:
            one=asyncio.create_task(self.c.async_connect())
            await started.wait()
            two=asyncio.create_task(self.c.async_connect())
            await asyncio.sleep(0)
            self.assertEqual(mock.await_count,1)
            release.set()
            await asyncio.gather(one,two)
        self.assertTrue(self.c.connected)
    async def test_reconnect_owned_by_config_entry(self):
        self.c._client=None
        with patch.object(self.c,"async_connect",side_effect=HomeAssistantError("offline")) as connect:
            self.c.start()
            await asyncio.sleep(0)
            connect.assert_awaited_once()
            task=self.c._reconnect_task
            self.assertIn(task,self.background)
            self.assertFalse(task.done())
            await self.c.async_disconnect()
            await asyncio.gather(task,return_exceptions=True)
            self.assertTrue(task.cancelled())
    async def test_retired_client_does_not_start_reconnect(self):
        current=self.c._client
        self.c._handle_disconnect(object())
        self.assertIs(self.c._client,current)
        self.assertEqual(self.background,[])
if __name__=="__main__":
    main(verbosity=2)
