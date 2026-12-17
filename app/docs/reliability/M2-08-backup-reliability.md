# M2-08 | PostgreSQL backup reliability

**Client Intake & Case Tracking API · Issue #103**  
**Status:** deployed in pre-customer environment; final evidence and merge pending  
**Evidence date:** 2026-12-17 UTC (2026-12-16 in Bogotá)  
**Feature branch:** `reliability/103-backup-automation`

## 1. Executive summary

The backup utility evolved from a manual PostgreSQL dump and offsite transfer into a configuration-driven operational service with explicit authorization, noninteractive authentication, integrity checks, POSIX locking, crash-consistent publication, state reconciliation and conditional scheduling. The local application backup path was exercised on Ubuntu, restored into an isolated database, and deployed behind a daily systemd timer. This is a bounded pre-customer release, not a claim of complete production disaster recovery.

## 2. Requirements and decisions

| Requirement | Decision |
|---|---|
| Application target | `client_intake_dev`, `client_backup_user` |
| Performance target | `client_intake_perf`, `client_perf_user` |
| Allowed modes | App: local only. Perf: local and explicitly authorized encrypted offsite. |
| Backup policy | 30 days; evaluate daily; manual execution creates immediately |
| Retention | 90 days, manual policy; automatic deletion deferred |
| Schedule | 08:00 UTC / 03:00 America/Bogota, persistent calendar timer |
| Storage | `~/db-backups/client_intake_dev` for app; local disk |
| Credentials | `.pgpass`, mode 0600; no password in source or arguments |
| Execution identity | `djdev`; dedicated PostgreSQL read-oriented role |
| Deployment | Root-owned standalone script, separate from API worktree |
| Exit contract | 0 success or not due; 1 handled operational failure; 2 invalid CLI |

A 30-day interval is not a guaranteed RPO. Daily evaluation adds scheduling granularity, while outages and failures can increase recovery-point age. Before onboarding customers, agree on RPO/RTO, independent offsite copies, encryption/key recovery, retention and alerting.

## 3. Architecture

```mermaid
flowchart TD
    T[Daily systemd timer] --> S[Oneshot service]
    S --> A[Parse CLI and verify environment]
    A --> L[Acquire target-specific lock]
    L --> M{Conditional execution?}
    M -- Yes --> R[Reconcile local artifacts]
    R --> D{Backup due?}
    D -- No --> K[Skip successfully]
    D -- Yes --> B[Create backup]
    M -- No --> B
    B --> V[Inspect archive and hash]
    V --> P[Sync files and publish pair]
    P --> O{Offsite mode?}
    O -- Approved perf only --> U[Verify encryption and transfer]
    O -- Local --> E[Release lock]
    U --> E
    K --> E
    E --> J[Report outcome to journal]
```

The deployed timer uses app/local/if-due only. Manual perf offsite is a separate supported CLI path; it is not enabled for the application database.

| Component | Responsibility |
|---|---|
| BackupConfig / get_target_config | Explicit approved target configuration |
| parse_arguments | Validate CLI inputs and allowed combinations |
| verify_environment | Authorization, required tools, database identity and role |
| backup_lock | Coordinate cooperating processes per target |
| create_backup | Dump, inspect, hash and publish local artifacts |
| verify_backup_pair | Check path, regular files, nonempty archive, manifest and digest |
| parse_backup_timestamp | Parse strict UTC timestamp from filename |
| find_latest_valid_backup | Derive latest eligible timestamp from actual artifacts |
| backup_is_due | Deterministic scheduling decision |
| upload_backup | Authorize and validate encrypted offsite operation |
| main | Orchestrate execution and report failure stage |

### Publication protocol

Generate temporary archive; inspect archive; calculate SHA-256; write temporary manifest; synchronize both files; rename manifest; synchronize directory; rename archive last; synchronize directory again; report success. A final archive name is the publication marker. File and directory synchronization improve crash durability on a correctly functioning filesystem and storage stack. They do not provide a multi-file atomic transaction or guarantee survival of device loss. A final directory sync failure can leave a visible pair whose durability is uncertain; reconciliation can later recognize a surviving checksum-valid pair.

### Security and failure handling

Target allowlisting, per-target authorization flags, narrow database privileges, restricted local files, archive/manifest regular-file checks and symlink rejection, and encryption validation for offsite transfers provide defense in depth. `BackupIntegrityError` identifies invalid artifacts; operational I/O failures propagate rather than being mistaken for missing backups. The lock protects reconciliation and creation together, not arbitrary writers. `O_NOFOLLOW` protects the final lock path component; trusted parent directories and OS identity remain assumptions. Checksums detect accidental changes relative to the manifest, not authenticity against an attacker who can modify both artifacts.

## 4. Review findings and disposition

| ID | Correction / disposition |
|---|---|
| F-08 | Correct local/offsite success reporting; failure stage reporting |
| F-09 | Simplify argument parsing and semantic validation |
| F-10 | Assert invalid CLI exit code |
| F-11 | Exercise actual parametrized target |
| F-12 | Reject forbidden CLI combination before operations |
| F-13 | File and directory sync; ordered publication |
| F-14 | Restore process umask even if cleanup fails |
| F-15 | PostgreSQL initial lock-wait timeout of 5 seconds |
| F-16 | Lock symlink protection and descriptor-based release |
| F-17 | Linux concurrency, process termination and fault injection tests |
| F-18 | Duplicate imports / formatting cleanup; final diff review |
| F-19 | Incomplete remote pair handling deferred |

## 5. Acceptance evidence

Evidence below is from the developer's terminal screenshots, not an independently executed audit.

| Check | Observed |
|---|---|
| Initial Windows full regression baseline | 63 passed, 3 skipped |
| E.4 Windows full regression suite | 140 passed, 3 skipped |
| Linux backup suite after hardening | 89 passed in 1.83s |
| Linux final backup suite | 96 passed in 2.24s, no skips reported |
| Server readiness | PostgreSQL 18.6 tools; PostgreSQL/API/Nginx active; ext4, 85 GB available at check; synchronized UTC clock |
| Backup directory / password file | 0700 / 0600, djdev ownership |
| Real archive | `client_intake_dev_20261217T040807Z_df6a337b7f8e.dump` |
| Archive | 27,441 bytes, 0600, custom format, 86 TOC entries |
| Manifest | 119 bytes, 0600; independent sha256sum verification OK |
| Conditional execution | SKIP, exit 0, observed directory contains two archive pairs |
| Restore | `client_intake_restore_20261217041323`, eight tables under `client_restore_owner` |
| Foreign keys | 12, zero unvalidated |
| Service invocation | 2026-12-17 04:45:08 UTC, successful scheduled-skip path, journal available |
| Timer activation | 2026-12-17 04:46:16 UTC, enabled, active (waiting) |
| First scheduled evaluation | 2026-12-17 08:00 UTC, pending at evidence capture |

Restored row counts: clients 5; cases 4; users 3; assignments 5; audit logs 18; notes 0; tasks 0. These match the earlier verified baseline. Final live source-versus-restore counts, sequences and Alembic comparison were not shown in the latest evidence. The restore intentionally omitted original ownership and grants. No application smoke test against the restored database or full host rebuild was demonstrated.

## 6. Release gate

- [x] Local creation, checksum verification and isolated recovery
- [x] Linux fault-injection and concurrency suite
- [x] systemd service skip path and timer activation
- [ ] Capture exact deployed commit and script hash; compare to validated worktree
- [ ] Compare live source and restored metadata/counts, accounting for later writes
- [ ] Verify one timer-triggered run from journald
- [ ] Exercise actual creation under systemd sandbox (controlled manual run; preserve all existing copies)
- [ ] Verify committed unit templates match deployed configuration
- [ ] Run CI and record final full-suite results; review PR, merge and close issue

The systemd creation-path check and final metadata comparison are bounded acceptance checks, not a new feature scope. If a check fails, diagnose before closure. No evidence here establishes that a timer-triggered run has already happened.

## 7. Explicit backlog / before real customers

Reliable encrypted offsite backups of application data; Google authentication lifecycle; remote pair reconciliation; recovery-key management; automatic safe retention; failure alerting and backup-age monitoring; agreed RPO/RTO and repeatable recovery drills; independent restore of global roles/configuration and external files; PITR/WAL strategy if required; dedicated OS backup account; signed manifests if threat model requires them. A local disk copy is not protection against host loss. Do not onboard sensitive customer data based solely on this milestone.
