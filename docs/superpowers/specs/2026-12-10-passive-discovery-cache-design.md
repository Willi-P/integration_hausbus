# Passive Geräteerkennung mit Cache (Haus-Bus)

Stand: 2026-12-10 · Status: Entwurf zur Freigabe · Repos: `PyHausBus` (Branch `local-fix`), `integration_hausbus` (Branch `local-fix`)

## Intent und Warum

Nach einem HA-Neustart sind die meisten Haus-Bus-Entitäten `unavailable`. Ursache: Entitäten entstehen nur in `HausbusGateway.newDeviceDetected`, also erst nach erfolgreicher UDP-Discovery. Diese Discovery (Broadcast `searchDevices`, danach pro Gerät `getConfiguration` und `getRemoteObjects`) überlastet den Bus des Nutzers. Es antworten nie alle Geräte. Pro Gerät gibt es genau einen Versuch ohne erneutes Senden (`DeviceWorker.run`), Verluste werden nur auf Debug-Level geloggt. Alles, was HA aus der Registry kennt und die Integration nicht neu anlegt, bleibt `unavailable` (`restored: true`).

Der Betreiber (ca. 50 Geräte) übernimmt Bibliothek und Integration selbst und pflegt beide in eigenen Forks. Es gibt keine Rücksicht auf Upstream-Kompatibilität.

## Ziele

- Nach HA-Neustart sind alle bereits bekannten Geräte und Entitäten sofort da, ohne Bus-Verkehr.
- Kein Broadcast-Discovery beim Start. `searchDevices` läuft nur noch auf manuellen Knopfdruck.
- Neue, unbekannte Geräte werden angelegt, sobald sie ihr erstes Telegramm senden.
- Pro Gerät höchstens eine Auffrischung der Gerätebeschreibung pro HA-Lauf, gestaffelt, mit Wiederholung bei Verlust.
- Gelöschte Geräte verschwinden vollständig (HA-Registry, Gateway-Zustand, Cache).

## Nicht-Ziele

- Keine automatische Entfernung von Geräten, die lange schweigen (Stille ist bei überlastetem Bus kein Beweis).
- Kein periodisches Abfragen aller Geräte im Hintergrund (Variante C wurde verworfen).
- Keine Rückwärtskompatibilität zu Upstream-Versionen von PyHausBus oder zur Integration.
- Keine Änderung der Entitätstypen, Namen oder `unique_id`-Schemata (`{device_id}-{typ}-{instanz}`), damit bestehende Entitäten in HA erhalten bleiben.

## Anti-Ziele (wäre ein Fehlschlag, auch wenn es technisch läuft)

- Der Bus wird beim Start oder durch Auffrischungen erneut geflutet.
- Bestehende Entitäten bekommen neue `entity_id`/`unique_id` und verlieren Historie und Automationen.
- Ein Gerät taucht trotz Löschung nach jedem Neustart wieder auf, oder lässt sich nach dem Löschen bis zum Neustart nicht neu anlegen.

## Constraints

- Die Integration ist in `manifest.json` auf `pyhausbus==1.0.52` festgelegt, die Bibliothek steht auf 1.0.75. Ausgangsstand beider Repos ist ihr neuester Stand. Die Lauffähigkeit der Integration mit 1.0.75 ist zuerst zu prüfen (Imports in `gateway.py`, z. B. `from custom_components.hausbus...`).
- Bibliothek bleibt ohne Home Assistant nutzbar und testbar (`pytest` mit simulierten UDP-Paketen). Sie kennt keinen HA-Konfigurationsordner.
- Die Bibliothek braucht `netifaces`. Die Template-Dateien (`pyhausbus/templates/*.tpl`) werden per `__file__` geladen.
- Es gibt keinen Zugriff auf den echten Bus. Verhalten wird mit simulierten Telegrammen getestet. Auslieferung und echter Test erfolgen beim Betreiber.
- Nichts wird nach GitHub gepusht oder geforkt, bevor der Betreiber es ausdrücklich freigibt. Entwicklung und Test sind lokal.

## Ansätze

1. **Nur Integration ändern, Bibliothek unverändert:** schnell einsetzbar, kein Fork der Bibliothek nötig. Der fehlende Retry der Bibliothek müsste von außen ersetzt werden, ein Pflaster auf dem eigentlichen Fehler.
2. **Logik in der Bibliothek, Integration dünn (gewählt):** Fehler wird dort behoben, wo er entsteht, der Kern ist ohne HA testbar. Kosten: zwei Repos, Git-Pin im `manifest.json` (braucht später zwei GitHub-Forks), Wechsel von 1.0.52 auf den neuesten Stand.
3. **Bibliothek in die Integration kopieren:** ein Ordner zum Einspielen, aber ca. 480 Dateien mit umzuschreibenden Importen, schlechtere Testbarkeit, vermischte Zuständigkeiten.

Der Betreiber hat Ansatz 2 gewählt, weil er beide Repos ohnehin selbst übernimmt. Die Zusammenlegung (Ansatz 3) wurde bewusst verworfen.

## Entscheidungen des Betreibers

- Variante B: Cache beim Start plus passive Auffrischung. A (rein passiv) und C (Hintergrundabfragen) sind verworfen.
- Auffrischung pro Gerät (nicht pro Entität), einmal pro HA-Lauf, durch die erste Nachricht irgendeines Kanals des Geräts.
- Erneute Auffrischung nur nach `EvStarted` des Geräts und nach einem fehlgeschlagenen Versuch.
- Gelöschte Geräte werden nur manuell über die HA-Geräteseite entfernt, ohne automatisches Aufräumen.
- Zwei Repos bleiben, Ansatz 2.

## Design

### Bibliothek (`PyHausBus`)

**DeviceCache.** Ein Speicher pro Gerät mit: `device_id`, Modulname, `size`, `majorRelease`, `minorRelease`, `firmwareId`, `FCKE`, `startupDelay` (diese beiden braucht die Integration), Objektliste (`RemoteObjects.getObjectList()`), `last_seen`. Format: JSON, Pfad wird von außen übergeben (z. B. `HomeServer(cache_path=...)`), ohne Pfad arbeitet die Bibliothek ohne Persistenz. Schreiben atomar (temporäre Datei, dann `rename`). Wird eine Cache-Datei beim Laden als beschädigt erkannt, wird sie ignoriert und beim nächsten Schreiben ersetzt.

**Start.** `HomeServer` lädt den Cache, speist `module_ids`, `configurations`, `remote_objects` und `known_devices` daraus und meldet jedes Gerät mit allen Kanälen an die Listener (`newDeviceDetected`), ohne Bus-Verkehr. Dafür müssen `ModuleId`- und `Configuration`-Objekte aus den gespeicherten Feldern rekonstruierbar sein (Konstruktoren existieren; nicht gecachte Felder von `Configuration` erhalten neutrale Werte). Ob ein Konsument diese anderen Felder benötigt, ist vom Builder zu prüfen.

**`verifyCommunication` und `searchDevices`.** `verifyCommunication` (10-s-Blockade, `TimeoutError` beim Start) entfällt oder wird nicht-blockierend und nicht fatal. `searchDevices` wird nicht mehr automatisch aufgerufen.

**Passive Erkennung.** In `HomeServer.busDataReceived`: Telegramm von Gerät X (nicht intern, siehe `is_internal_device`):
- X unbekannt (nicht im Cache): sofort Auffrischung einplanen (komplettes Lesen: Modul-ID, Konfiguration, Objektliste), danach `newDeviceDetected`.
- X bekannt, in diesem Lauf noch nicht aufgefrischt: Auffrischung einplanen.
- X bekannt und bereits aufgefrischt: nichts.
- `EvStarted` von X: Auffrischung erzwingen (wie heute `getModuleId`).

**Auffrischung (Refresher).** Eine Warteschlange mit einem Gerät gleichzeitig und festem Mindestabstand zwischen Geräten (Startwert 0,5 s, konfigurierbar). Pro Gerät: `getModuleId`, `getConfiguration`, `getRemoteObjects`, jeweils mit erneutem Senden bei Timeout (3 Versuche, 3 s Wartezeit). Gelingt es nicht, gilt das Gerät als nicht aufgefrischt. Der nächste Telegrammeingang löst einen neuen Versuch aus, frühestens nach 30 s und höchstens 5 Versuchen pro Lauf (danach nur noch Warnung im Log). Bei Erfolg: Cache aktualisieren, `last_seen` setzen, bei geänderter Objektliste Listener informieren. Fehlschläge werden auf Warn-Level mit Geräte-ID geloggt.

**Löschen.** Neue Methode `forget_device(device_id)` entfernt Gerät aus `module_ids`, `configurations`, `remote_objects`, `known_devices` und dem Cache.

### Integration (`integration_hausbus`)

- `__init__.py`: Cache-Pfad im HA-Config-Ordner (z. B. `.storage/hausbus_devices.json`) an die Bibliothek übergeben, kein Aufruf von `searchDevices` beim Start. Der Button "Discover Haus-Bus Devices" bleibt als manueller Notnagel (löst `searchDevices` aus).
- `gateway.py`: Der Listener wird erst nach dem Registrieren aller Plattform-Callbacks angemeldet. Dadurch gibt es kein `KeyError` mehr durch Telegramme vor der Plattform. Ein Kanal wird erst nach erfolgreichem Anlegen der Entität in `registered_channels` eingetragen.
- `async_remove_config_entry_device`/`removeDevice`: ruft `forget_device` auf und leert Kanäle, Events und `registered_channels` des Geräts vollständig.
- `HomeServer`-Fehler beim Start führen zu `ConfigEntryNotReady` (HA wiederholt) statt zu einem harten Fehlschlag.
- Entitäten aus dem Cache sind zunächst ohne bekannten Zustand. Beim ersten Telegramm eines Geräts wird wie heute `get_hardware_status()` aufgerufen (nur einmal pro Gerät und Lauf, im gestaffelten Refresher, nicht beim Start).

### Datenfluss

```
Start:   Cache -> HomeServer -> newDeviceDetected -> Entitäten (kein Busverkehr)
Telegramm von X:
   unbekannt  -> Refresher (lesen, Cache schreiben) -> newDeviceDetected
   bekannt, 1. Mal im Lauf -> Refresher (auffrischen, ggf. Listener informieren)
   sonst      -> normale Zustandsverarbeitung
EvStarted(X) -> Refresher erzwingen
HA: Gerät löschen -> forget_device + Gateway-Zustand leeren
```

## Teststrategie

Bibliothek: `pytest` ohne HA, mit simulierter `BusHandler`-Schicht. Fälle: Start aus Cache ohne gesendete Pakete; unbekanntes Gerät wird nach erstem Telegramm vollständig gelesen; Retry bei verlorener Antwort; Mindestabstand zwischen Geräten; keine zweite Auffrischung bei weiteren Telegrammen; Auffrischung nach `EvStarted`; beschädigter Cache; `forget_device`. Integration: Tests mit dem HA-Testframework, sofern ohne großen Aufwand möglich, sonst mit gezielten Stubs für Gateway-Logik (Löschen, Reihenfolge der Listener-Anmeldung).

## Dem Builder überlassen

- Genaues Cache-Dateiformat und Dateiname, Wahl der Konstanten (Abstand, Versuche, Wartezeiten).
- Reihenfolge der Umsetzung. Vorschlag: zuerst Lauffähigkeit mit Bibliothek 1.0.75 prüfen, dann Cache und Start, dann passive Erkennung samt Refresher, dann Löschen.
- Wie die Konsumenten der `Configuration`-Objekte (außer FCKE und startupDelay) abgesichert werden.
- Verteilweg (lokales Kopieren oder zwei GitHub-Forks mit Tag-Pin) bleibt offen, bis der Betreiber entscheidet.

## Offene Risiken

- Rekonstruktion von `ModuleId`/`Configuration` aus gecachten Feldern, falls ein Konsument weitere Felder liest.
- Verhalten der Integration mit Bibliothek 1.0.75 statt 1.0.52 (nicht geprüft).
- Ohne Zugriff auf den echten Bus sind Timing-Werte (Abstand, Retries) Schätzwerte und beim Betreiber nachzujustieren.
