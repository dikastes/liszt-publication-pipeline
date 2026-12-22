# TYPO3-Anbindung (Variante 1, DDEV lokal)

Die Pipeline läuft **auf dem Host** neben DDEV und schreibt den
Exportordner im TYPO3-Projekt, aber außerhalb von `fileadmin`:

```text
TYPO3-Projekt/
  var/
    portal-export/
      snapshots/
        <snapshot-id>/
          manifest.json
          statistics.json
      active.json
      status.json
      .lock
```

Auf dem Host ist das z. B. `../typo3-project/var/portal-export`; im
DDEV-Web-Container erscheint derselbe Ordner unter
`/var/www/html/var/portal-export`. Die Pipeline schreibt **nie** nach
`fileadmin`, FAL, `typo3conf` oder in die TYPO3-Datenbank.

## Konfigurierbarer Pfad in TYPO3

Der Pfad sollte konfigurierbar sein (z. B. Site-Setting
`portalExportPath` oder Extension-Konfiguration):

- lokal/DDEV: `/var/www/html/var/portal-export`
- produktiv: absoluter Pfad z. B. `/var/lib/portal-export`

## Lesezugriff (read-only)

TYPO3 liest ausschließlich lesend und in dieser Reihenfolge:

1. `<portalExportPath>/active.json` lesen. Fehlt die Datei, ist sie
   ungültiges JSON oder fehlen Pflichtfelder → Fallback/Fehlerzustand.
2. `snapshot_id` und `manifest` aus `active.json` prüfen:
   - `snapshot_id` nur `[A-Za-z0-9._-]`, nicht `.`/`..`,
   - `manifest` muss exakt `snapshots/<snapshot-id>/manifest.json` sein,
   - Pfade müssen innerhalb von `portalExportPath` bleiben (kein
     Path-Traversal, Symlinks beachten).
3. `manifest.json` laden und prüfen: `schema_version == 1`,
   `snapshot_id` passt, Dateieintrag für `statistics.json` mit `size` und
   `sha256`.
4. `statistics.json` laden, Größe und SHA-256 gegen das Manifest prüfen,
   JSON parsen und als Schema v2 interpretieren (`schema_version == 2`,
   `columns` mit `manuscripts`/`prints`).
5. Erst dann die Grafik/Statistik rendern.

Fehlerfälle (fehlende/defekte `active.json`, fehlende Dateien, Hash-
Mismatch, ungültiges Schema) müssen abgefangen werden und dürfen die
TYPO3-Seite nicht mit einem 500er brechen. Sinnvoll ist ein definierter
Fallback (z. B. Hinweis „Derzeit keine Statistik verfügbar“) und ein
Log-Eintrag. Optional kann TYPO3 den zuletzt bekannten gültigen Snapshot
zwischenspeichern.

Die Python-Referenzimplementierung für genau diese Auflösung ist
`portal_pipeline.reader.resolve_active_snapshot(storage_dir)`. Sie wird im
Integrationstest (`tests/test_reader.py`) mit einem echten
Pipeline-Ausgabeverzeichnis getestet und kann als Spezifikation für die
TYPO3-Implementierung (z. B. PHP-Service/Controller) dienen.

## Cache-Verhalten

- TYPO3 soll den aktiven Snapshot anhand von `active.json` bestimmen
  (nicht anhand des neuesten Verzeichnisses in `snapshots/`).
- Wenn `active.json` sich ändert (neue `snapshot_id` bzw.
  `activated_at`), muss TYPO3 den Snapshot wechseln. Möglichkeiten:
  - Cache-Tag/Version in die URL des Statistik-Endpunkts aufnehmen
    (z. B. `?v=<snapshot-id>`),
  - TYPO3-Seiten-Cache beim Wechsel leeren (z. B. per Scheduler-Cache-
    Flush oder CLI-Hook) oder den Statistik-Inhalt ohne Seiten-Cache
    ausliefern,
  - `active.json`-Inhalt (bzw. `snapshot_id`) als Cache-Key verwenden.
- Da Snapshots immutable sind, darf ein einmal gelesener Snapshot beliebig
  gecacht werden, solange die `snapshot_id` Teil des Cache-Keys ist.

## `.gitignore` im TYPO3-Projekt

Damit Test-Snapshots nicht commitet werden, muss `var/portal-export/`
ignoriert sein. Im bestehenden TYPO3-Projekt (`ddev-liszt-portal-v12`)
deckt `/var/*` in `.gitignore` das bereits ab; ansonsten ergänzen:

```gitignore
var/portal-export/
```

## Lokaler Aufruf

```bash
uv run portal-publish run --config pipeline.toml
# oder mit lokaler Testdatei:
uv run portal-publish run --config pipeline.toml \
  --source-file ./tests/fixtures/statistics_valid.json
```
