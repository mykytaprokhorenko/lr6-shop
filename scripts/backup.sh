#!/bin/bash
# backup.sh — резервна копія баз даних shop, warehouse і bank у S3 (префікс backups/).
#
# Запускати на інстансі Магазину (лише він має доступ і до RDS, і до S3):
#   sudo /opt/lr6/scripts/backup.sh
# Адреса RDS, користувач, пароль і назва бакета беруться зі змінних середовища служби
# (/etc/shop.env, створюється up.sh) — у цьому файлі і в репозиторії їх немає.
set -euo pipefail
set -a; source /etc/shop.env; set +a

FILE="backup-$(date -u +%Y%m%d-%H%M%S).sql.gz"
python3 /opt/lr6/scripts/dump.py shop warehouse bank | gzip > "/tmp/$FILE"
aws s3 cp "/tmp/$FILE" "s3://$BUCKET/backups/$FILE"
rm -f "/tmp/$FILE"
echo "Резервну копію збережено: s3://$BUCKET/backups/$FILE"
aws s3 ls "s3://$BUCKET/backups/"
