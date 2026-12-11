import asyncio
import json
import threading
import unittest
from pathlib import Path
from unittest import mock

import custom_components.hausbus.config_flow as config_flow
from custom_components.hausbus.const import DATA_BROADCAST_IP, DOMAIN

from .helpers import FakeHass, FakeHomeServer

ROOT = Path(__file__).resolve().parent.parent / "custom_components" / "hausbus"
CANNOT_CONNECT = ("Cannot open the Haus-Bus UDP connection (port 5855). "
                  "Home Assistant must run with host networking.")


class ConfigFlowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.hass = FakeHass()
        self.addCleanup(self.hass.config.cleanup)
        self.fake = FakeHomeServer()
        self.build_threads: list[str] = []

        def build(ip):
            self.build_threads.append(threading.current_thread().name)
            return self.fake

        patcher = mock.patch.object(config_flow, "build_home_server", side_effect=build)
        self.build_mock = patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        for task in self.hass.tasks:
            task.cancel()
        await asyncio.gather(*self.hass.tasks, return_exceptions=True)

    def make_flow(self):
        flow = config_flow.ConfigFlow()
        flow.hass = self.hass
        return flow

    async def test_constructor_builds_nothing(self):
        flow = self.make_flow()
        self.build_mock.assert_not_called()
        self.assertIsNone(flow.home_server)
        flow.remove_bus_event_listeners()  # tolerates home_server None

    async def test_form_without_input_builds_nothing(self):
        result = await self.make_flow().async_step_user()
        self.assertEqual(result["type"], "form")
        self.build_mock.assert_not_called()

    async def test_flow_builds_server_in_executor(self):
        self.hass.data[DOMAIN] = {DATA_BROADCAST_IP: "172.30.0.255"}
        flow = self.make_flow()
        result = await flow.async_step_user({})
        self.assertEqual(result["type"], "progress")
        self.assertEqual(self.build_mock.call_args.args, ("172.30.0.255",))
        self.assertNotEqual(self.build_threads[0], "MainThread")
        self.assertIn(("addBusEventListener", flow), self.fake.calls)
        flow.remove_bus_event_listeners()
        self.assertIn(("removeBusEventListener", flow), self.fake.calls)

    async def test_flow_without_yaml_passes_none(self):
        await self.make_flow().async_step_user({})
        self.assertEqual(self.build_mock.call_args.args, (None,))

    async def test_flow_cannot_connect(self):
        for error in (OSError("no broadcast interface found"), TimeoutError("timed out")):
            self.build_mock.side_effect = error
            with self.assertLogs(config_flow._LOGGER, "WARNING"):
                result = await self.make_flow().async_step_user({})
            self.assertEqual(result["type"], "form")
            self.assertEqual(result["step_id"], "user")
            self.assertEqual(result["errors"], {"base": "cannot_connect"})
        self.assertEqual(self.fake.calls, [])

    async def test_retry_after_cannot_connect_registers_once(self):
        flow = self.make_flow()
        self.build_mock.side_effect = [OSError("no broadcast interface found"), self.fake, self.fake]
        with self.assertLogs(config_flow._LOGGER, "WARNING"):
            await flow.async_step_user({})
        self.assertEqual((await flow.async_step_user({}))["type"], "progress")
        await flow.async_step_user({})
        self.assertEqual(self.build_mock.call_count, 2)
        self.assertEqual(self.fake.calls.count(("addBusEventListener", flow)), 1)

    def test_strings_contain_cannot_connect(self):
        for name in ("strings.json", "translations/en.json"):
            with open(ROOT / name) as f:
                self.assertEqual(json.load(f)["config"]["error"]["cannot_connect"], CANNOT_CONNECT, name)
