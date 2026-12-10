# Passive Geräteerkennung mit Cache (Haus-Bus)

Stand: 2026-12-10 · Status: Entwurf zur Freigabe (sechs Review-Runden eingearbeitet) · Repos: `PyHausBus` (Branch `local-fix`), `integration_hausbus` (Branch `local-fix`)

## Intent und Warum

Nach einem HA-Neustart sind die meisten Haus-Bus-Entitäten `unavailable`. Entitäten entstehen nur in `HausbusGateway.newDeviceDetected`, also erst nach erfolgreicher UDP-Discovery. Diese Discovery (Broadcast `searchDevices`, danach pro Gerät `getConfiguration` und `getRemoteObjects`) überlastet den Bus des Betreibers, und es antworten nie alle Geräte. Pro Gerät gibt es genau einen Versuch ohne erneutes Senden (`DeviceWorker.run`), Verluste landen nur im Debug-Log. Alles, was HA aus der Registry kennt und die Integration nicht neu anlegt, bleibt `unavailable` (`restored: true`).

Zusätzlich existiert schon eine ungebremste passive Pipeline: `HomeServer.busDataReceived` schickt bei jedem Telegramm eines unbekannten Geräts `getModuleId`, und jede `ModuleId`-Antwort startet über `DeviceCollector`/`DeviceWorker` ein komplettes Nachlesen (in 1.0.52 identisch).

Der Betreiber (ca. 50 Geräte) übernimmt Bibliothek und Integration selbst und pflegt beide in eigenen Forks. Upstream-Kompatibilität ist nicht nötig.

## Ziele

- Nach HA-Neustart sind alle bekannten Geräte und Entitäten sofort da, ohne Bus-Verkehr beim Anlegen.
- Kein Broadcast-Discovery beim Start. `searchDevices` läuft nur auf manuellen Knopfdruck und im Config-Flow.
- Unbekannte Geräte werden beim ersten Telegramm angelegt.
- Auch stille Geräte (z. B. Relais, die nie von selbst senden) werden automatisch, einzeln und gedrosselt per Unicast aufgefrischt (siehe Auffrischung).
- Pro Gerät eine Auffrischung pro HA-Lauf, mit begrenzter Wiederholung bei Verlust (siehe Wiederholung und Abkühlung) und erneuter Auffrischung nur nach `EvStarted`.
- Neue oder umkonfigurierte Entitäten erscheinen automatisch.

## Nicht-Ziele

- Keine automatische Löschung von Geräten oder Entitäten, die schweigen oder entfallen sind (sie werden `unavailable`, nicht gelöscht).
- Sensoren (Temperatur, Helligkeit, Feuchte, Analogeingang, Leistungsmesser, RFID) werden beim Start nicht abgefragt; sie melden periodisch von selbst.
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
- Kein Zugriff auf den echten Bus. Timing-Werte (0,5 s Mindestabstand, 3 Versuche à 3 s, 30 s Wiederholungsabstand, höchstens 5 Versuche) sind vom Betreiber akzeptiert und beim Betreiber nachzujustieren.
- Laufzeitumgebung des Betreibers: Home Assistant im Docker-Container auf einem Debian-Host. UDP-Broadcast funktioniert im Container nur mit Host-Netzwerk (`network_mode: host`); das ist die Voraussetzung und wird beim Setup geprüft und dokumentiert. `netifaces` ist im HA-Container per Wheel verfügbar (musllinux), ein Compiler wird nicht gebraucht.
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

**Laden und Melden (Singleton).** `HomeServer` ist ein Singleton und wird schon im Config-Flow und Gateway ohne Argumente gebaut. Der Cache kommt daher nicht über den Konstruktor, sondern über `load_cache(path)`. `replay_known_devices(listener, allowed_ids)` wird von der Integration ausdrücklich aufgerufen (nicht automatisch beim Anmelden) und meldet alle Geräte mit vollständigem Cache-Eintrag (auch nach einem Reload der Config-Entry). Beim Unload meldet sich das Gateway per `removeBusDeviceListener` ab (tolerant, wenn nicht angemeldet). `HomeServer()` darf den Event-Loop nicht blockieren.

**Ersatz der alten Pipeline.** `DeviceCollector`, `DeviceWorker.run` und der ungebremste `getModuleId`-Aufruf (`HomeServer.py:239-241`) entfallen. `getHomeassistantChannels` und `getDeviceInstances` ziehen nach `HomeServer` um, `shutdown()` wird angepasst. Eingehende `ModuleId`/`Configuration`/`RemoteObjects` füllen nur noch den Speicher. `get_configuration_from_cache`/`get_module_id_from_cache` werden reine Dict-Lookups ohne Busverkehr (heute liefert der eine nichts, der andere ruft `getModuleId()` ohne Pflichtargument). Ein Gerät startet nur mit vollständigem Cache-Eintrag.

**Sende-Warteschlange (`BusHandler`).** Alle Pakete laufen über eine zentrale Warteschlange mit Mindestabstand (0,5 s), die nie den Event-Loop blockiert. Drei Prioritäten: (1) Bedienbefehle der Nutzer, (2) Auffrischung (Modul-ID, Konfiguration, Objektliste), (3) Statusabfragen. Der Kontextmanager setzt je nach Zweck 2 oder 3. Ein Bedienbefehl wartet damit höchstens auf das gerade gesendete Paket. Uhr und Sendefunktion sind austauschbar (Tests). Details: `HausBusCommand.send()` hat keinen Prioritätsparameter, alle generierten Proxys rufen es gleich auf. Standard ist daher Priorität 1 (Bedienbefehl). Refresher und Statuslauf setzen ihre Priorität über einen Kontextmanager (`with bus.priority(2):`, per `contextvars`), nicht über Parameter der generierten Klassen. `sendData` kehrt sofort zurück. Ein eigener Sende-Thread entnimmt die Pakete; erst dabei wird entschieden, ob an `broadcastIps` oder an die gelernte Adresse gesendet wird. `shutdown()` beendet den Sende-Thread. Die 3-s-Antwortwartezeit zählt ab dem tatsächlichen Senden, nicht ab dem Einreihen. Dafür bekommt `sendData` einen Hook "Paket gesendet" (Callback oder `threading.Event`, per `contextvars` an den aufrufenden Refresher gebunden), denn `Controller.getModuleId/getConfiguration/getRemoteObjects` verwerfen den Rückgabewert von `send()` (`Controller.py:49/60/131`).

**Refresher.** Ein einziger Thread, ein Gerät gleichzeitig. Pro Gerät: `getModuleId(EIndex.RUNNING)`, `getConfiguration`, `getRemoteObjects`, jeweils mit erneutem Senden bei Timeout (3 Versuche, 3 s Wartezeit). Antworten werden in `HomeServer.busDataReceived` (UDP-Thread) pro `(device_id, Antwortklasse)` (Absender-Objekt-ID und Klasse der Antwort, nicht der bloße Klassenname, denn es gibt mehrere Klassen namens `Configuration`) einem `threading.Event` und einem Puffer des Geräts zugeordnet, nicht über den `ResultWorker` (dessen einziger globaler Ergebnisplatz wird von jedem Befehl überschrieben). Der Puffer wird nur bei vollem Erfolg in Speicher und Cache übernommen, sonst bleibt der alte Eintrag unverändert. Ein Zustand pro Gerät (`idle`/`geplant`/`läuft`) verhindert, dass die eigenen Antworten ein neues Einplanen auslösen. Kommt während eines laufenden Refreshs ein `EvStarted`, wird nach Abschluss erneut gelesen. Zwei Flags pro Gerät: `read_ok` und `delivered`. Ohne Listener wird erst bei dessen Anmeldung zugestellt, ohne erneut zu lesen.

**Wiederholung und Abkühlung.** Schlägt ein Refresh fehl, plant der Refresher das Gerät selbst nach 30 s erneut ein (höchstens 5 Versuche pro Lauf). Das gilt auch für stille Geräte, die nie senden. Der Zustand pro Gerät ist: idle / geplant / läuft / Wartezeit / erschöpft (Abkühlung). Während der Wartezeit und nach Erschöpfung der Versuche ändern Telegramme des Geräts nur noch die Verfügbarkeit (Gerät lebt, Entitäten wieder verfügbar) und planen nichts neu ein. Neu scharf gestellt wird nur durch `EvStarted`, die manuelle Aktion (Discover-Button oder Service) oder eine Abkühlzeit von 1 h nach dem letzten Fehlversuch. Ein Gerät, das regelmäßig sendet, aber nie auf Konfigurationsabfragen antwortet (virtuelle oder fremde IDs), erzeugt damit höchstens 5 Versuche pro Stunde, nie einen Dauerstrom. Nach Ablauf der Abkühlzeit wird das Gerät nur wieder scharf gestellt (Zähler zurückgesetzt) und wartet auf das nächste Telegramm, `EvStarted` oder eine manuelle Aktion. Der Refresher plant es nicht selbst erneut ein, damit stille oder physisch entfernte Registry-Geräte nicht für immer stündlich abgefragt werden.

**Auslöser.** In `busDataReceived` (UDP-Thread, nur Einplanen, nie Lesen/Schreiben von Dateien):
- Gerät unbekannt (ohne vollständigen Cache-Eintrag): Refresher plant komplettes Lesen, sofern es nicht in Wartezeit oder Abkühlung ist. Der Zustand pro Gerät (Versuche, Abkühlung) wird auch für unbekannte IDs geführt, damit fremde oder virtuelle IDs nicht bei jedem Telegramm neu eingeplant werden.
- Gerät bekannt, in diesem Lauf noch nicht aufgefrischt und weder geplant noch in Abkühlung: einplanen.
- `EvStarted`: Auffrischung erzwingen.
- Sonst: nichts.
Zusätzlich plant `refresh_devices(ids)` auf Anforderung der Integration beim Start alle noch nicht aufgefrischten Geräte aus der HA-Geräteregistry gestaffelt ein. Das sind gezielt adressierte Befehle an bekannte Geräte-IDs; auf UDP-Ebene bleibt es ein Broadcast an die Bus-Adresse, aber nur ein Gerät antwortet (kein Gruppen-Discovery).

**Zustellung.** Nach jeder erfolgreichen Auffrischung wird immer zugestellt (`newDeviceDetected` ist idempotent), damit Änderungen von Objektliste, `startupDelay` oder Modelltyp ankommen, gefolgt von `deviceRefreshed(device_id)` (neuer Callback in `IBusDeviceListener`). Es gibt genau einen zustellenden Thread: den Refresher. Auch `replay_known_devices` läuft über seine Warteschlange und nicht in einem eigenen Thread; Replay-Aufträge haben Vorrang vor Auffrischungen (eigene Queue-Stufe), damit Entitäten sofort da sind. Listener-Callbacks werden nie unter einem Lock aufgerufen, weil `newDeviceDetected` per `.result()` auf den Event-Loop wartet und ein gehaltenes Lock sonst den UDP-Thread blockieren würde.

**Nebenläufigkeit.** Ein Lock in `HomeServer` schützt `known_devices`, Speicher und Cache und wird nur für kurze Dict-Zugriffe gehalten. Iteriert wird über Kopien, auch bei `BusHandler.listeners`. `forget_device(device_id)` entfernt das Gerät aus Speicher, Cache und Warteschlange und erhöht einen Generationszähler, sodass eine laufende Auffrischung das Gerät weder in den Cache schreibt noch an Listener zustellt (der Zähler wird vor dem Zustellen und vor dem Schreiben geprüft).

**Broadcast-Adresse.** Die Adresse wird bei jedem eingehenden Telegramm aus der Absender-IP gelernt (nicht nur bei aktivem Discovery). Ignoriert werden Telegramme von `HOMESERVER_DEVICE_ID`, internen Geräten und eigenen lokalen IPs. Eine über `setBroadcastIp` fest vorgegebene Adresse wird mit einem Flag geschützt und nie überschrieben, auch nicht von `searchDevices`. Solange nichts gelernt wurde und keine feste Adresse gesetzt ist, sendet `sendData` an alle `broadcastIps` (wie heute während der Discovery). Findet `netifaces` keine Interfaces, wird das als Fehler gemeldet, statt mit `broadcastIp=None` zu senden.

**`verifyCommunication`/`searchDevices`.** `verifyCommunication` blockiert nicht mehr und ist nicht mehr fatal. `searchDevices` läuft nur auf Knopfdruck und im Config-Flow (`config_flow.py:92`). Die daraus eingehenden `ModuleId`-Antworten laufen über die normale passive Regel und werden über `replay_known_devices` zugestellt, wenn das Gateway sich anmeldet.

### Integration (`integration_hausbus`)

- `manifest.json`: `pyhausbus==1.0.75` (später Git-Pin auf den Fork).
- `__init__.py` und `config_flow.py`: `HomeServer()` entsteht nie im Event-Loop, sondern per `async_add_executor_job`. Im Config-Flow führen `TimeoutError`/`OSError` zu einem Formularfehler `cannot_connect`, im Setup zu `ConfigEntryNotReady`. Danach `load_cache(<config>/hausbus_devices.json)`; ein zweiter Aufruf (Reload) überschreibt den Speicher nicht, was der Config-Flow schon gelernt hat, wird übernommen. Kein `searchDevices` beim Start. Nach `async_forward_entry_setups` meldet sich das Gateway als Listener an und `replay_known_devices` läuft über die Warteschlange des Refreshers, danach `refresh_devices(...)` mit den Geräte-IDs aus der HA-Geräteregistry (`identifiers (hausbus, id)`, tolerant per `int()`, nur eigene `config_entry`).
- Abgleich Cache und Registry beim Start: Es werden nur Einträge aus der Cache-Datei gefiltert, nie im Lauf gelernte Geräte (bei Erstinstallation ist die Registry leer, und der Config-Flow lernt per `searchDevices` Geräte). Die Integration übergibt die erlaubten IDs aus der Registry als Parameter an `replay_known_devices(listener, allowed_ids)`. Dateieinträge ohne Gerät in der Registry werden verworfen; Alle Registry-Geräte, die in diesem Lauf noch nicht aufgefrischt sind (mit und ohne Cache-Eintrag), werden über `refresh_devices` einmal aufgefrischt. Ist die Registry leer (Erstinstallation), wird die Datei nicht gefiltert. `async_remove_entry` löscht die Cache-Datei.
- Unload: `removeBusEventListener` und `removeBusDeviceListener` (neu tolerant gegen fehlenden Listener, heute `ValueError` in `BusHandler.py:236` und `HomeServer.py:177`). Services (`discover_devices`, `reset_device`) bleiben in `async_setup`. Der tote Lesezugriff auf `hass.data[DOMAIN]["host"]` entfällt.
- Lebenszyklus gegen Races: Das Gateway hat ein Flag `closed`, das zu Beginn des Unloads gesetzt wird; ist es gesetzt, kehrt `newDeviceDetected` sofort zurück. `closed` wird zusätzlich in jeder Coroutine auf dem Event-Loop vor dem Hinzufügen einer Entität geprüft (atomar zum Unload, auch bei einer schon laufenden Zustellung) sowie vor der Statusabfrage in `deviceRefreshed`. Der Unload wartet nicht blockierend auf den Refresher (Deadlock-Gefahr wegen `.result()`). `async_remove_entry` existiert heute nicht und wird neu angelegt. Dort werden Refresher und Sende-Thread gestoppt (`HomeServer.shutdown()` im Executor, weil es Threads per `join` beendet), bevor die Cache-Datei gelöscht wird, damit sie nicht neu geschrieben wird. Refresher- und Sende-Thread sind `daemon`, und `.result()` in `newDeviceDetected` hat ein Timeout (z. B. 30 s), damit ein HA-Stopp ohne Unload nicht hängt. Nach einem Timeout wird `future.cancel()` aufgerufen und die Zustellung gilt als nicht zugestellt (`delivered` bleibt unset); der Eintrag in `registered_channels` wird innerhalb der Coroutine auf dem Event-Loop gesetzt, damit eine später doch noch ausgeführte Coroutine nicht zu doppelter `unique_id` führt. Die feste Broadcast-IP wird nicht nur in `async_setup`, sondern in jedem Setup-Versuch vor dem Bauen des `HomeServer` gesetzt, damit ein Wiederholversuch nach `ConfigEntryNotReady` sie nicht verliert (`BusHandler.shutdown` setzt das Singleton zurück). Der Config-Flow kann vor `load_cache` gelernte Geräte im Speicher halten; `load_cache` ergänzt den Speicher nur und überschreibt nichts. Vor `load_cache` wird nur in den Speicher geschrieben (kein Dateizugriff); `load_cache` führt zusammen und speichert einmal.
- Der Button "Discover Haus-Bus Devices" bleibt als manueller Notnagel (`searchDevices`).
- `gateway.py`: Listener-Anmeldung wandert aus dem Konstruktor hinter die Plattform-Registrierung. `newDeviceDetected` ist idempotent und serialisiert (kein paralleler Aufruf). `registered_channels` führt Kanäle nach `(object_id, Domain)`, Eintrag erst nach erfolgreichem Anlegen. `HausbusDevice` wird bei jeder Zustellung aktualisiert (`sw_version`, `firmware_id`, Modell, auch in der HA-Registry).
- Statusabfrage (`deviceRefreshed`): Der alte Aufruf `get_hardware_status()` in `newDeviceDetected` (`gateway.py:256`) wird gestrichen. `get_hardware_status` sendet nur noch `getStatus` (1 Paket), nicht `getConfiguration`; die Konfiguration holt `ensure_configuration` bei Bedarf. Alle Services, die `_configuration` voraussetzen (z. B. `switch_set_configuration`, `switch.py:164-167`, sowie die entsprechenden Dimmer-/Licht-/Rollladen-/Number-Services), rufen dafür `await ensure_configuration()` auf, statt beim ersten Aufruf zu scheitern. Welche Entitäten abgefragt werden, steht als Klassenattribut `poll_on_refresh` an den Entitätsklassen (True für Schalter, Licht/Dimmer/LED/RGB/`LogicalButton`-Backlight, Rollladen, Number, Binärsensor; False für alle Sensoren inkl. Temperatur, Helligkeit, Feuchte, Analogeingang, Leistungsmesser, RFID, und für die Event-Entität eines Tasters). Abgefragt wird einmal pro `object_id` (ein Taster-Kanal hat BinarySensor und Event, aber nur ein `getStatus`), in der Reihenfolge Aktoren vor Eingängen. Die Abfrage läuft mit niedrigster Priorität in der Sende-Warteschlange.
- Entitätszustand: Switch, Licht, Binärsensor und Number starten mit `None` statt `False`/0 (Cover und Sensoren sind schon unbekannt); `None != False` schreibt das erste Event. Bei Number wird `_value` umgestellt.
- Verfügbarkeit: Entitäten aus dem Cache sind verfügbar mit Zustand `unknown`. Sind alle Versuche eines Geräts erschöpft, werden seine Entitäten `unavailable` (`_attr_available = False` und `call_soon_threadsafe(async_write_ha_state)`) und bei einer späteren Antwort oder einem Telegramm wieder verfügbar. Kanäle, die bei einem Refresh entfallen, werden sofort `unavailable` und nie gelöscht.
- Umkonfiguration: Erkennt eine Zustellung eine geänderte Objektliste, einen anderen `startupDelay` (Normal/Leistungsregler/Rollo) oder Modelltyp, werden die passenden Entitäten neu angelegt. Eine ersetzte Entität wird im selben Lauf `unavailable` und aus `channels` entfernt, damit sie keine Events mehr bekommt. Pro Änderung eine Info-Zeile im Log. Zu testen: Switch zu Number (gleicher Klassenname, HA unterscheidet über die Domain) und Rollo-Umstellung.
- Löschen (`async_remove_config_entry_device`/`removeDevice`): ruft `forget_device` auf (Dateizugriff im Executor), leert Kanäle, Events, `registered_channels` und die Einträge in `hass.data`. Ein Gerät, das danach noch sendet, wird wieder angelegt (gewollt). Dauerhaft wirkt das Löschen nur bei physisch entfernten Geräten.

### Ablauf

```
Start:  Cache laden -> Plattformen -> Listener anmelden -> replay (aus Cache, 0 Pakete)
        -> refresh_devices(Geräteregistry-IDs): gestaffelt, mit Retry (auch ohne Telegramm)
Telegramm von X:  unbekannt / 1. Mal im Lauf -> Refresher; sonst normale Verarbeitung
EvStarted(X):     Refresher erzwingen (bei laufendem Refresh: danach erneut)
Refresher ok:     Puffer -> Speicher + Cache -> newDeviceDetected -> deviceRefreshed -> Status (Prio 3)
                  (Replay aus dem Cache sendet kein deviceRefreshed; der Status kommt erst nach refresh_devices)
Refresher erschöpft: Entitäten unavailable; Telegramme ändern nur die Verfügbarkeit; neu scharf nur durch EvStarted, manuelle Aktion oder 1 h Abkühlung
Bedienbefehl:     Prio 1, überholt Auffrischung und Status
HA: Gerät löschen: forget_device + Gateway-Zustand leeren
```

Zeitbedarf bei 50 Geräten (Schätzung, beim Betreiber zu messen): Auffrischung 3 Pakete pro Gerät sind ca. 75 s ohne Verluste. Die Statusabfrage der Aktoren und Eingänge (1 Paket pro Kanal, Abstand 0,5 s) dauert je nach Kanalzahl einige Minuten. Entitäten sind sofort da (aus dem Cache) und werden in dieser Zeit nach und nach mit Zustand gefüllt; Bedienbefehle sind davon nicht betroffen. Beim ersten Start nach der Umstellung (leerer Cache) kommen die Entitäten ebenfalls nach und nach.

## Teststrategie

Aufbau: Die Bibliothek hat weder Tests noch eine pytest-Konfiguration, die Integration nur einen fragilen Config-Flow-Test. Der Aufbau der Testumgebung ist eine eigene Aufgabe im Plan. Uhr und Sendefunktion sind austauschbar, damit Timing ohne echte Wartezeit prüfbar ist.

Bibliothek (`pytest` ohne HA, Stub für `BusHandler.sendData`):
- Start aus Cache sendet 0 Pakete.
- Unbekanntes Gerät wird nach dem ersten Telegramm komplett gelesen.
- Retry bei verlorener Antwort; fehlgeschlagener Refresh verändert den Cache nicht.
- Stilles Gerät mit Fehlschlag wird ohne Telegramm nach 30 s erneut versucht, höchstens 5-mal, danach Warnung mit Geräte-ID.
- Sende-Warteschlange: höchstens 2 Pakete pro Sekunde (Abstand 0,5 s); ein Bedienbefehl während eines Statuslaufs wird vor wartenden Statuspaketen gesendet (Latenzgrenze: höchstens ein Abstand).
- Nie mehr als ein Gerät gleichzeitig im Refresh; keine zweite Auffrischung bei weiteren Telegrammen; keine Selbstauslösung durch eigene Antworten.
- `EvStarted` erzwingt Auffrischung, auch während eines laufenden Refreshs.
- Beschädigter Cache, unbekannte Felder, falsche Typen oder Wertebereiche (JSON, kein pickle) werden verworfen; Cache-Eintrag ohne Registry-Gerät wird nicht zugestellt.
- `forget_device` mit laufender Auffrischung schreibt das Gerät nicht wieder in den Cache.
- Zustellung bei fehlendem Listener und `replay_known_devices` nach Reload; parallele Telegramme während des Replays führen weder zu doppelter Zustellung noch zu `RuntimeError`; kein Listener-Aufruf unter einem Lock.
- Passives Lernen der Broadcast-Adresse (eigene IP, interne Geräte, feste IP geschützt).

Integration (HA-Testframework oder Stubs): Löschen, Reihenfolge der Listener-Anmeldung, doppelte `unique_id`, Startzustand `None` (erstes `False`-Event schreibt), Umkonfiguration inkl. Unavailable-Setzen der alten Entität, Unavailable nach erschöpften Versuchen und Rückkehr, Statusabfrage ohne Sensoren, Gerät im Cache aber nicht in der Registry.

## Dem Builder überlassen

- Dateiname und Details des Cache-Formats, Wahl der Konstanten.
- Reihenfolge der Umsetzung. Vorschlag: zuerst Lauffähigkeit mit 1.0.75 prüfen, dann Cache und Replay, dann Refresher und Ersatz der alten Pipeline, dann Integration (Listener-Reihenfolge, Zustand `None`, Löschen, Umkonfiguration).
- Verteilweg (lokales Kopieren oder zwei GitHub-Forks mit Tag-Pin) bleibt offen, bis der Betreiber entscheidet.

## Offene Risiken

- Die Schnittstelle zu Bibliothek 1.0.75 ist kompatibel (alle 122 Importe der Integration lösen auf, Signaturen gleich, siehe Review). Ein echter HA-Lauf und das Laden von `netifaces` im HA-Container sind nicht getestet. Der heutige `HomeServer()`-Konstruktor von 1.0.75 (bis 15 s, `TimeoutError`) wird durch den neuen, nicht blockierenden Ablauf ersetzt und läuft außerdem im Executor.
- Timing-Werte sind Schätzwerte und beim Betreiber nachzujustieren; der Statuslauf kann bei vielen Kanälen Minuten dauern.
- Im Docker-Container ohne Host-Netzwerk kommen keine Broadcasts an. Bei mehreren Interfaces ist das passive Lernen der Broadcast-Adresse ohne echtes Netz nicht testbar; als Absicherung bleibt die feste Bridge-IP-Option.
