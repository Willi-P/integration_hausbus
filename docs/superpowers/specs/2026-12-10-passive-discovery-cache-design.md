# Passive Geräteerkennung mit Cache (Haus-Bus)

Stand: 2026-12-10 · Status: Entwurf zur Freigabe (zwei Review-Runden eingearbeitet) · Repos: `PyHausBus` (Branch `local-fix`), `integration_hausbus` (Branch `local-fix`)

## Intent und Warum

Nach einem HA-Neustart sind die meisten Haus-Bus-Entitäten `unavailable`. Entitäten entstehen nur in `HausbusGateway.newDeviceDetected`, also erst nach erfolgreicher UDP-Discovery. Diese Discovery (Broadcast `searchDevices`, danach pro Gerät `getConfiguration` und `getRemoteObjects`) überlastet den Bus des Betreibers, und es antworten nie alle Geräte. Pro Gerät gibt es genau einen Versuch ohne erneutes Senden (`DeviceWorker.run`), Verluste landen nur im Debug-Log. Alles, was HA aus der Registry kennt und die Integration nicht neu anlegt, bleibt `unavailable` (`restored: true`).

Zusätzlich existiert schon eine ungebremste passive Pipeline: `HomeServer.busDataReceived` schickt bei jedem Telegramm eines unbekannten Geräts `getModuleId`, und jede `ModuleId`-Antwort startet über `DeviceCollector`/`DeviceWorker` ein komplettes Nachlesen (in 1.0.52 identisch).

Der Betreiber (ca. 50 Geräte) übernimmt Bibliothek und Integration selbst und pflegt beide in eigenen Forks. Upstream-Kompatibilität ist nicht nötig.

## Ziele

- Nach HA-Neustart sind alle bekannten Geräte und Entitäten sofort da, ohne Bus-Verkehr beim Anlegen.
- Kein Broadcast-Discovery beim Start. `searchDevices` läuft nur auf manuellen Knopfdruck und im Config-Flow.
- Unbekannte Geräte werden beim ersten Telegramm angelegt.
- Auch stille Geräte (z. B. Relais, die nie von selbst senden) werden automatisch, einzeln und gedrosselt per Unicast aufgefrischt (siehe Auffrischung).
- Pro Gerät höchstens eine Auffrischung pro HA-Lauf, mit Wiederholung bei Verlust.
- Neue oder umkonfigurierte Entitäten erscheinen automatisch.

## Nicht-Ziele

- Keine automatische Entfernung von Geräten oder Entitäten, die schweigen oder entfallen sind (sie bleiben `unavailable`).
- Kein Broadcast, kein periodisches Dauer-Polling aller Geräte.
- Keine Rückwärtskompatibilität zu Upstream.
- Keine Änderung der `unique_id`-Schemata (`{device_id}-{typ}-{instanz}`) und der Entitätsnamen.
- Docker-Bridge-Netze ohne Broadcast-Weiterleitung werden nicht unterstützt.

## Anti-Ziele

- Der Bus wird beim Start oder durch Auffrischungen erneut geflutet.
- Bestehende Entitäten bekommen neue `entity_id`/`unique_id`.
- Ein physisch entferntes Gerät kommt nach Löschung bei jedem Neustart zurück, oder ein Gerät lässt sich nach Löschung bis zum Neustart nicht neu anlegen.
- Ein stilles, eingeschaltetes Relais zeigt dauerhaft "aus".
- Ein fehlgeschlagener Refresh beschädigt den Cache-Eintrag.

## Constraints

- Die Integration pinnt `pyhausbus==1.0.52`, die Bibliothek steht auf 1.0.75. Ausgangsstand beider Repos ist der neueste Stand; die Lauffähigkeit mit 1.0.75 ist zuerst zu prüfen. Der echte Unterschied ist `verifyCommunication` mit `TimeoutError`; `from custom_components.hausbus...` in `gateway.py` ist ein interner Import.
- Die Bibliothek bleibt ohne Home Assistant nutzbar und testbar (`pytest`, simulierte UDP-Pakete) und kennt keinen HA-Ordner.
- Abhängigkeit `netifaces`; Templates (`pyhausbus/templates/*.tpl`) werden per `__file__` geladen.
- Kein Zugriff auf den echten Bus. Timing-Werte sind Schätzwerte.
- Nichts wird nach GitHub gepusht oder geforkt, bevor der Betreiber es freigibt.

## Ansätze

1. **Nur die Integration ändern:** schnell einsetzbar, aber der fehlende Retry der Bibliothek wäre ein Pflaster von außen.
2. **Logik in der Bibliothek, Integration dünn (gewählt):** Fehler wird dort behoben, wo er entsteht, Kern ohne HA testbar. Kosten: zwei Repos, später Git-Pin und zwei GitHub-Forks, Wechsel von 1.0.52 auf neuesten Stand.
3. **Bibliothek in die Integration kopieren:** ein Ordner, aber ca. 480 Dateien mit umzuschreibenden Importen, schlechtere Testbarkeit. Verworfen.

## Entscheidungen des Betreibers

- Variante B (Cache plus passive Auffrischung), keine rein passive Variante, kein Dauer-Polling.
- Auffrischung pro Gerät, einmal pro HA-Lauf, ausgelöst durch das erste Telegramm eines Kanals oder (für stille Geräte und beim ersten Start mit leerem Cache) automatisch gestaffelt per Unicast aus der HA-Geräteregistry.
- Erneute Auffrischung nur nach `EvStarted` und nach einem Fehlschlag.
- Gelöscht wird nur manuell über die HA-Geräteseite, kein automatisches Aufräumen.
- Bei Umkonfiguration werden Entitäten automatisch neu angelegt; alte bleiben als `unavailable` stehen.
- Ansatz 2, zwei Repos.

## Design

### Bibliothek (`PyHausBus`)

**DeviceCache.** Pro Gerät: `device_id`, Modulname, `size`, `majorRelease`, `minorRelease`, `firmwareId` (Enum-Name), `FCKE`, `startupDelay`, Objektliste (`RemoteObjects.getObjectList()`), `last_seen`; die Datei enthält ein Feld `version` für das Format. Von `Configuration` werden nur `FCKE` und `startupDelay` gelesen (`device.py`, `HomeServer.py`), übrige Felder bei der Rekonstruktion erhalten neutrale Werte. Schreiben atomar (temporäre Datei, dann `rename`), im Executor. Eine beschädigte Datei wird ignoriert und beim nächsten Schreiben ersetzt.

**Laden und Melden (Singleton).** `HomeServer` ist ein Singleton und wird schon im Config-Flow und Gateway ohne Argumente gebaut. Der Cache kommt daher nicht über den Konstruktor, sondern über `load_cache(path)`. `replay_known_devices(listener)` meldet beim Anmelden eines Listeners alle Geräte mit vollständigem Cache-Eintrag (auch nach einem Reload der Config-Entry). Beim Unload meldet sich das Gateway per `removeBusDeviceListener` ab (tolerant, wenn nicht angemeldet). `HomeServer()` darf den Event-Loop nicht blockieren.

**Ersatz der alten Pipeline.** `DeviceCollector`, `DeviceWorker.run` und der ungebremste `getModuleId`-Aufruf (`HomeServer.py:239-241`) entfallen. `getHomeassistantChannels` und `getDeviceInstances` ziehen nach `HomeServer` um, `shutdown()` wird angepasst. Eingehende `ModuleId`/`Configuration`/`RemoteObjects` füllen nur noch den Speicher. `get_configuration_from_cache`/`get_module_id_from_cache` werden reine Dict-Lookups ohne Busverkehr (heute liefert der eine nichts, der andere ruft `getModuleId()` ohne Pflichtargument). Ein Gerät startet nur mit vollständigem Cache-Eintrag.

**Refresher.** Ein einziger Thread mit Warteschlange, ein Gerät gleichzeitig, Mindestabstand zwischen Paketen (Startwert 0,5 s, konfigurierbar; gilt für alle Pakete inkl. Status). Pro Gerät: `getModuleId`, `getConfiguration`, `getRemoteObjects`, jeweils mit erneutem Senden bei Timeout (3 Versuche, 3 s Wartezeit). Antworten gehen in einen eigenen Puffer pro Gerät und werden nur bei vollem Erfolg in Speicher und Cache übernommen; sonst bleibt der alte Eintrag unverändert. Ein Zustand pro Gerät (`idle`/`geplant`/`läuft`) verhindert, dass die eigenen Antworten oder Statusantworten ein neues Einplanen auslösen. Zwei getrennte Flags: `read_ok` (Daten gelesen) und `delivered` (an einen Listener zugestellt). Ohne Listener wird erst bei dessen Anmeldung zugestellt, ohne erneut zu lesen. Nach einem Fehlschlag löst das nächste Telegramm des Geräts einen neuen Versuch aus (frühestens nach 30 s, höchstens 5 Versuche pro Lauf, danach eine Warnung mit Geräte-ID).

**Auslöser.** In `busDataReceived` (UDP-Thread, nur Einplanen, nie Lesen/Schreiben von Dateien):
- Gerät unbekannt: Refresher plant komplettes Lesen.
- Gerät bekannt, in diesem Lauf noch nicht aufgefrischt: einplanen.
- `EvStarted`: Auffrischung erzwingen.
- Sonst: nichts.
Zusätzlich plant `refresh_devices(ids)` auf Anforderung der Integration beim Start alle noch nicht aufgefrischten Geräte aus der HA-Geräteregistry gestaffelt ein (stille Geräte, erster Start mit leerem Cache). Das ist Unicast an bekannte IDs, kein Broadcast.

**Zustellung.** Nach jeder erfolgreichen Auffrischung wird immer zugestellt (`newDeviceDetected` ist idempotent), damit Änderungen von Objektliste, `startupDelay` oder Modelltyp ankommen, gefolgt von `deviceRefreshed(device_id)` für den Statusabruf. Nur ein Thread stellt zu.

**Nebenläufigkeit.** Ein Lock in `HomeServer` schützt `known_devices`, Speicher und Cache. Iteriert wird nur über Kopien. `BusHandler.listeners` wird kopiert iteriert. `forget_device(device_id)` entfernt das Gerät aus Speicher, Cache und Warteschlange und erhöht einen Generationszähler, sodass eine laufende Auffrischung das Gerät nicht wieder in den Cache schreibt.

**Broadcast-Adresse.** Passives Lernen aus der Absender-IP (`BusHandler.busDataReceived`) ignoriert Telegramme von `HOMESERVER_DEVICE_ID`, internen Geräten und eigenen lokalen IPs. Eine über `setBroadcastIp` fest vorgegebene Adresse wird mit einem Flag geschützt und nie überschrieben. Solange nichts gelernt wurde, wird wie heute während der Discovery an alle `broadcastIps` gesendet.

**`verifyCommunication`/`searchDevices`.** `verifyCommunication` blockiert nicht mehr und ist nicht mehr fatal. `searchDevices` läuft nur auf Knopfdruck und im Config-Flow (`config_flow.py:92`). Die daraus eingehenden `ModuleId`-Antworten laufen über die normale passive Regel und werden über `replay_known_devices` zugestellt, wenn das Gateway sich anmeldet.

### Integration (`integration_hausbus`)

- `__init__.py`: `load_cache(<config>/.storage/hausbus_devices.json)`; kein `searchDevices` beim Start; nach `async_forward_entry_setups` meldet sich das Gateway als Listener an (`replay_known_devices` im Executor, nie `.result()` im Event-Loop-Thread), danach `refresh_devices(...)` mit den IDs aus der HA-Geräteregistry (`identifiers (hausbus, id)`). Fehler beim Start führen zu `ConfigEntryNotReady`. Services (`discover_devices`, `reset_device`) bleiben in `async_setup` und werden beim Unload nicht entfernt. Der tote Lesezugriff auf `hass.data[DOMAIN]["host"]` entfällt.
- Der Button "Discover Haus-Bus Devices" bleibt als manueller Notnagel (`searchDevices`).
- `gateway.py`: `HomeServer()` und Listener-Anmeldung wandern aus dem Konstruktor hinter die Plattform-Registrierung. `newDeviceDetected` ist idempotent und durch ein Lock geschützt. `registered_channels` führt Kanäle nach `(object_id, Domain)`, Eintrag erst nach erfolgreichem Anlegen. `get_hardware_status` wird aus `newDeviceDetected` gelöst und im Callback `deviceRefreshed` gedrosselt gesendet (pro Paket, nicht pro Gerät; 2 Pakete pro Kanal). Geräteinformationen (Modell, `sw_version`) werden bei jeder Zustellung in der Registry aktualisiert.
- Entitätszustand: Switch, Licht, Binärsensor und Number starten mit `None` statt `False`/0 (Cover und Sensoren sind schon unbekannt). Entitäten sind nach dem Anlegen verfügbar, ihr Zustand ist `unknown` bis Status oder Event eintrifft. Die Vergleiche in `handle_event` müssen mit `None` weiter funktionieren.
- Umkonfiguration: Erkennt eine Zustellung eine geänderte Objektliste, einen anderen `startupDelay` (Normal/Leistungsregler/Rollo) oder Modelltyp, werden die passenden Entitäten neu angelegt. Eine ersetzte Entität wird im selben Lauf unavailable gesetzt (`_attr_available = False`, `call_soon_threadsafe(async_write_ha_state)`) und wird aus `channels` entfernt, damit sie keine Events mehr bekommt. Entfallene Kanäle werden nie gelöscht, sondern bleiben `unavailable`. Pro Änderung eine Info-Zeile im Log. Zu testen: Switch zu Number (gleicher Klassenname, HA unterscheidet über die Domain) und Rollo-Umstellung.
- Löschen (`async_remove_config_entry_device`/`removeDevice`): ruft `forget_device` auf (Dateizugriff im Executor), leert Kanäle, Events, `registered_channels` und die Einträge in `hass.data`. Ein Gerät, das danach noch sendet, wird wieder angelegt (gewollt). Dauerhaft wirkt das Löschen nur bei physisch entfernten Geräten.

### Ablauf

```
Start:  Cache laden -> Plattformen -> Listener anmelden -> replay (aus Cache, 0 Pakete)
        -> refresh_devices(Geräteregistry-IDs): gestaffelt, Unicast, Retry
Telegramm von X:  unbekannt / 1. Mal im Lauf -> Refresher; sonst normale Verarbeitung
EvStarted(X):     Refresher erzwingen
Refresher ok:     Puffer -> Speicher + Cache -> newDeviceDetected -> deviceRefreshed -> Status (gedrosselt)
HA: Gerät löschen: forget_device + Gateway-Zustand leeren
```

Leerer Cache beim ersten Start nach der Umstellung: Die IDs kommen aus der HA-Geräteregistry, die Auffrischung läuft gestaffelt, Entitäten erscheinen nach und nach. Erwartete Dauer bei 50 Geräten ohne Verluste ca. 25 s, mit Verlusten pro Gerät bis ca. 27 s.

## Teststrategie

Bibliothek (`pytest` ohne HA, Stub für `BusHandler.sendData`):
- Start aus Cache sendet 0 Pakete.
- Unbekanntes Gerät wird nach dem ersten Telegramm komplett gelesen.
- Retry bei verlorener Antwort; fehlgeschlagener Refresh verändert den Cache nicht.
- Höchstens N Pakete pro Sekunde, nie mehr als ein Gerät gleichzeitig.
- Keine zweite Auffrischung bei weiteren Telegrammen und keine Selbstauslösung durch eigene Antworten.
- Auffrischung nach `EvStarted`; Warnung nach 5 Fehlversuchen mit Geräte-ID.
- Beschädigter Cache; `forget_device` mit laufender Auffrischung.
- Zustellung bei fehlendem Listener und `replay_known_devices` nach Reload.
- Parallele Telegramme während Replay (keine doppelte Zustellung, kein `RuntimeError`).
- Passives Lernen der Broadcast-Adresse (eigene IP, interne Geräte, feste IP geschützt).

Integration (HA-Testframework oder Stubs): Löschen, Reihenfolge der Listener-Anmeldung, doppelte `unique_id`, Startzustand `None`, Umkonfiguration inkl. Unavailable-Setzen der alten Entität.

## Dem Builder überlassen

- Dateiname und Details des Cache-Formats, Wahl der Konstanten.
- Reihenfolge der Umsetzung. Vorschlag: zuerst Lauffähigkeit mit 1.0.75 prüfen, dann Cache und Replay, dann Refresher und Ersatz der alten Pipeline, dann Integration (Listener-Reihenfolge, Zustand `None`, Löschen, Umkonfiguration).
- Verteilweg (lokales Kopieren oder zwei GitHub-Forks mit Tag-Pin) bleibt offen, bis der Betreiber entscheidet.

## Offene Risiken

- Verhalten der Integration mit Bibliothek 1.0.75 statt 1.0.52 (noch nicht geprüft).
- Timing-Werte sind Schätzwerte und beim Betreiber nachzujustieren.
- Unter HAOS mit mehreren Netzwerk-Interfaces ist das passive Lernen der Broadcast-Adresse ohne echtes Netz nicht testbar; als Absicherung bleibt die feste Bridge-IP-Option.
