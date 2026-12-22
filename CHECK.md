# CHECK – Portal-Pipeline (Meilenstein 1)

Stand: 2026-12-22. Diese Datei fasst zusammen, was umgesetzt und wie es
überprüft wurde. Die Spezifikation steht unverändert in
[`PORTAL_PIPELINE.md`](PORTAL_PIPELINE.md).

## Schnellprüfung

```bash
cd /home/marichter/Dokumente/liszt_publication_pipeline
uv sync
uv run pytest                       # 281 Tests, alle grün
uv run portal-publish --help
uv run portal-publish --version
```

Manueller End-to-End-Lauf mit Testdatei in einem Testverzeichnis:

```bash
PORTAL_PIPELINE_SNAPSHOT_DIR=/tmp/portal-export-demo \
  uv run portal-publish run --config pipeline.example.toml \
  --source-file tests/fixtures/statistics_valid.json
```

Hinweis: `pipeline.example.toml` enthält den generischen Platzhalter
`../typo3-project/var/portal-export`; für lokale Tests
`PORTAL_PIPELINE_SNAPSHOT_DIR` setzen oder `pipeline.toml` anpassen.

## Abgehakte Punkte aus PORTAL_PIPELINE.md

### Aufgabe 1 – Projektgerüst

- [x] Git-Repository initialisiert (`git init` im Projektsverzeichnis).
- [x] `pyproject.toml`: Python `>=3.14` (venv nutzt 3.14.3), Paket
      `portal_pipeline`, CLI-Einstieg `portal-publish = portal_pipeline.cli:main`.
- [x] `uv sync` eingerichtet, `uv.lock` vorhanden.
- [x] `.gitignore` für `.venv/`, `__pycache__/`, `.pytest_cache/`,
      lokale Snapshot-Testverzeichnisse, `pipeline.toml`/Secrets.
- [x] `README.md` mit lokaler Nutzung, Konfigurationsbeispiel, Ablauf,
      Validierungsregeln, Exit-Codes, TYPO3- und Scheduling-Hinweisen.
- [x] CLI mit `--help`, `--version`, Unterbefehl `run` (inkl.
      `--config`, `--source-file`, `--log-format`, `-v`/`-q`).

### Aufgabe 2 – Konfiguration und Abruf

- [x] `pipeline.example.toml` mit `[source]` (`url`, Timeout, Retries,
      Backoff, optional `token_env`, optional `file`) und `[storage]`
      (`snapshot_dir`, `keep_last`, optional `max_age_days`).
- [x] Quellen: HTTP(S)-URL, lokale Datei, `--source-file`,
      Bearer-Token aus `source.token_env`.
- [x] Timeout, begrenzte Retries mit exponentiellem Backoff bei
      Netzwerk-/Timeout-Fehlern und HTTP 408/425/429/5xx; numerisches
      `Retry-After` bis max. 60 s.
- [x] Fehler bei HTTP-Status ≠ 200, leerer Antwort (Exit 2) und
      ungültigem JSON (Validierungsfehler, Exit 1).
- [x] Keine Secrets in Logs: Token wird nie geloggt; URLs werden in
      Logs/Fehlermeldungen ohne Zugangsdaten/Query ausgegeben.
- [x] Abruf separat testbar über `httpx.MockTransport` (Tests) und
      lokalen HTTP-Server (CLI-Integrationstest).

### Aufgabe 3 – Schema-Validierung

- [x] `schema_version == 2`; andere/nicht-Integer-Versionen abgelehnt.
- [x] `generated_at` vorhanden, ISO-8601-String, parsebar, zeitzonenbehaftet.
- [x] `language` vorhanden und nicht leer.
- [x] `columns` genau `manuscripts` und `prints`; Reihenfolge wird
      normalisiert; Duplikate/Extras/fehlende Spalten abgelehnt.
- [x] Pro Spalte: `label` nicht leer, nicht-negative strikte Integers,
      `total == linked + unlinked`, `linked <= total`, `source_types`
      ist Liste (leer erlaubt), Einträge mit `code`, `label`, `count`,
      `linked`, `count >= 0`, `linked >= 0`, `linked <= count`.
- [x] Eindeutige `code`-Werte pro Spalte.
- [x] `sum(source_types.count) <= total` und
      `sum(source_types.linked) <= linked`; Untersummen erlaubt.
- [x] Unbekannte Zusatzfelder werden ignoriert und als Warnung mit
      Feldpfad geloggt; sie landen nicht im kanonischen `statistics.json`.
- [x] Validierungsfehler → Exit 1, kein neuer aktiver Snapshot.

### Aufgabe 4 – Snapshot erzeugen

- [x] Kanonisches JSON (UTF-8, sortierte Keys, 2 Spaces, Trailing Newline).
- [x] SHA-256 über `statistics.json`, Snapshot-ID
      `YYYYMMDDTHHMMSSZ-<sha256[:8]>`, Manifest mit Größe/Hash/Schema.
- [x] Schreiben in `incoming/<snapshot-id>.tmp/`, Verifikation, atomare
      Umbenennung nach `snapshots/<snapshot-id>/`.
- [x] Immutable: bestehende Snapshot-Verzeichnisse werden nie
      überschrieben (identische Inhalte werden verifiziert wiederverwendet,
      abweichende Inhalte führen zum Fehler).
- [x] `active.json` atomar über Temp-Datei + `os.replace`.
- [x] Kein Zugriff auf `fileadmin`/FAL/`typo3conf`.
- [x] Snapshot-ID nur `[A-Za-z0-9._-]`, `.`/`..` verboten, zusätzlich
      Pfad-Containment-/Symlink-Prüfung (`ensure_within`).

### Aufgabe 5 – Aktivierung, Locking, Aufräumen

- [x] Datei-Lock `fcntl.flock` (nicht blockierend) auf `.lock`.
- [x] Schreib-/Validierungsfehler lassen `active.json` unverändert.
- [x] `active.json` erst nach vollständiger Verifikation des neuen
      Snapshots (Manifest, Größe, SHA-256, Schema, Timestamps).
- [x] Prune nach `keep_last` und optional `max_age_days`; aktiver und
      gerade geschriebener Snapshot werden nie gelöscht; Aufräumen nur
      nach erfolgreicher Aktivierung; Fehler beim Löschen werden geloggt
      und brechen den Lauf nicht ab.
- [x] Exit-Codes: 0 Erfolg (aktiviert/unchanged), 1 Konfiguration/CLI/
      Validierung, 2 Abruf, 3 Lock belegt, 4 interner Speicher-/Snapshot-/
      Aktivierungsfehler (zusätzlich dokumentiert).
- [x] Logs mit `snapshot_id`, `duration_ms`, `exit_code`, Fehlerursache;
      `--log-format json` für maschinenlesbare Ausgabe.
- [x] Idempotenz: identischer Inhalt zum gültigen aktiven Snapshot →
      kein neuer Snapshot, `active.json` unverändert, Status `unchanged`.
- [x] `status.json` als Statusdatei für Monitoring (best effort).

### Aufgabe 6 – TYPO3-Anbindung

Im Rahmen dieses eigenständigen Projekts umgesetzt/dokumentiert:

- [x] Ablage außerhalb `fileadmin`/FAL: `<snapshot_dir>/snapshots/...`,
      `active.json`; Pfadkonzept in
      [`docs/typo3-integration.md`](docs/typo3-integration.md) beschrieben
      (Host-Pfad bzw. `/var/www/html/var/portal-export` im DDEV-Container).
- [x] Read-only-Lesevertrag dokumentiert: `active.json` → Snapshot-ID/
      Manifest prüfen → `manifest.json`/`statistics.json` mit Größe/SHA-256
      prüfen → Schema v2 parsen → Fallback bei Fehlern.
- [x] Referenz-Reader `portal_pipeline.reader.resolve_active_snapshot`
      inkl. Integrationstest (`tests/test_reader.py`); TYPO3 soll nicht
      in den Snapshot-Ordner schreiben.
- [x] Cache-Hinweise (Snapshot-ID als Cache-Key/Version, Seiten-Cache-
      Leeren beim Wechsel) dokumentiert.
- [x] Lokale Aufrufbeispiele mit `uv run portal-publish ...` im README
      und in `docs/typo3-integration.md`.
- [x] `.gitignore` im bestehenden TYPO3-Projekt geprüft:
      `../ddev-liszt-portal-v12/.gitignore` enthält bereits `/var/*`,
      damit ist `var/portal-export/` bereits ignoriert (keine Änderung
      am TYPO3-Projekt nötig).

**Offen (nicht in diesem Projekt):** Die konkrete TYPO3-App-Seite bzw.
Site-Setting-Einbindung, die die erste Grafik aus dem Snapshot rendert,
liegt im TYPO3-Projekt und wurde hier nicht implementiert. Der
Referenz-Reader und die Dokumentation definieren den Vertrag dafür.
Weiterhin offen: Live-Test gegen den laufenden Edwoca-Endpunkt.

### Aufgabe 7 – Scheduling

- [x] Lokaler Wrapper `scripts/run-portal-publish.sh` (ausführbar).
- [x] `deploy/portal-pipeline.service` und `deploy/portal-pipeline.timer`
      als Vorlagen; `deploy/README.md` mit Installations-/Cron-Hinweisen
      und `deploy/portal-pipeline.env.example` für den Token.
- [x] Keine parallelen Läufe dank Lock (Exit 3).
- [x] Fehler sichtbar über Exit-Code, `journald` (`--log-format json`),
      `status.json`.

### Aufgabe 8 – Tests und Abnahmekriterien

`uv run pytest`: **281 Tests, alle grün** (Python 3.14.3, pytest 9.2.0).

- [x] Gültiges `statistics.json` (v2) wird validiert.
- [x] Fehlende/ungültige Felder, falsche Typen, Duplikate, negative Werte
      mit klaren Meldungen abgelehnt.
- [x] `total != linked + unlinked` wird abgelehnt.
- [x] Leere `source_types` akzeptiert.
- [x] `sum(source_types.count) < total` akzeptiert; Überschreitung abgelehnt.
- [x] `manifest.json` enthält korrekten SHA-256 und Dateigröße.
- [x] Atomares Anlegen; Schreib-/Rename-Fehler hinterlassen keinen
      halbfertigen aktiven Snapshot und räumen `incoming/` auf.
- [x] `active.json` wird erst nach erfolgreicher Prüfung/Aktivierung
      geändert; Fehler beim Aktivieren lassen den alten Stand intakt.
- [x] Zweiter Lauf mit gleichem Inhalt idempotent (`unchanged`), nachvollziehbar
      im Status; neuer Inhalt erzeugt neuen Snapshot.
- [x] Prune löscht nur alte, nicht aktive/geschützte Snapshots.
- [x] Lock verhindert parallele Läufe (Unit-Test und CLI-Exit 3).
- [x] CLI-Exit-Codes 0/1/2/3/4 inkl. HTTP-End-to-End-Tests mit lokalem
      Server.
- [x] TYPO3-ähnlicher Reader löst `active.json` auf und liest
      `statistics.json` (Integrationstest inkl. Fehlerfälle/Tampering).

Abnahmekriterien Meilenstein 1:

1. Edwoca-Endpunkt liefert valides `statistics.json` (v2) – Fixture aus
   der Spezifikation als Testdaten; Live-Endpunkt nicht in dieser
   Umgebung geprüft.
2. Pipeline holt ab, validiert und legt Snapshot mit `manifest.json` und
   `statistics.json` ab – erfüllt/getestet.
3. `active.json` zeigt auf neuen Snapshot; fehlerhafter Lauf lässt alten
   aktiv – erfüllt/getestet.
4. TYPO3 liest read-only und erzeugt erste Grafik – Reader-Vertrag und
   Referenz-Reader erfüllt/getestet; Rendering in TYPO3-App noch offen
   (siehe Aufgabe 6).
5. `fileadmin`/FAL bleiben unverändert – Pipeline schreibt ausschließlich
   in `snapshot_dir`; kein TYPO3-Code angefasst.
6. Tests und README vorhanden; ohne TYPO3/Django lauffähig – erfüllt
   (`uv run pytest`, `uv run portal-publish ...`).

## Testdateien

- `tests/test_validate.py` – Schema v2, Randfälle, JSON-Fehler, Warnungen.
- `tests/test_fetch.py` – HTTP/Retries/Backoff/Token/Redaction, Datei.
- `tests/test_config.py` – TOML, Defaults, Env-/CLI-Overrides, Fehler.
- `tests/test_snapshot.py` – kanonisches JSON, Manifest, Immutabilität,
  Fehlerfälle, Verifikation, Pfad-Validierung.
- `tests/test_activation.py` – Lock, atomares `active.json`,
  Aktivierungsfehler, Verifikation vor Aktivierung.
- `tests/test_prune.py` – `keep_last`, `max_age_days`, Schutzregeln.
- `tests/test_reader.py` – TYPO3-ähnlicher read-only Leser.
- `tests/test_pipeline.py` – Orchestrierung inkl. Idempotenz, Fehler,
  Cleanup, Status, Lock.
- `tests/test_cli.py` – CLI-Parser, Exit-Codes, JSON-Logs, lokaler
  HTTP-Server, Idempotenz.
