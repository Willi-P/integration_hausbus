# Changelog

## Unreleased (local-fix)

- Device cache: known devices are stored in `hausbus_devices.json` in the Home Assistant config folder (JSON, version 1, written atomically). After a restart all entities are created from the cache immediately.
- No discovery broadcast at start. The "discover devices" button and the `hausbus.discover_devices` service remain for manual use.
- Throttled refresh: the library sends at most one packet every 0.5 s (commands first, then refresh requests, then status polls). A device that does not answer is retried (3 attempts of 3 s, then again after 30 s, up to 5 rounds) and is then marked unavailable. A packet from it makes its entities available again; it is read again only after `EvStarted`, a manual discovery (button or service) or its first packet after a cool-down of 1 h. After an integration reload (without HA restart), entities of an already unavailable device start unavailable.
- Status polling only for actuators and inputs (switches, lights, covers, binary sensors, number entities). Sensors are never polled. Status requests have the lowest priority and never delay commands.
- The initial state of entities is unknown (not off) until the device reports it.
- Reconfiguring a device (for example relay to dimmer or cover) creates new entities; the old ones remain as unavailable and can be deleted manually.
- Entities are only removed by manually deleting the device in Home Assistant (this also removes it from the cache). Devices that were physically removed are never deleted automatically.
- Cache entries without a device in the Home Assistant registry are discarded at start.
- Removing the integration deletes `hausbus_devices.json`.
- Requires Docker host networking (`network_mode: host`) when Home Assistant runs in a container; a warning is logged otherwise.
- Requirement `pyhausbus` points to the fork `Willi-P/PyHausBus` at a fixed commit (version `1.0.75+localfix`); Home Assistant installs it automatically, also after container recreation. Bump the commit hash in `manifest.json` when the library changes.
