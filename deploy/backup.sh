#!/bin/sh
# Ежедневная копия базы: добавьте в crontab строку
#   0 3 * * * cd /opt/my-head-analytics && ./deploy/backup.sh
set -e
mkdir -p backups
docker compose exec -T db pg_dump -U analytics analytics | gzip > "backups/analytics-$(date +%F).sql.gz"
find backups -name 'analytics-*.sql.gz' -mtime +14 -delete
