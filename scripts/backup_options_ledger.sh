#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

mkdir -p data/backups
BACKUP_FILE="data/backups/options_brier_$(date +%Y%m%d).db"
sqlite3 "${OPTIONS_DB_PATH:-data/options_brier_ledger.db}" ".backup '${BACKUP_FILE}'"
echo "Atomic SQLite WAL backup completed: ${BACKUP_FILE}"
