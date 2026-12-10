# ЛР6 — хмарний сервіс з розподіленим зберіганням даних (рівень 1)

Лабораторна робота №6 з дисципліни «Розподілені бази даних та хмарні сховища» (ХНУ ім. В. Н. Каразіна).
Виконав: Прохоренко Микита, КС-32. Обраний рівень складності — **1 (базовий)**.

Інтернет-магазин продає 10 зарядних станцій; 20 покупців одночасно натискають «Купити».
Система з трьох сервісів на окремих EC2, спільної RDS MySQL і S3 не допускає перепродажу
та подвійного списання грошей.

## Архітектура

| Сервіс | Порт | База в RDS | Хто може звертатися |
|---|---|---|---|
| Магазин (`shop/`) | 8080 | `shop` (замовлення) | будь-хто з інтернету |
| Склад (`warehouse/`) | 8081 | `warehouse` (залишки, резерви) | лише security group Магазину |
| Банк (`bank/`) | 8082 | `bank` (рахунки, платежі) | лише security group Магазину |
| RDS MySQL | 3306 | — | лише security groups трьох сервісів |
| S3 | — | `receipts/<order_id>.json` — чеки, `backups/` — резервні копії баз | Магазин (через LabInstanceProfile) |

SSH (порт 22) відкритий лише з IP-адреси, переданої в `up.sh`.
Кожен сервіс працює лише зі своєю базою; до чужих даних — лише через HTTP API іншого сервісу.

### Обробка `POST /orders`
1. Магазин записує замовлення зі статусом `PENDING`.
2. Склад резервує товар **одним атомарним** `UPDATE stock SET qty = qty - ? WHERE product = ? AND qty >= ?` → 409, якщо не вистачає.
3. Банк списує гроші **одним атомарним** `UPDATE accounts SET balance = balance - ? WHERE user_id = ? AND balance >= ?` → 402, якщо не вистачає (тоді Магазин просить Склад повернути товар).
4. Магазин ставить `CONFIRMED`, кладе чек у S3 і повертає 201.

## Розгортання (AWS Academy Learner Lab, us-east-1)

Потрібно: запущена сесія Learner Lab, пара ключів EC2 `prokhorenko-key` (або інша — через `KEY_NAME=...`).
Усі команди виконуються в **AWS CloudShell** — облікові дані Learner Lab там уже налаштовані.

```bash
git clone https://github.com/mykytaprokhorenko/lr6-shop.git
cd lr6-shop
chmod +x deploy/*.sh scripts/*.sh
./deploy/up.sh <ваша-публічна-IP>        # ~15 хв: security groups, S3, RDS, 3 × EC2
set -a; source ~/.lr6-state; set +a; echo $SHOP   # адреса Магазину (SHOP, BUCKET)
```

`up.sh` створює всі ресурси без ручних дій у консолі. На кожному EC2 user data встановлює залежності,
клонує цей репозиторій і запускає сервіс як службу systemd (`Restart=always`).
Пароль до бази генерується під час розгортання і передається сервісам лише через змінні
середовища (`/etc/<сервіс>.env` на інстансі) — у репозиторії його немає.

Видалення всіх ресурсів:

```bash
./deploy/down.sh
```

## API Магазину

```bash
curl -X POST $SHOP/admin/reset
curl -X POST $SHOP/orders -H "Content-Type: application/json" -d '{"user": "u1", "product": "p1", "qty": 1}'
curl $SHOP/orders/<order_id>
curl $SHOP/state
```

Початкові дані: товар `p1` «Зарядна станція» — 10 шт. по 1000 грн; покупці `u1`–`u20` — по 1500 грн.

## Сценарії рівня 1

```bash
set -a; source ~/.lr6-state; set +a

# 1.1 Звичайна покупка
curl -X POST $SHOP/admin/reset
curl -X POST $SHOP/orders -H "Content-Type: application/json" -d '{"user": "u1", "product": "p1", "qty": 1}'
curl $SHOP/state

# 1.2 Розпродаж: спершу «наївне» резервування (SELECT, пауза 0,2 с, UPDATE), потім атомарне
curl -X POST $SHOP/admin/naive -H "Content-Type: application/json" -d '{"on": true}'
curl -X POST $SHOP/admin/reset && ./scripts/load.sh 20 && ./scripts/check.sh
curl -X POST $SHOP/admin/naive -H "Content-Type: application/json" -d '{"on": false}'
curl -X POST $SHOP/admin/reset && ./scripts/load.sh 20 && ./scripts/check.sh

# 1.3 Подвійне натискання
curl -X POST $SHOP/admin/reset && ./scripts/double.sh && ./scripts/check.sh
```

Резервна копія баз у S3 (на інстансі Магазину, по SSH):

```bash
sudo /opt/lr6/scripts/backup.sh
```

## Структура репозиторію

```
shop/app.py         Магазин (Flask)
warehouse/app.py    Склад (Flask)
bank/app.py         Банк (Flask)
deploy/up.sh        розгортання всієї системи (AWS CLI)
deploy/down.sh      видалення всіх ресурсів
scripts/load.sh     навантаження: N одночасних покупців
scripts/double.sh   подвійне натискання
scripts/check.sh    перевірки інваріантів за GET /state
scripts/backup.sh   резервна копія баз у S3 (backups/)
scripts/dump.py     SQL-дамп баз (для backup.sh)
```
