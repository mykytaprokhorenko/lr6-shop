#!/bin/bash
# down.sh — видаляє всі ресурси ЛР6 (EC2, RDS, S3-бакет, security groups).
# Запуск в AWS CloudShell:  ./deploy/down.sh
# Ресурси шукаються за тегом Project=lr6 і за назвами, тож скрипт працює і в новій сесії.
set -uo pipefail
export AWS_PAGER="" AWS_DEFAULT_REGION=us-east-1

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET="lr6-prokhorenko-$ACCOUNT"
DB_ID=lr6-db
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
log() { echo "[$(date +%H:%M:%S)] $*"; }

# 1. Інстанси EC2
IDS=$(aws ec2 describe-instances \
        --filters Name=tag:Project,Values=lr6 Name=instance-state-name,Values=pending,running,stopping,stopped \
        --query 'Reservations[].Instances[].InstanceId' --output text)
if [ -n "$IDS" ]; then
  log "Термінування EC2: $IDS"
  aws ec2 terminate-instances --instance-ids $IDS >/dev/null
  aws ec2 wait instance-terminated --instance-ids $IDS
fi

# 2. RDS (без фінального знімка)
if aws rds describe-db-instances --db-instance-identifier "$DB_ID" >/dev/null 2>&1; then
  log "Видалення RDS $DB_ID (5–10 хв)..."
  aws rds delete-db-instance --db-instance-identifier "$DB_ID" \
    --skip-final-snapshot --delete-automated-backups >/dev/null
  aws rds wait db-instance-deleted --db-instance-identifier "$DB_ID"
fi

# 3. S3-бакет разом з чеками і резервними копіями
if aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
  log "Видалення бакета s3://$BUCKET"
  aws s3 rb "s3://$BUCKET" --force >/dev/null
fi

# 4. Security groups (спершу ті, що посилаються на інші)
for name in lr6-rds-sg lr6-warehouse-sg lr6-bank-sg lr6-shop-sg; do
  id=$(aws ec2 describe-security-groups --filters Name=group-name,Values=$name Name=vpc-id,Values=$VPC \
         --query 'SecurityGroups[0].GroupId' --output text)
  [ "$id" = "None" ] && continue
  for try in $(seq 1 12); do                      # мережеві інтерфейси звільняються не одразу
    aws ec2 delete-security-group --group-id "$id" >/dev/null 2>&1 && { log "Видалено $name ($id)"; break; }
    sleep 10
  done
done
rm -f "$HOME/.lr6-state"

# 5. Перевірка, що нічого не залишилось
echo "--- Залишок ресурсів ЛР6 (усі списки мають бути порожні):"
echo -n "EC2 (не terminated): "; aws ec2 describe-instances --filters Name=tag:Project,Values=lr6 \
  Name=instance-state-name,Values=pending,running,stopping,stopped --query 'Reservations[].Instances[].InstanceId' --output text; echo
echo -n "RDS: "; aws rds describe-db-instances --query "DBInstances[?DBInstanceIdentifier=='$DB_ID'].DBInstanceIdentifier" --output text; echo
echo -n "S3: "; aws s3 ls | grep "$BUCKET"; echo
echo -n "Security groups: "; aws ec2 describe-security-groups --filters Name=tag:Project,Values=lr6 \
  --query 'SecurityGroups[].GroupName' --output text; echo
