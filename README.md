# Portal-Pipeline

Eigenständige Python-CLI (`portal-publish`), die den aggregierten
Statistik-Export aus Edwoca (`GET /edwoca/export/statistics.json`, Schema v2)
abruft, validiert, als unveränderlichen Snapshot ablegt und für TYPO3
atomar aktiviert.

Die Pipeline schreibt **nicht** in `fileadmin`, FAL, `typo3conf` oder die
TYPO3-Datenbank. Sie ist unabhängig von Django und TYPO3 lauffähig und
benötigt nur Python 3.14 sowie `uv`.

## Schnellstart

```bash
uv sync
uv run portal-publish --help
uv run portal-publish --version
uv run pytest
```

Lokaler Lauf mit einer Testdatei (ohne Edwoca/DDEV):

```bash
cp pipeline.example.toml pipeline.toml
# pipeline.toml anpassen (source.url bzw. [storage].snapshot_dir)
uv run portal-publish run --config pipeline.toml \
  --source-file tests/fixtures/statistics_valid.json
```

Ohne `pipeline.toml` anzupassen geht es mit Testverzeichnis über die
Umgebungsvariable `PORTAL_PIPELINE_SNAPSHOT_DIR`:

```bash
PORTAL_PIPELINE_SNAPSHOT_DIR=/tmp/portal-export-demo \
  uv run portal-publish run --config pipeline.example.toml \
  --source-file tests/fixtures/statistics_valid.json
```

Gegen den lokalen Edwoca-Endpunkt:

```bash
uv run portal-publish run --config pipeline.toml
```

## Konfiguration (`pipeline.toml`)

Beispiel siehe [`pipeline.example.toml`](pipeline.example.toml):

```toml
[source]
url = "http://localhost:8000/edwoca/export/statistics.json"
timeout_seconds = 30
max_retries = 3
backoff_seconds = 0.5
# Optional: Name der Umgebungsvariable mit Bearer-Token
# token_env = "EDWOCA_EXPORT_TOKEN"
# Alternative Quelle für Entwicklung/Tests (nicht zusammen mit url):
# file = "./fixtures/statistics.json"

[storage]
snapshot_dir = "../typo3-project/var/portal-export"
keep_last = 10
# Optional: zusätzliche Altersgrenze in Tagen
# max_age_days = 30
```

Regeln:

- `[source].url` **oder** `[source].file` muss gesetzt sein (nicht beide).
  `--source-file` überschreibt die konfigurierte Quelle.
- Relative Pfade in der TOML-Datei werden relativ zum Verzeichnis der
  Konfigurationsdatei aufgelöst. Relative Pfade aus CLI-Argumenten oder
  Umgebungsvariablen werden relativ zum aktuellen Arbeitsverzeichnis
  aufgelöst.
- Unbekannte Schlüssel in der TOML-Datei führen zu einem
  Konfigurationsfehler (Tippfehler-Schutz).
- Standardwerte: `timeout_seconds = 30`, `max_retries = 3`,
  `backoff_seconds = 0.5`, `keep_last = 10`, `max_age_days = aus`.
- `token_env`: Ist `source.token_env` gesetzt, wird der Wert der genannten
  Umgebungsvariable als `Authorization: Bearer <token>` gesendet. Fehlt
  die Variable, endet der Lauf mit Exit-Code 1. Tokens werden nie
  geloggt (auch URLs werden in Logs ohne Zugangsdaten/Query geloggt).

Umgebungsvariablen (überschreiben die TOML, CLI-Argumente haben Vorrang):

| Variable | Wirkung |
| --- | --- |
| `PORTAL_PIPELINE_SOURCE_URL` | überschreibt `[source].url` |
| `PORTAL_PIPELINE_SOURCE_FILE` | überschreibt `[source].file` |
| `PORTAL_PIPELINE_SNAPSHOT_DIR` | überschreibt `[storage].snapshot_dir` |
| `PORTAL_PIPELINE_KEEP_LAST` | überschreibt `[storage].keep_last` |

## Ablauf eines Laufs

1. Datei-Lock `<snapshot_dir>/.lock` setzen (`fcntl.flock`, nicht blockierend).
   Ist er belegt, endet der Lauf sofort mit Exit-Code 3.
2. Quelle abrufen (HTTP(S) mit Timeout, begrenzten Retries und
   exponentiellem Backoff bei Netzwerk-/Timeout-Fehlern und HTTP
   408/425/429/5xx; `Retry-After` wird bis max. 60 s berücksichtigt).
3. `statistics.json` gegen Schema v2 validieren.
4. Kanonisches JSON serialisieren (UTF-8, sortierte Keys, 2 Spaces
   Einrückung, abschließender Zeilenumbruch), SHA-256 berechnen,
   Snapshot-ID `YYYYMMDDTHHMMSSZ-<sha256[:8]>` mit dem UTC-Zeitpunkt des
   Laufs bilden.
5. Snapshot in `incoming/<snapshot-id>.tmp/` schreiben (`statistics.json`,
   `manifest.json`), intern verifizieren und atomar nach
   `snapshots/<snapshot-id>/` umbenennen. Bestehende Snapshots werden nie
   überschrieben.
6. Neuen Snapshot erneut vollständig prüfen (Manifest, Größen, SHA-256,
   Schema) und erst danach `active.json` atomar per Temp-Datei +
   `os.replace` umschreiben.
7. Alte Snapshots gemäß `keep_last` (und optional `max_age_days`) löschen;
   der aktive und der gerade geschriebene Snapshot werden nie gelöscht.
   Aufräumen passiert nur nach erfolgreicher Aktivierung.
8. `status.json` mit dem Ergebnis des letzten Laufs schreiben
   (best effort, für Monitoring).

Ist der SHA-256 des neuen Inhalts identisch mit dem aktiven Snapshot und
ist der aktive Snapshot gültig, wird **kein** neuer Snapshot angelegt und
`active.json` nicht verändert (idempotent, Status `unchanged`, Exit-Code 0).

## Ablageformat

```text
<snapshot_dir>/
  incoming/                          # temporäre Schreibverzeichnisse
  snapshots/
    <snapshot-id>/
      manifest.json
      statistics.json                # kanonisches JSON, validiert
  active.json                        # zeigt auf den aktiven Snapshot
  status.json                        # Ergebnis des letzten Laufs
  .lock                              # Datei-Lock
```

`manifest.json`:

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

Bei einer lokalen Dateiquelle steht in `source_url` die `file://`-URI der
Datei.

`active.json`:

```json
{
  "schema_version": 1,
  "snapshot_id": "20261222T101500Z-a1b2c3d4",
  "manifest": "snapshots/20261222T101500Z-a1b2c3d4/manifest.json",
  "activated_at": "2026-12-22T10:15:01+00:00"
}
```

`snapshot_id` wird nur akzeptiert, wenn es ausschließlich aus
`[A-Za-z0-9._-]` besteht und weder `.` noch `..` ist; Pfade werden
zusätzlich gegen das Speicherverzeichnis geprüft (kein Path-Traversal).

## Validierung (Schema v2)

- `schema_version` muss `2` sein; unbekannte Versionen werden abgelehnt.
- `generated_at` muss vorhanden, ISO-8601-parsebar und zeitzonenbehaftet sein.
- `language` muss ein nicht-leerer String sein.
- `columns` enthält genau die Schlüssel `manuscripts` und `prints`
  (Reihenfolge wird auf `manuscripts`, `prints` normalisiert; doppelte oder
  fehlende/fremde Schlüssel sind Fehler).
- Pro Spalte: `label` nicht leer; `total`, `linked`, `unlinked` sind
  nicht-negative Integers; `total == linked + unlinked`; `linked <= total`;
  `source_types` ist eine Liste (darf leer sein).
- Pro `source_types`-Eintrag: `code` und `label` nicht leer; `count`,
  `linked` nicht-negative Integers; `linked <= count`; `code`-Werte pro
  Spalte eindeutig.
- `sum(source_types.count) <= total` und
  `sum(source_types.linked) <= linked` (Datensätze ohne `source_type`
  bleiben erlaubt).
- Unbekannte Zusatzfelder werden ignoriert (vorwärtskompatibel) und als
  Warnung mit Feldpfad geloggt; sie landen nicht im kanonischen
  `statistics.json`.

## Exit-Codes

| Code | Bedeutung |
| --- | --- |
| `0` | Erfolg: neuer Snapshot aktiviert oder Inhalt unverändert (idempotent) |
| `1` | Konfigurations-, CLI- oder Validierungsfehler (inkl. ungültigem JSON, fehlendem Token-Env) |
| `2` | Abruf-/Netzwerkfehler (HTTP-Status ≠ 200, Retries erschöpft, Timeout, leere Antwort, Quelldatei fehlt/leer) |
| `3` | Lock ist durch einen anderen Lauf belegt |
| `4` | Interner Fehler beim Schreiben/Prüfen/Aktivieren eines Snapshots (oder unerwarteter Fehler) |

Bei jedem Fehler bleibt `active.json` unverändert; ein neuer Snapshot wird
nur nach vollständiger Prüfung aktiviert.

## Logging

Standardmäßig strukturierte Key-Value-Zeilen auf `stderr` mit Zeitstempel,
Level, Logger, Meldung sowie Extras wie `snapshot_id`, `duration_ms`,
`exit_code`, `error`. Mit `--log-format json` werden JSON-Zeilen
ausgegeben (geeignet für `journald`/Log-Aggregation). `-v`/`--verbose`
setzt DEBUG, `-q`/`--quiet` nur Warnungen/Fehler.

## TYPO3-Anbindung (Variante 1, DDEV lokal)

Die Pipeline läuft auf dem Host und schreibt nach
`../typo3-project/var/portal-export` (bzw. konfigurierten Pfad). Im
DDEV-Web-Container erscheint derselbe Ordner unter
`/var/www/html/var/portal-export`. TYPO3 liest ausschließlich lesend:

1. `active.json` lesen (fehlende/defekte Datei abfangen → Fallback).
2. `snapshot_id` gegen `[A-Za-z0-9._-]` prüfen, `manifest`-Pfad auflösen.
3. `manifest.json` und `statistics.json` laden, Größe/SHA-256 prüfen,
   `statistics.json` als Schema v2 parsen.
4. Bei Fehler den letzten bekannten gültigen Snapshot oder einen
   definierten Fehler-/Fallback-Zustand anzeigen.

`src/portal_pipeline/reader.py` (`resolve_active_snapshot`) implementiert
genau diese Auflösung als Referenz und wird im Integrationstest genutzt.
Weitere Hinweise zu Site-Setting/Konfiguration, Cache-Verhalten und
`.gitignore` enthält [`docs/typo3-integration.md`](docs/typo3-integration.md).

## Scheduling (Produktivbetrieb)

Vorlagen liegen unter `deploy/`:

- `deploy/portal-pipeline.service` (oneshot, `WorkingDirectory=/opt/portal-pipeline`,
  `ExecStart=... portal-publish run --config /etc/portal-pipeline.toml`)
- `deploy/portal-pipeline.timer` (`OnCalendar=hourly`, `Persistent=true`)
- `deploy/portal-pipeline.env.example` (Token-Umgebungsvariable, Rechte 600)
- `scripts/run-portal-publish.sh` als lokaler Wrapper

Details siehe [`deploy/README.md`](deploy/README.md). Parallele Läufe
verhindert der Lock; Fehler werden über Exit-Code, `journald` und
`status.json` sichtbar.

## Projektstruktur

```text
src/portal_pipeline/
  cli.py          # argparse-CLI: --help, --version, run
  config.py       # TOML-/Env-Konfiguration, Token-Auflösung
  fetch.py        # HTTP(S) mit Retries/Backoff, Dateiquelle
  models.py       # Pydantic-Modelle (Statistik, Manifest, active.json)
  validate.py     # JSON-Parsing und Schema-v2-Validierung
  snapshot.py     # kanonisches JSON, SHA-256, immutabler Snapshot
  activation.py   # Lock, atomares active.json, Aktivierung
  prune.py        # Aufbewahrung/Aufräumen
  paths.py        # Pfadlayout, Snapshot-ID-Validierung
  reader.py       # read-only Auflösung des aktiven Snapshots
  status.py       # status.json für Monitoring
  logging_utils.py# JSON-/Key-Value-Logging
  pipeline.py     # Orchestrierung eines Laufs
  exit_codes.py   # Exit-Code-Konstanten
tests/            # pytest-Suite inkl. Fixtures
docs/             # TYPO3-Integrationshinweise
deploy/           # systemd-/Cron-Vorlagen
scripts/          # lokaler Wrapper
```

## Tests

```bash
uv run pytest
```

Abgedeckt u. a.: Schema-v2-Validierung (gültig/ungültig, Randfälle),
HTTP-Abruf mit Retries/Backoff und ohne Secret-Logging, Konfiguration und
Overrides, kanonisches JSON und Manifest-Hash/Größe, atomares Anlegen und
Aktivieren, unveränderliche Snapshots, Fehler beim Schreiben/Aktivieren
lassen `active.json` unverändert, Idempotenz, Lock, Prune, CLI-Exit-Codes
sowie ein TYPO3-ähnlicher read-only Leser.
