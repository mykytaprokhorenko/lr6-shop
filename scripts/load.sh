#!/bin/bash
# load.sh — скрипт навантаження для сценарію 1.2 «Розпродаж».
# N різних покупців (u1..uN) ОДНОЧАСНО купують по одній станції p1.
# Кожен запит запускається у фоні (&), wait чекає завершення всіх — як у ЛР4.
#
# Використання:  SHOP=http://<IP>:8080 ./scripts/load.sh [N=20]
#   (у CloudShell після up.sh:  source ~/.lr6-state && ./scripts/load.sh)
set -u
# адреса Магазину: зі змінної SHOP або з файлу ~/.lr6-state, який створює up.sh
[ -z "${SHOP:-}" ] && [ -f "$HOME/.lr6-state" ] && source "$HOME/.lr6-state"
SHOP="${SHOP:?Задайте адресу Магазину: export SHOP=http://<IP>:8080}"
N="${1:-20}"
OUT=$(mktemp -d)

echo "Запуск $N одночасних замовлень на $SHOP ..."
START=$(date +%s.%N)
for i in $(seq 1 "$N"); do
  curl -s -o "$OUT/$i.body" -w "%{http_code} %{time_total}\n" -X POST "$SHOP/orders" \
       -H "Content-Type: application/json" \
       -d "{\"user\": \"u$i\", \"product\": \"p1\", \"qty\": 1}" > "$OUT/$i.code" &
done
wait
END=$(date +%s.%N)

echo "--- Відповіді покупцям:"
for i in $(seq 1 "$N"); do
  printf "u%-3s %s  %s\n" "$i" "$(cut -d' ' -f1 "$OUT/$i.code")" "$(cat "$OUT/$i.body")"
done
echo "--- Підсумок за HTTP-кодами (кількість код):"
cut -d' ' -f1 "$OUT"/*.code | sort | uniq -c
awk '{s += $2} END {printf "Середній час одного замовлення: %.3f с\n", s / NR}' "$OUT"/*.code
awk -v s="$START" -v e="$END" 'BEGIN {printf "Загальний час: %.3f с\n", e - s}'
rm -rf "$OUT"
