#!/usr/bin/env python3

"""Migrate local Codex chats when moving a project from iCloud Drive.

Usage:
1. Set USERNAME and PROJECT below.
2. Quit Codex and ChatGPT completely with Cmd+Q.
3. Preview the migration: python3 migrate_codex_path.py --check
4. Run the migration: python3 migrate_codex_path.py
5. Restore the latest backup if needed: python3 migrate_codex_path.py --restore

Before changing anything, the script backs up all affected metadata and SQLite
databases. It is intended specifically for moving a project on macOS from
~/Library/Mobile Documents/com~apple~CloudDocs/Developer to ~/Developer.
Codex's internal storage format may change. If the expected schema is missing,
the script stops with an error instead of guessing.

Tested with ChatGPT Version 26.707.72221.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any


# -----------------------------------------------------------------------------
# CONFIGURATION - replace both values before the first run.
# Example: USERNAME = "jane", PROJECT = "MyProject"
# -----------------------------------------------------------------------------
USERNAME = "**username**"
PROJECT = "**project**"


HOME = Path("/Users") / USERNAME
OLD_PATH = str(HOME / "Library/Mobile Documents/com~apple~CloudDocs/Developer" / PROJECT)
NEW_PATH = str(HOME / "Developer" / PROJECT)
SAFE_PROJECT = "".join(character if character.isalnum() or character in "-_" else "_" for character in PROJECT)
CODEX_DIR = HOME / ".codex"
STATE_DB = CODEX_DIR / "state_5.sqlite"
CATALOG_DB = CODEX_DIR / "sqlite" / "codex-dev.db"
GLOBAL_STATE_FILES = [
    CODEX_DIR / ".codex-global-state.json",
    CODEX_DIR / ".codex-global-state.json.bak",
]
PROCESS_FILE = CODEX_DIR / "process_manager" / "chat_processes.json"
CONFIG_FILE = CODEX_DIR / "config.toml"
SUCCESS_SEPARATOR = "=" * 72


class MigrationError(RuntimeError):
    pass


def validate_settings() -> None:
    if USERNAME in {"", "**username**", "__username__"}:
        raise MigrationError('Set USERNAME at the top of the file, for example USERNAME = "jane".')
    if PROJECT in {"", "**project**", "__project__"}:
        raise MigrationError('Set PROJECT at the top of the file, for example PROJECT = "MyProject".')
    if Path.home().resolve() != HOME.resolve():
        raise MigrationError(
            f"USERNAME does not match the current macOS account: expected {Path.home()}, configured {HOME}."
        )
    if not CODEX_DIR.is_dir():
        raise MigrationError(f"Codex data directory was not found: {CODEX_DIR}")
    if not STATE_DB.is_file() or not CATALOG_DB.is_file():
        raise MigrationError("The expected Codex SQLite databases were not found.")


def ensure_app_closed() -> None:
    checks = [
        ["/usr/bin/pgrep", "-x", "ChatGPT"],
        ["/usr/bin/pgrep", "-x", "Codex"],
    ]
    for command in checks:
        result = subprocess.run(command, capture_output=True, check=False)
        if result.returncode == 0:
            raise MigrationError("Codex or ChatGPT is still running. Quit the application completely with Cmd+Q.")
        if result.returncode != 1:
            raise MigrationError("Unable to determine safely whether Codex or ChatGPT is running.")


def sqlite_rows(db_path: Path, sql: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    uri = f"file:{db_path}?mode=ro"
    with sqlite3.connect(uri, uri=True) as connection:
        return connection.execute(sql, params).fetchall()


def session_files_with_path(path: str) -> list[Path]:
    matches: list[Path] = []
    for file_path in sorted((CODEX_DIR / "sessions").glob("**/*.jsonl")):
        try:
            with file_path.open("r", encoding="utf-8") as handle:
                first_line = handle.readline()
            record = json.loads(first_line)
        except (OSError, json.JSONDecodeError):
            continue
        if record.get("type") == "session_meta" and record.get("payload", {}).get("cwd") == path:
            matches.append(file_path)
    return matches


def exact_value_count(value: Any, searched: str) -> int:
    if isinstance(value, dict):
        return sum(exact_value_count(item, searched) for item in value.values())
    if isinstance(value, list):
        return sum(exact_value_count(item, searched) for item in value)
    return int(value == searched)


def replace_exact_values(value: Any, old: str, new: str) -> tuple[Any, int]:
    if isinstance(value, dict):
        changed = 0
        result: dict[str, Any] = {}
        for key, item in value.items():
            updated, count = replace_exact_values(item, old, new)
            result[key] = updated
            changed += count
        return result, changed
    if isinstance(value, list):
        changed = 0
        result_list: list[Any] = []
        for item in value:
            updated, count = replace_exact_values(item, old, new)
            if updated == new and updated in result_list:
                changed += count
                continue
            result_list.append(updated)
            changed += count
        return result_list, changed
    if value == old:
        return new, 1
    return value, 0


def json_exact_count(file_path: Path, searched: str) -> int:
    if not file_path.is_file():
        return 0
    with file_path.open("r", encoding="utf-8") as handle:
        return exact_value_count(json.load(handle), searched)


def collect_state() -> dict[str, Any]:
    state_thread_ids = [
        row[0]
        for row in sqlite_rows(STATE_DB, "SELECT id FROM threads WHERE cwd = ? ORDER BY id", (OLD_PATH,))
    ]
    catalog_keys = [
        [row[0], row[1]]
        for row in sqlite_rows(
            CATALOG_DB,
            "SELECT host_id, thread_id FROM local_thread_catalog WHERE cwd = ? ORDER BY host_id, thread_id",
            (OLD_PATH,),
        )
    ]
    sessions = session_files_with_path(OLD_PATH)
    return {
        "state_thread_ids": state_thread_ids,
        "catalog_keys": catalog_keys,
        "session_files": sessions,
        "global_exact_values": {
            str(path.relative_to(CODEX_DIR)): json_exact_count(path, OLD_PATH)
            for path in GLOBAL_STATE_FILES
            if path.is_file()
        },
        "process_exact_values": json_exact_count(PROCESS_FILE, OLD_PATH),
        "config_project_key": int(CONFIG_FILE.is_file() and f'[projects."{OLD_PATH}"]' in CONFIG_FILE.read_text("utf-8")),
    }


def print_state(state: dict[str, Any]) -> None:
    print(f"Threads in state_5.sqlite: {len(state['state_thread_ids'])}")
    print(f"Threads in the local catalog: {len(state['catalog_keys'])}")
    print(f"JSONL session_meta files: {len(state['session_files'])}")
    print(f"Exact workspace values in global JSON: {sum(state['global_exact_values'].values())}")
    print(f"Exact cwd values in the process manager: {state['process_exact_values']}")
    print(f"Project key in config.toml: {state['config_project_key']}")


def backup_sqlite(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as source_connection, sqlite3.connect(destination) as destination_connection:
        source_connection.backup(destination_connection)


def backup_file(source: Path, backup_dir: Path) -> str:
    relative = source.relative_to(CODEX_DIR)
    destination = backup_dir / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return str(relative)


def create_backup(state: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = HOME / f".codex-{SAFE_PROJECT}-path-backup-{timestamp}"
    backup_dir.mkdir(mode=0o700)

    database_files = [STATE_DB, CATALOG_DB]
    for database in database_files:
        backup_sqlite(database, backup_dir / database.relative_to(CODEX_DIR))

    text_files: list[Path] = []
    text_files.extend(path for path in GLOBAL_STATE_FILES if path.is_file())
    if PROCESS_FILE.is_file():
        text_files.append(PROCESS_FILE)
    if CONFIG_FILE.is_file():
        text_files.append(CONFIG_FILE)
    text_files.extend(state["session_files"])

    relative_text_files = [backup_file(path, backup_dir) for path in text_files]
    manifest = {
        "version": 2,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "old_path": OLD_PATH,
        "new_path": NEW_PATH,
        "database_files": [str(path.relative_to(CODEX_DIR)) for path in database_files],
        "text_files": relative_text_files,
        "state_thread_ids": state["state_thread_ids"],
        "catalog_keys": state["catalog_keys"],
    }
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return backup_dir, manifest


def atomic_write_text(file_path: Path, content: str) -> None:
    temporary = file_path.with_name(file_path.name + f".{SAFE_PROJECT}-migration.tmp")
    temporary.write_text(content, encoding="utf-8")
    shutil.copymode(file_path, temporary)
    temporary.replace(file_path)


def update_json_file(file_path: Path) -> int:
    if not file_path.is_file():
        return 0
    with file_path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    updated, count = replace_exact_values(value, OLD_PATH, NEW_PATH)
    if count:
        atomic_write_text(file_path, json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    return count


def update_session_file(file_path: Path) -> None:
    with file_path.open("r", encoding="utf-8") as handle:
        first_line = handle.readline()
        remainder = handle.read()
    record = json.loads(first_line)
    if record.get("type") != "session_meta" or record.get("payload", {}).get("cwd") != OLD_PATH:
        raise MigrationError(f"Unexpected session_meta record: {file_path}")
    record["payload"]["cwd"] = NEW_PATH
    atomic_write_text(file_path, json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" + remainder)


def migrate_databases() -> tuple[int, int]:
    with sqlite3.connect(STATE_DB) as connection:
        cursor = connection.execute("UPDATE threads SET cwd = ? WHERE cwd = ?", (NEW_PATH, OLD_PATH))
        state_count = cursor.rowcount

    with sqlite3.connect(CATALOG_DB) as connection:
        cursor = connection.execute(
            "UPDATE local_thread_catalog SET cwd = ? WHERE cwd = ?",
            (NEW_PATH, OLD_PATH),
        )
        catalog_count = cursor.rowcount
        connection.execute(
            "UPDATE automation_runs SET source_cwd = ? WHERE source_cwd = ?",
            (NEW_PATH, OLD_PATH),
        )
        connection.execute(
            "UPDATE automations SET project_id = ? WHERE project_id = ?",
            (NEW_PATH, OLD_PATH),
        )
        connection.execute(
            "UPDATE automations SET cwds = replace(cwds, ?, ?) WHERE instr(cwds, ?) > 0",
            (OLD_PATH, NEW_PATH, OLD_PATH),
        )
    return state_count, catalog_count


def migrate_config() -> int:
    if not CONFIG_FILE.is_file():
        return 0
    old_header = f'[projects."{OLD_PATH}"]'
    new_header = f'[projects."{NEW_PATH}"]'
    content = CONFIG_FILE.read_text("utf-8")
    if old_header not in content:
        return 0
    if new_header in content:
        raise MigrationError("config.toml already contains both the old and new project keys; migration stopped.")
    atomic_write_text(CONFIG_FILE, content.replace(old_header, new_header, 1))
    return 1


def restore_backup(backup_dir: Path, manifest: dict[str, Any]) -> None:
    for relative in manifest["database_files"]:
        destination = CODEX_DIR / relative
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(destination) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        shutil.copy2(backup_dir / relative, destination)
    for relative in manifest["text_files"]:
        source = backup_dir / relative
        destination = CODEX_DIR / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def latest_backup() -> Path | None:
    backups = sorted(HOME.glob(f".codex-{SAFE_PROJECT}-path-backup-*"), reverse=True)
    return backups[0] if backups else None


def load_manifest(backup_dir: Path) -> dict[str, Any]:
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise MigrationError(f"The backup does not contain manifest.json: {backup_dir}")
    manifest = json.loads(manifest_path.read_text("utf-8"))
    if manifest.get("old_path") != OLD_PATH or manifest.get("new_path") != NEW_PATH:
        raise MigrationError("The backup belongs to a different user, project, or path migration.")
    return manifest


def backup_current_before_restore(manifest: dict[str, Any]) -> Path:
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = HOME / f".codex-{SAFE_PROJECT}-before-restore-{timestamp}"
    backup_dir.mkdir(mode=0o700)

    for relative in manifest["database_files"]:
        source = CODEX_DIR / relative
        if source.is_file():
            backup_sqlite(source, backup_dir / relative)
    for relative in manifest["text_files"]:
        source = CODEX_DIR / relative
        if source.is_file():
            destination = backup_dir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return backup_dir


def run_restore(requested_backup: str | None) -> int:
    ensure_app_closed()
    backup_dir = latest_backup() if requested_backup in {None, "LATEST"} else Path(requested_backup).expanduser()
    if backup_dir is None or not backup_dir.is_dir():
        raise MigrationError("No migration backup was found.")
    manifest = load_manifest(backup_dir)
    safety_backup = backup_current_before_restore(manifest)
    restore_backup(backup_dir, manifest)
    print()
    print(SUCCESS_SEPARATOR)
    print("RESTORE COMPLETED SUCCESSFULLY")
    print(SUCCESS_SEPARATOR)
    print(f"Restored backup: {backup_dir}")
    print(f"Pre-restore safety snapshot: {safety_backup}")
    print("Next step: start Codex again.")
    print(SUCCESS_SEPARATOR)
    return 0


def validate_migration() -> None:
    remaining_state = sqlite_rows(STATE_DB, "SELECT count(*) FROM threads WHERE cwd = ?", (OLD_PATH,))[0][0]
    remaining_catalog = sqlite_rows(
        CATALOG_DB,
        "SELECT count(*) FROM local_thread_catalog WHERE cwd = ?",
        (OLD_PATH,),
    )[0][0]
    remaining_sessions = len(session_files_with_path(OLD_PATH))
    remaining_json = sum(json_exact_count(path, OLD_PATH) for path in GLOBAL_STATE_FILES)
    remaining_process = json_exact_count(PROCESS_FILE, OLD_PATH)
    remaining_config = int(CONFIG_FILE.is_file() and f'[projects."{OLD_PATH}"]' in CONFIG_FILE.read_text("utf-8"))
    remaining = (
        remaining_state
        + remaining_catalog
        + remaining_sessions
        + remaining_json
        + remaining_process
        + remaining_config
    )
    if remaining:
        raise MigrationError(f"{remaining} active metadata entries still contain the old path after migration.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate a Codex project from iCloud Drive to ~/Developer.")
    parser.add_argument("--check", action="store_true", help="Show what would be migrated without changing anything.")
    parser.add_argument(
        "--restore",
        nargs="?",
        const="LATEST",
        metavar="BACKUP",
        help="Restore the specified backup, or the latest backup created by this script.",
    )
    args = parser.parse_args()

    validate_settings()
    if args.check and args.restore is not None:
        raise MigrationError("Use either --check or --restore, not both at the same time.")
    if args.restore is not None:
        return run_restore(args.restore)

    print(f"Original project: {OLD_PATH}")
    print(f"New project:      {NEW_PATH}")

    state = collect_state()
    print_state(state)
    active_count = (
        len(state["state_thread_ids"])
        + len(state["catalog_keys"])
        + len(state["session_files"])
        + sum(state["global_exact_values"].values())
        + state["process_exact_values"]
        + state["config_project_key"]
    )
    if args.check:
        return 0
    if active_count == 0:
        print()
        print(SUCCESS_SEPARATOR)
        print("NOTHING TO MIGRATE")
        print(SUCCESS_SEPARATOR)
        print("The old path is no longer present in active Codex metadata.")
        print(SUCCESS_SEPARATOR)
        return 0

    ensure_app_closed()
    backup_dir, manifest = create_backup(state)
    try:
        state_count, catalog_count = migrate_databases()
        json_count = sum(update_json_file(path) for path in GLOBAL_STATE_FILES)
        process_count = update_json_file(PROCESS_FILE)
        config_count = migrate_config()
        for session_file in state["session_files"]:
            update_session_file(session_file)
        validate_migration()
    except Exception:
        restore_backup(backup_dir, manifest)
        raise

    print(f"Changed SQLite threads: {state_count}, catalog: {catalog_count}, session_meta: {len(state['session_files'])}.")
    print(f"Changed JSON workspace values: {json_count + process_count}, config.toml: {config_count}.")
    print()
    print(SUCCESS_SEPARATOR)
    print("MIGRATION COMPLETED SUCCESSFULLY")
    print(SUCCESS_SEPARATOR)
    print(f"New project: {NEW_PATH}")
    print(f"Backup: {backup_dir}")
    print(f"Restore command: python3 {Path(__file__).name} --restore '{backup_dir}'")
    print("Next step: start Codex again and open the new project path.")
    print(SUCCESS_SEPARATOR)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (MigrationError, OSError, sqlite3.Error, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
