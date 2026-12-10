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

- `__init__.py`: Cache-Pfad im HA-Config-Ordner (z. B. `.storage/hausbus_devices.json`) per `load_cache(path)` an die Bibliothek übergeben (siehe Änderungen nach Review, kein Konstruktor-Parameter), kein Aufruf von `searchDevices` beim Start. Der Button "Discover Haus-Bus Devices" bleibt als manueller Notnagel (löst `searchDevices` aus).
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

## Änderungen nach Review (Opus, gegen den Code geprüft)

Der Review hat Annahmen des ersten Entwurfs widerlegt. Die folgenden Punkte gelten vorrangig vor dem Text oben.

**Blocker, jetzt im Design:**
1. **Alte passive Pipeline wird ersetzt.** `HomeServer.busDataReceived` schickt heute bei jedem Telegramm eines unbekannten Geräts ungebremst `getModuleId` (`HomeServer.py:239-241`, in 1.0.52 identisch), und jede `ModuleId`-Antwort startet über `DeviceCollector` und `DeviceWorker.run` ein komplettes Nachlesen. Beides entfällt. `DeviceCollector`, `DeviceWorker.run` und der ungebremste Aufruf werden durch den Refresher ersetzt. Eine eingehende `ModuleId`/`Configuration`/`RemoteObjects`-Antwort füllt nur noch den Speicher des Geräts.
2. **Singleton.** `HomeServer()` wird schon im Config-Flow und im Gateway ohne Argumente gebaut, ein zweiter Aufruf kehrt sofort zurück. Der Cache wird deshalb nicht über den Konstruktor geladen, sondern über `load_cache(path)` und `replay_known_devices(listener)`. Beim Unload der Config-Entry wird der Gateway als Device-Listener abgemeldet (`removeBusDeviceListener`), beim neuen Setup meldet `replay_known_devices` alle bekannten Geräte erneut. Der Status "aufgefrischt" gilt erst nach erfolgreicher Zustellung an einen Listener.
3. **Kein `.result()` im Event-Loop.** Das Melden aus dem Cache läuft per `async_add_executor_job` erst nach `async_forward_entry_setups`, nie im Loop-Thread (sonst Deadlock bei `run_coroutine_threadsafe(...).result()`). `HomeServer()` darf den Loop nicht mehr blockieren.
4. **Broadcast-Adresse passiv lernen.** Ohne Discovery wird die richtige Adresse nie gelernt (`BusHandler.py`, nur bei `_discoveryActive`). Beim ersten empfangenen Telegramm wird die Absender-IP dem passenden lokalen Netz zugeordnet und `broadcastIp` gesetzt. Zusätzlich bleibt die feste Bridge-IP-Option aus der Integration.

**Wichtige Punkte, jetzt im Design:**
5. **`get_hardware_status` aus `newDeviceDetected` lösen.** Es wird heute pro neuer Entität gesendet (zwei Pakete pro Kanal). Beim Start aus dem Cache entsteht kein Busverkehr. Der Statusabruf läuft gedrosselt im Refresher, einmal pro Gerät und Lauf. Bis dahin ist der Zustand der Entität `unknown`.
6. **Fallbacks entfernen.** `get_configuration_from_cache` und `get_module_id_from_cache` senden nur und liefern kein Ergebnis bzw. rufen `getModuleId()` ohne Pflichtargument auf. Beide Fallbacks entfallen, ein Gerät startet nur mit vollständigem Cache-Eintrag.
7. **Löschen:** `forget_device` verwirft zusätzlich eingeplante Auffrischungen. Ein Gerät, das noch Telegramme sendet, taucht bewusst wieder auf. Löschen wirkt dauerhaft nur bei physisch entfernten Geräten. `removeDevice` leert außerdem `registered_channels` und die Einträge in `hass.data`.
8. **Listener-Lebenszyklus:** Services (`discover_devices`, `reset_device`) werden nicht mehr beim Entry-Unload entfernt, sondern bleiben in `async_setup`.
9. **Warten auf Antworten:** Der Refresher wartet wie der `DeviceWorker` auf Einträge in `module_ids`/`configurations`/`remote_objects` pro Gerät. Der globale Ergebnis-Platz des `ResultWorker` (wird bei jedem Befehl überschrieben) wird nicht verwendet.
10. **Konfigurationsänderungen (Entscheidung des Betreibers: automatisch).** Wird nach einer Auffrischung eine geänderte Objektliste, ein geänderter `startupDelay` (Normal, Leistungsregler, Rollo) oder ein geänderter Modelltyp erkannt, legt die Integration die passenden Entitäten selbst neu an. Alte Entitäten, die es nicht mehr gibt, bleiben in HA als `unavailable` stehen und werden nie automatisch gelöscht. Neue Entitäten sollen sofort sichtbar sein.
    - `registered_channels` wird nicht mehr nur nach `object_id` geführt, sondern nach `(object_id, Entitätstyp/Domain)`. Sonst würde ein Kanal, der von Switch zu Number wechselt, als "schon registriert" übersprungen (so geschieht es heute, `gateway.py:177`).
    - Eine laufende alte Entität, die durch die Umstellung ersetzt wird, wird im selben Lauf auf `unavailable` gesetzt (neues Flag `_attr_available = False` plus State-Update), damit nicht zwei aktive Entitäten denselben Kanal bedienen.
    - Die Geräteinformationen in der HA-Registry (Modellname, `sw_version`) werden bei jeder Auffrischung aktualisiert (heute aktualisiert `add_device` sie nicht).
    - Im Log steht eine Info-Zeile pro Änderung (neue Kanäle, entfallene Kanäle, geänderter Typ).
    - Schwierigkeit für den Builder: `unique_id` besteht aus `{device_id}-{Klassenname}-{Instanz}`. Bleibt der Klassenname gleich (z. B. `schalter` als Switch und als Number), unterscheidet HA die Entitäten über die Domain. Das ist ausdrücklich zu testen (Switch-zu-Number und Rollo-Umstellung).

**Weitere Klarstellungen:**
- Die Integration liest von `Configuration` nur `getFCKE` und `getStartupDelay`. Neutrale Werte für die übrigen Felder sind unkritisch (Risiko aus dem ersten Entwurf geschlossen).
- Cache-Format: `firmwareId` wird als Enum-Name gespeichert, dazu ein Feld `version` für das Cache-Format.
- Auch der Config-Flow ruft `searchDevices` auf (`config_flow.py:92`). Das bleibt, weil es ein manueller Einrichtungsschritt ist, und wird so dokumentiert.
- Der `KeyError` bei fehlenden Plattform-Callbacks entsteht in `newDeviceDetected` und `addStandaloneButton`, nicht in `busDataReceived`.
- Der Unterschied 1.0.52 zu 1.0.75 für die Integration ist `verifyCommunication` mit `TimeoutError`. `from custom_components.hausbus...` in `gateway.py` ist ein Import innerhalb der Integration und kein Problem.
- Akzeptanzkriterien: Beim Start aus dem Cache sendet ein Stub für `BusHandler.sendData` 0 Pakete. Der Refresher sendet höchstens 1 Gerät pro Mindestabstand. Nach 5 fehlgeschlagenen Versuchen schreibt die Bibliothek eine Warnung mit Geräte-ID.
