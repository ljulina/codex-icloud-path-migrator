# Codex iCloud Path Migrator

An unofficial, one-file migration utility for macOS that re-associates local
Codex chats after moving a project from iCloud Drive to a local `~/Developer`
directory.

> [!CAUTION]
> This tool modifies undocumented Codex metadata and SQLite databases. Codex's
> internal storage format may change at any time. Back up your data, review the
> script, and use it entirely at your own risk. The authors and contributors
> provide no warranty and accept no liability for lost chats, corrupted local
> state, overwritten metadata, or any other damage.

This project is not affiliated with, endorsed by, or supported by OpenAI.

## Why this exists

Keeping an actively developed repository in iCloud Drive can be risky. A large
number of small file updates, generated files, Git operations, and concurrent
sync activity can lead to conflicts or stale copies. Moving the repository to a
normal local directory avoids that sync layer.

However, local Codex tasks record the project's absolute working directory. If
a repository is moved from:

```text
/Users/alice/Library/Mobile Documents/com~apple~CloudDocs/Developer/MyProject
```

to:

```text
/Users/alice/Developer/MyProject
```

Codex treats the destination as another local project. Existing chats remain
associated with the old path and may disappear from the new project's task
list. This script updates the relevant local metadata so those chats follow the
project to its new location.

## Supported scenario

- macOS;
- a local Codex installation using the currently observed metadata layout;
- source directory:
  `~/Library/Mobile Documents/com~apple~CloudDocs/Developer/<project>`;
- destination directory: `~/Developer/<project>`;
- the same project directory name before and after the move;
- Python 3.9 or newer.

The script was tested with ChatGPT desktop version `26.707.72221`. It is not a
general-purpose path migration tool and may not work with later Codex versions.

## What the script changes

The migration is deliberately narrow:

- `~/.codex/state_5.sqlite`: matching `threads.cwd` values;
- `~/.codex/sqlite/codex-dev.db`: matching local thread catalog and automation
  paths;
- Codex global JSON state: values exactly equal to the old workspace path;
- `process_manager/chat_processes.json`: exact matching `cwd` values;
- `config.toml`: the matching project key;
- JSONL session files: only `payload.cwd` in the first `session_meta` record.

It does **not** replace paths inside chat messages, prompts, log text, source
files, Git history, or arbitrary binary data.

Before writing, the script creates a timestamped backup containing all affected
text files and consistent SQLite backups.

## Usage

### 1. Copy the project first

Copy the complete project directory, including `.git`, from iCloud Drive to
`~/Developer`. Verify the new copy before migrating Codex metadata.

Do not delete the original project yet.

### 2. Configure the script

Open `migrate_codex_path.py` and replace these two values:

```python
USERNAME = "**username**"
PROJECT = "**project**"
```

For example:

```python
USERNAME = "alice"
PROJECT = "MyProject"
```

`USERNAME` must be the current macOS account name. `PROJECT` must be the
directory name used in both locations.

### 3. Preview the migration

The preview is read-only and may be run while Codex is open:

```bash
python3 migrate_codex_path.py --check
```

Review the old and new paths and the reported metadata counts.

### 4. Quit Codex and ChatGPT

Use `Cmd+Q` to quit both applications completely. The migration refuses to run
while either main process is active.

### 5. Run the migration

From Terminal:

```bash
python3 migrate_codex_path.py
```

Alternatively, make the file executable and run it directly:

```bash
chmod +x migrate_codex_path.py
./migrate_codex_path.py
```

On success, the script prints `Done`, the number of changed records, and the
backup location. Start Codex again and open the project under `~/Developer`.

## Restoring a backup

Quit Codex and ChatGPT with `Cmd+Q`, then restore the latest backup:

```bash
python3 migrate_codex_path.py --restore
```

To restore a specific backup:

```bash
python3 migrate_codex_path.py --restore \
  ~/.codex-MyProject-path-backup-YYYYMMDD-HHMMSS
```

Before restoring, the script creates another snapshot of the current state in a
directory named `.codex-<project>-before-restore-<timestamp>`.

> [!WARNING]
> A restore puts the files and databases back into their exact pre-migration
> state. Codex activity created after the migration can therefore disappear
> from the restored local index. Restore promptly if needed, and preserve the
> automatically created pre-restore snapshot.

## Safety properties

- preview mode performs no writes;
- the migration stops if configuration placeholders were not replaced;
- the configured username must match the current macOS home directory;
- Codex and ChatGPT must be closed before migration or restore;
- SQLite changes use database transactions;
- JSON is parsed and updated structurally;
- chat text is not globally searched and replaced;
- an unexpected schema or incomplete migration raises an error;
- a failed migration automatically restores its initial backup.

These safeguards reduce risk but cannot make an unofficial migration of
undocumented internal state completely safe.

## License and disclaimer

Released under the [MIT License](LICENSE).

The software is provided "as is", without warranty of any kind. You are solely
responsible for reviewing the code, creating independent backups, and deciding
whether it is appropriate for your system and Codex version.
