# Runbook | PostgreSQL backup and recovery

**Scope:** djserver, pre-customer app/local deployment. Do not apply these host-specific commands to an unrelated server. The versioned unit templates reproduce the configuration proposed in the engineering conversation; compare with live units before committing. Never disclose credentials or actual customer records in tickets or public repositories.

## 1. Daily operation

```bash
systemctl is-enabled client-intake-backup.timer
systemctl is-active client-intake-backup.timer
systemctl list-timers --all client-intake-backup.timer
sudo journalctl -u client-intake-backup.service -n 40 --no-pager
sudo systemctl show client-intake-backup.service -p Result -p ExecMainStatus
```

Daily at 08:00 UTC (03:00 Bogotá), the timer activates a restricted oneshot service. A recent eligible backup produces `SKIP: Local backup is not due.` with success. `inactive (dead)` is normal after a successful oneshot. A skip is not a new backup. Verify the first scheduled invocation with the timer's LAST field and journal after its first scheduled time. For the initial release, expect a regular evaluation on December 17, 2026 at 08:00 UTC and a new backup around January 16, 2027 at 08:00 UTC if no newer eligible backup appears and the server remains healthy. Timing is approximate due to timer accuracy and availability.

## 2. Manual operations

Evaluate policy now:

```bash
sudo systemctl start client-intake-backup.service
sudo journalctl -u client-intake-backup.service -n 20 --no-pager
```

Create an immediate backup as `djdev` using deployed script (does not test systemd sandbox):

```bash
env -i HOME=/home/djdev PATH=/usr/bin:/bin \
    PGPASSFILE=/home/djdev/.pgpass RUN_APP_BACKUP=1 \
    /usr/bin/python3 -I -u \
    /usr/local/libexec/client-intake-backup/backup_postgres.py \
    --target app --mode local
```

Do not change the timer or remove existing archives to force a backup. To test the creation path under systemd, use an explicitly approved temporary runtime drop-in with the same service command but without `--if-due`, with the timer stopped temporarily and service inactive. Remove only that named drop-in afterward, reload, restore timer state and verify its next run. Never use `systemctl revert` indiscriminately, since it can remove unrelated overrides. This controlled test has not yet been performed. Keep existing backup pairs untouched.

Verify a chosen archive:

```bash
cd /home/djdev/db-backups/client_intake_dev
ls -lht
# Set BACKUP to the exact selected basename, not a wildcard.
BACKUP='REPLACE_WITH_EXACT_FILENAME.dump'
sha256sum -c -- "${BACKUP}.sha256"
stat -c '%a %U:%G %s %n' "$BACKUP" "${BACKUP}.sha256"
pg_restore --list "$BACKUP"
```

Stop if checksum fails, files are unexpected or permissions/identity are wrong. Never overwrite or delete the last known good archive. `backup.lock` is expected to remain; do not delete it to clear a lock.

## 3. Recovery drill (non-destructive to source)

Use a verified trusted archive only. Restore to a NEW database, never the running `client_intake_dev`. The following assumes `client_restore_owner` exists and is a dedicated NOLOGIN role. Inspect it first with `sudo -u postgres psql -X -c '\du client_restore_owner'`. Run as djdev, set BACKUP to a known verified exact filename.

```bash
(
    set -euo pipefail
    cd /home/djdev/db-backups/client_intake_dev
    : "${BACKUP:?Set exact archive basename first}"
    sha256sum -c -- "${BACKUP}.sha256"
    RESTORE_DB="client_intake_restore_$(date -u +%Y%m%d%H%M%S)"
    echo "Recovery target: $RESTORE_DB"
    sudo -u postgres createdb --template=template0 \
        --owner=client_restore_owner "$RESTORE_DB"
    sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d "$RESTORE_DB" \
        -c "REVOKE CONNECT, TEMPORARY ON DATABASE \"$RESTORE_DB\" FROM PUBLIC;"
    time sudo -u postgres pg_restore --dbname="$RESTORE_DB" \
        --role=client_restore_owner --no-owner --no-privileges \
        --clean --if-exists --single-transaction --verbose < "$BACKUP"
    echo "PASS: Recovery completed: $RESTORE_DB"
)
```

This isolates the target, avoids original ownership/grants, and applies restoration transactionally. A failed restore may still leave an empty verification database. Do not automatically drop databases on error. `--clean` is restricted here to the newly created target. The archive may contain executable SQL; restore only trusted artifacts. Never point the running application at the verification database without a separate controlled test configuration.

## 4. Compare source and recovered database

```bash
# Replace with the exact recovery target if using a new drill.
RESTORE_DB=client_intake_restore_20261217041323
for DB in client_intake_dev "$RESTORE_DB"; do
    echo "Database: $DB"
    sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d "$DB" <<'SQL'
SELECT current_database();
SELECT 'clients' AS entity, COUNT(*) FROM client
UNION ALL SELECT 'cases', COUNT(*) FROM cases
UNION ALL SELECT 'users', COUNT(*) FROM "user"
UNION ALL SELECT 'audit_logs', COUNT(*) FROM audit_log
UNION ALL SELECT 'notes', COUNT(*) FROM notes
UNION ALL SELECT 'tasks', COUNT(*) FROM tasks
UNION ALL SELECT 'assignments', COUNT(*) FROM users_cases
ORDER BY entity;
SELECT COUNT(*) AS foreign_keys,
       COUNT(*) FILTER (WHERE NOT convalidated) AS unvalidated
FROM pg_constraint WHERE contype='f' AND connamespace='public'::regnamespace;
SELECT sequencename, last_value FROM pg_sequences
WHERE schemaname='public' ORDER BY sequencename;
SELECT version_num FROM alembic_version;
SQL
    [ "$?" -eq 0 ] || break
done
```

Compare expected snapshot contents; live writes after the dump can cause legitimate differences. Row counts alone do not prove record equality. Record archive identifier, source and target, checks, elapsed restore time if measured, and remaining application smoke tests. Do not report full RTO based on pg_restore duration. Retain verification databases only as long as needed and arrange explicit cleanup after confirming their identity and access restrictions; never drop the original DB. No customer data should be exposed during evidence capture.

## 5. Reproducible deployment and release evidence

From the clean validated worktree:

```bash
git status --short
git rev-parse HEAD
/usr/bin/python3 --version
sha256sum app/scripts/backup_postgres.py \
    /usr/local/libexec/client-intake-backup/backup_postgres.py
systemctl cat client-intake-backup.service client-intake-backup.timer
```

Check deployed hash matches validated source and record it with commit. Compare versioned templates with live units; avoid copying secrets if live files have changed. For a new deployment, verify Python >=3.11 and credentials, pre-provision directories, install root-owned script mode 0644 under `/usr/local/libexec/client-intake-backup` (directory 0755), then install reviewed units in `/etc/systemd/system`. On an existing deployment do not overwrite without checking for local differences.

```bash
sudo systemd-analyze verify /etc/systemd/system/client-intake-backup.service \
    /etc/systemd/system/client-intake-backup.timer
systemd-analyze calendar '*-*-* 08:00:00 UTC'
sudo systemctl daemon-reload
sudo systemctl start client-intake-backup.service
# Only after successful service run:
sudo systemctl enable --now client-intake-backup.timer
```

## 6. Troubleshooting and rollback

| Symptom | Action |
|---|---|
| Timer inactive | Inspect unit, journal and enablement; verify calendar configuration |
| Authentication error | Verify .pgpass mode and read-only connection using dedicated role; never print password |
| Permission error | Inspect ownership and parent path (`namei -l`), service restrictions and disk state; don't chmod broadly |
| Lock busy | Inspect active backup process; don't remove lock file or kill unrelated processes |
| Invalid archive / checksum | Preserve and investigate; verify older eligible copies; initiate approved backup if needed |
| Sync or disk failure | Inspect storage and logs; do not claim successful durability; preserve artifacts |
| Backup overdue | Check journal, timer, NTP, disk and latest verified recovery point; escalate |
| Cloud failure | App local path independent; perf offsite troubleshooting separate |

Pause automation: `sudo systemctl disable --now client-intake-backup.timer`. This does not remove archives or necessarily stop a service already running. Inspect before stopping active work. Resume with `sudo systemctl enable --now client-intake-backup.timer` after correction. A rollback of code should use a known-good validated artifact; preserve current data and logs and confirm script hash and unit compatibility.

## 7. Limitations

Local backups remain in the same host failure domain. 90-day retention is a manual policy, not automated enforcement. No failure notification or reliable application offsite backup is deployed. Before customer data, agree RPO/RTO, verify independent encrypted copies and key recovery, and test complete application restoration. The first timer run, systemd creation path, current-source comparison and final CI evidence must be recorded separately.
