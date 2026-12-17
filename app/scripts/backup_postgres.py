#!/usr/bin/env python3

import os
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4
import hashlib
import tempfile
from contextlib import contextmanager
from configparser import ConfigParser, Error as ConfigError
from dataclasses import dataclass
import argparse
import re
import stat
from datetime import datetime, timedelta, timezone

BACKUP_INTERVAL = timedelta(days=30)

class BackupIntegrityError(RuntimeError):
    """A backup artifact failed integrity validation."""


def parse_arguments(
    argv: list[str] | None = None,
) -> argparse.Namespace:
    """Parse and validate backup command-line arguments."""

    combinations = {
        "perf": ["local", "offsite"],
        "app": ["local"],
    }

    parser = argparse.ArgumentParser(
        description="PostgreSQL backup automation",
        allow_abbrev=False,
    )

    parser.add_argument(
        "--target",
        choices=list(combinations),
        required=True,
        help="Approved database target",
    )

    parser.add_argument(
        "--mode",
        choices=["local", "offsite"],
        required=True,
        help="Backup execution mode",
    )

    parser.add_argument(
    "--if-due",
    action="store_true",
    help="Create a local backup only when the backup interval has elapsed",
)

    args = parser.parse_args(argv)

    if args.mode not in combinations[args.target]:
        parser.error(
            f"Mode {args.mode!r} is not allowed "
            f"for target {args.target!r}"
        )

    if args.if_due and args.mode != "local":
        parser.error(
        "--if-due is only supported in local mode"
    )

    return args

@dataclass(frozen=True)
class BackupConfig:
    database: str
    role: str
    host: str
    port: str
    backup_dir: Path
    authorization_flag: str
    remote: str | None

def get_target_config(target: str) -> BackupConfig:
    """Return the configuration for an approved backup target."""
    if target == 'app':
        backup_dir_path = Path.home() / 'db-backups'/ 'client_intake_dev'
        return BackupConfig(
            database ='client_intake_dev',
            role='client_backup_user',
            host= '127.0.0.1',
            port= '5432',
            backup_dir= backup_dir_path,
            authorization_flag= 'RUN_APP_BACKUP',
            remote= None,
        )
    elif target == 'perf':
        backup_dir_path = Path.home() / "db-recovery-lab" / "m2-08"
        return BackupConfig(
                database ='client_intake_perf',
                role='client_perf_user',
                host= '127.0.0.1',
                port= '5432',
                backup_dir= backup_dir_path,
                authorization_flag= 'RUN_PERF_BACKUP',
                remote= 'gdrive_crypt:postgresql/m2-08',
                )
    else:
        raise ValueError(f'Unsupported backup target: {target!r}')

@contextmanager
def backup_lock(config: BackupConfig):
    if os.name != "posix":
        raise RuntimeError("Backup locking requires Linux/POSIX")

    import fcntl
    lock_dir = config.backup_dir
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_dir.chmod(0o700)

    lock_path = lock_dir / "backup.lock"

    fd = os.open(
        lock_path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )

    acquired = False

    try:
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise RuntimeError("Invalid backup lock file type")
            fcntl.flock(
                fd,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError as exc:
            raise RuntimeError(
                "Another backup process is already running"
            ) from exc

        acquired = True
        yield

    finally:
        os.close(fd)


def run_command(command):
    """Execute a command and capture its result."""
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )


def verify_environment(config: BackupConfig) -> None:
    """Prevent accidental execution against unintended databases."""

    if os.getenv(config.authorization_flag) != "1":
        raise RuntimeError(
            f"Backup not authorized. "
            f"Set {config.authorization_flag}=1."
        )
       

    for executable in ("psql", "pg_dump","pg_restore"):
        if shutil.which(executable) is None:
            raise RuntimeError(
                f"Required executable not found: {executable}"
            )

    result = run_command([
        "psql",
        "-X",
        "-w",
        "-h", config.host,
        "-p", config.port,
        "-U", config.role,
        "-d", config.database,
        "-At",
        "-F", "|",
        "-c", "SELECT current_database(), current_user",
    ])

    identity = result.stdout.strip().split("|")

    if identity != [config.database, config.role]:
        raise RuntimeError(
            "STOP: Unexpected database connection identity"
        )

    print(f"Database verified: {config.database}")
    print(f"Role verified: {config.role}")

def sync_file(path: Path) -> None:
    """Synchronize file contents to persistent storage."""

    with path.open("r+b") as file:
        os.fsync(file.fileno())


def sync_directory(path: Path) -> None:
    """Synchronize directory metadata on POSIX systems."""

    if os.name != "posix":
        return

    fd = os.open(
        path,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def create_backup(config: BackupConfig) -> Path:
    """Create and verify a backup of the selected database."""

    old_umask = os.umask(0o077)
    partial_file = None
    checksum_partial = None

    try:
        config.backup_dir.mkdir(parents=True, exist_ok=True)
        config.backup_dir.chmod(0o700)

        timestamp = datetime.now(timezone.utc).strftime(
            "%Y%m%dT%H%M%SZ"
        )

        unique_id = uuid4().hex[:12]

        final_file = config.backup_dir / (
            f"{config.database}_{timestamp}_{unique_id}.dump"
        )

        # Create a temporary file in the backup directory.
        fd, temp_name = tempfile.mkstemp(
            prefix="backup_",
            suffix=".partial",
            dir=config.backup_dir,
        )

        os.close(fd)
        partial_file = Path(temp_name)

        # Generate the actual PostgreSQL backup.
        subprocess.run(
            [
                "pg_dump",
                "-w",
                "-h", config.host,
                "-p", config.port,
                "-U", config.role,
                "-d", config.database,
                "--format=custom",
                "--lock-wait-timeout=5s",
                "--file", str(partial_file),
                
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=180,
        )

        # Reject an empty backup.
        if partial_file.stat().st_size == 0:
            raise RuntimeError("Backup file is empty")

        # Verify the PostgreSQL archive can be inspected.
        result = subprocess.run(
            ["pg_restore", "--list", str(partial_file)],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )

        if "TABLE" not in result.stdout:
            raise RuntimeError("Backup archive has no table entries")

        # Calculate SHA-256 without loading the entire file into RAM.
        with partial_file.open("rb") as file:
            digest = hashlib.file_digest(
                file, "sha256"
            ).hexdigest()

        # Publish the verified backup.
        checksum_file = Path(str(final_file) + ".sha256")

        checksum_partial = config.backup_dir / (
        f".{final_file.name}.{uuid4().hex}.sha256"
        )

        checksum_partial.write_text(
        f"{digest}  {final_file.name}\n",
        encoding="utf-8",
        )

        # Publish the checksum first.
        
# Synchronize both temporary artifacts before publishing.
        sync_file(partial_file)
        sync_file(checksum_partial)

# Publish the checksum first.
        checksum_partial.rename(checksum_file)

# Make the checksum directory entry durable.
        sync_directory(config.backup_dir)

# Publish the archive LAST.
# Its final filename remains our completion marker.
        try:
            partial_file.rename(final_file)

        except BaseException:
            checksum_file.unlink(missing_ok=True)
            raise

        # Synchronize the final archive directory entry.
        sync_directory(config.backup_dir)


        print(f"Backup created: {final_file}")
        print(f"Backup size: {final_file.stat().st_size} bytes")
        print(f"Checksum file: {checksum_file}")

        return final_file
    
    finally:
        try:
            try:
                if partial_file is not None:
                    partial_file.unlink(missing_ok=True)
            finally:
                if checksum_partial is not None:
                    checksum_partial.unlink(missing_ok=True)
        finally:
            os.umask(old_umask)

def verify_crypt_remote(config: BackupConfig) -> None:
    """Verify rclone uses the approved encrypted destination."""

    if (
    config.database != "client_intake_perf"
    or config.remote != "gdrive_crypt:postgresql/m2-08"
):
        raise RuntimeError("Offsite backup is not authorized")

    remote_name = config.remote.split(":", 1)[0]

    if shutil.which("rclone") is None:
        raise RuntimeError("rclone is not installed")

    result = subprocess.run(
        ["rclone", "config", "show", remote_name],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )

    parser = ConfigParser(interpolation=None)

    try:
        parser.read_string(result.stdout)

    except ConfigError as exc:
        raise RuntimeError(
            "Unable to parse rclone configuration"
        ) from exc

    if not parser.has_section(remote_name):
        raise RuntimeError("Encrypted remote is missing")

    remote_section = parser[remote_name]

    if remote_section.get("type") != "crypt":
        raise RuntimeError("Remote is not encrypted")

    if remote_section.get("remote") != (
        "gdrive_backup:encrypted-postgres-backups"
    ):
        raise RuntimeError("Unexpected backup destination")

    if remote_section.get(
        "filename_encryption", "standard"
    ) != "standard":
        raise RuntimeError("Filename encryption is disabled")

    if remote_section.get(
        "directory_name_encryption", "true"
    ).lower() != "true":
        raise RuntimeError("Directory encryption is disabled")

    print("PASS: Encrypted rclone configuration verified.")



def verify_backup_pair(
    config: BackupConfig,
    backup_file: Path,
) -> tuple[Path, Path]:
    """Validate a backup archive and its checksum manifest."""

    backup_file = Path(backup_file)

    # 1. Validate the expected directory and filename.
    expected_dir = config.backup_dir.resolve()

    if (
        backup_file.parent.resolve() != expected_dir
        or not backup_file.name.startswith(
            f"{config.database}_"
        )
        or backup_file.suffix != ".dump"
    ):
        raise BackupIntegrityError(
            "Unexpected backup file location or name"
        )

    # Resolve the parent without following a possible
    # symbolic link at the archive filename.
    backup_file = expected_dir / backup_file.name

    # 2. Validate archive existence and file type.
    try:
        file_info = backup_file.lstat()

    except FileNotFoundError as exc:
        raise BackupIntegrityError(
            "Backup file does not exist"
        ) from exc

    if not stat.S_ISREG(file_info.st_mode):
        raise BackupIntegrityError(
            "Invalid backup file type"
        )

    # 3. Reject empty archives.
    if file_info.st_size == 0:
        raise BackupIntegrityError(
            "Backup file is empty"
        )

    # 4. Validate checksum existence and file type.
    checksum_file = Path(str(backup_file) + ".sha256")

    try:
        checksum_info = checksum_file.lstat()

    except FileNotFoundError as exc:
        raise BackupIntegrityError(
            "Checksum file is missing"
        ) from exc

    if not stat.S_ISREG(checksum_info.st_mode):
        raise BackupIntegrityError(
            "Invalid checksum file type"
        )

    # 5. Read and validate the checksum manifest.
    try:
        manifest = checksum_file.read_text(
            encoding="utf-8"
        ).strip().split(maxsplit=1)

    except UnicodeDecodeError as exc:
        raise BackupIntegrityError(
            "Invalid checksum manifest"
        ) from exc

    if (
        len(manifest) != 2
        or manifest[1] != backup_file.name
    ):
        raise BackupIntegrityError(
            "Invalid checksum manifest"
        )

    expected_digest = manifest[0]

    if re.fullmatch(
        r"[0-9a-f]{64}", expected_digest
    ) is None:
        raise BackupIntegrityError(
            "Invalid checksum manifest"
        )

    # 6. Calculate the actual SHA-256 digest.
    with backup_file.open("rb") as file:
        actual_digest = hashlib.file_digest(
            file, "sha256"
        ).hexdigest()

    # 7. Verify archive integrity.
    if actual_digest != expected_digest:
        raise BackupIntegrityError(
            "Backup checksum mismatch"
        )

    return backup_file, checksum_file


def upload_backup(
    config: BackupConfig,
    backup_file: Path,
) -> None:
    """Upload verified backup artifacts to an approved remote."""

    if os.getenv(config.authorization_flag) != "1":
        raise RuntimeError(
            "Offsite backup not authorized"
        )

    if config.remote is None:
        raise RuntimeError(
            "Offsite backup is not authorized for this target"
        )

    backup_file, checksum_file = verify_backup_pair(
        config,
        backup_file,
    )

    verify_crypt_remote(config)

    # Upload the archive and manifest through the crypt remote.
    for file_path in (backup_file, checksum_file):
        destination = f"{config.remote}/{file_path.name}"

        subprocess.run(
            ["rclone", "copyto", str(file_path), destination],
            capture_output=True,
            text=True,
            check=True,
            timeout=300,
        )

    print("PASS: Encrypted offsite upload completed.")



def parse_backup_timestamp(
    filename: str,
    database: str,
) -> datetime:
    """Extract a UTC timestamp from a valid backup filename."""
    
    pattern = (
    rf"{re.escape(database)}_"
    rf"(?P<timestamp>[0-9]{{8}}T[0-9]{{6}}Z)_"
    rf"[a-f0-9]{{12}}\.dump"
)
    filename_check = re.fullmatch(pattern, filename)

    if not filename_check:
        raise ValueError(f"Invalid backup filename: {filename!r}")
        
    timestamp = datetime.strptime(
        filename_check.group("timestamp"),
        "%Y%m%dT%H%M%SZ",
        )
    
    return timestamp.replace(tzinfo=timezone.utc)    

def backup_is_due(
    last_success: datetime | None,
    now: datetime,
) -> bool:
    """Determine whether a local backup is due."""

    
    
    if now.utcoffset() != timedelta(0):
        raise ValueError(
            "Current timestamp must be timezone-aware UTC"
        )

    if last_success is None:
        return True

    if last_success.utcoffset() != timedelta(0):
        raise ValueError(
            "Backup timestamp must be timezone-aware UTC"
        )

    if last_success > now:
        raise ValueError(
            "Backup timestamp cannot be in the future"
        )

    return now - last_success >= BACKUP_INTERVAL


def find_latest_valid_backup(
    config: BackupConfig,
    now: datetime,
) -> datetime | None:
    """Find the latest eligible local backup timestamp."""

    # Validate the current timestamp before accessing the filesystem.
    if now.utcoffset() != timedelta(0):
        raise ValueError(
            "Current timestamp must be timezone-aware UTC"
        )

    latest: datetime | None = None

    for backup_file in config.backup_dir.iterdir():

        # Ignore checksum manifests, lock files and partial backups.
        if backup_file.suffix != ".dump":
            continue

        # Validate and extract the backup timestamp.
        try:
            timestamp = parse_backup_timestamp(
                backup_file.name,
                config.database,
            )

        except ValueError:
            print(
                f"WARN: Invalid backup filename: "
                f"{backup_file.name!r}"
            )
            continue

        # Exclude future timestamps from scheduling decisions.
        if timestamp > now:
            print(
                f"WARN: Future backup timestamp: "
                f"{backup_file.name!r}"
            )
            continue

        # Verify the archive and its checksum manifest.
        try:
            verify_backup_pair(config, backup_file)

        except BackupIntegrityError as exc:
            print(
                f"WARN: Invalid backup artifact: "
                f"{backup_file.name!r}: {exc}"
            )
            continue

        # Update the latest eligible recovery point.
        if latest is None or timestamp > latest:
            latest = timestamp

    return latest



def main(argv: list[str] | None = None):
    stage = "preflight"

    try:
        args = parse_arguments(argv)
        config = get_target_config(args.target)

        verify_environment(config)

        stage = "lock acquisition"

        with backup_lock(config):

            if args.if_due:
                stage = "backup reconciliation"

                now = datetime.now(timezone.utc)

                latest = find_latest_valid_backup(
                    config,
                    now,
                )

                stage = "scheduling decision"

                if not backup_is_due(latest, now):
                    print(
                        "SKIP: Local backup is not due."
                    )

                    stage = "lock release"
                    return

            stage = "local backup"

            backup_file = create_backup(config)

            print("PASS: Local backup completed.")

            if args.mode == "offsite":
                stage = "offsite upload"

                upload_backup(config, backup_file)

            stage = "lock release"

        print(
            f"PASS: Requested backup mode completed: "
            f"{args.mode}"
        )

    except (
        RuntimeError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
        ValueError,
    ) as exc:
        print(
            f"Backup workflow failed during {stage}: "
            f"{type(exc).__name__}"
        )

        raise SystemExit(1) from None


if __name__ == "__main__":
    main()