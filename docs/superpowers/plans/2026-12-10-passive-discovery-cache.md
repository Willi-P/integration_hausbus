# Passive Geräteerkennung mit Cache – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Hinweise für Ausführende:** Ausführung subagent-driven. Jeder Task wird nach Abschluss von einem Opus-Reviewer gegen diesen Plan und die Spec geprüft, erst danach beginnt der nächste. Jeder Task nennt sein Repo; committet wird nur lokal auf Branch `local-fix`. **Nichts nach GitHub pushen, keine Forks anlegen.** Der Betreiber ist abwesend: Bei Blockaden (fehlende Rechte, nicht installierbare Pakete) Task als BLOCKED melden statt Umwege zu bauen.

**Goal:** Haus-Bus-Geräte und -Entitäten sind nach einem HA-Neustart sofort aus einem lokalen Cache da; Auffrischung läuft passiv, gedrosselt und mit begrenzter Wiederholung, ohne Broadcast-Discovery beim Start.

**Architecture:** Die Logik liegt in der Bibliothek `PyHausBus`: ein JSON-Cache (`DeviceCache`/`DeviceStore`), eine zentrale Sende-Warteschlange mit drei Prioritäten im `BusHandler`, ein einzelner Refresher-Thread mit Zustandsmaschine pro Gerät, der auch der einzige zustellende Thread ist. Die Integration bleibt dünn: Sie baut `HomeServer` im Executor, lädt den Cache, meldet sich nach den Plattformen als Listener an, stößt Replay und `refresh_devices` an und setzt Entitäten idempotent um (Schlüssel `(object_id, domain)`).

**Tech Stack:** Python 3.12 (lokal), `netifaces`, `threading`/`contextvars`, JSON; Tests mit stdlib `unittest` (von pytest ebenfalls sammelbar), `unittest.IsolatedAsyncioTestCase` für die Integration; Home Assistant nur als Stub.

**Spec:** `/home/claude/projects/hausbus/src/integration_hausbus/docs/superpowers/specs/2026-12-10-passive-discovery-cache-design.md` (einzige Wahrheit; Ausführende lesen Spec und Plan).

**Repos:**
- LIB = `/home/claude/projects/hausbus/src/PyHausBus` (Paket `pyhausbus/`, Version 1.0.75)
- INT = `/home/claude/projects/hausbus/src/integration_hausbus` (Komponente `custom_components/hausbus/`)

**Testbefehle (gelten für alle Tasks):**
- LIB: `cd /home/claude/projects/hausbus/src/PyHausBus && python3 -m unittest discover -s tests -t . -v` (einzeln: `python3 -m unittest tests.test_send_queue -v`)
- INT: `cd /home/claude/projects/hausbus/src/integration_hausbus && PYTHONPATH=/home/claude/projects/hausbus/src/PyHausBus python3 -m unittest discover -s tests -t . -v`
- Falls Task 1 eine venv mit pytest anlegen konnte, zusätzlich `/home/claude/projects/hausbus/src/.venv/bin/python -m pytest tests -q` im jeweiligen Repo (gleiches Ergebnis erwartet). pytest ist optional; maßgeblich ist `unittest`.

**Umgebungsbefund (geprüft 2026-12-10):** `python3` 3.12.3, `venv` vorhanden, aber kein `pip`/`ensurepip`; `netifaces` systemweit installiert; `pytest`, `voluptuous`, `homeassistant` fehlen. Ein Bootstrap von pip per Download wurde bei der Planung vom Rechtesystem abgelehnt. Deshalb: alle Tests als `unittest.TestCase`, HA und `voluptuous` werden in der Integration **immer** durch Stubs ersetzt (kein echtes HA; ein echter HA-Lauf ist Teil der manuellen Verifikation in Task 15).

## Global Constraints

- Bibliothek bleibt ohne Home Assistant nutzbar und testbar; kein Import von `homeassistant`, kein Wissen über den HA-Konfigurationsordner.
- Abhängigkeit `netifaces`; Templates werden weiter über `__file__` geladen.
- Timing-Konstanten (Modul-Konstanten, in Tests patchbar): Mindestabstand `MIN_SEND_INTERVAL = 0.5` s; `REQUEST_ATTEMPTS = 3`, `RESPONSE_TIMEOUT = 3.0` s ab tatsächlichem Senden; `RETRY_DELAY = 30.0` s; `MAX_REFRESH_ATTEMPTS = 5` pro Lauf; `COOLDOWN = 3600.0` s nach dem letzten Fehlversuch; `DELIVERY_TIMEOUT = 30.0` s für `.result()` in der Integration.
- Prioritäten: `PRIORITY_COMMAND = 1` (Standard, Bedienbefehle), `PRIORITY_REFRESH = 2`, `PRIORITY_STATUS = 3`; gesetzt nur per Kontextmanager (`contextvars`), nie über Parameter generierter Proxy-Klassen.
- Cache: JSON (kein pickle), Datei `<config>/hausbus_devices.json`, Feld `version` (Format 1), Schreiben atomar (temporäre Datei, dann `os.replace`), nie im Event-Loop.
- Kein `searchDevices` beim Start; nur Discover-Button, Service `discover_devices` und Config-Flow.
- `unique_id`-Schema `{device_id}-{typ}-{instanz}` und Entitätsnamen unverändert.
- Listener-Callbacks (`newDeviceDetected`, `deviceRefreshed`, `deviceAvailabilityChanged`) nie unter einem Lock der Bibliothek aufrufen; nur der Refresher-Thread stellt zu.
- Alle Zeitmessungen über `pyhausbus.Clock` (monoton), kein `time.time()` für Wartezeiten.
- Integration pinnt `pyhausbus==1.0.75`; die Bibliotheksversion bleibt 1.0.75.
- Keine Syntax jenseits Python 3.10 (HA-Container hat 3.12/3.13).
- Nichts pushen, nichts forken.

## Review Focus

1. **Reload der Config-Entry während einer laufenden Zustellung:** Die alte Gateway-Instanz wird mitten in `newDeviceDetected` abgemeldet; erwartet wird, dass die neue Instanz das Gerät beim Replay trotzdem bekommt (kein „delivered“ für eine abgemeldete Instanz). Test: Task 7, `test_reload_during_delivery_redelivers_to_new_listener`.
2. **Templates beim Replay noch nicht geladen:** Direkt nach dem Start lädt `Templates` in einem Hintergrund-Thread; ein Replay zu diesem Zeitpunkt würde generische Namen („Schalter 3“) und Modell `None` liefern und Entitäten umbenennen. Erwartet: Replay wartet auf die Templates. Test: Task 6, `test_channels_wait_for_templates`.
3. **Cache-Datei nicht schreibbar** (read-only Config-Ordner, Platte voll): erwartet wird, dass der Refresh im Speicher gilt, zugestellt wird, ein Fehler geloggt wird und der Refresher weiterläuft. Test: Task 3, `test_save_failure_is_logged_and_not_raised`, und Task 7, `test_unwritable_cache_still_delivers`.
4. **Fremder Busmaster sendet dauernd mit unbekannter Absender-ID** (z. B. eine zweite Steuerung oder virtuelle ID, die nie auf `getConfiguration` antwortet): erwartet werden höchstens 5 Leseversuche pro Stunde, kein Dauerstrom. Test: Task 6, `test_chatty_foreign_id_is_rate_limited`.
5. **`RemoteObjects` mit ungerader Länge** (abgeschnittenes Paket): erwartet wird, dass das letzte unvollständige Paar ignoriert wird statt `IndexError` in `getDeviceInstances` und Abbruch der Zustellung. Test: Task 6, `test_odd_length_object_list_is_tolerated`.

---

## Dateistruktur

LIB (neu): `pyhausbus/Clock.py` (Uhr, austauschbar), `pyhausbus/DeviceCache.py` (Format, Validierung, Datei-I/O), `pyhausbus/DeviceStore.py` (Speicher mit Lock, Generationen, Persistenz), `pyhausbus/SendQueue.py` (Prioritäts-Warteschlange, Kontextmanager, Sende-Hook), `pyhausbus/Refresher.py` (Refresher-Thread, Zustandsmaschine, Antwort-Zuordnung). Geändert: `BusHandler.py`, `HomeServer.py`, `Templates.py`, `IBusDeviceListener.py`, `HausBusUtils.py`, `pyproject.toml`, `README.md`. Tests: `tests/__init__.py`, `tests/support.py` (Fakes, Basisklasse), je Task eine `tests/test_*.py`.

INT (neu): `custom_components/hausbus/server.py` (Bau/Abbau von `HomeServer`, Registry-IDs), `tests/__init__.py` (installiert Stubs), `tests/ha_stubs.py`, `tests/helpers.py`, je Task eine `tests/test_*.py`, `CHANGELOG.md`, `docs/manual-verification.md`. Geändert: `manifest.json`, `__init__.py`, `config_flow.py`, `gateway.py`, `device.py`, `entity.py`, `switch.py`, `light.py`, `binary_sensor.py`, `number.py`, `cover.py`, `sensor.py`, `event.py`, `const.py`, `strings.json`, `translations/en.json`, `README.md`. Gelöscht: `custom_components/hausbus/tests/` (ersetzt durch `tests/`).

---

### Task 1: Testumgebung der Bibliothek (LIB)

**Files:**
- Create: `pyhausbus/Clock.py`, `tests/__init__.py` (leer), `tests/support.py`, `tests/test_infra.py`
- Modify: `pyhausbus/BusHandler.py:38-46` (Konstruktor), `:205-222` (`sendData`), `pyhausbus/Templates.py:27-79`, `pyproject.toml`

**Interfaces:**
- Produces:
  - `pyhausbus/Clock.py`: `class Clock` mit `monotonic() -> float`, `sleep(seconds: float) -> None`, `wait(event: threading.Event, timeout: float) -> bool`; `get_clock() -> Clock`; `set_clock(clock: Clock | None) -> None` (`None` = echte Uhr).
  - `BusHandler.autostart_threads: bool = True` (Klassenattribut). Bei `False` startet `__init__` keinen `UdpReceiveWorker` (stattdessen Null-Objekt mit no-op `wait_until_ready`/`stop`) und – ab Task 4 – keinen Sende-Thread.
  - `BusHandler._transmit(self, udpData: bytearray, targets: list[str]) -> None`: die bisherige `sendto`-Schleife (einzige Stelle, die den Socket benutzt).
  - `Templates.wait_until_loaded(self, timeout: float = 10.0) -> bool`; `_load_templates` setzt am Ende (im `finally`) ein `threading.Event`.
  - `tests/support.py`: `FakeClock(Clock)` mit `advance(seconds)`, `add_tick_hook(fn: Callable[[], None])`; `wait`/`sleep` rücken die Zeit in Schritten von `0.1` s vor und rufen nach jedem Schritt alle Hooks auf, `wait` gibt `True` zurück, sobald das Event gesetzt ist. `parse_packet(udp: bytes) -> tuple[int, int, int, bytes]` (sender_object_id, receiver_object_id, function_id, params; Layout: 2 Header-Bytes `0xef 0xef`, Kontroll-Byte, Zähler, Sender-DWord, Empfänger-DWord, Länge-Word, Function-ID). `FakeDevice` (Dataclass: `device_id`, `module_id: ModuleId`, `configuration: Configuration`, `remote_objects: RemoteObjects`, `drop: dict[int, int]` = Function-ID → Anzahl zu verwerfender Anfragen, `silent: bool`). `make_device(device_id, objects: list[tuple[int, int]], fcke=0x18, firmware=EFirmwareId.HBC, startup_delay=0) -> FakeDevice` (`objects` als Paare `(instance_id, class_id)`). `FakeNetwork` mit `devices: dict[int, FakeDevice]`, `sent: list[SentPacket]` (`SentPacket(time, receiver_device, function_id, targets)`), `transmit(udp, targets)` (zeichnet auf und beantwortet `getModuleId`=2, `getRemoteObjects`=3, `getConfiguration`=5 synchron, sofern nicht `silent`/`drop`), `emit(device_id, data, class_id=0, instance_id=1)` (Telegramm eines Geräts: `BusDataMessage` an eine Kopie von `BusHandler.getInstance().listeners`), `requests_for(device_id) -> list[int]` (Function-IDs). `BusTestCase(unittest.TestCase)`: `setUp` setzt `BusHandler._singleInstance`, `HomeServer._instance`, `ResultWorker._instance` auf `None`, leert `BusHandler.listeners`, setzt `BusHandler.autostart_threads = False`, patcht `pyhausbus.BusHandler.netifaces` (ein Interface `192.168.1.10/255.255.255.0`, Broadcast `192.168.1.255`), installiert `FakeClock` per `set_clock`, ersetzt `BusHandler._transmit` durch `FakeNetwork.transmit`, ruft `Templates.get_instance().wait_until_loaded()`; Attribute `self.clock`, `self.net`; `flush()` (Task 1: Hooks einmal ausführen; Task 4 erweitert); `tearDown` ruft `HomeServer._instance.shutdown()` falls vorhanden, sonst `BusHandler.shutdown()`, und `set_clock(None)`. `Templates._instance` bleibt über Tests hinweg geladen (Laden ist teuer und zustandslos). `setUp` merkt sich `BusHandler.autostart_threads` und `tearDown` stellt den Wert wieder her.
  - Weitere Testhelfer in `tests/support.py` (von späteren Tasks benutzt): `pkt(tag) -> bytearray` (eindeutiges Dummy-Paket für Queue-Tests); `CountingListener` (`IBusDataListener`, zählt `calls`); `SelfRemovingListener(bus)` (meldet sich in `busDataReceived` selbst ab); `RecordingListener(store_lock)` (`IBusDeviceListener`, Ereignisliste `events` mit `("new", id)`, `("refreshed", id)`, `("avail", id, bool)`, prüft bei jedem Aufruf `not store_lock.locked()`, Rückgabewert von `newDeviceDetected` über Attribut `result` steuerbar, Standard `True`; optionaler Hook `on_new(device_id)`); `write_cache(path, devices: list[FakeDevice])` (schreibt eine gültige Cache-Datei; erst ab Task 3 nutzbar).

- [ ] **Step 1: pytest-venv versuchen (optional, ein Versuch)**

Run: `python3 -m venv /home/claude/projects/hausbus/src/.venv && /home/claude/projects/hausbus/src/.venv/bin/python -m pip --version`
Expected: entweder pip-Version (dann `.venv/bin/python -m pip install pytest netifaces` und `pip install -e /home/claude/projects/hausbus/src/PyHausBus`) oder Fehler wegen fehlendem `ensurepip` (Stand der Planung). Im Fehlerfall **keinen** Download-Bootstrap versuchen; weiter nur mit `unittest`. Ergebnis im Task-Bericht nennen.

- [ ] **Step 2: Failing test schreiben** – `tests/test_infra.py`

```python
class InfraTest(BusTestCase):
    def test_command_reaches_fake_network(self):
        Controller.create(0x1234, 1).getModuleId(EIndex.RUNNING)
        self.flush()
        self.assertEqual(self.net.requests_for(0x1234), [2])
        self.assertEqual(self.net.sent[0].targets, ["192.168.1.255"])

    def test_parse_packet_roundtrip(self):
        cmd = HausBusCommand(HausBusUtils.getObjectId(0x1234, 0, 1), 5, "getConfiguration"); cmd.addByte(0); cmd._createBytes()
        sender, receiver, fn, _ = parse_packet(BusHandler.getInstance().prepareForUDP(cmd.bytes))
        self.assertEqual((HausBusUtils.getDeviceId(receiver), fn), (0x1234, 5))
        self.assertEqual(sender, HausBusUtils.HOMESERVER_OBJECT_ID)

    def test_no_receive_worker_when_autostart_disabled(self):
        self.assertNotIsInstance(BusHandler.getInstance()._receive_worker, UdpReceiveWorker)

    def test_fake_clock_wait_runs_hooks_and_advances(self):
        ev = threading.Event(); self.clock.add_tick_hook(lambda: self.clock.monotonic() >= 1.0 and ev.set())
        start = self.clock.monotonic()
        self.assertTrue(self.clock.wait(ev, 3.0))
        self.assertAlmostEqual(self.clock.monotonic() - start, 1.0, delta=0.11)
        self.assertFalse(self.clock.wait(threading.Event(), 2.0))

    def test_templates_wait_until_loaded(self):
        self.assertTrue(Templates.get_instance().wait_until_loaded(timeout=10))
        self.assertIsNotNone(Templates.get_instance().getModuleName(EFirmwareId.HBC, 0x18))
```

- [ ] **Step 3: Test laufen lassen, Fehlschlag prüfen**

Run: `python3 -m unittest tests.test_infra -v`
Expected: FAIL/ERROR (`tests.support` bzw. `pyhausbus.Clock` existiert nicht).

- [ ] **Step 4: Implementieren** – `Clock.py`, Seams in `BusHandler` (`autostart_threads`, `_transmit`), `Templates._loaded`/`wait_until_loaded`, `tests/support.py` wie unter Interfaces. `pyproject.toml`: `[tool.poetry.group.dev.dependencies] pytest = ">=8"` und `[tool.pytest.ini_options] testpaths = ["tests"]`. `.gitignore`: `.venv/` ergänzen.

- [ ] **Step 5: Tests laufen lassen**

Run: LIB-Testbefehl. Expected: 5 Tests PASS.

- [ ] **Step 6: Commit (LIB)**

```bash
git add pyhausbus/Clock.py pyhausbus/BusHandler.py pyhausbus/Templates.py pyproject.toml .gitignore tests/
git commit -m "test: add unittest infrastructure, clock and transmit seams"
```

---

### Task 2: Lauffähigkeit mit 1.0.75 – nicht blockierender Start (LIB)

**Files:**
- Modify: `pyhausbus/HomeServer.py:42-105` (`__init__`, `verifyCommunication`), `:169-177` (Listener-Abmeldung), `pyhausbus/BusHandler.py:200-201` (Iteration), `:235-236` (`removeBusEventListener`)
- Test: `tests/test_startup.py`

**Interfaces:**
- Consumes: `BusTestCase`, `FakeNetwork` (Task 1).
- Produces:
  - `HomeServer()` kehrt ohne Bus-Antwort sofort zurück (nur `wait_until_ready` des Empfängers, höchstens 5 s, darf weiter `TimeoutError`/`OSError` werfen).
  - `HomeServer.verifyCommunication(self, timeout: float = 10.0) -> None`: sendet `Controller(0).ping()`, kehrt sofort zurück, startet einen Daemon-`threading.Timer(timeout, ...)`, der eine Warnung loggt, falls bis dahin nichts empfangen wurde. Warntext enthält `"network_mode: host"`. Der Timer wird in `shutdown()` abgebrochen. Kein `setDiscoveryActive` mehr in dieser Methode.
  - `BusHandler.removeBusEventListener` und `HomeServer.removeBusDeviceListener` sind tolerant (kein `ValueError`, wenn nicht angemeldet).
  - `BusHandler.busDataReceived` iteriert über `list(self.listeners)`.

- [ ] **Step 1: Failing tests** – `tests/test_startup.py`

```python
class StartupTest(BusTestCase):
    def test_homeserver_starts_without_answer(self):
        t0 = time.perf_counter(); hs = HomeServer()
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.flush()
        self.assertEqual(self.net.requests_for(0), [127])   # ping
        self.assertFalse(hs.is_any_device_found())

    def test_silent_bus_logs_hint(self):
        hs = HomeServer()
        with self.assertLogs("pyhausbus", "WARNING") as cm:
            hs.verifyCommunication(timeout=0.05); time.sleep(0.3)
        self.assertTrue(any("network_mode: host" in m for m in cm.output))

    def test_remove_unknown_listeners_is_tolerated(self):
        hs = HomeServer(); hs.removeBusEventListener(object()); hs.removeBusDeviceListener(object())

    def test_listener_removing_itself_during_dispatch(self):
        bus = BusHandler.getInstance(); first, second = SelfRemovingListener(bus), CountingListener()
        bus.addBusEventListener(first); bus.addBusEventListener(second)
        bus.busDataReceived(getObjectId(0x10, 0, 1), HOMESERVER_OBJECT_ID, 202, bytearray([0]), "#UDP#", False)  # EvStarted
        self.assertEqual(second.calls, 1)                     # kein übersprungener Listener, kein RuntimeError
```

- [ ] **Step 2: Fehlschlag prüfen** – Run: `python3 -m unittest tests.test_startup -v`; Expected: `test_homeserver_starts_without_answer` dauert 10 s und wirft `TimeoutError`, Abmelde-Test wirft `ValueError`.

- [ ] **Step 3: Implementieren** wie unter Interfaces.

- [ ] **Step 4: Tests laufen lassen** – LIB-Testbefehl; Expected: alle PASS.

- [ ] **Step 5: Commit (LIB)** – `git commit -m "fix: non-blocking HomeServer start, tolerant listener removal"`

---

### Task 3: Cache-Format, Speicher und Rekonstruktion (LIB)

**Files:**
- Create: `pyhausbus/DeviceCache.py`, `pyhausbus/DeviceStore.py`
- Test: `tests/test_device_cache.py`, `tests/test_device_store.py`

**Interfaces:**
- Consumes: `ModuleId`, `controller.data.Configuration`, `RemoteObjects`, `EFirmwareId`, `MLogicalButtonMask`, `ESlotType`.
- Produces (`DeviceCache.py`):
  - `CACHE_FORMAT_VERSION = 1`
  - `@dataclass(frozen=True) class CachedDevice`: `device_id: int`, `name: str`, `size: int`, `major_release: int`, `minor_release: int`, `firmware_id: str` (Enum-Name), `fcke: int`, `startup_delay: int`, `object_list: tuple[int, ...]`, `last_seen: float`.
  - `CachedDevice.from_parts(device_id: int, module_id: ModuleId, configuration: Configuration, remote_objects: RemoteObjects, last_seen: float) -> CachedDevice` (ungerades letztes Byte der Objektliste wird verworfen).
  - `to_module_id() -> ModuleId`, `to_configuration() -> Configuration` (16 Argumente: `startupDelay`, `MLogicalButtonMask(0)`, `deviceId=device_id`, `reportMemoryStatusTime=0`, 8× `ESlotType.UNUSED`, `timeCorrection=0`, `reserve=0`, `dataBlockSize=0`, `FCKE`), `to_remote_objects() -> RemoteObjects` (`bytearray(object_list)`).
  - `load_cache_file(path: str) -> dict[int, CachedDevice]`: wirft nie wegen Inhalt; fehlende/kaputte Datei, falsche `version` → `{}`; ungültige Einträge einzeln verworfen.
  - `save_cache_file(path: str, devices: dict[int, CachedDevice]) -> None`: schreibt `path + ".tmp"`, dann `os.replace`; darf `OSError` werfen.
  - Dateiformat: `{"version": 1, "devices": {"<id>": {"device_id": ..., "name": ..., "size": ..., "major_release": ..., "minor_release": ..., "firmware_id": ..., "fcke": ..., "startup_delay": ..., "object_list": [...], "last_seen": ...}}}`.
  - Validierung pro Eintrag (sonst verwerfen): genau diese Felder (unbekannte Felder → verwerfen); Schlüssel == `str(device_id)`; `device_id` int (kein bool) 0..65535; `name` str, höchstens 64 Zeichen; `size` int 0..2³²−1; `major_release`, `minor_release`, `fcke`, `startup_delay` int 0..255; `firmware_id` ∈ `EFirmwareId.__members__` (nicht über `value_of`, das unbekannte Namen still auf `SER_UNKNOWN` abbildet); `object_list` Liste von int 0..255 mit gerader Länge; `last_seen` int/float ≥ 0.
- Produces (`DeviceStore.py`), `class DeviceStore` (ein `threading.Lock` für Dict-Zugriffe, ein separates Lock nur für Dateischreiben):
  - `path: str | None` (vor `load` `None` → kein Dateizugriff)
  - `load(path: str) -> int`: liest Datei, ergänzt nur IDs, die noch nicht im Speicher sind (markiert sie `from_file`), setzt `path`, speichert einmal; gibt Anzahl übernommener Einträge zurück. Zweiter Aufruf überschreibt nichts.
  - `get(device_id: int) -> CachedDevice | None`, `snapshot() -> dict[int, CachedDevice]`, `is_from_file(device_id: int) -> bool`, `generation(device_id: int) -> int`
  - `commit(entry: CachedDevice, expected_generation: int) -> bool`: `False` (nichts geändert), wenn sich die Generation geändert hat; sonst eintragen, `from_file` löschen, speichern (falls `path`), `True`.
  - `discard(device_ids: Iterable[int]) -> None`: entfernt Einträge, speichert.
  - `forget(device_id: int) -> None`: entfernt Eintrag, Generation +1, speichert.
  - `save() -> bool`: Snapshot unter Lock, Schreiben außerhalb; `OSError` → `LOGGER.error` mit Pfad, `False`.

- [ ] **Step 1: Failing tests** – `tests/test_device_cache.py`

```python
def test_roundtrip_preserves_entry(self):            # save → load gibt gleiches CachedDevice
def test_reconstruction(self):
    e = CachedDevice(0x1234, "HBC", 1000, 2, 7, "HBC", 0x18, 1, (1, 19, 2, 19), 5.0)
    m, c, r = e.to_module_id(), e.to_configuration(), e.to_remote_objects()
    self.assertEqual((m.getName(), m.getFirmwareId(), m.getMajorRelease(), m.getMinorRelease()), ("HBC", EFirmwareId.HBC, 2, 7))
    self.assertEqual((c.getFCKE(), c.getStartupDelay(), c.getDeviceId()), (0x18, 1, 0x1234))
    self.assertEqual(list(r.getObjectList()), [1, 19, 2, 19])
def test_from_parts_drops_odd_trailing_byte(self):   # RemoteObjects(bytearray([1,19,2])) → object_list == (1, 19)
def test_corrupt_json_returns_empty(self):           # Datei "{nope" → {}
def test_wrong_version_returns_empty(self):          # {"version": 2, ...} → {}
def test_invalid_entries_are_dropped_individually(self):
    # gültiger Eintrag bleibt; verworfen werden: unbekanntes Feld "x", device_id True, fcke 256,
    # firmware_id "NOPE", object_list [1,2,3], object_list ["a", 1], name 123, Schlüssel != device_id
def test_atomic_write_leaves_no_tmp_and_ignores_stale_tmp(self):
    # vorhandene "<path>.tmp" mit Müll stört load nicht; nach save existiert keine .tmp mehr
def test_not_pickle(self):                           # Datei beginnt mit "{" und ist json.loads-bar
```

`tests/test_device_store.py`:

```python
def test_commit_before_load_touches_no_file(self):   # path None, commit True, kein Datei-Schreiben (tmp_path leer)
def test_load_merges_without_overwriting(self):      # im Speicher Gerät 1 (neu), Datei hat 1 (alt) und 2 → get(1) neu, get(2) aus Datei, is_from_file(2)
def test_second_load_keeps_memory(self):
def test_commit_with_stale_generation_is_rejected(self):
    g = store.generation(5); store.forget(5)
    self.assertFalse(store.commit(entry5, g)); self.assertIsNone(store.get(5))
def test_forget_and_discard_persist(self):            # nach forget/discard enthält die Datei die IDs nicht mehr
def test_save_failure_is_logged_and_not_raised(self): # Review Focus 3
    store.load(os.path.join(readonly_dir, "c.json"))  # Verzeichnis chmod 0o500 (oder save_cache_file gepatcht: OSError)
    with self.assertLogs("pyhausbus", "ERROR"): self.assertTrue(store.commit(entry, store.generation(entry.device_id)))
    self.assertEqual(store.get(entry.device_id), entry)
```

- [ ] **Step 2: Fehlschlag prüfen** – Run: `python3 -m unittest tests.test_device_cache tests.test_device_store -v`; Expected: ImportError.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – LIB-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (LIB)** – `git commit -m "feat: JSON device cache and thread-safe device store"`

---

### Task 4: Sende-Warteschlange mit Prioritäten und Sende-Hook (LIB)

**Files:**
- Create: `pyhausbus/SendQueue.py`
- Modify: `pyhausbus/BusHandler.py` (`__init__`, `sendData`, `shutdown`), `tests/support.py` (`flush`, Tick-Hook)
- Test: `tests/test_send_queue.py`

**Interfaces:**
- Consumes: `Clock`/`get_clock` (Task 1), `BusHandler._transmit`.
- Produces (`SendQueue.py`):
  - `PRIORITY_COMMAND = 1`, `PRIORITY_REFRESH = 2`, `PRIORITY_STATUS = 3`, `MIN_SEND_INTERVAL = 0.5`
  - `priority(level: int)` – Kontextmanager (`contextvars`); `current_priority() -> int` (Standard 1)
  - `on_sent(callback: Callable[[], None])` – Kontextmanager; `current_on_sent() -> Callable[[], None] | None`
  - `class SendQueue(transmit: Callable[[bytearray], None], clock: Clock | None = None, min_interval: float | None = None)`: `put(packet: bytearray, debug: str) -> None` (liest Priorität und Hook beim Einreihen; FIFO innerhalb einer Priorität), `pump() -> bool` (sendet höchstens ein Paket, wenn seit dem letzten Senden ≥ `min_interval` vergangen ist; ruft danach den Hook des Pakets; `True` wenn gesendet), `next_due_in() -> float | None`, `__len__`, `start() -> None` (Daemon-Thread `"hausbus-send"`, Schleife wartet per `threading.Condition` bis `next_due_in` und ruft `pump`), `stop(timeout: float = 2.0) -> None`.
  - `min_interval=None` liest `MIN_SEND_INTERVAL` zur Laufzeit (patchbar).
  - Fehler in `transmit` (`OSError`) werden geloggt; das Paket gilt als gesendet (Hook feuert), der Thread läuft weiter.
- Produces (`BusHandler`): `sendData(data, debug)` reiht nur ein und kehrt sofort zurück; die Ziele werden erst beim Senden über `self._current_targets() -> list[str]` bestimmt (Task 4: bisherige Logik `broadcastIps if _discoveryActive else [broadcastIp]`; Task 8 ersetzt sie). `BusHandler.priority = staticmethod(priority)` als bequemer Zugang. `self._send_queue` startet nur bei `autostart_threads`. `shutdown()` stoppt den Sende-Thread.
- `tests/support.py`: `BusTestCase.setUp` registriert `clock.add_tick_hook(lambda: BusHandler.getInstance()._send_queue.pump())` (lazy, sobald die Instanz existiert); `flush()` rückt die Uhr in 0,5-s-Schritten vor, bis die Warteschlange leer ist (höchstens 600 s simuliert).

- [ ] **Step 1: Failing tests** – `tests/test_send_queue.py`

```python
def test_min_interval(self):          # 5 Pakete prio 3; pump bei t=0,0.2,0.5,0.7,1.0,...; gesendete Zeitpunkte paarweise ≥ 0.5 auseinander; in 2.0 s höchstens 5
def test_command_overtakes_status(self):
    for i in range(4): with priority(3): q.put(pkt(i), "s")
    q.pump()                                   # t=0: Status 0
    clock.advance(0.1); q.put(pkt("cmd"), "c") # Standardpriorität 1
    clock.advance(0.4); q.pump()
    self.assertEqual(sent[1], pkt("cmd"))      # Latenz ≤ ein Abstand
def test_fifo_within_priority(self):
def test_default_priority_is_command(self):    # current_priority() == 1 außerhalb jedes Kontexts
def test_priority_is_context_local(self):      # Thread mit priority(3) beeinflusst Hauptthread nicht
def test_hook_fires_at_transmit_not_enqueue(self):
    ev = threading.Event()
    with on_sent(ev.set): q.put(pkt(1), "x")
    self.assertFalse(ev.is_set()); q.pump(); self.assertTrue(ev.is_set())
def test_transmit_error_keeps_queue_alive(self):   # transmit wirft OSError beim 1. Paket: Hook feuert, 2. Paket geht nach 0.5 s raus, Fehler geloggt
def test_threaded_mode_real_clock(self):            # echte Uhr, min_interval 0.05, start(); 3 Pakete in ≤ 1 s gesendet, Abstände ≥ 0.045; stop() beendet Thread
def test_senddata_returns_immediately_and_uses_context_priority(self):  # BusTestCase
    with BusHandler.priority(2): Controller.create(7, 1).getModuleId(EIndex.RUNNING)
    self.assertEqual(len(self.net.sent), 0); self.assertEqual(BusHandler.getInstance()._send_queue.peek_priorities(), [2])
    self.flush(); self.assertEqual(self.net.requests_for(7), [2])
```

(`peek_priorities() -> list[int]` ist eine kleine Testhilfe an `SendQueue`, gibt die Prioritäten der wartenden Pakete in Sendereihenfolge zurück; auch Task 13 nutzt das Prinzip.)

- [ ] **Step 2: Fehlschlag prüfen** – Run: `python3 -m unittest tests.test_send_queue -v`; Expected: ImportError.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – LIB-Testbefehl; Expected: alle PASS, inklusive `test_infra` (nutzt `flush`).
- [ ] **Step 5: Commit (LIB)** – `git commit -m "feat: central send queue with priorities and sent hook"`

---

### Task 5: Refresher – Lesen, Antwort-Zuordnung, Wiederholung, Abkühlung (LIB)

Der Refresher wird hier eigenständig gebaut und getestet (ohne Verdrahtung in `HomeServer`); Task 6 verdrahtet ihn und entfernt gleichzeitig die alte Pipeline, Task 7 ergänzt die Zustellung.

**Files:**
- Create: `pyhausbus/Refresher.py`
- Test: `tests/test_refresher.py`

**Interfaces:**
- Consumes: `DeviceStore`, `CachedDevice.from_parts` (Task 3); `priority`, `on_sent`, `PRIORITY_REFRESH` (Task 4); `get_clock` (Task 1); `Controller.create(device_id, 1).getModuleId(EIndex.RUNNING)/getConfiguration()/getRemoteObjects()`.
- Produces (`Refresher.py`):
  - Konstanten `REQUEST_ATTEMPTS = 3`, `RESPONSE_TIMEOUT = 3.0`, `RETRY_DELAY = 30.0`, `MAX_REFRESH_ATTEMPTS = 5`, `COOLDOWN = 3600.0`, `SENT_TIMEOUT = 120.0` (höchste Wartezeit, bis ein Paket die Warteschlange verlassen hat; Überschreitung zählt als Fehlversuch).
  - `class RefreshState(Enum)`: `IDLE`, `SCHEDULED`, `RUNNING`, `WAITING`, `EXHAUSTED`.
  - `class DeviceRefresher(store: DeviceStore, clock: Clock | None = None, on_refreshed: Callable[[int, CachedDevice, int], None] | None = None, on_exhausted: Callable[[int], None] | None = None, on_alive: Callable[[int], None] | None = None)`
    - `notify_telegram(device_id: int, ev_started: bool = False) -> None` (UDP-Thread, nur Einplanen): EvStarted → Versuche 0, `read_ok` False; läuft gerade ein Refresh → `rerun` setzen, sonst `SCHEDULED` (auch aus `WAITING`/`EXHAUSTED`). Sonst: bei `EXHAUSTED` mit abgelaufener Abkühlung (`now - exhausted_at >= COOLDOWN`) → scharf stellen (`IDLE`, Versuche 0) und weiter auswerten; bei `WAITING`/`EXHAUSTED` → nur `on_alive` (falls vorher `on_exhausted` gemeldet), nichts einplanen; bei `IDLE` und nicht `read_ok` → `SCHEDULED`; sonst nichts. Zustand wird auch für unbekannte IDs geführt.
    - `offer_response(device_id: int, data: object) -> bool`: ordnet nach `(device_id, type(data))` (Klassenobjekt, z. B. `controller.data.Configuration`, nicht Klassenname) einem wartenden Auftrag zu, setzt dessen `threading.Event`; `True` bei Treffer.
    - `request_refresh(device_ids: Iterable[int]) -> None`: plant jede ID ein, die nicht `read_ok`, nicht `SCHEDULED`/`RUNNING` und nicht `WAITING`/`EXHAUSTED` ist.
    - `rearm_all() -> None` (manuelle Aktion): alle `WAITING`/`EXHAUSTED` → `IDLE`, Versuche 0, geplante Wiederholungen verworfen.
    - `reset_device(device_id: int) -> None`: Zustand vollständig löschen, aus Warteschlange entfernen.
    - `submit(job: Callable[[], None]) -> None`: dringender Auftrag (Replay, Zustellung, Verfügbarkeit), läuft vor jeder Auffrischung.
    - `state_of(device_id) -> RefreshState`, `attempts_of(device_id) -> int`, `is_read_ok(device_id) -> bool`
    - `run_pending() -> None`: arbeitet synchron alles ab, was jetzt fällig ist (dringende Aufträge, geplante Geräte, fällige Wiederholungen), bis nichts mehr fällig ist. Die Thread-Schleife ruft dasselbe.
    - `start() -> None` (Daemon-Thread `"hausbus-refresher"`), `stop(timeout: float = 5.0) -> bool` (`False`, wenn der Thread nicht endet).
  - Ablauf eines Refreshs (ein Gerät gleichzeitig): Generation merken; für ModuleId, Configuration, RemoteObjects je bis zu `REQUEST_ATTEMPTS`: Wartestelle scharf machen, unter `with priority(PRIORITY_REFRESH), on_sent(sent.set):` senden, `clock.wait(sent, SENT_TIMEOUT)`, dann `clock.wait(answer, RESPONSE_TIMEOUT)`. Antworten nur in den Puffer des Auftrags. Erfolg: `store.commit(CachedDevice.from_parts(...), generation)`; nur bei `True` → `read_ok`, `IDLE`, `on_refreshed(device_id, entry, generation)`; stand `rerun` an → sofort erneut `SCHEDULED`. Fehlschlag: Speicher unverändert, Versuche +1; < `MAX_REFRESH_ATTEMPTS` → `WAITING` mit Fälligkeit `now + RETRY_DELAY` (der Refresher plant selbst neu ein, auch ohne Telegramm); sonst `EXHAUSTED`, `exhausted_at = now`, `LOGGER.warning` mit Geräte-ID, `on_exhausted(device_id)`. Nach Ablauf der Abkühlung plant der Refresher **nicht** selbst ein.
  - Callbacks werden außerhalb jedes Locks aufgerufen.

Testaufbau: `BusTestCase`; `store = DeviceStore()`; `r = DeviceRefresher(store, self.clock, on_refreshed=..., on_exhausted=...)`; ein kleiner Bus-Listener leitet `msg.getData()` an `r.offer_response(device_id, data)` weiter und ruft `r.notify_telegram(device_id)` (simuliert die spätere Verdrahtung).

- [ ] **Step 1: Failing tests** – `tests/test_refresher.py`

```python
def test_unknown_device_is_read_completely(self):
    self.net.devices[0x10] = make_device(0x10, [(1, 19), (2, 19)])
    r.notify_telegram(0x10); r.run_pending()
    self.assertEqual(self.net.requests_for(0x10), [2, 5, 3])
    self.assertEqual(store.get(0x10).object_list, (1, 19, 2, 19)); self.assertTrue(r.is_read_ok(0x10))
def test_retry_on_lost_answer(self):          # drop={5: 2} → requests [2,5,5,5,3], Erfolg
def test_failed_refresh_keeps_old_entry(self):
    # store enthält alten Eintrag; drop={3: 3} → Fehlschlag, store.get unverändert, state WAITING, attempts 1
def test_timeout_counts_from_actual_send(self):
    # 10 Bedienbefehle (prio 1) vor dem Refresh in der Queue (verzögern das Refresh-Paket um ca. 5 s);
    # Antwort kommt 2.9 s nach tatsächlichem Senden (FakeDevice-Verzögerung) → kein Wiederholversuch, requests_for == [2,5,3]
def test_silent_device_retried_every_30s_max_5_then_warning(self):
    self.net.devices[0x20] = make_device(0x20, [], silent=True)
    r.request_refresh([0x20]); r.run_pending()
    for _ in range(4): self.clock.advance(30); r.run_pending()
    self.assertEqual(r.attempts_of(0x20), 5); self.assertEqual(r.state_of(0x20), RefreshState.EXHAUSTED)
    self.assertEqual(len(self.net.requests_for(0x20)), 5 * 3)          # je Versuch 3× getModuleId
    # assertLogs WARNING enthält "0x20"/"32"; on_exhausted genau einmal mit 0x20
    self.clock.advance(3600); r.run_pending(); self.assertEqual(len(self.net.requests_for(0x20)), 15)  # keine Selbst-Einplanung nach Abkühlung
def test_telegram_during_waiting_only_signals_alive(self):   # state WAITING/EXHAUSTED: notify_telegram plant nichts, on_alive nur nach on_exhausted
def test_cooldown_rearms_on_next_telegram(self):             # EXHAUSTED, +3600 s, notify_telegram → SCHEDULED, attempts 0
def test_ev_started_forces_refresh_even_when_exhausted(self):
def test_ev_started_during_refresh_reruns_after(self):
    # on_refreshed-Hook ruft beim ersten Mal r.notify_telegram(0x10, ev_started=True) → requests_for == [2,5,3,2,5,3]
def test_no_second_refresh_on_further_telegrams(self):       # 5 Telegramme nach Erfolg → requests bleiben [2,5,3]
def test_own_answers_do_not_retrigger(self):                 # Listener ruft notify_telegram auch für die Antworten → genau 3 Requests
def test_one_device_at_a_time(self):                         # 3 Geräte geplant: Requests strikt gruppiert [a,a,a,b,b,b,c,c,c]
def test_answer_classes_are_not_confused(self):              # taster.data.Configuration desselben Geräts erfüllt den Configuration-Wartepunkt nicht
def test_request_refresh_skips_read_ok_and_cooling(self):
def test_rearm_all_resets_exhausted(self):
def test_reset_device_during_refresh_discards_result(self):  # Hook nach getConfiguration-Antwort ruft store.forget + r.reset_device → nichts in store, on_refreshed nicht gerufen, state IDLE
def test_submit_runs_before_refreshes(self):
def test_refresh_uses_priority_2(self):                      # SendQueue.peek_priorities während des Refreshs == [2]
```

- [ ] **Step 2: Fehlschlag prüfen** – Run: `python3 -m unittest tests.test_refresher -v`; Expected: ImportError.
- [ ] **Step 3: Implementieren** wie unter Interfaces. `FakeDevice` bekommt bei Bedarf ein Feld `delay: float` (Antwort per Tick-Hook verzögert) – in `tests/support.py` ergänzen.
- [ ] **Step 4: Tests laufen lassen** – LIB-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (LIB)** – `git commit -m "feat: single-thread device refresher with retry and cooldown"`

---

### Task 6: HomeServer-Umbau – Ersatz der alten Pipeline (LIB)

**Files:**
- Modify: `pyhausbus/HomeServer.py` (gesamte Datei: `__init__`, `searchDevices`, `shutdown`, `get_*_from_cache`, `get_model`, `busDataReceived`; `DeviceWorker`/`DeviceCollector` `:257-461` entfernen)
- Test: `tests/test_homeserver_pipeline.py`

**Interfaces:**
- Consumes: `DeviceStore` (Task 3), `DeviceRefresher` (Task 5), `Templates.wait_until_loaded` (Task 1).
- Produces:
  - `HomeServer.__init__`: legt `self._store = DeviceStore()` und `self._refresher = DeviceRefresher(self._store, get_clock(), on_refreshed=self._on_refreshed, on_exhausted=..., on_alive=...)` an (Callbacks in Task 6 nur Logging-Platzhalter, Task 7 füllt sie); startet den Refresher nur bei `BusHandler.autostart_threads`. `_store`, `_refresher` und der Verify-Timer werden wie die bestehenden Attribute **vor** dem `try` auf `None` gesetzt, damit `shutdown()` im `except`-Pfad keinen `AttributeError` wirft und den eigentlichen `OSError`/`TimeoutError` verdeckt. `known_devices`, `module_ids`, `configurations`, `remote_objects`, `worker`, `collector` entfallen.
  - `load_cache(self, path: str) -> None` → `self._store.load(path)`.
  - `get_module_id_from_cache(device_id: int) -> ModuleId | None`, `get_configuration_from_cache(device_id: int) -> Configuration | None`: reine Lookups (über `self._store.get(...)` und Rekonstruktion), nie Busverkehr.
  - `get_model(device_id: int) -> str | None` (wartet auf Templates).
  - `getHomeassistantChannels(self, device_id: int, remoteObjects: RemoteObjects) -> list[ABusFeature]` und `getDeviceInstances(self, device_id: int, remoteObjects: RemoteObjects) -> list[ABusFeature]`: aus `DeviceWorker` verschoben, Verhalten gleich (Filter `"LogicalButton 2"`, `"Schalter 210"`, generische Namen), plus: `Templates.get_instance().wait_until_loaded()` am Anfang; Iteration nur über vollständige Paare.
  - `busDataReceived(self, msg)`: interne Geräte ignorieren; `_receivedSomething = True`; ist `msg.getData()` vom Typ `ModuleId`, `controller.data.Configuration` oder `RemoteObjects` → `self._refresher.offer_response(device_id, data)`; immer `self._refresher.notify_telegram(device_id, ev_started=isinstance(data, EvStarted))`. Keine Dateizugriffe, kein Senden.
  - `shutdown()`: Verify-Timer abbrechen, `self._refresher.stop()`, `bushandler.shutdown()`; `RuntimeError("Refresher failed to stop")`, wenn `stop` `False` liefert.
  - Ein Gerät gilt als „startbar“ nur mit vollständigem Eintrag im Store.

- [ ] **Step 1: Failing tests** – `tests/test_homeserver_pipeline.py`

```python
def test_start_from_cache_sends_zero_packets(self):
    write cache file with 3 devices; hs = HomeServer(); hs.load_cache(path); self.flush(); hs._refresher.run_pending()
    self.assertEqual([p for p in self.net.sent if p.function_id != 127], [])   # nur der Ping aus verifyCommunication
def test_unknown_device_read_after_first_telegram(self):
    self.net.devices[0x10] = make_device(0x10, [(1, 19)]); self.net.emit(0x10, SchalterEvOn(...), class_id=19); hs._refresher.run_pending()
    self.assertEqual(self.net.requests_for(0x10), [2, 5, 3])
def test_module_id_answer_does_not_start_second_read(self):  # früher DeviceCollector/DeviceWorker
    # unaufgefordertes ModuleId (wie aus searchDevices) → genau ein Refresh, requests [2,5,3]
def test_cache_lookups_send_nothing(self):
    self.assertIsNone(hs.get_configuration_from_cache(0x99)); self.assertIsNone(hs.get_module_id_from_cache(0x99)); self.flush()
    self.assertEqual(self.net.requests_for(0x99), [])
def test_channels_from_cache_entry(self):           # HBC/0x18, Objekte (1,19) → Instanz Schalter mit Template-Namen
def test_channels_wait_for_templates(self):         # Review Focus 2
    # Templates._instance durch frische Instanz ersetzen, deren _load_templates per Event künstlich 0.3 s verzögert wird;
    # getHomeassistantChannels im selben Moment aufrufen → Namen aus Template, nicht "Schalter 1"
def test_odd_length_object_list_is_tolerated(self): # Review Focus 5
    chans = hs.getHomeassistantChannels(0x10, RemoteObjects(bytearray([1, 19, 2]))); self.assertEqual(len(chans), 1)
def test_chatty_foreign_id_is_rate_limited(self):   # Review Focus 4
    # ID 0x4444 ohne FakeDevice (antwortet nie); über 2 h simuliert alle 10 s ein Telegramm, dazwischen run_pending
    reqs = self.net.requests_for(0x4444)
    self.assertLessEqual(len(reqs), 2 * MAX_REFRESH_ATTEMPTS * REQUEST_ATTEMPTS)   # höchstens 5 Versuche je Stunde
def test_no_device_worker_or_collector_left(self):  # hasattr(HomeServer module, "DeviceWorker") is False
def test_shutdown_stops_refresher_thread(self):     # autostart an für diesen Test: Thread "hausbus-refresher" endet nach shutdown()
```

- [ ] **Step 2: Fehlschlag prüfen** – Run: `python3 -m unittest tests.test_homeserver_pipeline -v`; Expected: FAIL (`load_cache` fehlt, doppelte Requests).
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – LIB-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (LIB)** – `git commit -m "refactor: replace DeviceCollector/DeviceWorker with refresher pipeline"`

---

### Task 7: Zustellung, Replay, refresh_devices, forget_device (LIB)

**Files:**
- Modify: `pyhausbus/IBusDeviceListener.py`, `pyhausbus/HomeServer.py` (Listener-Verwaltung, `_on_refreshed`, neue API, `searchDevices`)
- Test: `tests/test_delivery.py`

**Interfaces:**
- Consumes: Task 3, 5, 6.
- Produces:
  - `IBusDeviceListener.newDeviceDetected(...) -> bool | None` (abstrakt wie bisher; `False` = nicht zugestellt), neu und **nicht** abstrakt (no-op): `deviceRefreshed(self, device_id: int) -> None`, `deviceAvailabilityChanged(self, device_id: int, available: bool) -> None`. `deviceAvailabilityChanged` ist eine Ergänzung zur Spec (nötig für „erschöpft → unavailable, Telegramm → wieder verfügbar“).
  - `HomeServer.replay_known_devices(self, listener: IBusDeviceListener, allowed_ids: set[int] | None) -> None`: reiht einen dringenden Refresher-Auftrag ein. Der Auftrag verwirft (`store.discard`) Dateieinträge (`is_from_file`), deren ID nicht in `allowed_ids` ist (bei `None` kein Filter, im Lauf gelernte Einträge nie), und stellt danach jedes noch nicht zugestellte Gerät mit vollständigem Eintrag an `listener` zu – ohne `deviceRefreshed`.
  - `HomeServer.refresh_devices(self, device_ids: Iterable[int]) -> None` → `self._refresher.request_refresh(device_ids)`.
  - `HomeServer.forget_device(self, device_id: int) -> None`: `store.forget` (Datei), `refresher.reset_device`, Gerät aus der Zustellmenge entfernen. Dateizugriff → Aufrufer nutzt Executor.
  - `addBusDeviceListener(listener)`: reiht einen dringenden Auftrag ein, der alle in diesem Lauf gelesenen (`read_ok`, nicht `from_file`), noch nicht zugestellten Geräte an diesen Listener zustellt, mit `deviceRefreshed`.
  - `removeBusDeviceListener(listener)`: tolerant; erhöht `self._listener_epoch` und leert die Zustellmenge (`self._delivered: set[int]`).
  - `_deliver(device_id: int, entry: CachedDevice, generation: int, refreshed: bool, targets: list[IBusDeviceListener]) -> None` (nur Refresher-Thread): Generation prüfen; ohne Ziele nichts tun (bleibt unzugestellt); Epoche merken; `get_model`, `getHomeassistantChannels(entry.to_remote_objects())`; für jedes Ziel `newDeviceDetected(device_id, model, entry.to_module_id(), entry.to_configuration(), channels)` (Ausnahme → loggen, gilt als `False`); nur wenn kein Ziel `False` lieferte **und** Epoche und Generation unverändert sind → in `_delivered` aufnehmen und bei `refreshed` `deviceRefreshed(device_id)` je Ziel. Kein Lock während der Aufrufe.
  - `_on_refreshed(device_id, entry, generation)` → `_deliver(..., refreshed=True, targets=list(self.device_listeners))` (immer zustellen, auch wenn schon zugestellt).
  - `on_exhausted`/`on_alive` → `refresher.submit(...)` eines Auftrags, der `deviceAvailabilityChanged(device_id, False/True)` an eine Kopie der Listener meldet.
  - `searchDevices()` ruft zuerst `self._refresher.rearm_all()` (manuelle Aktion), sendet dann wie bisher.

- [ ] **Step 1: Failing tests** – `tests/test_delivery.py` (`RecordingListener` zeichnet `("new", id)`, `("refreshed", id)`, `("avail", id, bool)` auf und prüft bei jedem Aufruf `not hs._store._lock.locked()`)

```python
def test_refresh_delivers_then_refreshed(self):        # events == [("new",0x10), ("refreshed",0x10)]
def test_every_successful_refresh_delivers_again(self): # EvStarted nach Erfolg → zweites ("new",0x10)
def test_no_listener_delivers_on_registration_without_reread(self):
    refresh ohne Listener; dann addBusDeviceListener(l); run_pending → l.events == [("new",..),("refreshed",..)], requests weiterhin [2,5,3]
def test_replay_filters_file_entries_not_in_registry(self):
    Datei: 1, 2; allowed {1} → l bekommt nur 1; store.get(2) is None; Datei enthält 2 nicht mehr
def test_replay_without_registry_filter(self):          # allowed None → 1 und 2
def test_replay_keeps_devices_learned_this_run(self):   # Gerät 3 im Lauf gelesen, allowed {1} → 3 wird zugestellt
def test_replay_after_reload(self):                     # remove + neuer Listener + replay → alle erneut zugestellt
def test_parallel_telegrams_during_replay(self):
    # newDeviceDetected des Listeners ruft self.net.emit(...) für andere Geräte; danach run_pending:
    # kein RuntimeError, jedes Gerät genau einmal ("new", id) aus dem Replay
def test_replay_sends_no_packets_and_no_refreshed(self):
def test_reload_during_delivery_redelivers_to_new_listener(self):   # Review Focus 1
    # alter Listener ruft in newDeviceDetected hs.removeBusDeviceListener(self) und liefert True;
    # danach neuer Listener + replay → neuer Listener bekommt ("new", id)
def test_listener_returning_false_is_not_marked_delivered(self):    # danach replay → erneute Zustellung
def test_forget_during_refresh_does_not_reappear(self):
    # Hook nach getConfiguration-Antwort ruft hs.forget_device(0x10) → kein ("new",0x10), store/Datei ohne 0x10
    # danach Telegramm von 0x10 → wird neu gelesen und zugestellt
def test_refresh_devices_reads_registry_devices(self):  # refresh_devices([1,2]) ohne Telegramm → beide gelesen, gestaffelt (Abstände ≥ 0.5 s)
def test_startup_burst_reads_each_device_once(self):
    # 50 FakeDevices, je 10 Telegramme vor run_pending, dazu refresh_devices(alle) → je Gerät requests == [2,5,3], 50× ("new", id)
def test_exhausted_device_reports_unavailable_then_alive(self):
    # silent → 5 Fehlversuche → ("avail", id, False); dann Telegramm → ("avail", id, True); kein neuer Refresh
def test_search_devices_rearms_exhausted(self):
def test_unwritable_cache_still_delivers(self):          # Review Focus 3: save_cache_file wirft OSError → ("new", id) kommt, Refresher arbeitet nächstes Gerät ab
def test_threaded_end_to_end(self):
    # echte Uhr (set_clock(None)), MIN_SEND_INTERVAL=0.01, Refresher- und Sende-Thread gestartet; Telegramm von 0x10
    # → innerhalb 5 s ("new",0x10) und ("refreshed",0x10); shutdown() beendet beide Threads
```

- [ ] **Step 2: Fehlschlag prüfen** – Run: `python3 -m unittest tests.test_delivery -v`; Expected: FAIL (`replay_known_devices` fehlt).
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – LIB-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (LIB)** – `git commit -m "feat: refresher-driven delivery, replay, refresh_devices and forget_device"`

---

### Task 8: Broadcast-Adresse passiv lernen (LIB)

**Files:**
- Modify: `pyhausbus/BusHandler.py:77-176` (`setDiscoveryActive` entfernen, `setBroadcastIp`, `_getBroadcastIp`, Lernen in `busDataReceived`, `_current_targets`), `pyhausbus/HausBusUtils.py` (Konstante), `pyhausbus/HomeServer.py` (`is_internal_device`, `searchDevices`, Prüfung im Konstruktor)
- Test: `tests/test_broadcast.py`

**Interfaces:**
- Produces:
  - `HausBusUtils.INTERNAL_DEVICE_IDS = frozenset({HOMESERVER_DEVICE_ID, 9999, 12222})`; `HomeServer.is_internal_device` nutzt sie.
  - `BusHandler.setBroadcastIp(ip: str) -> None` setzt `broadcastIp` und `_broadcast_fixed = True`; eine feste Adresse wird nie überschrieben (weder durch Lernen noch durch `searchDevices`).
  - `_getBroadcastIp` sammelt zusätzlich `self.localIps: set[str]` und setzt `broadcastIp` **nicht** mehr auf das erste Interface; findet es keine Interfaces → `LOGGER.error`.
  - Lernen in `busDataReceived(..., sender_ip)`: bei jedem Telegramm (nicht nur bei Discovery), außer `_broadcast_fixed`, Absender-Gerät in `INTERNAL_DEVICE_IDS`, `sender_ip in self.localIps`; Broadcast des Netzes, das `sender_ip` enthält → `broadcastIp`, `_broadcast_learned = True`.
  - `_current_targets() -> list[str]`: fest oder gelernt → `[broadcastIp]`; sonst alle `broadcastIps`.
  - `has_send_targets() -> bool`; `HomeServer.__init__` wirft `OSError("no broadcast interface found")`, wenn `False` (fest gesetzte Adresse zählt als Ziel). Der Integration erscheint das als `cannot_connect` bzw. `ConfigEntryNotReady`.
  - `searchDevices` ruft kein `setDiscoveryActive` mehr.

- [ ] **Step 1: Failing tests** – `tests/test_broadcast.py` (`netifaces`-Fake mit zwei Interfaces `192.168.1.10/24` und `10.0.0.5/24`; Telegramme über `BusHandler.getInstance().busDataReceived(sender_oid, receiver_oid, fn, data, "#UDP#", False, sender_ip)` mit einem einfachen Event, z. B. `EvStarted` Function-ID 202 Klasse 0)

```python
def test_sends_to_all_until_learned(self):        # targets == ["192.168.1.255", "10.0.0.255"]
def test_learns_from_any_telegram(self):          # Telegramm von 10.0.0.77 → targets == ["10.0.0.255"]
def test_ignores_own_ip_and_internal_devices(self):  # sender_ip 192.168.1.10 bzw. Absender 9998/9999/12222 → nichts gelernt
def test_fixed_ip_is_never_overwritten(self):     # setBroadcastIp("172.30.0.255"); Telegramm 10.0.0.77; searchDevices() → targets == ["172.30.0.255"]
def test_no_interfaces_raises_oserror(self):      # netifaces ohne AF_INET → HomeServer() wirft OSError; mit setBroadcastIp vorher → kein Fehler
```

- [ ] **Step 2: Fehlschlag prüfen** – Run: `python3 -m unittest tests.test_broadcast -v`; Expected: FAIL.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – LIB-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (LIB)** – `git commit -m "feat: learn broadcast address passively, protect fixed address"`

---

### Task 9: Testumgebung der Integration, Pin 1.0.75, Import-Smoke-Test (INT)

**Files:**
- Create: `tests/__init__.py`, `tests/ha_stubs.py`, `tests/helpers.py`, `tests/test_imports.py`
- Modify: `custom_components/hausbus/manifest.json` (`"requirements": ["pyhausbus==1.0.75"]`), `custom_components/hausbus/gateway.py:57-61` (absolute Importe `custom_components.hausbus.sensor/number` → relativ `.sensor`/`.number`)
- Delete: `custom_components/hausbus/tests/_init__.py`, `custom_components/hausbus/tests/test_config_flow.py` (setzt `pytest_homeassistant_custom_component` voraus; wird in Task 10 durch `tests/test_config_flow.py` ersetzt)

**Interfaces:**
- Produces:
  - `tests/__init__.py` ruft `ha_stubs.install()` auf, bevor ein Testmodul `custom_components.hausbus` importiert. Die Stubs ersetzen `homeassistant` und `voluptuous` **immer** (auch falls installiert), damit die Tests deterministisch sind. Tests importieren ausschließlich als `custom_components.hausbus.*` (nie `hausbus.*`, sonst doppelte Module und stille `isinstance`-Fehler).
  - `ha_stubs.install()` legt per `types.ModuleType` in `sys.modules` an: `homeassistant`, `.core` (`HomeAssistant`, `ServiceCall`, `CALLBACK_TYPE`, `callback` = Identität), `.const` (`CONF_HOST`, `Platform` als `StrEnum` mit LIGHT/SWITCH/BINARY_SENSOR/SENSOR/EVENT/COVER/BUTTON/NUMBER, `LIGHT_LUX`, `PERCENTAGE`, `UnitOfTemperature`, `UnitOfPower`), `.exceptions` (`HomeAssistantError`, `ConfigEntryNotReady`), `.config_entries` (`ConfigEntry` mit `__class_getitem__`, `ConfigFlow` mit `__init_subclass__(domain=...)` und `async_show_form`/`async_show_progress`/`async_show_progress_done`/`async_create_entry`, die Dicts mit `"type"` liefern, `SOURCE_USER`), `.data_entry_flow` (`FlowResult = dict`), `.helpers` mit `config_validation` (`string`, `entity_id`), `entity` (`Entity`: `hass=None`, `entity_id=None`, `_attr_available=True`, Property `available`, `async_write_ha_state()` und `schedule_update_ha_state()` erhöhen `self._writes`), `entity_platform` (`AddEntitiesCallback`, `async_get_current_platform()` mit no-op `async_register_entity_service`), `device_registry` (`DeviceInfo = dict`, `DeviceEntry`, `DeviceRegistry`, `async_get(hass)` → `hass.device_registry`, `async_entries_for_config_entry(registry, entry_id)`), `entity_registry` (`async_get(hass)` → Objekt mit no-op `async_update_entity_options`), `typing` (`ConfigType = dict`), `homeassistant.components.<light|switch|cover|button|sensor|number|binary_sensor|event>` mit `DOMAIN` = Plattformname und Entitäts-Basisklassen (`LightEntity`, `SwitchEntity`, … als leere Klassen), Konstanten-Klassen (`ColorMode`, `CoverEntityFeature` mit `IntFlag`, `CoverDeviceClass`, `SensorDeviceClass`, `SensorStateClass`, `ATTR_BRIGHTNESS`, `ATTR_BRIGHTNESS_PCT`, `ATTR_HS_COLOR`), `homeassistant.components.device_automation.trigger.DEVICE_TRIGGER_BASE_SCHEMA` (Objekt mit `.extend()`), sowie `voluptuous` (`Schema`, `Optional`, `Required`, `All`, `Coerce`, `Range`, `In`, `Any`, `ALLOW_EXTRA` als permissive Platzhalter).
  - `tests/helpers.py`:
    - `FakeDeviceRegistry`: `async_get_or_create(config_entry_id, identifiers, manufacturer, model, name, sw_version=None, hw_version=None) -> DeviceEntry` (stabile `id` je Identifier), `async_get_device(identifiers, connections=None)`, `async_update_device(device_id, **changes)`, `devices: dict`.
    - `FakeHass`: `loop` (laufender Loop), `data = {}`, `device_registry`, `config.path(name) -> str` (temporäres Verzeichnis), `async_add_executor_job(fn, *args)` (`loop.run_in_executor`; zeichnet den Thread-Namen in `executor_calls` auf), `async_create_task`, `services` (Registrierung aufzeichnen), `bus.async_fire` (aufzeichnen), `config_entries.async_forward_entry_setups(entry, platforms)` (registriert für jede Plattform eine `FakePlatform` am Gateway aus `entry.runtime_data` und zeichnet die Reihenfolge auf), `config_entries.async_unload_platforms` → `True`, `config_entries.async_entries(domain)`.
    - `FakePlatform(domain)`: Callback für `register_platform_add_channel_callback`; setzt `entity.hass`, `entity.entity_id = f"{domain}.{unique_id}"`, ruft `await entity.async_added_to_hass()`, sammelt `entities`; doppelte `unique_id` innerhalb derselben Domain → in `hass.duplicate_unique_ids` notieren statt hinzufügen (wie HA). Optional `block: asyncio.Event` (Callback wartet darauf vor dem Hinzufügen).
    - `FakeHomeServer`: zeichnet Aufrufe in `calls: list[tuple]` auf (`addBusEventListener`, `removeBusEventListener`, `addBusDeviceListener`, `removeBusDeviceListener`, `replay_known_devices`, `refresh_devices`, `forget_device`, `load_cache`, `searchDevices`, `shutdown`); `is_internal_device` wie Bibliothek.
    - `RecordingBusHandler`: wird in `setUp` als `BusHandler._singleInstance` gesetzt; `sendData(data, debug)` zeichnet `(receiver_object_id, function_id, current_priority())` in `sent` auf (`data` ist das Paket ohne UDP-Header: Empfänger-DWord an Offset 6, Function-ID an Offset 12).
    - `make_config(device_id, startup_delay=0, fcke=0x18) -> Configuration` und `make_module_id(minor_release: int = 7) -> ModuleId` (HBC, Release 2.minor_release) über `CachedDevice(...).to_configuration()/to_module_id()` der Bibliothek; `channel(cls, device_id, instance, name)` erzeugt eine Proxy-Instanz (`Schalter`, `Dimmer`, `Taster`, `Rollladen`, `Temperatursensor`, …) mit `setName`; Kurzformen für Gerät `0x10`: `schalter(i)`, `dimmer(i)`, `taster(i)`, `rollladen(i)`, `temperatursensor(i)` (Name z. B. `"Schalter {i}"`).
    - `GatewayTestCase(unittest.IsolatedAsyncioTestCase)`: baut in `asyncSetUp` `FakeHass`, `FakeHomeServer`, `RecordingBusHandler`, Config-Entry-Stub und `HausbusGateway(hass, entry, fake)`, registriert für jede Domain (`light`, `switch`, `cover`, `sensor`, `number`, `binary_sensor`, `button`, `EVENTS`) eine `FakePlatform` (`self.platforms[domain]`); Methoden `async deliver(device_id, channels, startup_delay=0, minor_release=7) -> bool` (`await asyncio.to_thread(gateway.newDeviceDetected, device_id, model, make_module_id(minor_release), make_config(device_id, startup_delay), channels)`), `msg(object_id, data) -> BusDataMessage`, `entities_of(device_id) -> list[HausbusEntity]` (aktive Entitäten aus `channels` und `events`), `device_of(key) -> int` (Geräte-ID aus dem `object_id` eines `registered_channels`-Schlüssels). Tasks 10–14 erben davon.

- [ ] **Step 1: Failing test** – `tests/test_imports.py`

```python
class ImportTest(unittest.TestCase):
    def test_all_runtime_modules_import(self):
        for m in ["__init__", "gateway", "config_flow", "light", "switch", "cover", "sensor", "binary_sensor", "event", "button", "number", "device", "entity", "device_trigger", "device_action"]:
            importlib.import_module("custom_components.hausbus" + ("" if m == "__init__" else "." + m))
    def test_manifest_pins_1_0_75(self):
        self.assertEqual(json.load(open(MANIFEST))["requirements"], ["pyhausbus==1.0.75"])
    def test_uses_local_library(self):
        import pyhausbus.HomeServer as m   # pyhausbus ist ein Namespace-Paket (kein __init__.py), daher Modul-__file__
        self.assertTrue(m.__file__.startswith("/home/claude/projects/hausbus/src/PyHausBus/"))
    def test_gateway_has_no_absolute_self_import(self):
        self.assertNotIn("from custom_components.hausbus", open(GATEWAY_PY).read())
```

- [ ] **Step 2: Fehlschlag prüfen** – INT-Testbefehl; Expected: FAIL (Stubs fehlen bzw. Pin 1.0.52).
- [ ] **Step 3: Implementieren** – Stubs/Helfer wie unter Interfaces; Pin; relative Importe; alten Testordner löschen. Fehlt beim Import ein Name, den Stub ergänzen (nie Produktionscode an Stubs anpassen).
- [ ] **Step 4: Tests laufen lassen** – INT-Testbefehl; Expected: 4 PASS.
- [ ] **Step 5: Commit (INT)** – `git commit -m "test: HA stubs and import smoke test; pin pyhausbus 1.0.75"`

---

### Task 10: Setup, Config-Flow, Unload, Entfernen (INT)

**Files:**
- Create: `custom_components/hausbus/server.py`, `tests/test_setup.py`, `tests/test_config_flow.py`
- Modify: `custom_components/hausbus/__init__.py` (gesamt), `config_flow.py:34-50`, `:94-98`, `gateway.py:72-104` (Konstruktor, Button, neue `start`/`close`), `const.py`, `strings.json`, `translations/en.json`

**Interfaces:**
- Consumes: `HomeServer.load_cache`, `replay_known_devices`, `refresh_devices`, `removeBusDeviceListener`, `shutdown`, `BusHandler.setBroadcastIp` (Tasks 2, 6, 7, 8).
- Produces:
  - `const.py`: `CACHE_FILE_NAME = "hausbus_devices.json"`, `DATA_BROADCAST_IP = "broadcast_ip"`.
  - `server.py`: `build_home_server(fixed_broadcast_ip: str | None) -> HomeServer` (setzt bei Bedarf `BusHandler.getInstance().setBroadcastIp(ip)`, dann `HomeServer()`; nur im Executor aufrufen); `shutdown_and_delete_cache(path: str) -> None` (`HomeServer._instance.shutdown()` falls vorhanden, danach Datei löschen, `FileNotFoundError` ignorieren); `registry_device_ids(hass, entry) -> set[int]` (`async_entries_for_config_entry`, Identifier `(DOMAIN, x)`, `int(x)` mit `ValueError`/`TypeError` → überspringen).
  - `HausbusGateway(hass, config_entry, home_server: HomeServer)`: meldet im Konstruktor **nichts** an; `closed: bool = False`; `createDiscoveryButton() -> None` (Button bleibt, Callback `await hass.async_add_executor_job(home_server.searchDevices)`, **kein** automatisches Discovery); `start(allowed_ids: set[int] | None, refresh_ids: list[int]) -> None` (in dieser Reihenfolge: `addBusEventListener(self)`, `addBusDeviceListener(self)`, `replay_known_devices(self, allowed_ids)`, `refresh_devices(refresh_ids)`); `close() -> None` (`closed = True`, dann `removeBusEventListener(self)`, `removeBusDeviceListener(self)`); `newDeviceDetected` kehrt mit `False` zurück, wenn `closed`.
  - `__init__.py`:
    - `async_setup`: speichert `CONF_HOST` aus YAML unter `hass.data[DOMAIN][DATA_BROADCAST_IP]` (kein `BusHandler` im Event-Loop); registriert `discover_devices` (`await hass.async_add_executor_job(gateway.home_server.searchDevices)`) und `reset_device`.
    - `async_setup_entry`: `home_server = await hass.async_add_executor_job(build_home_server, hass.data[DOMAIN].get(DATA_BROADCAST_IP))` (in jedem Versuch); `TimeoutError`/`OSError` → `ConfigEntryNotReady`; `await hass.async_add_executor_job(home_server.load_cache, hass.config.path(CACHE_FILE_NAME))`; Gateway bauen; `runtime_data`; `await async_forward_entry_setups`; `gateway.createDiscoveryButton()`; `ids = registry_device_ids(...)`; `gateway.start(ids or None, sorted(ids))`. Der Lesezugriff auf `hass.data[DOMAIN]["host"]` entfällt.
    - `async_unload_entry`: `gateway.close()` zuerst, dann `async_unload_platforms`; Services werden **nicht** entfernt (bleiben aus `async_setup`); wartet nicht auf den Refresher.
    - `async_remove_entry(hass, entry)` (neu): `await hass.async_add_executor_job(shutdown_and_delete_cache, hass.config.path(CACHE_FILE_NAME))`.
  - `config_flow.py`: kein `HomeServer()` im Konstruktor; in `async_step_user` (bei Eingabe) `self.home_server = await self.hass.async_add_executor_job(build_home_server, self.hass.data.get(DOMAIN, {}).get(DATA_BROADCAST_IP))`, `TimeoutError`/`OSError` → `async_show_form(step_id="user", errors={"base": "cannot_connect"})`; danach `addBusEventListener(self)`; `remove_bus_event_listeners` toleriert `home_server is None`.
  - `strings.json`/`translations/en.json`: `config.error.cannot_connect` = `"Cannot open the Haus-Bus UDP connection (port 5855). Home Assistant must run with host networking."`

- [ ] **Step 1: Failing tests** – `tests/test_setup.py` (`unittest.IsolatedAsyncioTestCase`; `build_home_server` gepatcht → `FakeHomeServer`)

```python
async def test_home_server_built_in_executor_with_fixed_ip(self):
    hass.data[DOMAIN] = {DATA_BROADCAST_IP: "172.30.0.255"}; await async_setup_entry(hass, entry)
    self.assertEqual(build_mock.call_args.args, ("172.30.0.255",)); self.assertNotEqual(build_thread, "MainThread")
async def test_fixed_ip_set_again_on_retry(self):         # 1. Versuch OSError → ConfigEntryNotReady; 2. Versuch wieder mit "172.30.0.255"
async def test_timeout_raises_not_ready(self):
async def test_cache_loaded_from_config_dir_in_executor(self):   # ("load_cache", hass.config.path("hausbus_devices.json")) in executor_calls
async def test_no_search_on_start_but_button_exists(self):       # "searchDevices" nicht in calls; Button-Entität "hausbus_discovery_button" angelegt
async def test_listener_order(self):
    names = [c[0] for c in fake.calls]
    self.assertLess(names.index("addBusDeviceListener"), names.index("replay_known_devices"))
    self.assertLess(names.index("replay_known_devices"), names.index("refresh_devices"))
    # beim addBusDeviceListener-Aufruf waren alle 8 Plattform-Callbacks schon registriert (FakeHomeServer zeichnet len(gateway._new_channel_listeners) auf)
async def test_registry_ids_filter_and_tolerance(self):
    # Registry (eigener Entry): ("hausbus","4660"), ("hausbus","abc"), ("other","5"); fremder Entry: ("hausbus","7")
    # → replay_known_devices(gateway, {4660}), refresh_devices([4660])
async def test_empty_registry_means_no_filter(self):  # replay_known_devices(gateway, None), refresh_devices([])
async def test_unload_sets_closed_and_removes_listeners_keeps_services(self):
    await async_unload_entry(hass, entry)
    self.assertTrue(gateway.closed); self.assertIn(("removeBusDeviceListener", gateway), fake.calls)
    self.assertIn("discover_devices", hass.services.registered)
async def test_closed_gateway_ignores_delivery(self):  # nach close(): newDeviceDetected(...) is False, keine Entität
async def test_remove_entry_shuts_down_before_deleting_cache(self):
    # Reihenfolge: shutdown, dann Datei weg (shutdown-Fake prüft, dass die Datei noch existiert); im Executor
```

`tests/test_config_flow.py`:

```python
async def test_flow_builds_server_in_executor(self):   # erster Schritt mit Eingabe → build im Executor, Ergebnis type "progress"
async def test_flow_cannot_connect(self):               # build wirft OSError → {"type": "form", "errors": {"base": "cannot_connect"}}
async def test_constructor_builds_nothing(self):        # ConfigFlow() ruft build_home_server nicht
async def test_strings_contain_cannot_connect(self):    # strings.json und translations/en.json
```

- [ ] **Step 2: Fehlschlag prüfen** – INT-Testbefehl; Expected: FAIL.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – INT-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (INT)** – `git commit -m "feat: executor setup, cache load, listener order, unload and remove_entry"`

---

### Task 11: Zustellung im Gateway – idempotent, serialisiert, Zustand `None` (INT)

**Files:**
- Modify: `custom_components/hausbus/gateway.py:106-275` (`add_device`, `newDeviceDetected`, `async_register_device`), `device.py` (Aktualisierung), `switch.py:93`, `light.py:169`, `binary_sensor.py:85`, `number.py:64-72`
- Test: `tests/test_gateway_delivery.py`

**Interfaces:**
- Consumes: `HausbusGateway.closed`, `FakePlatform`, `FakeHomeServer` (Tasks 9, 10).
- Produces:
  - `gateway.DELIVERY_TIMEOUT = 30.0`.
  - `registered_channels: dict[tuple[int, str], HausbusEntity]` (Schlüssel `(object_id, domain)`, Domain-Strings wie die Plattform-Konstanten, Event-Entität `"event"`; Listener-Schlüssel bleibt `"EVENTS"`).
  - `plan_entities(self, channel: ABusFeature, device: HausbusDevice) -> list[tuple[tuple[int, str], Callable[[], HausbusEntity]]]`: die bestehende `isinstance`-Kette (inkl. Leistungsregler-Sonderfall und Event-Entität für `Taster`) als Fabriken, ohne Entitäten anzulegen.
  - `newDeviceDetected(...) -> bool`: nimmt `self._delivery_lock` (`threading.Lock`, serialisiert); `closed` → `False`; aktualisiert `HausbusDevice` (`update_module(module_id)`: `software_version`, `hardware_version`, `firmware_id`; `set_config`; Modelllogik wie bisher); plant Entitäten; führt **eine** Coroutine `_async_apply_device(device_id: int, device: HausbusDevice, planned) -> bool` per `run_coroutine_threadsafe(...).result(timeout=DELIVERY_TIMEOUT)` aus; `TimeoutError` → `future.cancel()`, `False`.
  - `_async_apply_device` (auf dem Loop): `closed` prüfen (auch vor jeder einzelnen Entität); Gerät in der HA-Registry anlegen/aktualisieren (`async_get_or_create` und `async_update_device` mit `model`, `sw_version`, `hw_version`); für jeden geplanten Schlüssel: existiert er in `registered_channels` → Entität wiederverwenden (in `channels`/`events` sicherstellen), sonst anlegen, `await` Plattform-Callback, **danach** `registered_channels[key] = entity` und in `channels`/`events` eintragen; `hass.data[DOMAIN][hass_device_entry_id] = {"inputs": [...]}` wie bisher; `True`.
  - Der Aufruf `new_entity.get_hardware_status()` (`gateway.py:257`) entfällt.
  - Startzustand `None`: `HausbusSwitch._attr_is_on`, `HausbusLight._attr_is_on`, `HausbusBinarySensor._attr_is_on`, `HausbusControl._value` (Cover und Sensoren sind bereits `None`).

- [ ] **Step 1: Failing tests** – `tests/test_gateway_delivery.py` (Zustellung immer über `await asyncio.to_thread(gateway.newDeviceDetected, ...)`)

```python
async def test_delivery_creates_entities_once(self):
    for _ in range(2): self.assertTrue(await deliver(0x10, [schalter(1), taster(2)]))
    self.assertEqual(hass.duplicate_unique_ids, [])
    self.assertEqual(sorted(e.unique_id for e in platforms["switch"].entities), ["16-schalter-1"])
    self.assertEqual(len(platforms["binary_sensor"].entities) + len(platforms["EVENTS"].entities), 2)
async def test_registered_channels_keyed_by_object_id_and_domain(self):
async def test_parallel_deliveries_are_serialized(self):   # zwei Threads gleichzeitig → keine doppelte unique_id
async def test_timeout_returns_false_and_no_duplicate_later(self):
    gateway_module.DELIVERY_TIMEOUT = 0.1; platforms["switch"].block = asyncio.Event()
    self.assertFalse(await deliver(0x10, [schalter(1)]))
    platforms["switch"].block.set(); await asyncio.sleep(0.05)
    self.assertTrue(await deliver(0x10, [schalter(1)])); self.assertEqual(len(platforms["switch"].entities), 1)
async def test_close_during_delivery_adds_nothing_more(self):   # Plattform-Callback ruft gateway.close() → zweite Entität wird nicht angelegt, Rückgabe False
async def test_device_info_updated_in_registry(self):           # zweite Zustellung mit minorRelease 8 → registry sw_version endet auf "8"
async def test_no_status_request_on_delivery(self):              # RecordingBusHandler.sent == []
async def test_initial_state_none_and_first_false_writes(self):
    sw = platforms["switch"].entities[0]; self.assertIsNone(sw.is_on)
    sw.handle_event(SchalterEvOff()); self.assertFalse(sw.is_on); self.assertEqual(sw._writes, 1)
    # gleiches Muster: HausbusDimmerLight (EvOff), HausbusBinarySensor (EvFree), HausbusControl (Status OFF → 0; native_value vorher None)
```

- [ ] **Step 2: Fehlschlag prüfen** – INT-Testbefehl; Expected: FAIL.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – INT-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (INT)** – `git commit -m "feat: idempotent serialized delivery keyed by (object_id, domain); unknown start state"`

---

### Task 12: Umkonfiguration und Verfügbarkeit (INT)

**Files:**
- Modify: `custom_components/hausbus/gateway.py` (`_async_apply_device`, neues `deviceAvailabilityChanged`)
- Test: `tests/test_reconfigure.py`

**Interfaces:**
- Consumes: `registered_channels`, `_async_apply_device` (Task 11), `IBusDeviceListener.deviceAvailabilityChanged` (Task 7).
- Produces:
  - In `_async_apply_device`: Schlüssel dieses Geräts in `registered_channels`, die nicht mehr geplant sind (entfallene Kanäle oder ersetzte Domain), werden aus `channels`/`events` entfernt (keine Events mehr), `_attr_available = False` gesetzt und geschrieben, nie gelöscht; je Änderung eine `LOGGER.info`-Zeile mit Geräte-ID, `object_id`, alter und neuer Domain. Taucht ein Schlüssel später wieder auf, wird dieselbe Entität wieder verfügbar und eingehängt.
  - `deviceAvailabilityChanged(self, device_id: int, available: bool) -> None` (Refresher-Thread): `closed` → nichts; für alle aktiven Entitäten des Geräts (`channels` und `events`) `_attr_available = available` und, falls `entity.hass` gesetzt, `hass.loop.call_soon_threadsafe(entity.async_write_ha_state)`.
  - Entitäten aus dem Replay sind verfügbar (Zustand `unknown`).

- [ ] **Step 1: Failing tests** – `tests/test_reconfigure.py`

```python
async def test_switch_to_number_on_startup_delay_change(self):
    await deliver(0x10, [schalter(1)], startup_delay=0); old = platforms["switch"].entities[0]
    with self.assertLogs("custom_components.hausbus", "INFO"): await deliver(0x10, [schalter(1)], startup_delay=1)
    new = platforms["number"].entities[0]
    self.assertFalse(old.available); self.assertIs(gateway.get_channel(ObjectId(schalter(1).getObjectId())), new)
    self.assertEqual(hass.duplicate_unique_ids, [])           # gleiche unique_id, andere Domain
    w = old._writes; gateway.busDataReceived(msg(schalter_oid, SchalterEvOn())); self.assertEqual(old._writes, w)   # alte Entität bekommt keine Events mehr
async def test_rollo_switch(self):          # startupDelay 2 + Objektliste mit Rollladen statt Schalter → Cover angelegt, alte Switches unavailable, Modell "2-fach Rollos"
async def test_dropped_channel_becomes_unavailable_not_deleted(self):
async def test_returning_channel_reuses_entity(self):     # Kanal entfällt und kommt zurück → gleiche Entität, available True, keine neue Entität
async def test_exhausted_then_alive(self):
    gateway.deviceAvailabilityChanged(0x10, False); await asyncio.sleep(0)
    self.assertTrue(all(not e.available for e in entities_of(0x10)))
    gateway.deviceAvailabilityChanged(0x10, True); await asyncio.sleep(0)
    self.assertTrue(all(e.available for e in entities_of(0x10)))
async def test_replayed_entities_are_available_and_unknown(self):
```

- [ ] **Step 2: Fehlschlag prüfen** – INT-Testbefehl; Expected: FAIL.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – INT-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (INT)** – `git commit -m "feat: recreate entities on reconfiguration, availability from refresher"`

---

### Task 13: Statusabfrage nach Auffrischung, `poll_on_refresh`, `ensure_configuration` (INT)

**Files:**
- Modify: `custom_components/hausbus/gateway.py` (neues `deviceRefreshed`), `entity.py:49-53` (`get_hardware_status`, `poll_on_refresh`, `CONFIGURATION_TIMEOUT`), `switch.py:161-170`, Klassenattribute in `light.py`, `cover.py`, `number.py`, `binary_sensor.py`, `sensor.py`, `event.py`
- Test: `tests/test_status_poll.py`

**Interfaces:**
- Consumes: `PRIORITY_STATUS`, `priority`, `current_priority` aus `pyhausbus.SendQueue` (Task 4); `RecordingBusHandler` (Task 9).
- Produces:
  - `HausbusEntity.poll_on_refresh: bool = False`; `True` an `HausbusSwitch`, `HausbusLight` (deckt Dimmer, LED, RGB, Backlight ab), `HausbusCover`, `HausbusControl`, `HausbusBinarySensor`; `False` an `HausbusSensor` (alle Sensoren inkl. RFID) und `HausBusEvent`.
  - `HausbusEntity.get_hardware_status()` sendet nur noch `getStatus()` (kein `getConfiguration`). `HausBusEvent.get_hardware_status` (sendet zusätzlich `getEnabled`) bleibt unverändert, wird aber wegen `poll_on_refresh = False` bei Auffrischungen nicht mehr aufgerufen.
  - `HausbusEntity.CONFIGURATION_TIMEOUT = 5.0` (von `ensure_configuration` benutzt, in Tests patchbar).
  - `HausbusGateway.deviceRefreshed(self, device_id: int) -> None` (Refresher-Thread): `closed` → nichts; Kopie der aktiven Entitäten des Geräts (`list(...)`), Filter `type(e).poll_on_refresh`, eine Abfrage je `object_id`, Reihenfolge Aktoren vor Eingängen (Eingang = `HausbusBinarySensor`), innerhalb beider Gruppen stabil in Einfüge-Reihenfolge von `channels` (nicht nach `object_id` sortieren), alle Aufrufe innerhalb `with priority(PRIORITY_STATUS):` auf diesem Thread.
  - `HausbusSwitch.async_switch_set_configuration`: `if not await self.ensure_configuration(): raise HomeAssistantError("Configuration could not be read. Please repeat command.")`, danach wie bisher. (Cover, LED, Binärsensor und Sensoren rufen `ensure_configuration` bereits; Dimmer und RGB lesen `_configuration` nicht; Number hat keine Konfigurations-Services.)

- [ ] **Step 1: Failing tests** – `tests/test_status_poll.py`

```python
async def test_refreshed_polls_actuators_before_inputs_once_per_object(self):
    await deliver(0x10, [taster(1), schalter(2), temperatursensor(3), dimmer(4)])
    await asyncio.to_thread(gateway.deviceRefreshed, 0x10)
    sent = recording_bus.sent
    self.assertEqual([(getClassId(oid), fn) for oid, fn, _ in sent], [(19, 5), (17, 5), (16, 3)])   # Schalter, Dimmer (je getStatus=5), dann Taster (getStatus=3); kein Sensor, kein Event
    self.assertTrue(all(prio == 3 for _, _, prio in sent))
async def test_refreshed_after_close_sends_nothing(self):
async def test_get_hardware_status_sends_only_get_status(self):
async def test_switch_set_configuration_waits_for_configuration(self):
    sw.CONFIGURATION_TIMEOUT = 1.0
    # getConfiguration-Aufruf löst per call_soon die Antwort SchalterConfiguration aus → Service sendet setConfiguration statt Fehler
async def test_switch_set_configuration_raises_after_timeout(self):   # keine Antwort, Timeout 0.05 → HomeAssistantError
async def test_poll_flags(self):   # Tabelle der Klassenattribute wie unter Interfaces
```

- [ ] **Step 2: Fehlschlag prüfen** – INT-Testbefehl; Expected: FAIL.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – INT-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (INT)** – `git commit -m "feat: status poll after refresh with lowest priority; ensure_configuration in switch service"`

---

### Task 14: Gerät löschen (INT)

**Files:**
- Modify: `custom_components/hausbus/gateway.py:345-362` (`removeDevice`), `__init__.py` (`async_remove_config_entry_device`)
- Test: `tests/test_remove_device.py`

**Interfaces:**
- Consumes: `HomeServer.forget_device` (Task 7), `registered_channels` (Task 11).
- Produces: `async removeDevice(self, device_id: str) -> bool`: `await hass.async_add_executor_job(self.home_server.forget_device, int(device_id))`; entfernt `devices[device_id]`, `channels[device_id]`, alle `events` und `registered_channels`-Schlüssel dieses Geräts sowie `hass.data[DOMAIN][hass_device_entry_id]`; `True` (auch wenn das Gerät unbekannt ist; nicht-numerische ID → `False`). Kein Löschen während der Iteration über `self.devices`.

- [ ] **Step 1: Failing tests** – `tests/test_remove_device.py`

```python
async def test_remove_clears_state_and_forgets_in_executor(self):
    await deliver(0x10, [schalter(1), taster(2)]); ok = await async_remove_config_entry_device(hass, entry, device_entry(0x10))
    self.assertTrue(ok); self.assertIn(("forget_device", 16), fake.calls); self.assertNotEqual(forget_thread, "MainThread")
    self.assertNotIn("16", gateway.devices); self.assertEqual([k for k in gateway.registered_channels if device_of(k) == 16], [])
    self.assertEqual(gateway.events, {}); self.assertNotIn(hass_entry_id, hass.data[DOMAIN])
async def test_device_that_sends_again_is_recreated(self):   # nach Entfernen erneute Zustellung → Entitäten neu angelegt, keine doppelte unique_id
async def test_remove_unknown_device_returns_true(self):
async def test_non_numeric_identifier_returns_false(self):
```

- [ ] **Step 2: Fehlschlag prüfen** – INT-Testbefehl; Expected: FAIL.
- [ ] **Step 3: Implementieren** wie unter Interfaces.
- [ ] **Step 4: Tests laufen lassen** – INT-Testbefehl und LIB-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commit (INT)** – `git commit -m "fix: remove device via forget_device and clear gateway state"`

---

### Task 15: Dokumentation und manuelle Verifikationsliste (INT, LIB)

**Files:**
- Create: INT `CHANGELOG.md`, INT `docs/manual-verification.md`
- Modify: INT `README.md` (Abschnitte „Config Flow“, „Services“, neu „Voraussetzungen: Docker mit Host-Netzwerk“ und „Geräte-Cache“), LIB `README.md` (Abschnitt „Passive discovery and cache“: `load_cache`, `replay_known_devices`, `refresh_devices`, `forget_device`, `deviceRefreshed`, `deviceAvailabilityChanged`, Prioritäten)

**Interfaces:** keine Code-Schnittstellen.

- [ ] **Step 1: `CHANGELOG.md` (INT)** mit Abschnitt „Unreleased (local-fix)“: Cache `hausbus_devices.json`, kein Discovery beim Start (Button/Service bleiben), gedrosselte Auffrischung mit Retry, Statusabfrage nur für Aktoren/Eingänge, Startzustand unbekannt, Umkonfiguration legt Entitäten neu an (alte bleiben unavailable), Pin `pyhausbus==1.0.75` (lokal geänderte Bibliothek, siehe Verifikation Schritt 1).
- [ ] **Step 2: `docs/manual-verification.md` (INT)** als abhakbare Liste für den Betreiber:
  1. Bibliothek in den HA-Container bringen (lokal geänderte 1.0.75, z. B. `pip install /pfad/PyHausBus` im Container, bevor HA aus PyPI installiert) – Verteilweg ist offen und Entscheidung des Betreibers.
  2. `docker inspect` zeigt `"NetworkMode": "host"`; ohne Host-Netz meldet das Log nach 10 s die Warnung mit `network_mode: host`.
  3. `python -c "import netifaces"` im Container ok.
  4. Erstinstallation/Config-Flow: Geräte erscheinen nach und nach; `hausbus_devices.json` entsteht im Config-Ordner.
  5. HA-Neustart: alle Entitäten sofort da (nicht `restored`), Zustand zunächst unbekannt, Log zeigt keine `getModuleId`-Broadcasts beim Start; Paketrate ≤ 2/s (Debug-Log `pyhausbus`, Zeitstempel `DATA OUT`).
  6. Bedienbefehl während der Statusabfrage wirkt ohne spürbare Verzögerung.
  7. Gerät stromlos machen → nach 5 Versuchen Warnung mit Geräte-ID, Entitäten unavailable; Strom an → `EvStarted`, Entitäten verfügbar, aufgefrischt.
  8. Gerät in HA löschen → nach Neustart nicht zurück (physisch entfernt) bzw. sofort neu (sendet weiter).
  9. Umkonfiguration (Relais ↔ Leistungsregler bzw. Rollo) → neue Entität, alte unavailable, Info-Zeile im Log.
  10. Integration entfernen → `hausbus_devices.json` gelöscht.
  11. Timing-Werte (0,5 s / 3×3 s / 30 s / 5 / 1 h) beobachten und ggf. Konstanten anpassen.
- [ ] **Step 3: README-Abschnitte** wie unter Files.
- [ ] **Step 4: Gesamtlauf** – LIB- und INT-Testbefehl; Expected: alle PASS.
- [ ] **Step 5: Commits** – LIB: `git commit -m "docs: passive discovery and cache API"`; INT: `git commit -m "docs: changelog, README and manual verification checklist"`

---

## Self-Review (durchgeführt)

- **Spec-Abdeckung:** Cache-Format/atomar/kaputte Datei → T3; Singleton/`load_cache`/Replay/Abmeldung tolerant/kein Blockieren → T2, T6, T7, T10; Ersatz alte Pipeline, `*_from_cache` als Lookups, Start nur mit vollständigem Eintrag → T6; Sende-Warteschlange, Prioritäten per `contextvars`, Hook ab tatsächlichem Senden, `shutdown` → T4; Refresher, Zuordnung `(device_id, Klasse)`, Puffer, Zustände, EvStarted-Rerun, `read_ok`/`delivered` → T5, T7; Wiederholung/Abkühlung inkl. unbekannter IDs → T5, T6; Auslöser → T6; `refresh_devices` → T7; Zustellung nur Refresher-Thread, Replay mit Vorrang, kein Lock → T5 (`submit`), T7; `forget_device` mit Generation → T3, T7; Broadcast-Lernen, feste IP, keine Interfaces → T8; `verifyCommunication` nicht blockierend/nicht fatal → T2; Integration: Pin → T9; Executor/`cannot_connect`/`ConfigEntryNotReady`/`load_cache`/Reload/Registry-Abgleich/`async_remove_entry`/Unload/Services in `async_setup`/toter `host`-Zugriff/`closed`/Timeout/Feste IP je Versuch → T10, T11; Button bleibt → T10; Listener-Reihenfolge, Idempotenz, `(object_id, Domain)`, Geräte-Update → T10, T11; Statusabfrage/`poll_on_refresh`/`ensure_configuration` → T13; Zustand `None` → T11; Verfügbarkeit → T7, T12; Umkonfiguration → T12; Löschen → T14; Docker/Host-Netz dokumentiert und geprüft → T2 (Warnung), T8 (`OSError`), T15.
- **Typen:** `CachedDevice`, `DeviceStore.commit(entry, expected_generation)`, `DeviceRefresher(... on_refreshed(device_id, entry, generation))`, `replay_known_devices(listener, allowed_ids)`, `refresh_devices(ids)`, `forget_device(int)`, `newDeviceDetected -> bool | None`, `deviceRefreshed(int)`, `deviceAvailabilityChanged(int, bool)`, `registered_channels: dict[tuple[int, str], HausbusEntity]` einheitlich in allen Tasks verwendet.
- **Abweichungen/Annahmen:** siehe Abschnitt unten.

## Annahmen und Abweichungen von der Spec

1. Tests als stdlib-`unittest` statt `pytest`-Pflicht (lokal kein pip; pytest bleibt optional und sammelt dieselben Tests). Integration ausschließlich gegen HA-/voluptuous-Stubs.
2. Reihenfolge: Refresher zuerst eigenständig (T5), dann Verdrahtung zusammen mit dem Ersatz der alten Pipeline (T6), danach Zustellung/Replay/`refresh_devices` (T7) – sonst würde die alte `ModuleId`-Pipeline die Selbstauslösungs-Tests verfälschen.
3. Neuer Listener-Callback `deviceAvailabilityChanged(device_id, available)` (Spec nennt nur `deviceRefreshed`); beide nicht abstrakt.
4. `newDeviceDetected` darf `False` zurückgeben (= nicht zugestellt); die Zustellmenge ist global (nicht pro Listener) und wird beim Abmelden geleert; eine Epoche verhindert „zugestellt“ an abgemeldete Listener.
5. Unaufgeforderte `ModuleId`/`Configuration`/`RemoteObjects` ohne wartenden Refresh-Auftrag ändern den Speicher nicht; sie wirken nur als Auslöser (der Speicher enthält nur vollständige Einträge).
6. `last_seen` = Zeitpunkt der letzten erfolgreichen Auffrischung.
7. Keine Interfaces → `OSError` aus `HomeServer()` (Integration: `cannot_connect`/`ConfigEntryNotReady`), sofern keine feste IP gesetzt ist.
8. Fester Broadcast-Host aus YAML wird unter `hass.data[DOMAIN]["broadcast_ip"]` abgelegt und in jedem Setup-Versuch im Executor gesetzt.
9. `firmware_id` im Cache akzeptiert jeden Namen aus `EFirmwareId.__members__` (auch `SER_UNKNOWN`), lehnt unbekannte Namen ab.
10. `HausBusEvent` sendet bei Auffrischungen kein `getEnabled` mehr (wird nicht abgefragt).
11. Spec nennt `gateway.py:256` für `get_hardware_status()`; tatsächlich Zeile 257.
