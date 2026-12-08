#!/usr/bin/env bash
# Daily database backup: ~/mfi-backups/mfi-YYYY-MM-DD.dump, keeps the last 14.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p "$HOME/mfi-backups"
docker compose exec -T db pg_dump -U mfi -d mfi -Fc > "$HOME/mfi-backups/mfi-$(date +%F).dump"
ls -1t "$HOME"/mfi-backups/mfi-*.dump | tail -n +15 | xargs -r rm --
echo "$(date) backup ok"
