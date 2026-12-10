#!/bin/bash
# up.sh — одна команда піднімає всю систему ЛР6 в AWS Academy Learner Lab (регіон us-east-1).
#
# Запуск в AWS CloudShell (облікові дані Learner Lab там уже є):
#   ./deploy/up.sh <ваша-публічна-IP>
# Свою IP можна дізнатися на ПК: curl.exe -s https://checkip.amazonaws.com
#
# Створює: 4 security groups, S3-бакет, RDS MySQL і 3 інстанси EC2 (Склад, Банк, Магазин).
# Програмне забезпечення на EC2 встановлюється через user data: git clone цього репозиторію,
# встановлення залежностей і запуск сервісу як служби systemd з Restart=always.
# Пароль до бази генерується тут і передається сервісам лише через змінні середовища.
set -euo pipefail
export AWS_PAGER="" AWS_DEFAULT_REGION=us-east-1

MY_IP="${1:?Використання: ./deploy/up.sh <ваша-публічна-IP>}"
REPO_URL="${REPO_URL:-https://github.com/mykytaprokhorenko/lr6-shop.git}"
KEY_NAME="${KEY_NAME:-prokhorenko-key}"          # пара ключів для SSH (створена в ЛР1)
TYPE=t3.micro
DB_ID=lr6-db
DB_USER=admin
DB_PASS="$(openssl rand -hex 16)"                 # випадковий пароль, у репозиторій не потрапляє
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET="lr6-prokhorenko-$ACCOUNT"
STATE="$HOME/.lr6-state"                          # ідентифікатори створених ресурсів (поза репозиторієм)

log() { echo "[$(date +%H:%M:%S)] $*"; }

if [ -f "$STATE" ]; then
  echo "Система вже піднята (існує $STATE). Спершу виконайте ./deploy/down.sh"; exit 1
fi
aws ec2 describe-key-pairs --key-names "$KEY_NAME" >/dev/null
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
AMI=$(aws ec2 describe-images --owners amazon \
        --filters "Name=name,Values=al2023-ami-2023*-kernel-*-x86_64" "Name=state,Values=available" \
        --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)
log "VPC $VPC, AMI $AMI (Amazon Linux 2023), бакет $BUCKET"
echo "BUCKET=$BUCKET" > "$STATE"

# ---------------------------------------------------------------- 1. Security groups
sg() {
  aws ec2 create-security-group --group-name "$1" --description "$2" --vpc-id "$VPC" \
    --tag-specifications "ResourceType=security-group,Tags=[{Key=Project,Value=lr6},{Key=Name,Value=$1}]" \
    --query GroupId --output text
}
allow_cidr() { aws ec2 authorize-security-group-ingress --group-id "$1" --protocol tcp --port "$2" --cidr "$3" >/dev/null; }
allow_sg()   { aws ec2 authorize-security-group-ingress --group-id "$1" --protocol tcp --port "$2" --source-group "$3" >/dev/null; }

SG_SHOP=$(sg lr6-shop-sg      "LR6 shop: 8080 from internet, 22 from my IP")
SG_WH=$(sg   lr6-warehouse-sg "LR6 warehouse: 8081 only from shop SG, 22 from my IP")
SG_BANK=$(sg lr6-bank-sg      "LR6 bank: 8082 only from shop SG, 22 from my IP")
SG_RDS=$(sg  lr6-rds-sg       "LR6 RDS: 3306 only from service SGs")
printf 'SG_SHOP=%s\nSG_WH=%s\nSG_BANK=%s\nSG_RDS=%s\n' "$SG_SHOP" "$SG_WH" "$SG_BANK" "$SG_RDS" >> "$STATE"

allow_cidr "$SG_SHOP" 8080 0.0.0.0/0              # Магазин доступний з інтернету
allow_sg   "$SG_WH"   8081 "$SG_SHOP"             # Склад — лише від Магазину
allow_sg   "$SG_BANK" 8082 "$SG_SHOP"             # Банк — лише від Магазину
for g in "$SG_SHOP" "$SG_WH" "$SG_BANK"; do
  allow_cidr "$g" 22 "$MY_IP/32"                  # SSH — лише з моєї IP-адреси
  allow_sg "$SG_RDS" 3306 "$g"                    # RDS — лише від security groups сервісів
done
log "Security groups: shop $SG_SHOP, warehouse $SG_WH, bank $SG_BANK, rds $SG_RDS"

# ---------------------------------------------------------------- 2. S3-бакет
aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1 || aws s3 mb "s3://$BUCKET" >/dev/null
log "S3: s3://$BUCKET"

# ---------------------------------------------------------------- 3. RDS MySQL (Single-AZ)
aws rds create-db-instance --db-instance-identifier "$DB_ID" --engine mysql \
  --db-instance-class db.t4g.micro --allocated-storage 20 --storage-type gp2 \
  --master-username "$DB_USER" --master-user-password "$DB_PASS" \
  --vpc-security-group-ids "$SG_RDS" --no-publicly-accessible --no-multi-az \
  --backup-retention-period 0 --no-deletion-protection \
  --tags Key=Project,Value=lr6 >/dev/null
echo "DB_ID=$DB_ID" >> "$STATE"
log "RDS $DB_ID створюється (5–10 хв)..."
aws rds wait db-instance-available --db-instance-identifier "$DB_ID"
DB_HOST=$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
            --query 'DBInstances[0].Endpoint.Address' --output text)
log "RDS доступна: $DB_HOST"

# ---------------------------------------------------------------- 4. EC2 з user data
# user data: встановлює залежності, клонує репозиторій, пише змінні середовища в /etc/<сервіс>.env
# і запускає сервіс як службу systemd з Restart=always
userdata() {   # $1 = сервіс, $2 = порт, $3 = додаткові змінні середовища
cat <<EOF
#!/bin/bash
dnf install -y git python3-pip
git clone $REPO_URL /opt/lr6
pip3 install --ignore-installed -r /opt/lr6/requirements.txt
cat > /etc/$1.env <<'ENV'
PORT=$2
DB_HOST=$DB_HOST
DB_USER=$DB_USER
DB_PASS=$DB_PASS
AWS_DEFAULT_REGION=us-east-1
$3
ENV
chmod 600 /etc/$1.env
cat > /etc/systemd/system/$1.service <<'UNIT'
[Unit]
Description=LR6 $1 service
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/$1.env
ExecStart=/usr/bin/python3 /opt/lr6/$1/app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now $1
EOF
}

launch() {     # $1 = сервіс, $2 = security group, $3 = файл user data
  aws ec2 run-instances --image-id "$AMI" --instance-type "$TYPE" --key-name "$KEY_NAME" \
    --security-group-ids "$2" --iam-instance-profile Name=LabInstanceProfile \
    --user-data "file://$3" \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=lr6-$1},{Key=Project,Value=lr6}]" \
    --query 'Instances[0].InstanceId' --output text
}
private_ip() { aws ec2 describe-instances --instance-ids "$1" --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text; }
public_ip()  { aws ec2 describe-instances --instance-ids "$1" --query 'Reservations[0].Instances[0].PublicIpAddress' --output text; }

TMP=$(mktemp -d)
userdata warehouse 8081 "" > "$TMP/warehouse.sh"
userdata bank      8082 "" > "$TMP/bank.sh"
ID_WH=$(launch warehouse "$SG_WH" "$TMP/warehouse.sh")
ID_BANK=$(launch bank "$SG_BANK" "$TMP/bank.sh")
printf 'ID_WH=%s\nID_BANK=%s\n' "$ID_WH" "$ID_BANK" >> "$STATE"
aws ec2 wait instance-running --instance-ids "$ID_WH" "$ID_BANK"
WH_IP=$(private_ip "$ID_WH"); BANK_IP=$(private_ip "$ID_BANK")
log "Склад $ID_WH ($WH_IP), Банк $ID_BANK ($BANK_IP)"

# Магазин отримує приватні адреси Складу і Банку та назву бакета через змінні середовища
userdata shop 8080 "WAREHOUSE_URL=http://$WH_IP:8081
BANK_URL=http://$BANK_IP:8082
BUCKET=$BUCKET" > "$TMP/shop.sh"
ID_SHOP=$(launch shop "$SG_SHOP" "$TMP/shop.sh")
echo "ID_SHOP=$ID_SHOP" >> "$STATE"
rm -rf "$TMP"                                     # файли user data містили пароль — видаляємо
aws ec2 wait instance-running --instance-ids "$ID_SHOP"
SHOP_IP=$(public_ip "$ID_SHOP")
echo "SHOP=http://$SHOP_IP:8080" >> "$STATE"
log "Магазин $ID_SHOP ($SHOP_IP)"

# ---------------------------------------------------------------- 5. Очікування готовності сервісів
log "Чекаю, поки сервіси встановляться і запустяться (2–5 хв)..."
for i in $(seq 1 60); do
  if curl -s -m 5 "http://$SHOP_IP:8080/state" | grep -q '"stock"'; then
    log "Систему піднято. Магазин: http://$SHOP_IP:8080"
    curl -s "http://$SHOP_IP:8080/state"; echo
    echo "Щоб працювати з адресою Магазину: set -a; source ~/.lr6-state; set +a; echo \$SHOP"
    exit 0
  fi
  sleep 10
done
log "Магазин не відповів за 10 хв — перевірте журнал: sudo journalctl -u shop (по SSH на $SHOP_IP)"
exit 1
