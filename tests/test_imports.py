import importlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "custom_components" / "hausbus" / "manifest.json"
GATEWAY_PY = ROOT / "custom_components" / "hausbus" / "gateway.py"
MODULES = ["__init__", "gateway", "config_flow", "light", "switch", "cover", "sensor",
           "binary_sensor", "event", "button", "number", "device", "entity",
           "device_trigger", "device_action"]


class ImportTest(unittest.TestCase):
    def test_all_runtime_modules_import(self):
        for m in MODULES:
            importlib.import_module("custom_components.hausbus" + ("" if m == "__init__" else "." + m))

    def test_manifest_pins_1_0_75(self):
        with open(MANIFEST) as f:
            self.assertEqual(json.load(f)["requirements"], ["pyhausbus @ git+https://github.com/Willi-P/PyHausBus@b00ea3cfa55bed072733c11ad2e5d2aff3e14762"])

    def test_uses_local_library(self):
        import pyhausbus.HomeServer as m  # namespace package without __init__.py, so use the module __file__
        self.assertTrue(m.__file__.startswith("/home/claude/projects/hausbus/src/PyHausBus/"))

    def test_gateway_has_no_absolute_self_import(self):
        with open(GATEWAY_PY) as f:
            self.assertNotIn("from custom_components.hausbus", f.read())
