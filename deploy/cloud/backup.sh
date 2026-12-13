#!/usr/bin/env bash
# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Daily PostgreSQL backup for the cloud control plane.
# Install as /opt/keeper-cloud/backup.sh and schedule with cron:
#   0 3 * * * root /opt/keeper-cloud/backup.sh >> /var/log/keeper-cloud-backup.log 2>&1
set -euo pipefail

APP_DIR="${KEEPER_CLOUD_APP_DIR:-/opt/keeper-cloud}"
BACKUP_DIR="${KEEPER_CLOUD_BACKUP_DIR:-/var/backups/keeper-cloud}"
RETENTION_DAYS="${KEEPER_CLOUD_BACKUP_RETENTION_DAYS:-14}"

mkdir -p "$BACKUP_DIR"
cd "$APP_DIR/deploy/cloud"

stamp="$(date +%Y%m%d-%H%M%S)"
target="$BACKUP_DIR/keeper-$stamp.sql.gz"
docker compose exec -T postgres pg_dump -U keeper -d keeper | gzip > "$target"
gzip -t "$target"
chmod 600 "$target"

find "$BACKUP_DIR" -name 'keeper-*.sql.gz' -type f -mtime "+$RETENTION_DAYS" -delete
echo "backup ok: $target ($(du -h "$target" | cut -f1))"
