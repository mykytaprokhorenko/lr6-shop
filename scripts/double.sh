#!/bin/bash
# double.sh — сценарій 1.3 «Подвійне натискання».
# Покупець u1 ОДНОЧАСНО надсилає два замовлення; грошей у нього вистачає лише на одне.
#
# Використання:  SHOP=http://<IP>:8080 ./scripts/double.sh
set -u
# адреса Магазину: зі змінної SHOP або з файлу ~/.lr6-state, який створює up.sh
[ -z "${SHOP:-}" ] && [ -f "$HOME/.lr6-state" ] && source "$HOME/.lr6-state"
SHOP="${SHOP:?Задайте адресу Магазину: export SHOP=http://<IP>:8080}"
OUT=$(mktemp -d)

for i in 1 2; do
  curl -s -o "$OUT/$i.body" -w "%{http_code}" -X POST "$SHOP/orders" \
       -H "Content-Type: application/json" \
       -d '{"user": "u1", "product": "p1", "qty": 1}' > "$OUT/$i.code" &
done
wait

for i in 1 2; do
  echo "Замовлення $i: HTTP $(cat "$OUT/$i.code")  $(cat "$OUT/$i.body")"
done
rm -rf "$OUT"
