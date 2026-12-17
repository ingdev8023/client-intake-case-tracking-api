# M2-08 | Engineering study guide

**Purpose:** understand and explain the engineering decisions behind the Client Intake backup utility, reproduce them independently, and transfer the concepts to backend services and autonomous workers.

## 1. Architecture and Python

**Separation of concerns (SoC)** separates decisions, validation, storage and orchestration. **Single responsibility (SRP)** is about reasons to change, not a requirement that every function be one line. **Cohesion** groups related behavior; **coupling** measures how components depend on one another. **DRY** avoids duplicated knowledge, such as checksum rules in both the scheduler and uploader. Extract a function when it represents a coherent reusable responsibility, not merely to reduce line count.

**Dependency injection:** pass `BackupConfig` instead of reading target-specific globals; pass `now` into scheduling functions instead of consulting the system clock inside them. An immutable configuration object limits accidental mutation (a frozen dataclass is shallowly immutable). A stable policy constant such as `BACKUP_INTERVAL` is different from mutable global execution state.

**Functional core, imperative shell:** keep calculations pure when practical; let orchestration perform necessary I/O. `backup_is_due(last_success, now)` is deterministic. `verify_backup_pair` reads mutable filesystem state and is therefore not pure. `main` composes components and manages outcomes.

**Design by contract:** preconditions constrain inputs, postconditions describe successful outputs, and invariants describe properties that must hold. Validate mandatory inputs before early returns. Type hints communicate contracts but don't enforce them at runtime. A guard clause can reject malformed state before business logic; authorization must precede any successful return of protected information.

```python
from datetime import datetime, timedelta, timezone

BACKUP_INTERVAL = timedelta(days=30)

def backup_is_due(last_success: datetime | None, now: datetime) -> bool:
    if now.utcoffset() != timedelta(0):
        raise ValueError('Expected UTC current time')
    if last_success is None:
        return True
    if last_success.utcoffset() != timedelta(0) or last_success > now:
        raise ValueError('Invalid recovery-point time')
    return now - last_success >= BACKUP_INTERVAL
```

This accepts zero-offset aware values. For a broader timezone contract, normalize to UTC before comparison. A naive datetime has no usable offset; a literal `Z` in `strptime` does not set tzinfo. Assign UTC only when the representation is known to be UTC; use `astimezone` to convert an aware datetime. Reject future timestamps in reconciliation; preserve the artifacts for investigation.

**Regex:** `fullmatch` validates the whole name; `re.escape(database)` treats the target literally; `\.` matches a literal dot; a named capture group avoids numerical group fragility. `strptime` rejects impossible dates. `raise ValueError(...)` propagates an exception, whereas `return ValueError(...)` returns an object and violates a datetime return contract.

**Exceptions:** translate expected artifact failures into `BackupIntegrityError(RuntimeError)`; use `raise ... from exc` to retain a cause. Do not catch all exceptions and silently continue. An inaccessible disk is not an empty backup directory. Failure reporting should avoid secrets, and specify the stage and category of failure.

**Context managers:** `__enter__`/`__exit__` define resource lifetime. `@contextmanager` wraps a generator; `yield` transfers control to the protected block; `finally` runs on ordinary returns and exceptions. It does not run after SIGKILL, sudden power loss or `os._exit()`. `nonlocal` lets a test double update a variable in an enclosing function.

## 2. PostgreSQL and security

A logical dump captures a database's logical schema/data, not a full cluster or physical disk image. PostgreSQL `pg_dump` uses a consistent snapshot for ordinary table data and acquires locks to protect objects against conflicting changes. It can run while ordinary reads and writes continue; initial lock acquisition may fail under contention. The 5-second `--lock-wait-timeout` and overall subprocess timeout address different failure modes. Custom format supports archive inspection and flexible `pg_restore`. A table of contents is not a complete restore test.

Roles distinguish privileges from ownership. Database CONNECT, schema USAGE, table SELECT and sequence SELECT address separate layers. Default privileges apply to objects created subsequently by the specified creator in the relevant scope; they do not retroactively grant rights to existing objects. A migration executed by another creator may need a separate privilege policy. Membership alone does not make another role's default privileges apply. Row-level security and large objects would need additional design if introduced.

Least privilege limits consequences of credential compromise: the backup role can read data, but should not modify application tables or administer the cluster. Reading the entire database is still sensitive. `.pgpass` enables noninteractive authentication, not encryption at rest. Keep permissions 0600; do not print its contents. `-w` disallows password prompts. `env -i` limits inherited settings, while explicit allowlisted targets and flags reduce accidental execution; an environment flag is not a substitute for OS and database access control.

**Defense in depth:** target/mode restrictions, credential boundaries, file permissions, symlink rejection and encrypted remote checks protect different layers. App/local cannot upload; perf/offsite is separately authorized. SHA-256 is not encryption or a digital signature. A matching digest confirms bytes relative to a trusted manifest, not who generated the backup.

## 3. Linux filesystem and concurrency

A file descriptor is a process-level handle to an open resource; `fileno()` exposes it from Python file objects. `stat` follows symlinks by default, `lstat` examines the final link itself, `fstat` checks the opened descriptor. `resolve()` follows links; resolving the final path before checking can conceal a link. `O_NOFOLLOW` protects the final component when opening the lock. Trusted parent directories are still necessary. A check followed by open is not atomic against arbitrary concurrent modification.

`umask` masks permissions at creation time; it is process-wide. Preserve the old value and restore it in a `finally`, including when cleanup fails. A 0700 directory allows only its owner ordinary access; 0600 files allow owner read/write. These are discretionary permissions, not encryption.

`flock` is advisory: cooperating processes lock the same file. Locks are tied to open file descriptions; closing all references releases the lock, including when the OS reclaims descriptors after process exit. The lock file can remain on disk without a held lock. Do not delete a live lock file; another process could lock a different inode. Separate targets can use independent locks. A nonblocking lock can reject overlapping runs; it does not queue all requests.

**Critical section / TOCTOU:** if two processes decide a backup is due outside the lock, both can later create redundant backups. Acquire the lock first, capture current time, reconcile, evaluate and create (or skip) under the lock. Context manager cleanup handles ordinary errors; SIGKILL tests demonstrate OS-level release, not real disk power-loss recovery.

## 4. Storage reliability and algorithms

- **Atomicity:** a rename is indivisible as a namespace operation; two renames are not one atomic transaction.
- **Durability:** changes survive failures within the filesystem/device guarantees. File data may live in page cache. `fsync` requests persistence; directory entries require directory synchronization on the target Linux filesystem.
- **Integrity:** content matches expected representation. A SHA-256 digest is 64 hexadecimal characters. Streaming `hashlib.file_digest` uses bounded working memory, whereas `read_bytes` loads the entire archive.
- **Recoverability:** prove that the archive can be restored and that the result supports the required application behavior.

Publication protocol: create temporary archive and manifest, verify, sync both files, publish manifest, sync directory, publish archive last, sync directory again. An interrupted run can leave partial artifacts or an orphan manifest. Preserve them; don't count them as recovery points. The protocol assumes a previously provisioned trusted directory and working storage. After final directory sync failure, a visible pair might later pass integrity verification; this is a documented limitation.

**State reconciliation:** derive state from actual resources instead of trusting a separate last-success JSON marker that may become stale. `iterdir` lets directory failures surface; skip non-dump artifacts, parse timestamp, exclude future timestamps, verify pair, maintain running maximum. Report invalid artifacts without deleting them. Selection is O(n) time and O(1) auxiliary state; full scanning includes filesystem and total hashing costs. Sorting would require O(n log n) comparisons and typically O(n) storage. Short-circuit evaluation in `latest is None or timestamp > latest` avoids comparing datetime with None.

**Conditional idempotency:** repeated scheduled runs skip while a valid recent recovery point exists. Manual runs deliberately create fresh archives. Remote transfer of two separate objects is not exactly-once and may leave an incomplete pair.

## 5. Testing and evidence

RED/GREEN/refactor: write a test for the desired behavior, observe the intended failure, implement and rerun, then improve structure. Parametrization must actually use the parameter. Fixtures isolate setup; helpers create scenarios. `tmp_path` provides isolated filesystem storage; monkeypatch replaces selected dependencies; `capsys` verifies output. Test the actual digest and filesystem with synthetic contents, while mocking subprocesses to avoid database or cloud operations. A matching synthetic digest does not prove PostgreSQL recoverability.

Boundary analysis: no previous backup; 29 days; one second before 30 days; exactly 30; one second after; future dates; naive and nonzero offset times. Negative tests must exercise malformed filenames, manifest digest/filename, missing artifacts, permissions, and forbidden CLI paths. Assert exit codes, call order and forbidden side effects—not merely that an exception occurred. Branch coverage is different from effective behavioral testing; test counts are not coverage metrics.

Fault injection: raise at file sync, directory sync, or cleanup to verify failure semantics. Wrap real sync operations to observe publication order. Spawn a test-only process and use SIGKILL to test abrupt termination and lock recovery. Always terminate and reap child processes. Platform parity matters: POSIX locking and symlink checks may be skipped on Windows but must run in Linux. The final Linux backup suite reported 96 passed. The real backup/restore complements synthetic tests; it does not replace them.

## 6. Operations and disaster recovery

RPO = acceptable data loss measured in time. RTO = acceptable service unavailability. The 30-day backup policy is not a guaranteed RPO, and an isolated SQL restoration is not a measured end-to-end RTO. A recovery drill should verify checksum, archive, isolated restore, business records, constraints, sequences, migrations and application usability. Rebuilding a host also requires roles, configuration, secrets, app code and external document storage. Offsite copies reduce shared failure domains; retention determines how long versions are kept. A 90-day retention policy is not implemented automatic deletion.

Git worktrees isolate source checkouts, not runtime processes, databases or credentials. Record commit and deployed hash. Install tested standalone utility at a stable root-owned location, not a disposable validation checkout. systemd oneshot executes and exits; inactive/dead after a successful run is expected. The timer owns the schedule, and Persistent catches missed calendar activation when it becomes active again (not a replay of every missed occurrence). Requires/After express dependencies and ordering. Service sandboxing narrows filesystem writes; it is not a complete security boundary against processes sharing the same OS identity. Journald provides evidence but not notification unless monitoring is added.

## 7. Knowledge checks (self-test)

1. Why validate `now` before returning True for `last_success is None`?
2. Why is `return ValueError(...)` incorrect in a datetime parser?
3. Why does `re.fullmatch` not by itself validate a real calendar date?
4. If two valid dumps are 35 and 15 days old, while a newer dump has a bad hash, what is the scheduling basis?
5. Why propagate a permission failure rather than treating it as an invalid artifact?
6. Why hold the lock during reconciliation and the scheduling decision?
7. Does returning from inside a with block prevent resource release?
8. What happens to the lock after SIGKILL? What happens to partial files?
9. Does a successful rename guarantee persistence after power loss?
10. Does a matching checksum guarantee recovery or authenticity?
11. Why might future migrations need new default privilege grants?
12. Why can a systemd oneshot be inactive even though its execution was successful?
13. What evidence distinguishes an enabled timer from an actual scheduled execution?
14. Why does a local verified backup not constitute full disaster recovery?

### Answer key

1. The timestamp is a mandatory precondition independent of backup existence. 2. It returns an object rather than raising the exception. 3. Regex verifies shape; datetime parsing verifies date semantics. 4. The 15-day valid recovery point; no backup due. 5. Infrastructure failure must remain visible and cannot prove absence of backups. 6. Prevent stale decisions by cooperating processes. 7. No; context exit executes during normal returns. 8. OS closes descriptors and releases lock when references are gone; partial files may remain. 9. No; directory sync and storage guarantees matter. 10. No; restore testing and independent trust are separate. 11. Default privileges are creator-specific and apply to future objects. 12. Finite task finished and exited. 13. Journal entries and timer last-trigger evidence, not just active status. 14. Host loss can destroy both the live DB and local copies; recovery also requires other resources and tested procedures.

## 8. Further reading and interview practice

- Python: https://docs.python.org/3/library/contextlib.html ; https://docs.python.org/3/library/datetime.html ; https://docs.python.org/3/library/pathlib.html ; https://docs.python.org/3/library/hashlib.html ; https://docs.python.org/3/library/subprocess.html
- PostgreSQL: https://www.postgresql.org/docs/18/app-pgdump.html ; https://www.postgresql.org/docs/18/app-pgrestore.html ; https://www.postgresql.org/docs/18/sql-alterdefaultprivileges.html
- Linux: https://man7.org/linux/man-pages/man2/fsync.2.html ; https://man7.org/linux/man-pages/man2/flock.2.html ; https://man7.org/linux/man-pages/man2/open.2.html
- Testing: https://docs.pytest.org/en/stable/how-to/fixtures.html ; https://docs.pytest.org/en/stable/how-to/monkeypatch.html
- systemd: https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html ; https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html ; https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html

Interview exercise: explain why the lock must encompass the decision, why publication is not a two-file transaction, how you would change this design for multiple hosts, and how you would prove a customer-facing RPO/RTO. Explain what is actually verified versus still pending, without claiming production disaster recovery has been solved.
