"""Test package: installs the Home Assistant stubs before any test module imports the integration."""
from . import ha_stubs

ha_stubs.install()
