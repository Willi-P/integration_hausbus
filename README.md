# Haus-Bus Integration for Home Assistant

## High-Level Description

[Haus-Bus.de](https://www.haus-bus.de/) is a manufacturer of smart home components based in Germany.
This integration communicates to any of the Haus-Bus devices natively within Home assistant without communicating to any external server or cloud.

The integration works on push basis to achieve optimal performance without any latence.

## Supported Platforms
- Light  
- Switch  
- Sensor  
- Binary Sensor  
- Cover  
- Button  
- Event  

## Config Flow
This integration supports UI config flow  

1. Home Assistant → „Settings“ → „Devices and Services“ → „Add integration" → enter **Haus-Bus**   
2. Known devices are loaded from the device cache and appear immediately; new devices are added as soon as they are heard on the bus (no discovery broadcast at start)
3. In addition a button is generated to manually start the device discovery   
4. Optionally set a fixed broadcast address with `host:` under `hausbus:` in `configuration.yaml` if automatic interface detection does not fit your network


## Services

### `hausbus.discover_devices`
- Description: Manually starts a device discovery (broadcast). Newly found devices are read and added; devices marked unavailable are tried again.

### `hausbus.reset_device`
- Description: Resets the selected device controller  

## Requirements: Docker with host network

The integration talks to the Haus-Bus via UDP broadcast on port 5855. When Home Assistant runs in Docker, the container must use host networking (`network_mode: host`, or `--network host`). Otherwise no packets are received; the log then shows a warning after 10 s.

## Device cache

Known devices are stored in `hausbus_devices.json` in the Home Assistant config folder. After a restart the entities are created from this file at once (initial state unknown) and the devices are read again slowly in the background (at most 2 packets per second, commands always first). A device that does not answer is marked unavailable after 5 attempt rounds and is tried again on its next message, on `EvStarted`, on manual discovery and every hour. Sensors are never polled.

- Entities are removed only by deleting the device manually in Home Assistant; this also removes it from the cache.
- Reconfiguring a device creates new entities; the old ones stay unavailable until deleted.
- Removing the integration deletes the cache file.


## Installation

### 📦 HACS Installation (Recommended)

The easiest way to install **Hausbus* is via **[HACS (Home Assistant Community Store)](https://hacs.xyz/)**.

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=hausbus&repository=integration_hausbus&category=Integration)

### Manual Steps:

1. Ensure **[HACS](https://hacs.xyz/docs/use/download/download/#to-download-hacs)** is installed in Home Assistant.
2. Go to **HACS → Custom Repositories**.
3. Add this repository: `https://github.com/hausbus/integration_hausbus` as type `Integration`
4. Install **Hausbus** from HACS.
5. **Clear your browser cache** and reload Home Assistant.

## Supported devices
All devices shown on www.haus-bus.de are supported by this integration.
The devices are automatically detected in the local network via UDP broadcast, upon loading the integration.

## Debugging integration

If you have problems with the Hausbus integration you can add debug prints to the log.

```yaml
logger:
  default: info
  logs:
    custom_components.hausbus: debug
```

## Removal Instructions

To remove the Haus-Bus integration from Home Assistant, follow these steps:

1. Go to **Settings → Devices & Integrations** in Home Assistant.
2. Find the **Haus-Bus** integration and click **Remove**.
3. This will:
   - Unload all platforms (light, switch, sensor, etc.)
   - Deregister the `hausbus.discover_devices` service
   - Remove all Config Entries and options
   - Clean up local device registry entries

After removal, all Haus-Bus devices and settings will be fully cleaned from Home Assistant.

