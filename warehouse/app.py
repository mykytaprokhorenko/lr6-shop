"""Склад (Warehouse) — веде облік залишків товару.

Порт 8081, база даних `warehouse` в RDS MySQL.
Сервіс доступний лише Магазину (security group), з інтернету — ні.

Внутрішній API (проєктується самостійно на рівні 1):
  POST /reserve        {"order_id", "product", "qty"} -> 200 {"reserved": true, "price"} | 409 {"error": "out_of_stock"}
  POST /release        {"order_id"}                   -> 200 {"released": true|false}
  GET  /stock                                         -> 200 {"p1": 10, ...}
  POST /admin/reset                                   -> 200 {"status": "ok"}
  POST /admin/naive    {"on": true|false}             -> 200 {"naive": ...}   (лише для сценарію 1.2)
  GET  /health                                        -> 200 {"status": "ok"}
"""
import os
import time

import pymysql
from flask import Flask, jsonify, request

PORT = int(os.getenv("PORT", "8081"))
DB_NAME = "warehouse"
# Адреса RDS, користувач і пароль приходять лише зі змінних середовища (/etc/warehouse.env)
DB_PARAMS = dict(host=os.environ["DB_HOST"], user=os.environ["DB_USER"], password=os.environ["DB_PASS"],
                 connect_timeout=5, cursorclass=pymysql.cursors.DictCursor, autocommit=False)

INITIAL_STOCK = [("p1", "Зарядна станція", 1000, 10)]   # (товар, назва, ціна, кількість)

# «Наївний» режим резервування (перевірка і зміна окремими запитами).
# Вмикається лише для демонстрації перепродажу в сценарії 1.2.
NAIVE = {"on": False}

app = Flask(__name__)


def db():
    return pymysql.connect(database=DB_NAME, **DB_PARAMS)


def init_db():
    """Створює базу і таблиці під час запуску (CREATE ... IF NOT EXISTS)."""
    for attempt in range(60):                      # RDS може бути ще недоступна — чекаємо до 10 хв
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
        cur.execute("""CREATE TABLE IF NOT EXISTS stock (
                         product VARCHAR(20) PRIMARY KEY,
                         name    VARCHAR(100) NOT NULL,
                         price   INT NOT NULL,
                         qty     INT NOT NULL CHECK (qty >= 0))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS reservations (
                         order_id   VARCHAR(36) PRIMARY KEY,
                         product    VARCHAR(20) NOT NULL,
                         qty        INT NOT NULL,
                         state      VARCHAR(10) NOT NULL,          -- RESERVED | RELEASED
                         created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        for row in INITIAL_STOCK:
            cur.execute("INSERT IGNORE INTO stock (product, name, price, qty) VALUES (%s, %s, %s, %s)", row)
    conn.commit()
    conn.close()


def reserve_atomic(cur, product, qty):
    """Правильна версія: перевірка залишку і його зменшення — ОДИН атомарний UPDATE.

    Умова `qty >= %s` перевіряється самою MySQL у момент зміни рядка (рядок блокується),
    тому два паралельні запити не можуть обидва забрати останню станцію.
    rowcount = 1 — товар зарезервовано, 0 — не вистачило.
    """
    n = cur.execute("UPDATE stock SET qty = qty - %s WHERE product = %s AND qty >= %s",
                    (qty, product, qty))
    return n == 1


def reserve_naive(cur, product, qty):
    """НЕПРАВИЛЬНА версія для сценарію 1.2: «перевірити, потім діяти» (check-then-act).

    Залишок читається окремим SELECT, потім пауза 0,2 с, потім записується нове значення.
    За цей час інші покупці встигають прочитати той самий залишок — і товар продається
    більше разів, ніж його є (втрачене оновлення, як у ЛР4).
    """
    cur.execute("SELECT qty FROM stock WHERE product = %s", (product,))
    current = cur.fetchone()["qty"]
    time.sleep(0.2)
    if current < qty:
        return False
    cur.execute("UPDATE stock SET qty = %s WHERE product = %s", (current - qty, product))
    return True


@app.post("/reserve")
def reserve():
    body = request.get_json(silent=True) or {}
    order_id, product, qty = body.get("order_id"), body.get("product"), int(body.get("qty", 1))
    if not order_id or not product or qty <= 0:
        return jsonify(error="bad_request"), 400
    conn = db()
    try:
        with conn.cursor() as cur:
            # Повторний запит з тим самим order_id нічого не змінює (ідемпотентність)
            cur.execute("SELECT state FROM reservations WHERE order_id = %s", (order_id,))
            if cur.fetchone():
                cur.execute("SELECT price FROM stock WHERE product = %s", (product,))
                return jsonify(reserved=True, price=cur.fetchone()["price"]), 200
            cur.execute("SELECT price FROM stock WHERE product = %s", (product,))
            row = cur.fetchone()
            if row is None:
                return jsonify(error="unknown_product"), 404
            ok = reserve_naive(cur, product, qty) if NAIVE["on"] else reserve_atomic(cur, product, qty)
            if not ok:
                conn.rollback()
                print(f"reserve {order_id}: out_of_stock", flush=True)
                return jsonify(error="out_of_stock"), 409
            cur.execute("INSERT INTO reservations (order_id, product, qty, state) VALUES (%s, %s, %s, 'RESERVED')",
                        (order_id, product, qty))
        conn.commit()
        print(f"reserve {order_id}: {product} x{qty} RESERVED (naive={NAIVE['on']})", flush=True)
        return jsonify(reserved=True, price=row["price"]), 200
    finally:
        conn.close()


@app.post("/release")
def release():
    """Повертає зарезервований товар на склад (якщо Банк не списав гроші)."""
    order_id = (request.get_json(silent=True) or {}).get("order_id")
    conn = db()
    try:
        with conn.cursor() as cur:
            # FOR UPDATE блокує рядок резерву, щоб товар не повернули двічі
            cur.execute("SELECT product, qty, state FROM reservations WHERE order_id = %s FOR UPDATE", (order_id,))
            r = cur.fetchone()
            if r is None or r["state"] != "RESERVED":
                conn.rollback()
                return jsonify(released=False), 200
            cur.execute("UPDATE stock SET qty = qty + %s WHERE product = %s", (r["qty"], r["product"]))
            cur.execute("UPDATE reservations SET state = 'RELEASED' WHERE order_id = %s", (order_id,))
        conn.commit()
        print(f"release {order_id}: {r['product']} x{r['qty']} returned to stock", flush=True)
        return jsonify(released=True), 200
    finally:
        conn.close()


@app.get("/stock")
def stock():
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT product, qty FROM stock ORDER BY product")
            return jsonify({r["product"]: r["qty"] for r in cur.fetchall()}), 200
    finally:
        conn.close()


@app.post("/admin/reset")
def admin_reset():
    conn = db()
    try:
        with conn.cursor() as cur:
            for product, name, price, qty in INITIAL_STOCK:
                cur.execute("UPDATE stock SET name = %s, price = %s, qty = %s WHERE product = %s",
                            (name, price, qty, product))
            cur.execute("DELETE FROM reservations")
        conn.commit()
        print("admin reset: stock restored", flush=True)
        return jsonify(status="ok"), 200
    finally:
        conn.close()


@app.post("/admin/naive")
def admin_naive():
    NAIVE["on"] = bool((request.get_json(silent=True) or {}).get("on"))
    print(f"naive reservation mode: {NAIVE['on']}", flush=True)
    return jsonify(naive=NAIVE["on"]), 200


@app.get("/health")
def health():
    return jsonify(status="ok", service="warehouse"), 200


if __name__ == "__main__":
    init_db()
    # threaded=True — кожен запит обробляється в окремому потоці, тож покупці справді паралельні
    app.run(host="0.0.0.0", port=PORT, threaded=True)
