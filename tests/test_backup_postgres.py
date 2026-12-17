import subprocess
from pathlib import Path
import os
import sys
import time
import hashlib
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest

from app.scripts import backup_postgres as backup


def test_failed_pg_dump_does_not_publish_backup(monkeypatch, tmp_path):
    # Redirect backup output into pytest's temporary directory.
    monkeypatch.setattr(backup.Path, "home", lambda: tmp_path)

    def fake_run(command, **kwargs):
        assert command[0] == "pg_dump"

        # Simulate pg_dump writing some data before failing.
        output_path = Path(command[command.index("--file") + 1])
        output_path.write_bytes(b"incomplete backup")

        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(backup.subprocess, "run", fake_run)

    with pytest.raises(subprocess.CalledProcessError):
        config = backup.get_target_config("perf")
        backup.create_backup(config)

    backup_dir = tmp_path / "db-recovery-lab" / "m2-08"

    # No partial file or successful backup should remain.
    assert list(backup_dir.iterdir()) == []


def test_empty_backup_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(backup.Path, "home", lambda: tmp_path)

    def fake_run(command, **kwargs):
        assert command[0] == "pg_dump"

        # Return success without writing anything.
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(backup.subprocess, "run", fake_run)

    with pytest.raises(RuntimeError, match="Backup file is empty"):
        config = backup.get_target_config("perf")
        backup.create_backup(config)

    backup_dir = tmp_path / "db-recovery-lab" / "m2-08"

    assert list(backup_dir.iterdir()) == []

def test_checksum_failure_does_not_publish_backup(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(backup.Path, "home", lambda: tmp_path)

    def fake_run(command, **kwargs):
        if command[0] == "pg_dump":
            output_path = Path(
                command[command.index("--file") + 1]
            )
            output_path.write_bytes(b"fake backup data")

            return subprocess.CompletedProcess(command, 0)

        if command[0] == "pg_restore":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="TABLE public cases",
            )

        raise AssertionError(f"Unexpected command: {command}")

    monkeypatch.setattr(backup.subprocess, "run", fake_run)

    original_write_text = Path.write_text

    def fake_write_text(self, data, **kwargs):
        if self.suffix == ".sha256":
            raise OSError("Simulated checksum write failure")

        return original_write_text(self, data, **kwargs)

    monkeypatch.setattr(Path, "write_text", fake_write_text)

    with pytest.raises(
        OSError,
        match="Simulated checksum write failure",
    ):
        config = backup.get_target_config("perf")
        backup.create_backup(config)

    backup_dir = tmp_path / "db-recovery-lab" / "m2-08"

    assert list(backup_dir.iterdir()) == [], (
        "A failed checksum write left a published backup"
    )


@pytest.mark.skipif(
    os.name != "posix",
    reason="fcntl locking requires POSIX",
)
def test_backup_lock_prevents_overlapping_processes(tmp_path):
    """Two independent processes cannot hold the same backup lock."""

    repo_root = Path(__file__).resolve().parents[1]

    # Both processes share the same isolated HOME,
    # ensuring they use the same lock file.
    env = {**os.environ, "HOME": str(tmp_path)}

    ready_file = tmp_path / "holder_ready"

    holder_code = """
import sys
from pathlib import Path
from app.scripts.backup_postgres import (
    backup_lock,
    get_target_config,
)

config = get_target_config("perf")

with backup_lock(config):
    Path(sys.argv[1]).write_text("ready")
    sys.stdin.read(1)
"""

    contender_code = """
from app.scripts.backup_postgres import (
    backup_lock,
    get_target_config,
)

config = get_target_config("perf")

try:
    with backup_lock(config):
        print("ACQUIRED")
except RuntimeError as exc:
    if "already running" in str(exc):
        print("BLOCKED")
    else:
        raise
"""

    # Process A acquires the lock and waits for input.
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(ready_file)],
        cwd=repo_root,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        deadline = time.monotonic() + 10

        while not ready_file.exists():
            if holder.poll() is not None:
                pytest.fail("Process A exited before acquiring the lock")

            if time.monotonic() >= deadline:
                pytest.fail("Process A never acquired the lock")

            time.sleep(0.05)

        # Process B attempts to acquire A's lock.
        contender = subprocess.run(
            [sys.executable, "-c", contender_code],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

        assert contender.returncode == 0, contender.stderr
        assert contender.stdout.strip() == "BLOCKED"

    finally:
        # Always release A, including when assertions fail.
        try:
            if holder.poll() is None:
                holder.communicate(input="x", timeout=5)
            else:
                holder.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.communicate()

    assert holder.returncode == 0

    # After A exits, a new process must acquire the lock.
    after_release = subprocess.run(
        [sys.executable, "-c", contender_code],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert after_release.returncode == 0, after_release.stderr
    assert after_release.stdout.strip() == "ACQUIRED"

@pytest.mark.parametrize("target", ["perf", "app"])
def test_successful_backup_returns_verified_file(
    monkeypatch, tmp_path, target
):
    monkeypatch.setattr(backup.Path, "home", lambda: tmp_path)
    
    data = b"synthetic PostgreSQL backup test data"

    def fake_run(command, **kwargs):
        if command[0] == "pg_dump":
            output = Path(command[command.index("--file") + 1])
            output.write_bytes(data)
            assert command[command.index("-d") + 1] == config.database

            assert command[command.index("-U") + 1] == config.role

            assert command[command.index("-h") + 1] == config.host

            assert command[command.index("-p") + 1] == config.port

        elif command[0] == "pg_restore":
            return subprocess.CompletedProcess(
                command, 0, stdout="TABLE public cases"
            )

        else:
            raise AssertionError(command)

        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    config = backup.get_target_config(target)
    result = backup.create_backup(config)
    assert result.parent == config.backup_dir

    assert result.name.startswith(
    f"{config.database}_"
    )
    assert result is not None
    assert result.exists()
    assert result.suffix == ".dump"
    assert result.read_bytes() == data

    checksum = Path(str(result) + ".sha256")

    assert checksum.exists()
    assert checksum.read_text().split()[0] == (
        hashlib.sha256(data).hexdigest()
    )

def test_sync_failure_does_not_publish_backup(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        Path, "home", lambda: tmp_path
    )

    config = backup.get_target_config("perf")

    def fake_run(command, **kwargs):
        if command[0] == "pg_dump":
            output = Path(
                command[command.index("--file") + 1]
            )

            output.write_bytes(b"synthetic backup")

            return subprocess.CompletedProcess(
                command, 0
            )

        if command[0] == "pg_restore":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="TABLE public cases",
            )

        pytest.fail(f"Unexpected command: {command}")

    def failed_sync(path):
        raise OSError("Simulated synchronization failure")

    monkeypatch.setattr(
        backup.subprocess, "run", fake_run
    )

    monkeypatch.setattr(
        backup, "sync_file", failed_sync
    )

    with pytest.raises(
        OSError,
        match="Simulated synchronization failure",
    ):
        backup.create_backup(config)

    assert list(config.backup_dir.iterdir()) == []

@pytest.mark.skipif(
    os.name != "posix",
    reason="Linux symbolic-link security test",
)
@pytest.mark.parametrize(
    "artifact", ["archive", "checksum"]
)
def test_verify_backup_pair_rejects_symlinks(
    app_backup_config, tmp_path, artifact
):
    config = app_backup_config

    backup_file, checksum_file = write_test_backup(
        config, "20261210T000000Z"
    )

    selected = (
        backup_file
        if artifact == "archive"
        else checksum_file
    )

    external_file = tmp_path / "external-file"

    external_file.write_bytes(selected.read_bytes())

    selected.unlink()
    selected.symlink_to(external_file)

    with pytest.raises(
        backup.BackupIntegrityError,
        match="Invalid .* file type",
    ):
        backup.verify_backup_pair(
            config, backup_file
        )

def test_upload_rejects_corrupted_backup(monkeypatch, tmp_path):
    monkeypatch.setenv("RUN_PERF_BACKUP", "1")
    monkeypatch.setattr(backup.Path, "home", lambda: tmp_path)

    backup_dir = tmp_path / "db-recovery-lab" / "m2-08"
    backup_dir.mkdir(parents=True)

    backup_file = backup_dir / "client_intake_perf_test.dump"
    backup_file.write_bytes(b"CORRUPTED BACKUP")

    checksum_file = Path(str(backup_file) + ".sha256")

    # The checksum belongs to DIFFERENT content.
    original_hash = hashlib.sha256(
        b"ORIGINAL BACKUP"
    ).hexdigest()

    checksum_file.write_text(
        f"{original_hash}  {backup_file.name}\n",
        encoding="utf-8",
    )

    def forbidden_upload(*args, **kwargs):
        pytest.fail("rclone must not run for corrupted backups")

    monkeypatch.setattr(
        backup.subprocess, "run", forbidden_upload
    )

    with pytest.raises(
        RuntimeError, match="Backup checksum mismatch"
    ):
        config = backup.get_target_config("perf")
        backup.upload_backup(config, backup_file)

def test_upload_failure_is_reported(
    monkeypatch, tmp_path, capsys
    ):
    monkeypatch.setenv("RUN_PERF_BACKUP", "1")
    monkeypatch.setattr(backup.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
    backup,
    "verify_crypt_remote",
    lambda config: None,
    )

    backup_dir = tmp_path / "db-recovery-lab" / "m2-08"
    backup_dir.mkdir(parents=True)

    backup_file = backup_dir / "client_intake_perf_test.dump"
    data = b"synthetic test backup"
    backup_file.write_bytes(data)

    checksum_file = Path(str(backup_file) + ".sha256")
    digest = hashlib.sha256(data).hexdigest()

    checksum_file.write_text(
        f"{digest}  {backup_file.name}\n",
        encoding="utf-8",
    )

    # Pretend rclone is installed.
    monkeypatch.setattr(
        backup.shutil,
        "which",
        lambda executable: "/usr/bin/rclone",
    )

    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)

        if len(calls) == 1:
            return subprocess.CompletedProcess(command, 0)

        raise subprocess.CalledProcessError(
            returncode=1,
            cmd=command,
            stderr="Simulated cloud upload failure",
        )

    monkeypatch.setattr(backup.subprocess, "run", fake_run)

    with pytest.raises(subprocess.CalledProcessError):
        config = backup.get_target_config("perf")
        backup.upload_backup(config, backup_file)

    assert len(calls) == 2

    assert calls[0][-1].startswith("gdrive_crypt:")
    assert calls[1][-1].endswith(".sha256")

    captured = capsys.readouterr()
    assert "PASS: Encrypted offsite upload" not in captured.out

def test_verify_crypt_remote_accepts_valid_config(monkeypatch):
    monkeypatch.setattr(
        backup.shutil,
        "which",
        lambda executable: "/usr/bin/rclone",
    )
    config = backup.get_target_config("perf")
    def fake_run(command, **kwargs):
        assert command == [
            "rclone", "config", "show", "gdrive_crypt"
        ]

        return subprocess.CompletedProcess(
            command,
            0,
            stdout=(
                "[gdrive_crypt]\n"
                "type = crypt\n"
                "remote = gdrive_backup:encrypted-postgres-backups\n"
                "filename_encryption = standard\n"
                "directory_name_encryption = true\n"
            ),
        )

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    
    backup.verify_crypt_remote(config)

def test_verify_crypt_remote_rejects_plaintext(monkeypatch):
    monkeypatch.setattr(
        backup.shutil,
        "which",
        lambda executable: "/usr/bin/rclone",
    )
    config = backup.get_target_config("perf")
    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=(
                "[gdrive_crypt]\n"
                "type = drive\n"
            ),
        )

    monkeypatch.setattr(backup.subprocess, "run", fake_run)

    with pytest.raises(
        RuntimeError, match="Remote is not encrypted"
    ):  
        
        backup.verify_crypt_remote(config)



def test_cloud_configuration_failure_preserves_local_backup(
    monkeypatch, tmp_path, capsys
):
    """Cloud configuration failure must not prevent local backup."""

    from contextlib import nullcontext

    # Isolate the filesystem.
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config("perf")

    # Authorize the performance backup.
    monkeypatch.setenv(config.authorization_flag, "1")

    calls = []

    backup_file = (
        config.backup_dir / "client_intake_perf_test.dump"
    )

    checksum_file = Path(str(backup_file) + ".sha256")

    def fake_create_backup(config):
        calls.append("create_backup")

        config.backup_dir.mkdir(parents=True, exist_ok=True)

        data = b"synthetic backup"
        backup_file.write_bytes(data)

        digest = hashlib.sha256(data).hexdigest()

        checksum_file.write_text(
            f"{digest}  {backup_file.name}\n",
            encoding="utf-8",
        )

        return backup_file

    def fake_verify_crypt_remote(config):
        calls.append("verify_crypt_remote")
        raise RuntimeError("Invalid cloud configuration")

    def forbidden_command(*args, **kwargs):
        pytest.fail(
            "External commands must not execute in this test"
        )

    monkeypatch.setattr(
        backup, "verify_environment", lambda config: None
    )

    monkeypatch.setattr(
        backup, "backup_lock", lambda config: nullcontext()
    )

    monkeypatch.setattr(
        backup, "create_backup", fake_create_backup
    )

    monkeypatch.setattr(
        backup, "verify_crypt_remote", fake_verify_crypt_remote
    )

    monkeypatch.setattr(
        backup.subprocess, "run", forbidden_command
    )

    # Execute the real orchestration.
    with pytest.raises(SystemExit) as exc:
        backup.main([
    "--target", "perf",
    "--mode", "offsite",
])

    # Verify failure reporting.
    assert exc.value.code == 1

    # Verify local backup preservation.
    assert backup_file.exists()
    assert checksum_file.exists()

    assert backup_file.read_bytes() == b"synthetic backup"

    # Verify execution order.
    assert calls == [
        "create_backup",
        "verify_crypt_remote",
    ]

    captured = capsys.readouterr()

    assert "PASS: Local backup completed." in captured.out

    assert "Backup workflow failed during offsite upload" in captured.out

    assert "PASS: Requested backup mode completed" not in captured.out


def test_get_perf_target_config(tmp_path, monkeypatch):

    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config("perf")

    assert config.database == "client_intake_perf"
    assert config.role == "client_perf_user"
    assert config.host == "127.0.0.1"
    assert config.port == "5432"

    assert config.backup_dir == (
        tmp_path / "db-recovery-lab" / "m2-08"
    )

    assert config.authorization_flag == "RUN_PERF_BACKUP"

    assert config.remote == "gdrive_crypt:postgresql/m2-08"

def test_get_app_target_config(tmp_path, monkeypatch):

    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config("app")

    assert config.database == "client_intake_dev"
    assert config.role == "client_backup_user"
    assert config.host == "127.0.0.1"
    assert config.port == "5432"

    assert config.backup_dir == (
        tmp_path / "db-backups" / "client_intake_dev"
    )

    assert config.authorization_flag == "RUN_APP_BACKUP"
    assert config.remote is None

def test_get_target_config_rejects_unknown_database():

    with pytest.raises(ValueError):
        backup.get_target_config("postgres")

def test_backup_config_is_immutable():

    config = backup.get_target_config("perf")

    with pytest.raises(FrozenInstanceError):
        config.database = "postgres"

@pytest.mark.parametrize("target", ["perf", "app"])
def test_verify_environment_accepts_approved_identity(
    monkeypatch, target
):
    config = backup.get_target_config(target)

    monkeypatch.setenv(
        config.authorization_flag, "1"
    )

    monkeypatch.setattr(
        backup.shutil,
        "which",
        lambda executable: executable
    )

    def fake_run_command(command):
        assert command == [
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
        ]

        return SimpleNamespace(
            stdout=f"{config.database}|{config.role}\n"
        )

    monkeypatch.setattr(
        backup, "run_command", fake_run_command
    )

    backup.verify_environment(config)


def test_app_backup_requires_its_own_authorization(
    monkeypatch
):
    config = backup.get_target_config("app")

    monkeypatch.delenv("RUN_APP_BACKUP", raising=False)
    monkeypatch.setenv("RUN_PERF_BACKUP", "1")

    def forbidden_command(*args, **kwargs):
        pytest.fail(
            "Database command must not execute "
            "without authorization"
        )

    monkeypatch.setattr(
        backup, "run_command", forbidden_command
    )

    with pytest.raises(RuntimeError, match="not authorized"):
        backup.verify_environment(config)

@pytest.mark.parametrize(
    "identity",
    [
        "postgres|client_backup_user",
        "client_intake_dev|postgres",
    ],
)
def test_verify_environment_rejects_wrong_identity(
    monkeypatch, identity
):
    config = backup.get_target_config("app")

    monkeypatch.setenv(
        config.authorization_flag, "1"
    )

    monkeypatch.setattr(
        backup.shutil,
        "which",
        lambda executable: executable
    )

    monkeypatch.setattr(
        backup,
        "run_command",
        lambda command: SimpleNamespace(
            stdout=identity + "\n"
        )
    )

    with pytest.raises(
        RuntimeError, match="Unexpected database"
    ):
        backup.verify_environment(config)

def test_app_target_rejects_offsite_validation(monkeypatch):

    config = backup.get_target_config("app")

    def forbidden_command(*args, **kwargs):
        pytest.fail("Application offsite operations are forbidden")

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_command,
    )

    with pytest.raises(
        RuntimeError,
        match="Offsite backup is not authorized"
    ):
        backup.verify_crypt_remote(config)

def test_app_target_rejects_offsite_upload(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config("app")

    monkeypatch.setenv(
        config.authorization_flag, "1"
    )

    backup_file = (
        config.backup_dir / "client_intake_dev_test.dump"
    )

    def forbidden_command(*args, **kwargs):
        pytest.fail(
            "Application offsite operations are forbidden"
        )

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_command,
    )

    with pytest.raises(
        RuntimeError,
        match="Offsite backup is not authorized"
    ):
        backup.upload_backup(config, backup_file)

def test_upload_requires_authorization(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config("perf")

    monkeypatch.delenv(
        config.authorization_flag,
        raising=False,
    )

    def forbidden_command(*args, **kwargs):
        pytest.fail("Unauthorized external command")

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_command,
    )

    with pytest.raises(
        RuntimeError,
        match="Offsite backup not authorized",
    ):
        backup.upload_backup(
            config,
            config.backup_dir / "test.dump",
        )

def test_upload_rejects_unencrypted_remote(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config("perf")

    monkeypatch.setenv(config.authorization_flag, "1")

    config.backup_dir.mkdir(parents=True)

    backup_file = (
        config.backup_dir / "client_intake_perf_test.dump"
    )

    data = b"synthetic backup"
    backup_file.write_bytes(data)

    digest = hashlib.sha256(data).hexdigest()

    checksum_file = Path(str(backup_file) + ".sha256")

    checksum_file.write_text(
        f"{digest}  {backup_file.name}\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        backup.shutil,
        "which",
        lambda executable: "/usr/bin/rclone",
    )

    def fake_run(command, **kwargs):

        if command == [
            "rclone", "config", "show", "gdrive_crypt"
        ]:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="[gdrive_crypt]\ntype = drive\n",
            )

        pytest.fail("Unencrypted upload must not execute")

    monkeypatch.setattr(
        backup.subprocess, "run", fake_run
    )

    with pytest.raises(
        RuntimeError,
        match="Remote is not encrypted",
    ):
        backup.upload_backup(config, backup_file)

@pytest.mark.parametrize(
    "target, mode",
    [
        ("perf", "local"),
        ("perf", "offsite"),
        ("app", "local"),
    ],
)
def test_parse_arguments_accepts_valid_combinations(
    target, mode
):
    args = backup.parse_arguments([
        "--target", target,
        "--mode", mode,
    ])
    print(args.target)
    assert args.target == target
    assert args.mode == mode

@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--target", "app"],
        ["--mode", "local"],
        ["--target", "postgres", "--mode", "local"],
        ["--target", "perf", "--mode", "invalid"],
        ["--target", "app", "--mode", "offsite"],
    ],
)
def test_parse_arguments_rejects_invalid_commands(argv):

    with pytest.raises(SystemExit) as exc:
        backup.parse_arguments(argv)

    assert exc.value.code == 2

@pytest.mark.parametrize("target", ["perf", "app"])
def test_local_mode_never_attempts_cloud_upload(
    monkeypatch, tmp_path, target, capsys
):
    from contextlib import nullcontext

    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    expected_config = backup.get_target_config(target)

    calls = []

    def fake_verify_environment(config):
        assert config == expected_config
        calls.append("verify_environment")

    def fake_create_backup(config):
        assert config == expected_config
        calls.append("create_backup")

        return config.backup_dir / "test.dump"

    def forbidden_cloud_operation(*args, **kwargs):
        pytest.fail("Local mode must not use cloud services")

    monkeypatch.setattr(
        backup,
        "verify_environment",
        fake_verify_environment,
    )

    monkeypatch.setattr(
        backup,
        "backup_lock",
        lambda config: nullcontext(),
    )

    monkeypatch.setattr(
        backup,
        "create_backup",
        fake_create_backup,
    )

    monkeypatch.setattr(
        backup,
        "upload_backup",
        forbidden_cloud_operation,
    )

    monkeypatch.setattr(
        backup,
        "verify_crypt_remote",
        forbidden_cloud_operation,
    )

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_cloud_operation,
    )

    backup.main([
        "--target", target,
        "--mode", "local",
    ])

    assert calls == [
        "verify_environment",
        "create_backup",
    ]

    captured = capsys.readouterr()

    assert "PASS: Local backup completed." in captured.out

    assert "PASS: Requested backup mode completed: local" in captured.out

    assert "encrypted offsite backup completed" not in captured.out.lower()

def test_main_rejects_app_offsite_before_execution(
    monkeypatch
):
    def forbidden_operation(*args, **kwargs):
        pytest.fail("Invalid command must not execute")

    for name in (
        "verify_environment",
        "backup_lock",
        "create_backup",
        "upload_backup",
    ):
        monkeypatch.setattr(
            backup, name, forbidden_operation
        )

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_operation,
    )

    with pytest.raises(SystemExit) as exc:
        backup.main([
            "--target", "app",
            "--mode", "offsite",
        ])

    assert exc.value.code == 2

def test_parse_backup_timestamp_accepts_valid_filename():

    result = backup.parse_backup_timestamp(
        "client_intake_dev_20261128T182151Z_e298f6a37868.dump",
        "client_intake_dev",
    )

    assert result == datetime(
        2026, 11, 28, 18, 21, 51,
        tzinfo=timezone.utc,
    )

    assert result.tzinfo == timezone.utc


@pytest.mark.parametrize(
    "filename",
    [
        # Incorrect database.
        "client_intake_perf_20261128T182151Z_e298f6a37868.dump",

        # Impossible calendar date.
        "client_intake_dev_20260230T182151Z_e298f6a37868.dump",

        # Incomplete backup.
        "client_intake_dev_20261128T182151Z_e298f6a37868.dump.partial",

        # Invalid unique identifier.
        "client_intake_dev_20261128T182151Z_invalid.dump",

        # Missing UTC indicator.
        "client_intake_dev_20261128T182151_e298f6a37868.dump",

        # Checksum instead of an archive.
        "client_intake_dev_20261128T182151Z_e298f6a37868.dump.sha256",
        "client_intake_dev_20261128T182151Z_e298f6a37868Xdump",
    ],
)
def test_parse_backup_timestamp_rejects_invalid_filename(
    filename,
):
    with pytest.raises(ValueError):
        backup.parse_backup_timestamp(
            filename,
            "client_intake_dev",
        )


@pytest.mark.parametrize(
    "elapsed, expected",
    [
        (timedelta(days=0), False),
        (timedelta(days=29), False),
        (timedelta(days=30, seconds=-1), False),
        (timedelta(days=30), True),
        (timedelta(days=30, seconds=1), True),
        (timedelta(days=31), True),
    ],
)
def test_backup_is_due_respects_interval(
    elapsed, expected
):
    last_success = datetime(
        2026, 11, 28,
        tzinfo=timezone.utc,
    )

    now = last_success + elapsed

    assert backup.backup_is_due(
        last_success, now
    ) is expected

def test_backup_is_due_without_previous_backup():

    now = datetime(
        2026, 12, 2,
        tzinfo=timezone.utc,
    )

    assert backup.backup_is_due(None, now) is True

def test_backup_is_due_rejects_future_timestamp():

    now = datetime(
        2026, 12, 2,
        tzinfo=timezone.utc,
    )

    last_success = now + timedelta(days=10)

    with pytest.raises(ValueError):
        backup.backup_is_due(last_success, now)


@pytest.mark.parametrize("naive_field", ["last_success", "now"])
def test_backup_is_due_rejects_naive_datetime(
    naive_field,
):
    last_success = datetime(
        2026, 11, 28,
        tzinfo=timezone.utc,
    )

    now = last_success + timedelta(days=30)

    if naive_field == "last_success":
        last_success = last_success.replace(tzinfo=None)
    else:
        now = now.replace(tzinfo=None)

    with pytest.raises(ValueError):
        backup.backup_is_due(last_success, now)

def test_backup_is_due_validates_now_without_previous_backup():

    now = datetime(2026, 12, 14)

    with pytest.raises(ValueError):
        backup.backup_is_due(None, now)

@pytest.mark.parametrize("field", ["now", "last_success"])
def test_backup_is_due_rejects_non_utc_datetime(field):

    last_success = datetime(
        2026, 11, 1, tzinfo=timezone.utc
    )

    now = last_success + timedelta(days=30)

    other_timezone = timezone(timedelta(hours=-5))

    if field == "now":
        now = now.astimezone(other_timezone)
    else:
        last_success = last_success.astimezone(other_timezone)

    with pytest.raises(ValueError):
        backup.backup_is_due(last_success, now)

@pytest.mark.parametrize("target", ["perf", "app"])
def test_verify_backup_pair_accepts_valid_artifacts(
    monkeypatch, tmp_path, target
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config(target)

    config.backup_dir.mkdir(parents=True)

    backup_file = config.backup_dir / (
        f"{config.database}_"
        "20261128T182151Z_e298f6a37868.dump"
    )

    data = b"synthetic backup data"

    backup_file.write_bytes(data)

    checksum_file = Path(str(backup_file) + ".sha256")

    digest = hashlib.sha256(data).hexdigest()

    checksum_file.write_text(
        f"{digest}  {backup_file.name}\n",
        encoding="utf-8",
    )

    def forbidden_command(*args, **kwargs):
        pytest.fail(
            "Integrity validation must not execute commands"
        )

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_command,
    )

    result = backup.verify_backup_pair(
        config,
        backup_file,
    )

    assert result == (
        backup_file.resolve(),
        checksum_file.resolve(),
    )

@pytest.mark.parametrize(
    "scenario, expected_error",
    [
        (
            "missing_archive",
            "Backup file does not exist",
        ),
        (
            "missing_checksum",
            "Checksum file is missing",
        ),
        (
            "corrupted_archive",
            "Backup checksum mismatch",
        ),
        (
            "invalid_manifest",
            "Invalid checksum manifest",
        ),
        (
            "invalid_digest",
            "Invalid checksum manifest",
        ),
        (
            "wrong_database",
            "Unexpected backup file location or name",
        ),
        (
            "wrong_directory",
            "Unexpected backup file location or name",
        ),
        (
            "empty_archive",
            "Backup file is empty",
        ),
    ],
)
def test_verify_backup_pair_rejects_invalid_artifacts(
    monkeypatch, tmp_path, scenario, expected_error
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    config = backup.get_target_config("app")

    backup_dir = config.backup_dir
    database = config.database

    if scenario == "wrong_directory":
        backup_dir = tmp_path / "unexpected-directory"

    if scenario == "wrong_database":
        database = "client_intake_perf"

    backup_dir.mkdir(parents=True)

    backup_file = backup_dir / (
        f"{database}_"
        "20261128T182151Z_e298f6a37868.dump"
    )

    data = (
        b"" if scenario == "empty_archive"
        else b"synthetic backup data"
    )

    backup_file.write_bytes(data)

    checksum_file = Path(str(backup_file) + ".sha256")

    digest = hashlib.sha256(data).hexdigest()
    manifest_name = backup_file.name

    if scenario == "invalid_manifest":
        manifest_name = "another_backup.dump"

    if scenario == "invalid_digest":
        digest = "invalid-digest"

    checksum_file.write_text(
        f"{digest}  {manifest_name}\n",
        encoding="utf-8",
    )

    if scenario == "missing_archive":
        backup_file.unlink()

    elif scenario == "missing_checksum":
        checksum_file.unlink()

    elif scenario == "corrupted_archive":
        backup_file.write_bytes(b"corrupted data")

    with pytest.raises(
        backup.BackupIntegrityError,
        match=expected_error,
    ):
        backup.verify_backup_pair(
            config,
            backup_file,
        )

@pytest.fixture
def app_backup_config(monkeypatch, tmp_path):

    monkeypatch.setattr(
        Path, "home", lambda: tmp_path
    )

    config = backup.get_target_config("app")

    config.backup_dir.mkdir(parents=True)

    return config

def write_test_backup(
    config,
    timestamp,
    data=b"synthetic backup",
):
    backup_file = config.backup_dir / (
        f"{config.database}_"
        f"{timestamp}_e298f6a37868.dump"
    )

    backup_file.write_bytes(data)

    checksum_file = Path(
        str(backup_file) + ".sha256"
    )

    digest = hashlib.sha256(data).hexdigest()

    checksum_file.write_text(
        f"{digest}  {backup_file.name}\n",
        encoding="utf-8",
    )

    return backup_file, checksum_file



def test_find_latest_valid_backup_selects_latest(
    app_backup_config, capsys
):
    config = app_backup_config

    now = datetime(
        2026, 12, 14,
        tzinfo=timezone.utc,
    )

    # Two valid recovery points.
    write_test_backup(
        config, "20261109T000000Z"
    )

    write_test_backup(
        config, "20261129T000000Z"
    )

    # More recent, but corrupted.
    corrupted, _ = write_test_backup(
        config, "20261212T000000Z"
    )

    corrupted.write_bytes(b"corrupted data")

    # More recent, but incomplete.
    incomplete, checksum = write_test_backup(
        config, "20261213T000000Z"
    )

    checksum.unlink()

    # Valid checksum, but future timestamp.
    future, _ = write_test_backup(
        config, "20261224T000000Z"
    )

    result = backup.find_latest_valid_backup(
        config, now
    )

    assert result == datetime(
        2026, 11, 29,
        tzinfo=timezone.utc,
    )

    assert backup.backup_is_due(
        result, now
    ) is False

    # Invalid artifacts must be preserved.
    assert corrupted.exists()
    assert incomplete.exists()
    assert future.exists()

    # Invalid artifacts must be reported.
    captured = capsys.readouterr()

    assert corrupted.name in captured.out
    assert incomplete.name in captured.out
    assert future.name in captured.out


@pytest.mark.parametrize(
    "include_partial", [False, True]
)
def test_find_latest_valid_backup_without_candidates(
    app_backup_config, include_partial
):
    config = app_backup_config

    if include_partial:
        partial_file = config.backup_dir / (
            f"{config.database}_"
            "20261214T000000Z_e298f6a37868.dump.partial"
        )

        partial_file.write_bytes(b"incomplete backup")

    now = datetime(
        2026, 12, 14,
        tzinfo=timezone.utc,
    )

    result = backup.find_latest_valid_backup(
        config, now
    )

    assert result is None

    assert backup.backup_is_due(
        result, now
    ) is True

    if include_partial:
        assert partial_file.exists()

@pytest.mark.parametrize(
    "scenario",
    [
        "corrupted",
        "missing_checksum",
        "future",
        "invalid_timestamp",
    ],
)
def test_find_latest_valid_backup_excludes_invalid_artifacts(
    app_backup_config, scenario, capsys
):
    config = app_backup_config

    now = datetime(
        2026, 12, 14,
        tzinfo=timezone.utc,
    )

    timestamp = "20261210T000000Z"

    if scenario == "future":
        timestamp = "20261224T000000Z"

    elif scenario == "invalid_timestamp":
        timestamp = "20260230T000000Z"

    backup_file, checksum_file = write_test_backup(
        config, timestamp
    )

    if scenario == "corrupted":
        backup_file.write_bytes(b"corrupted")

    elif scenario == "missing_checksum":
        checksum_file.unlink()

    result = backup.find_latest_valid_backup(
        config, now
    )

    assert result is None
    assert backup_file.exists()

    captured = capsys.readouterr()

    assert backup_file.name in captured.out

def test_find_latest_valid_backup_propagates_permission_error(
    app_backup_config, monkeypatch
):
    config = app_backup_config

    write_test_backup(
        config, "20261210T000000Z"
    )

    now = datetime(
        2026, 12, 14,
        tzinfo=timezone.utc,
    )

    def fake_verify_backup_pair(config, backup_file):
        raise PermissionError("Access denied")

    monkeypatch.setattr(
        backup,
        "verify_backup_pair",
        fake_verify_backup_pair,
    )

    with pytest.raises(PermissionError):
        backup.find_latest_valid_backup(
            config, now
        )

def test_find_latest_valid_backup_rejects_missing_directory(
    app_backup_config,
):
    config = app_backup_config

    config.backup_dir.rmdir()

    now = datetime(
        2026, 12, 14,
        tzinfo=timezone.utc,
    )

    with pytest.raises(FileNotFoundError):
        backup.find_latest_valid_backup(
            config, now
        )

def test_find_latest_valid_backup_rejects_naive_now(
    app_backup_config,
):
    now = datetime(2026, 12, 14)

    with pytest.raises(ValueError):
        backup.find_latest_valid_backup(
            app_backup_config, now
        )


@pytest.mark.parametrize("target", ["perf", "app"])
def test_parse_arguments_accepts_if_due(target):

    args = backup.parse_arguments([
        "--target", target,
        "--mode", "local",
        "--if-due",
    ])

    assert args.target == target
    assert args.mode == "local"
    assert args.if_due is True

def test_parse_arguments_rejects_scheduled_offsite():

    with pytest.raises(SystemExit) as exc:
        backup.parse_arguments([
            "--target", "perf",
            "--mode", "offsite",
            "--if-due",
        ])

    assert exc.value.code == 2


@pytest.mark.parametrize(
    "scheduled, age, should_create",
    [
        (True, 29, False),
        (True, 30, True),
        (True, 31, True),
        (True, None, True),
        (False, 1, True),
    ],
)
def test_main_scheduling_policy(
    app_backup_config,
    monkeypatch,
    capsys,
    scheduled,
    age,
    should_create,
):
    from contextlib import contextmanager

    calls = []
    lock_active = False

    def fake_verify_environment(config):
        assert config == app_backup_config
        calls.append("verify_environment")

    @contextmanager
    def fake_backup_lock(config):
        nonlocal lock_active

        assert config == app_backup_config

        lock_active = True
        calls.append("acquire_lock")

        try:
            yield
        finally:
            lock_active = False
            calls.append("release_lock")

    def fake_find_latest(config, now):
        assert config == app_backup_config
        assert lock_active is True

        calls.append("reconcile")

        if age is None:
            return None

        return now - timedelta(days=age)

    def fake_create_backup(config):
        assert config == app_backup_config
        assert lock_active is True

        calls.append("create_backup")

        return config.backup_dir / "test.dump"

    def forbidden_operation(*args, **kwargs):
        pytest.fail("Unexpected external operation")

    monkeypatch.setattr(
        backup,
        "verify_environment",
        fake_verify_environment,
    )

    monkeypatch.setattr(
        backup,
        "backup_lock",
        fake_backup_lock,
    )

    monkeypatch.setattr(
        backup,
        "find_latest_valid_backup",
        fake_find_latest,
    )

    monkeypatch.setattr(
        backup,
        "create_backup",
        fake_create_backup,
    )

    monkeypatch.setattr(
        backup,
        "upload_backup",
        forbidden_operation,
    )

    monkeypatch.setattr(
        backup,
        "verify_crypt_remote",
        forbidden_operation,
    )

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_operation,
    )

    argv = [
        "--target", "app",
        "--mode", "local",
    ]

    if scheduled:
        argv.append("--if-due")

    backup.main(argv)

    expected_calls = [
        "verify_environment",
        "acquire_lock",
    ]

    if scheduled:
        expected_calls.append("reconcile")

    if should_create:
        expected_calls.append("create_backup")

    expected_calls.append("release_lock")

    assert calls == expected_calls
    assert lock_active is False

    captured = capsys.readouterr()

    if should_create:
        assert "PASS: Local backup completed." in captured.out
    else:
        assert "SKIP: Local backup is not due." in captured.out
        assert "PASS: Local backup completed." not in captured.out


def test_scheduled_backup_stops_on_reconciliation_error(
    app_backup_config,
    monkeypatch,
    capsys,
):
    from contextlib import nullcontext

    def fake_find_latest(config, now):
        raise PermissionError("Access denied")

    def forbidden_backup(*args, **kwargs):
        pytest.fail(
            "Backup must not execute after reconciliation failure"
        )

    monkeypatch.setattr(
        backup,
        "verify_environment",
        lambda config: None,
    )

    monkeypatch.setattr(
        backup,
        "backup_lock",
        lambda config: nullcontext(),
    )

    monkeypatch.setattr(
        backup,
        "find_latest_valid_backup",
        fake_find_latest,
    )

    monkeypatch.setattr(
        backup,
        "create_backup",
        forbidden_backup,
    )

    monkeypatch.setattr(
        backup.subprocess,
        "run",
        forbidden_backup,
    )

    with pytest.raises(SystemExit) as exc:
        backup.main([
            "--target", "app",
            "--mode", "local",
            "--if-due",
        ])

    assert exc.value.code == 1

    captured = capsys.readouterr()

    assert (
        "Backup workflow failed during backup reconciliation"
        in captured.out
    )

    assert "PASS: Local backup completed." not in captured.out

@pytest.mark.skipif(
    os.name != "posix",
    reason="Requires POSIX file locking",
)
def test_backup_locks_are_independent_between_targets(
    app_backup_config,
):
    perf_config = backup.get_target_config("perf")

    with backup.backup_lock(app_backup_config):

        with backup.backup_lock(perf_config):

            assert (
                app_backup_config.backup_dir
                / "backup.lock"
            ).exists()

            assert (
                perf_config.backup_dir
                / "backup.lock"
            ).exists()

@pytest.mark.skipif(
    os.name != "posix",
    reason="Requires POSIX symbolic links",
)
def test_backup_lock_rejects_symlink(
    app_backup_config, tmp_path
):
    import errno

    config = app_backup_config

    external_file = tmp_path / "protected-file"

    external_file.write_bytes(b"protected content")

    lock_path = config.backup_dir / "backup.lock"

    lock_path.symlink_to(external_file)

    with pytest.raises(OSError) as exc:
        with backup.backup_lock(config):
            pytest.fail("Symbolic link lock was accepted")

    assert exc.value.errno == errno.ELOOP

    assert external_file.read_bytes() == b"protected content"



@pytest.mark.skipif(
    os.name != "posix",
    reason="Requires POSIX process termination",
)
def test_backup_recovers_after_process_termination(
    app_backup_config, tmp_path
):
    import sys
    import select
    import signal

    config = app_backup_config

    child_code = """
import time
from app.scripts.backup_postgres import (
    backup_lock,
    get_target_config,
)

config = get_target_config("app")

with backup_lock(config):
    partial = config.backup_dir / "interrupted.dump.partial"

    partial.write_bytes(b"incomplete backup")

    print("READY", flush=True)

    time.sleep(60)
"""

    child = subprocess.Popen(
        [sys.executable, "-c", child_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={
            **os.environ,
            "HOME": str(tmp_path),
        },
    )

    try:
        ready, _, _ = select.select(
            [child.stdout], [], [], 10
        )

        assert ready, "Child process did not become ready"

        assert child.stdout.readline().strip() == "READY"

        with pytest.raises(
            RuntimeError,
            match="already running",
        ):
            with backup.backup_lock(config):
                pytest.fail("Overlapping lock acquired")

        child.kill()
        child.wait(timeout=5)

        assert child.returncode == -signal.SIGKILL

        partial = (
            config.backup_dir
            / "interrupted.dump.partial"
        )

        assert partial.exists()

        # The lock must now be available again.
        with backup.backup_lock(config):

            latest = backup.find_latest_valid_backup(
                config,
                datetime.now(timezone.utc),
            )

            assert latest is None

        # Reconciliation must preserve the partial artifact.
        assert partial.exists()

    finally:
        if child.poll() is None:
            child.kill()

        child.communicate(timeout=5)

@pytest.fixture
def synthetic_dump_commands(monkeypatch):

    def fake_run(command, **kwargs):

        if command[0] == "pg_dump":
            output = Path(
                command[command.index("--file") + 1]
            )

            output.write_bytes(b"synthetic backup")

            return subprocess.CompletedProcess(
                command, 0
            )

        if command[0] == "pg_restore":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="TABLE public cases",
            )

        pytest.fail(f"Unexpected command: {command}")

    monkeypatch.setattr(
        backup.subprocess, "run", fake_run
    )



@pytest.mark.skipif(
    os.name != "posix",
    reason="Requires POSIX umask semantics",
)
def test_umask_restored_after_cleanup_failure(
    app_backup_config,
    synthetic_dump_commands,
    monkeypatch,
):
    config = app_backup_config

    original_unlink = Path.unlink

    cleanup_attempts = []

    def failed_sync(path):
        raise OSError("Simulated synchronization failure")

    def fake_unlink(self, *args, **kwargs):

        cleanup_attempts.append(self.name)

        if self.suffix == ".partial":
            raise PermissionError(
                "Simulated cleanup failure"
            )

        return original_unlink(
            self, *args, **kwargs
        )

    monkeypatch.setattr(
        backup, "sync_file", failed_sync
    )

    monkeypatch.setattr(
        Path, "unlink", fake_unlink
    )

    original_umask = os.umask(0o027)

    try:
        with pytest.raises(
            PermissionError,
            match="Simulated cleanup failure",
        ):
            backup.create_backup(config)

        observed_umask = os.umask(0o027)

        assert observed_umask == 0o027

        # Checksum cleanup must also have been attempted.
        assert any(
            name.endswith(".sha256")
            for name in cleanup_attempts
        )

    finally:
        os.umask(original_umask)


@pytest.mark.parametrize("failure_point", [1, 2])
def test_directory_sync_failure_is_reported(
    app_backup_config,
    synthetic_dump_commands,
    monkeypatch,
    capsys,
    failure_point,
):
    config = app_backup_config

    sync_calls = 0

    def fake_sync_directory(path):
        nonlocal sync_calls

        sync_calls += 1

        if sync_calls == failure_point:
            raise OSError(
                "Directory synchronization failed"
            )

    monkeypatch.setattr(
        backup,
        "sync_directory",
        fake_sync_directory,
    )

    with pytest.raises(
        OSError,
        match="Directory synchronization failed",
    ):
        backup.create_backup(config)

    assert sync_calls == failure_point

    captured = capsys.readouterr()

    assert "Backup created:" not in captured.out

    archives = list(
        config.backup_dir.glob("*.dump")
    )

    manifests = list(
        config.backup_dir.glob("*.dump.sha256")
    )

    if failure_point == 1:
        assert archives == []
        assert len(manifests) == 1

    else:
        assert len(archives) == 1
        assert len(manifests) == 1

        # Integrity is still verifiable.
        backup.verify_backup_pair(
            config, archives[0]
        )

def test_backup_publication_order(
    app_backup_config,
    synthetic_dump_commands,
    monkeypatch,
):
    config = app_backup_config

    events = []

    original_sync_file = backup.sync_file
    original_sync_directory = backup.sync_directory

    def tracked_sync_file(path):

        events.append(
            ("file", path.suffix)
        )

        original_sync_file(path)

    def tracked_sync_directory(path):

        archives = list(path.glob("*.dump"))
        manifests = list(path.glob("*.dump.sha256"))

        events.append(
            ("directory", len(archives), len(manifests))
        )

        original_sync_directory(path)

    monkeypatch.setattr(
        backup, "sync_file", tracked_sync_file
    )

    monkeypatch.setattr(
        backup, "sync_directory", tracked_sync_directory
    )

    result = backup.create_backup(config)

    assert events == [
        ("file", ".partial"),
        ("file", ".sha256"),
        ("directory", 0, 1),
        ("directory", 1, 1),
    ]

    backup.verify_backup_pair(config, result)