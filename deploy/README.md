# Deployment und Scheduling

## Dateien

- `portal-pipeline.service`: systemd-Unit (`Type=oneshot`), startet
  `portal-publish run --config /etc/portal-pipeline.toml --log-format json`.
- `portal-pipeline.timer`: stündlicher Lauf (`OnCalendar=hourly`,
  `Persistent=true`). Verpasste Läufe werden nachgeholt.
- `portal-pipeline.env.example`: Vorlage für `/etc/portal-pipeline.env`
  (optionaler Bearer-Token; Rechte `600`).
- `../scripts/run-portal-publish.sh`: lokaler Wrapper für manuelle Läufe.

## Installation (Produktivbeispiel)

```bash
sudo useradd --system --home /opt/portal-pipeline --shell /usr/sbin/nologin portal-publish
sudo git clone <repo> /opt/portal-pipeline
cd /opt/portal-pipeline
sudo uv sync --frozen --no-dev
sudo install -d -o portal-publish -g portal-publish /var/lib/portal-export
sudo install -m 640 deploy/portal-pipeline.service /etc/systemd/system/portal-pipeline.service
sudo install -m 640 deploy/portal-pipeline.timer /etc/systemd/system/portal-pipeline.timer
sudo install -m 600 deploy/portal-pipeline.env.example /etc/portal-pipeline.env
sudo editor /etc/portal-pipeline.toml   # snapshot_dir z. B. /var/lib/portal-export
sudo systemctl daemon-reload
sudo systemctl enable --now portal-pipeline.timer
```

Hinweise:

- `User=portal-publish` muss Schreibrechte auf das in
  `[storage].snapshot_dir` konfigurierte Verzeichnis haben; TYPO3 braucht
  dort nur Leserechte (inkl. Ausführungsrecht auf Verzeichnissen).
- `uv sync --frozen --no-dev` muss vor dem ersten Timer-Lauf als
  passender Benutzer bzw. mit passenden Rechten ausgeführt werden, damit
  `/opt/portal-pipeline/.venv/bin/portal-publish` existiert.
- Kein paralleler Lauf: Der Datei-Lock in `<snapshot_dir>/.lock` führt bei
  Überschneidung zu Exit-Code 3.
- Fehler sichtbar machen: `systemctl status portal-pipeline.service`,
  `journalctl -u portal-pipeline.service`, Exit-Code der Unit sowie
  `<snapshot_dir>/status.json` (letzter Lauf, Fehler, Dauer).

## Cron-Alternative

```cron
17 * * * * portal-publish /opt/portal-pipeline/.venv/bin/portal-publish run --config /etc/portal-pipeline.toml --log-format json >> /var/log/portal-pipeline.log 2>&1
```

Der Lock verhindert auch bei Cron oder manuellen Läufen parallele
Ausführungen. Für den Token bei Cron die Umgebungsvariable in der
Crontab/Environment-Datei setzen (nicht im Repository ablegen).
