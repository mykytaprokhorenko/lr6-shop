#!/bin/bash
# check.sh — перевірки з розділу 8 завдання за результатом GET /state.
#
# Використання:  SHOP=http://<IP>:8080 ./scripts/check.sh
set -u
# адреса Магазину: зі змінної SHOP або з файлу ~/.lr6-state, який створює up.sh
[ -z "${SHOP:-}" ] && [ -f "$HOME/.lr6-state" ] && source "$HOME/.lr6-state"
SHOP="${SHOP:?Задайте адресу Магазину: export SHOP=http://<IP>:8080}"

curl -s "$SHOP/state" | python3 -c '
import json, sys
INITIAL_STOCK, INITIAL_BALANCE, PRICE, USERS = 10, 1500, 1000, 20
s = json.load(sys.stdin)
stock = s["stock"]["p1"]
balances = s["balances"]
orders = s["orders"]
confirmed = orders.get("CONFIRMED", 0)
charged = INITIAL_BALANCE * USERS - sum(balances.values())

print("GET /state:", json.dumps(s, ensure_ascii=False))
print(f"Підтверджено замовлень: {confirmed}, залишок на складі: {stock}, списано: {charged} грн")
checks = [
    ("залишок на складі не від’ємний", stock >= 0),
    ("продано + залишок = 10", confirmed + stock == INITIAL_STOCK),
    ("баланс жодного покупця не від’ємний", min(balances.values()) >= 0),
    ("списано = підтверджені × 1000 грн", charged == confirmed * PRICE),
    ("немає замовлень у стані PENDING", orders.get("PENDING", 0) == 0),
]
for name, ok in checks:
    print(("OK    " if ok else "FAIL  ") + name)
'
