# Portal-Pipeline: Übergabe & Aufgabenliste

Eigenständiges Python-Projekt für die Publikationspipeline zwischen Edwoca
(und später MeLODy) und dem TYPO3-Portal.

Ziel des ersten Meilensteins: **Aggregierten Export aus Edwoca abholen,
validieren, als versionierten Snapshot ablegen und für TYPO3 bereitstellen.**

Die Pipeline läuft lokal auf dem Host neben DDEV (Variante 1) und später
auf der TYPO3-Maschine. Sie schreibt **nicht** in `fileadmin`, FAL,
`typo3conf` oder die TYPO3-Datenbank.

---

## 1. Ausgangslage / Schnittstelle zu Edwoca

Edwoca bietet bereits einen GET-Endpunkt an:

```text
GET /edwoca/export/statistics.json
```

Route in Edwoca: `edwoca:statistics_export`

Aktuelles JSON-Schema (`schema_version: 2`):

```json
{
  "schema_version": 2,
  "generated_at": "2026-12-22T10:15:00+00:00",
  "language": "de",
  "columns": [
    {
      "key": "manuscripts",
      "label": "Handschriften",
      "total": 42,
      "linked": 31,
      "unlinked": 11,
      "source_types": [
        {"code": "AUT", "label": "Autograph", "count": 18, "linked": 15}
      ]
    },
    {
      "key": "prints",
      "label": "Drucke",
      "total": 57,
      "linked": 40,
      "unlinked": 17,
      "source_types": [
        {"code": "PRC", "label": "Nachweisexemplar", "count": 48, "linked": 35}
      ]
    }
  ]
}
```

Fachliche Bedeutung:

- `manuscripts`: Manifestationen mit `is_singleton=True`;
  Aufschlüsselung nach `Manifestation.source_type`.
- `prints`: Items, deren Manifestation `is_singleton=False` ist;
  Aufschlüsselung nach `Item.source_type`.
- `total`: Gesamtzahl der Manifestationen bzw. Items der Spalte.
- `linked`: Anzahl der Datensätze, deren Manifestation mit mindestens einer
  Expression verknüpft ist (`distinct`).
- `unlinked`: `total - linked`.
- `source_types`: nur Datensätze mit gesetztem `source_type`.
  Datensätze ohne `source_type` bleiben in `total`/`linked`, erscheinen
  aber nicht in `source_types` (deshalb kann die Summe der
  `source_types`-Counts kleiner als `total` sein).
- Die Pipeline muss mit fehlenden oder unbekannten `source_types`-Einträgen
  umgehen können; `source_types` darf leer sein.

Der Endpunkt liefert aktuell nur `statistics.json`, noch kein
`manifest.json` und keinen Hash. Dieses Manifest erzeugt die Pipeline
selbst, solange Edwoca keinen vollständigen Snapshot-Bundle-Endpunkt
anbietet.

---

## 2. Technologie und Projektaufbau

- **Sprache:** Python 3.14
- **Paketmanager:** `uv`
- **Projekttyp:** eigenständiges Python-Paket/CLI, kein Django, keine
  TYPO3-Abhängigkeit
- **Empfohlener Name:** `portal-pipeline` / CLI `portal-publish`
- **HTTP:** `httpx` oder `requests`
- **Validierung:** `pydantic` (bevorzugt) oder JSON Schema
- **Konfiguration:** TOML-Datei und/oder Umgebungsvariablen, per
  `tomllib` aus der Standardbibliothek lesbar
- **Logging:** Standardbibliothek `logging`, strukturierte Ausgabe
  (JSON oder Key-Value), Exit-Codes für Fehler
- **Tests:** `pytest` oder `unittest` mit Fixtures

Vorschlag für die Struktur:

```text
portal-pipeline/
  pyproject.toml
  README.md
  src/portal_pipeline/
    __init__.py
    __main__.py
    cli.py
    config.py
    fetch.py
    models.py
    validate.py
    snapshot.py
    activation.py
    prune.py
    paths.py
  tests/
    fixtures/
    test_validate.py
    test_snapshot.py
    test_activation.py
    test_cli.py
```

---

## 3. Aufgabe 1: Projektgerüst anlegen

- [ ] Neues Git-Repository / eigenständiges Projekt anlegen.
- [ ] `pyproject.toml` mit Python 3.14, Paket `portal_pipeline`,
      CLI-Einstieg `portal-publish = portal_pipeline.cli:main`.
- [ ] `uv sync` / Lockfile einrichten.
- [ ] `.gitignore` für `.venv/`, `__pycache__/`, `.pytest_cache/`,
      lokale Snapshot-Testverzeichnisse.
- [ ] `README.md` mit lokaler Nutzung und Konfigurationsbeispiel.
- [ ] Einfacher CLI-Einstieg mit `--help`, `--version`, Unterbefehl `run`.

---

## 4. Aufgabe 2: Konfiguration und Abruf

Konfigurationsbeispiel (`pipeline.toml`):

```toml
[source]
url = "http://localhost:8000/edwoca/export/statistics.json"
timeout_seconds = 30
# Optional für später:
# token_env = "EDWOCA_EXPORT_TOKEN"

[storage]
snapshot_dir = "../typo3-project/var/portal-export"
keep_last = 10
```

Unterstützte Quellen:

- HTTP(S)-URL zum Edwoca-Endpunkt (`source.url`),
- lokale Datei (`source.file`) für Entwicklung und Tests (`--source-file`),
- optional `Authorization: Bearer ...` aus Umgebungsvariable (nicht ins
  Repository schreiben).

Anforderungen:

- [ ] Timeout, begrenzte Retries mit Backoff bei transienten HTTP-Fehlern.
- [ ] Fehler bei HTTP-Status != 200, ungültigem JSON, leerer Antwort.
- [ ] Keine Secrets in Logs ausgeben.
- [ ] Abruf separat testbar (Mock/HTTP-Fixtures).

---

## 5. Aufgabe 3: Schema-Validierung

`statistics.json` vor dem Speichern validieren:

- [ ] `schema_version` unterstützt (aktuell `2`); unbekannte Version
      ablehnen.
- [ ] `generated_at` vorhanden und parsebar.
- [ ] `language` vorhanden.
- [ ] `columns` enthält genau die erwarteten Schlüssel
      `manuscripts` und `prints` (Reihenfolge kann erzwungen oder
      normalisiert werden).
- [ ] Pro Spalte:
  - `label` nicht leer,
  - `total`, `linked`, `unlinked` sind nicht-negative Integers,
  - `total == linked + unlinked`,
  - `linked <= total`,
  - `source_types` ist eine Liste,
  - Einträge haben `code`, `label`, `count`, `linked`,
  - `count >= 0`, `linked >= 0`, `linked <= count`.
- [ ] Eindeutige `code`-Werte pro Spalte.
- [ ] `sum(source_types.count) <= total` und
      `sum(source_types.linked) <= linked` (wegen enthaltener Datensätze
      ohne `source_type`).
- [ ] Unbekannte Zusatzfelder entweder ignorieren (vorwärtskompatibel)
      oder als Warnung loggen, aber nicht stillschweigend falsch
      interpretieren.
- [ ] Validierungsfehler führen zu Exit-Code ungleich 0 und **keiner**
      Aktivierung eines neuen Snapshots.

---

## 6. Aufgabe 4: Snapshot erzeugen

Ablauf:

```text
1. Quelle abrufen
2. JSON validieren
3. Kanonisches JSON serialisieren (UTF-8, sortierte Keys oder stabile
   Reihenfolge)
4. SHA-256 über statistics.json berechnen
5. Snapshot-ID erzeugen: UTC-Zeitstempel + Kurzhash
   z. B. 20261222T101500Z-a1b2c3d4
6. In temporäres Verzeichnis schreiben
7. manifest.json schreiben
8. Vollständig nach snapshots/<snapshot-id>/ umbenennen
9. active.json atomar aktualisieren
```

Verzeichnisstruktur:

```text
<snapshot-dir>/
  incoming/
    20261222T101500Z-a1b2c3d4.tmp/
  snapshots/
    20261222T101500Z-a1b2c3d4/
      manifest.json
      statistics.json
  active.json
  .lock
```

`manifest.json` mindestens:

```json
{
  "schema_version": 1,
  "snapshot_id": "20261222T101500Z-a1b2c3d4",
  "created_at": "2026-12-22T10:15:01+00:00",
  "source_url": "http://localhost:8000/edwoca/export/statistics.json",
  "statistics_schema_version": 2,
  "statistics_generated_at": "2026-12-22T10:15:00+00:00",
  "sha256": "…",
  "files": [
    {"path": "statistics.json", "size": 1234, "sha256": "…"}
  ]
}
```

Anforderungen:

- [ ] Immutable Snapshots: bestehende Snapshot-Verzeichnisse werden nie
      überschrieben.
- [ ] Schreiben immer zuerst in `incoming/`, dann atomar umbenennen.
- [ ] `manifest.json` enthält Hash, Größe und Schema-Version.
- [ ] `active.json` wird atomar geschrieben (temp file + `os.replace`).
- [ ] Kein `fileadmin`/FAL-Zugriff.
- [ ] Pfade validieren (Snapshot-ID nur `[A-Za-z0-9._-]`, kein
      Path-Traversal).

Beispiel `active.json`:

```json
{
  "schema_version": 1,
  "snapshot_id": "20261222T101500Z-a1b2c3d4",
  "manifest": "snapshots/20261222T101500Z-a1b2c3d4/manifest.json",
  "activated_at": "2026-12-22T10:15:01+00:00"
}
```

---

## 7. Aufgabe 5: Aktivierung, Locking und Aufräumen

- [ ] Datei-Lock (z. B. `fcntl.flock` auf `.lock`) gegen parallele Läufe.
- [ ] Fehler beim Schreiben/Validieren lassen `active.json` unverändert.
- [ ] `active.json` erst nach erfolgreicher Prüfung des neuen Snapshots
      umschalten.
- [ ] Alte Snapshots gemäß `keep_last` oder Aufbewahrungsfrist löschen;
      niemals den aktiven Snapshot oder den gerade geschriebenen löschen.
- [ ] Aufräumen nur nach erfolgreicher Aktivierung.
- [ ] Exit-Codes definieren:
  - 0 = Erfolg (neuer Snapshot aktiv oder identischer Stand),
  - 1 = Validierungs-/Konfigurationsfehler,
  - 2 = Abruf-/Netzwerkfehler,
  - ggf. 3 = Lock belegt.
- [ ] Logs mit Snapshot-ID, Laufzeit und Fehlerursache.

Optional, aber sinnvoll:

- [ ] Wenn Hash identisch zum aktiven Snapshot: keinen neuen Snapshot
      anlegen bzw. Aktivierung überspringen (idempotent).
- [ ] Statusdatei/JSON mit letztem Lauf für Monitoring schreiben.

---

## 8. Aufgabe 6: TYPO3-Anbindung (Variante 1, DDEV lokal)

Die Pipeline läuft **auf dem Host**, TYPO3 im DDEV-Web-Container. Der
Exportordner liegt im Projekt, aber außerhalb von `fileadmin`:

```text
TYPO3-Projekt/
  var/
    portal-export/
      snapshots/
        <snapshot-id>/
          manifest.json
          statistics.json
      active.json
```

Auf dem Host schreibt die Pipeline nach `../typo3-project/var/portal-export`;
im DDEV-Web-Container erscheint derselbe Ordner unter
`/var/www/html/var/portal-export`.

Festlegen und dokumentieren:

- [ ] Konfigurierbarer Pfad in TYPO3 (Site-Setting/Extension-Konfiguration)
      für `/var/www/html/var/portal-export` bzw. produktiv den absoluten
      Pfad.
- [ ] TYPO3 liest `active.json`, prüft die referenzierte Snapshot-ID und
      liest `statistics.json` ausschließlich lesend.
- [ ] TYPO3 schreibt nicht in den Snapshot-Ordner und die Pipeline schreibt
      nicht in `fileadmin`/FAL.
- [ ] TYPO3 fängt fehlende/defekte `active.json` oder fehlende Dateien ab
      und zeigt einen sinnvollen Fallback/Fehlerzustand.
- [ ] Cache-Verhalten klären: TYPO3 soll den Snapshot wechseln, wenn
      `active.json` sich ändert; ggf. TYPO3-Seiten-Cache leeren oder
      Cache-Tag/Version in die URL aufnehmen.
- [ ] Beispiel für lokalen Aufruf:

  ```bash
  uv run portal-publish run --config pipeline.toml
  ```

  Alternativ mit lokaler Testdatei:

  ```bash
  uv run portal-publish run --config pipeline.toml \
    --source-file ./fixtures/statistics.json
  ```

- [ ] `var/portal-export/` in `.gitignore` des TYPO3-Projekts aufnehmen,
      damit Test-Snapshots nicht commitet werden.

---

## 9. Aufgabe 7: Scheduling

- [ ] Lokal manueller Aufruf oder kleines Shell-Wrapper-Skript.
- [ ] Produktiv `systemd`-Timer oder Cron-Eintrag vorbereiten:

  ```ini
  # Beispiel: /etc/systemd/system/portal-pipeline.service
  [Unit]
  Description=Portal export snapshot pipeline

  [Service]
  Type=oneshot
  WorkingDirectory=/opt/portal-pipeline
  ExecStart=/opt/portal-pipeline/.venv/bin/portal-publish run --config /etc/portal-pipeline.toml
  User=portal-publish
  ```

  ```ini
  # Beispiel: /etc/systemd/system/portal-pipeline.timer
  [Unit]
  Description=Run portal export pipeline periodically

  [Timer]
  OnCalendar=hourly
  Persistent=true

  [Install]
  WantedBy=timers.target
  ```

- [ ] Keine parallelen Läufe (Lock).
- [ ] Fehler sichtbar machen (Logdatei/journald/Exit-Code).

---

## 10. Aufgabe 8: Tests und Abnahmekriterien (Schritt 1)

Tests:

- [ ] gültiges `statistics.json` (Schema v2) wird korrekt validiert.
- [ ] fehlende/ungültige Felder werden mit klarer Fehlermeldung abgelehnt.
- [ ] `total != linked + unlinked` wird abgelehnt.
- [ ] `source_types` mit leerer Liste wird akzeptiert.
- [ ] `sum(source_types.count) < total` (wegen fehlender
      `source_type`-Werte) wird akzeptiert.
- [ ] `manifest.json` enthält korrekten SHA-256 und Dateigröße.
- [ ] Snapshot wird atomar angelegt; Fehler im Schreibvorgang hinterlassen
      keinen halbfertigen aktiven Snapshot.
- [ ] `active.json` wird erst nach erfolgreicher Aktivierung geändert.
- [ ] Zweiter Lauf mit demselben Inhalt ist idempotent bzw. erzeugt
      nachvollziehbaren neuen/alten Zustand.
- [ ] Prune löscht nur alte, nicht aktive Snapshots.
- [ ] Lock verhindert parallele Läufe.
- [ ] CLI liefert definierte Exit-Codes.
- [ ] TYPO3-ähnlicher Leser kann aus `active.json` den aktiven Snapshot
      auflösen (Integrationstest mit Testverzeichnis).

Abnahmekriterien für Meilenstein 1:

1. Edwoca-Endpunkt liefert valides `statistics.json` (Schema v2).
2. Pipeline ruft die Daten ab, validiert sie und legt einen Snapshot mit
   `manifest.json` und `statistics.json` ab.
3. `active.json` zeigt auf den neuen Snapshot; ein fehlerhafter Lauf lässt
   den alten Snapshot aktiv.
4. TYPO3 kann den aktiven Snapshot read-only lesen und die erste Grafik
   daraus erzeugen.
5. `fileadmin` und FAL bleiben unverändert.
6. Tests und README sind vorhanden; Pipeline ist ohne TYPO3 und ohne
   Django lauffähig.

---

## 11. Spätere Meilensteine (nur vormerken, nicht jetzt bauen)

### Meilenstein 2: Einzelansichten

- Export weiterer JSON-Dateien pro Datensatz, z. B.
  `entities/<typ>/<public-id>.json`.
- Vorher `public_id`/URI-Schema in Edwoca festlegen (stabile öffentliche
  IDs, nicht Auto-Increment-PKs nach außen).
- Pipeline erweitert `manifest.json` um Dateiliste und Validierung.

### Meilenstein 3: Suche und Listen

- Facts/Detaildokumente aus dem Snapshot in Elasticsearch indexieren
  (optional, abgeleiteter Index).
- Index pro Snapshot (`manifestations-<snapshot-id>`), Alias
  `manifestations-current` atomar umschalten, Bulk-Import mit
  `refresh=false`.
- Elasticsearch ist kein Source of Truth; bei Ausfall bleibt der
  Datei-Snapshot als Fallback.
- Einzelansichten können zunächst weiter aus Dateien kommen und später
  auf Elasticsearch-Dokumente per stabiler ID umgestellt werden.

### Meilenstein 4: Grafiken in Einzelansichten

- Detaildaten bzw. vorgefertigte Chartdaten im Snapshot mitliefern.
- Serverseitige Aufbereitung; kein d3/Client-Charting nötig.

### RDF / MeLODy

- Ziel: gleiches RDF-Anwendungsprofil mit stabilen URIs; MeLODy soll
  dieselben URIs übernehmen oder eine Mapping-/Redirect-Schicht liefern.
- Pipeline bekommt einen `SourceAdapter` (`fetch_snapshot()`), der
  zunächst Edwoca und später MeLODy bedient.
- RDF-Snapshot als versioniertes Datei-Artefakt ablegen und optional mit
  `rdflib`/`pyoxigraph` validieren/transformieren.
- Triple Store und öffentlicher SPARQL-Endpunkt sind **nicht** Teil dieses
  Projekts; sie können später als separater Konsument desselben Snapshots
  ergänzt werden.

---

## 12. Offene Punkte vor Produktivbetrieb

- [ ] Produktiver Ablagepfad und Benutzer/Rechte auf der TYPO3-Maschine.
- [ ] Ob Edwoca später einen kompletten Snapshot-Bundle-Endpunkt
      (`manifest.json` + Dateien) liefert, statt nur `statistics.json`.
- [ ] Auth/Netzwerkzugang zwischen Pipeline und Edwoca (Token, VPN,
      Firewall).
- [ ] Aufbewahrungsdauer/Anzahl alter Snapshots.
- [ ] Wie TYPO3 über einen neuen aktiven Snapshot informiert wird
      (Datei-Beobachtung, Scheduler, CLI-Hook, Cache-Tag).
- [ ] Monitoring/Benachrichtigung bei fehlgeschlagenen Läufen.
