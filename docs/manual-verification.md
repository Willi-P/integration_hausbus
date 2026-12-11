# Manual verification (operator)

Tick off each step on the real installation.

- [ ] 1. Library: `manifest.json` points `pyhausbus` at the fork `Willi-P/PyHausBus` (fixed commit, version `1.0.75+localfix`). Home Assistant installs it by itself on the next start (needs `git` in the container; the log shows the pip install). If a previously installed PyPI `pyhausbus` 1.0.75 is already present, run `pip install --force-reinstall --no-deps` for the manifest URL once in the container. Check with `pip show pyhausbus` (version `1.0.75+localfix`).
- [ ] 2. `docker inspect` shows `"NetworkMode": "host"`. Without host networking the log shows, after 10 s, the warning mentioning `network_mode: host`.
- [ ] 3. `python -c "import netifaces"` works inside the container.
- [ ] 4. First installation / config flow: devices appear one after another; `hausbus_devices.json` is created in the config folder.
- [ ] 5. Restart Home Assistant: all entities are present immediately (not `restored`), their state is initially unknown, the log shows no `getModuleId to 0` broadcast at start (exactly one `getModuleId to <id>` per known device is expected), and the packet rate is at most 2/s (debug log `pyhausbus`, timestamps of `DATA OUT`).
- [ ] 6. A command issued during the status polling takes effect without noticeable delay.
- [ ] 7. Power off a device: after 5 attempts a warning with the device id appears and its entities become unavailable. Power it on again: `EvStarted`, entities available and refreshed.
- [ ] 8. Delete a device in Home Assistant: after a restart it does not come back if it was physically removed, and reappears immediately if it keeps sending.
- [ ] 9. Reconfigure a device (relay to dimmer, or to cover): a new entity appears, the old one is unavailable, and an info line is logged.
- [ ] 10. Remove the integration: `hausbus_devices.json` is deleted.
- [ ] 11. Watch the timing values (0.5 s / 3 x 3 s / 30 s / 5 rounds / 1 h) and adjust the constants if needed (`MIN_SEND_INTERVAL`, `REQUEST_ATTEMPTS`, `RESPONSE_TIMEOUT`, `RETRY_DELAY`, `MAX_REFRESH_ATTEMPTS`, `COOLDOWN`).
- [ ] 12. With a device unavailable (step 7), reload the integration without restarting Home Assistant: its entities start unavailable, and become available when it sends again.
- [ ] 13. With a device unavailable, press the Discover button (or call `hausbus.discover_devices`): the device is read again and, if it answers, becomes available.
- [ ] 14. Set `host:` under `hausbus:` in `configuration.yaml` to a fixed broadcast address: packets are sent to that address (debug log) and the integration starts without finding a broadcast interface.
