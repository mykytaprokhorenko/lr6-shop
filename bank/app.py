"""Банк (Bank) — веде рахунки покупців і списує гроші.

Порт 8082, база даних `bank` в RDS MySQL.
Сервіс доступний лише Магазину (security group), з інтернету — ні.

Внутрішній API (проєктується самостійно на рівні 1):
  POST /charge       {"order_id", "user", "amount"} -> 200 {"charged": true, "balance"} | 402 {"error": "insufficient_funds"}
  GET  /balances                                    -> 200 {"u1": 1500, ...}
  POST /admin/reset                                 -> 200 {"status": "ok"}
  GET  /health                                      -> 200 {"status": "ok"}
"""
import os
import time

import pymysql
from flask import Flask, jsonify, request

PORT = int(os.getenv("PORT", "8082"))
DB_NAME = "bank"
# Адреса RDS, користувач і пароль приходять лише зі змінних середовища (/etc/bank.env)
DB_PARAMS = dict(host=os.environ["DB_HOST"], user=os.environ["DB_USER"], password=os.environ["DB_PASS"],
                 connect_timeout=5, cursorclass=pymysql.cursors.DictCursor, autocommit=False)

INITIAL_BALANCE = 1500
USERS = [f"u{i}" for i in range(1, 21)]          # покупці u1..u20

app = Flask(__name__)


def db():
    return pymysql.connect(database=DB_NAME, **DB_PARAMS)


def init_db():
    """Створює базу і таблиці під час запуску (CREATE ... IF NOT EXISTS)."""
    for attempt in range(60):
        try:
            conn = pymysql.connect(**DB_PARAMS)
            break
        except pymysql.MySQLError as e:
            print(f"DB not ready ({e}), retry {attempt + 1}/60", flush=True)
            time.sleep(10)
    else:
        raise SystemExit("cannot connect to DB")
    with conn.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS {DB_NAME}")
        cur.execute(f"USE {DB_NAME}")
        cur.execute("""CREATE TABLE IF NOT EXISTS accounts (
                         user_id VARCHAR(20) PRIMARY KEY,
                         balance INT NOT NULL CHECK (balance >= 0))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS payments (
                         order_id   VARCHAR(36) PRIMARY KEY,
                         user_id    VARCHAR(20) NOT NULL,
                         amount     INT NOT NULL,
                         created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        for u in USERS:
            cur.execute("INSERT IGNORE INTO accounts (user_id, balance) VALUES (%s, %s)", (u, INITIAL_BALANCE))
    conn.commit()
    conn.close()


@app.post("/charge")
def charge():
    body = request.get_json(silent=True) or {}
    order_id, user, amount = body.get("order_id"), body.get("user"), int(body.get("amount", 0))
    if not order_id or not user or amount <= 0:
        return jsonify(error="bad_request"), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            # Повторний запит з тим самим order_id не списує гроші вдруге (ідемпотентність)
            cur.execute("SELECT amount FROM payments WHERE order_id = %s", (order_id,))
            if cur.fetchone():
                cur.execute("SELECT balance FROM accounts WHERE user_id = %s", (user,))
                return jsonify(charged=True, balance=cur.fetchone()["balance"]), 200
            # АТОМАРНЕ списання: перевірка «чи вистачає грошей» і зміна балансу в ОДНОМУ UPDATE.
            # MySQL блокує рядок рахунку, тому два одночасні замовлення одного покупця
            # виконуються по черзі, і друге вже бачить зменшений баланс.
            n = cur.execute("UPDATE accounts SET balance = balance - %s WHERE user_id = %s AND balance >= %s",
                            (amount, user, amount))
            if n == 0:
                conn.rollback()
                cur.execute("SELECT 1 FROM accounts WHERE user_id = %s", (user,))
                if cur.fetchone() is None:
                    return jsonify(error="unknown_user"), 404
                print(f"charge {order_id}: {user} insufficient_funds", flush=True)
                return jsonify(error="insufficient_funds"), 402
            cur.execute("INSERT INTO payments (order_id, user_id, amount) VALUES (%s, %s, %s)",
                        (order_id, user, amount))
            cur.execute("SELECT balance FROM accounts WHERE user_id = %s", (user,))
            balance = cur.fetchone()["balance"]
        conn.commit()
        print(f"charge {order_id}: {user} -{amount}, balance {balance}", flush=True)
        return jsonify(charged=True, balance=balance), 200
    finally:
        conn.close()


@app.get("/balances")
def balances():
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, balance FROM accounts ORDER BY CAST(SUBSTRING(user_id, 2) AS UNSIGNED)")
            return jsonify({r["user_id"]: r["balance"] for r in cur.fetchall()}), 200
    finally:
        conn.close()


@app.post("/admin/reset")
def admin_reset():
    conn = db()
    try:
        with conn.cursor() as cur:
            for u in USERS:
                cur.execute("INSERT INTO accounts (user_id, balance) VALUES (%s, %s) "
                            "ON DUPLICATE KEY UPDATE balance = VALUES(balance)", (u, INITIAL_BALANCE))
            cur.execute("DELETE FROM payments")
        conn.commit()
        print("admin reset: balances restored", flush=True)
        return jsonify(status="ok"), 200
    finally:
        conn.close()


@app.get("/health")
def health():
    return jsonify(status="ok", service="bank"), 200


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
