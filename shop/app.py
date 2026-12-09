"""Магазин (Shop) — приймає замовлення покупців і керує їх виконанням.

Порт 8080, база даних `shop` в RDS MySQL, чеки — у бакеті S3 (receipts/<order_id>.json).
Єдиний сервіс, доступний з інтернету. Зі Складом і Банком спілкується лише через їхній HTTP API.

Зовнішній API (контракт з розділу 5 завдання):
  POST /orders        {"user": "u1", "product": "p1", "qty": 1}
                      -> 201 {"order_id", "status": "CONFIRMED"} | 409 out_of_stock | 402 insufficient_funds
                         | 503 service_unavailable
  GET  /orders/<id>   -> 200 {"order_id", "user", "product", "qty", "status"}
  GET  /state         -> 200 {"stock": {...}, "balances": {...}, "orders": {"CONFIRMED", "FAILED", "PENDING"}}
  POST /admin/reset   -> 200 {"status": "ok"}
Додатково (не з контракту, для сценарію 1.2):
  POST /admin/naive   {"on": true|false} — перемикає «наївне» резервування на Складі
"""
import json
import os
import time
import uuid
from datetime import datetime, timezone

import boto3
import pymysql
import requests
from flask import Flask, jsonify, request

PORT = int(os.getenv("PORT", "8080"))
DB_NAME = "shop"
# Усі адреси, пароль і назва бакета — лише зі змінних середовища (/etc/shop.env), не з коду
DB_PARAMS = dict(host=os.environ["DB_HOST"], user=os.environ["DB_USER"], password=os.environ["DB_PASS"],
                 connect_timeout=5, cursorclass=pymysql.cursors.DictCursor, autocommit=True)
WAREHOUSE_URL = os.environ["WAREHOUSE_URL"]      # напр. http://172.31.x.x:8081
BANK_URL = os.environ["BANK_URL"]                # напр. http://172.31.x.x:8082
BUCKET = os.environ["BUCKET"]
TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "10"))  # тайм-аут запиту до Складу/Банку, с

s3 = boto3.client("s3")                           # доступ до S3 через профіль LabInstanceProfile
app = Flask(__name__)


def db():
    return pymysql.connect(database=DB_NAME, **DB_PARAMS)


def init_db():
    """Створює базу і таблицю замовлень під час запуску (CREATE ... IF NOT EXISTS)."""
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
        cur.execute("""CREATE TABLE IF NOT EXISTS orders (
                         order_id   VARCHAR(36) PRIMARY KEY,
                         user_id    VARCHAR(20) NOT NULL,
                         product    VARCHAR(20) NOT NULL,
                         qty        INT NOT NULL,
                         amount     INT,
                         status     VARCHAR(10) NOT NULL,          -- PENDING | CONFIRMED | FAILED
                         error      VARCHAR(40),
                         created_at TIMESTAMP(3) DEFAULT CURRENT_TIMESTAMP(3),
                         updated_at TIMESTAMP(3) DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3))""")
    conn.close()


def set_status(order_id, status, error=None, amount=None):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE orders SET status = %s, error = %s, amount = COALESCE(%s, amount) WHERE order_id = %s",
                        (status, error, amount, order_id))
    finally:
        conn.close()


def release(order_id):
    """Просить Склад повернути зарезервований товар (компенсація, якщо оплата не пройшла)."""
    try:
        requests.post(f"{WAREHOUSE_URL}/release", json={"order_id": order_id}, timeout=TIMEOUT)
    except requests.RequestException as e:
        print(f"order {order_id}: release failed: {e}", flush=True)


def fail(order_id, http_code, error, started):
    set_status(order_id, "FAILED", error)
    print(f"order {order_id}: FAILED {http_code} {error} ({time.time() - started:.3f} s)", flush=True)
    return jsonify(error=error), http_code


@app.post("/orders")
def create_order():
    started = time.time()
    body = request.get_json(silent=True) or {}
    user, product = body.get("user"), body.get("product")
    try:
        qty = int(body.get("qty", 1))
    except (TypeError, ValueError):
        qty = 0
    if not user or not product or qty <= 0:
        return jsonify(error="bad_request"), 400

    # 0) Записуємо замовлення зі статусом PENDING, щоб воно не загубилося
    order_id = str(uuid.uuid4())
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO orders (order_id, user_id, product, qty, status) VALUES (%s, %s, %s, %s, 'PENDING')",
                        (order_id, user, product, qty))
    finally:
        conn.close()

    # 1) Просимо Склад зарезервувати товар (атомарно на боці Складу)
    try:
        r = requests.post(f"{WAREHOUSE_URL}/reserve",
                          json={"order_id": order_id, "product": product, "qty": qty}, timeout=TIMEOUT)
    except requests.RequestException as e:
        print(f"order {order_id}: warehouse unavailable: {e}", flush=True)
        return fail(order_id, 503, "service_unavailable", started)
    if r.status_code == 409:
        return fail(order_id, 409, "out_of_stock", started)
    if r.status_code == 404:
        return fail(order_id, 400, "unknown_product", started)
    if r.status_code != 200:
        return fail(order_id, 503, "service_unavailable", started)
    amount = r.json()["price"] * qty

    # 2) Просимо Банк списати гроші (атомарно на боці Банку)
    try:
        r = requests.post(f"{BANK_URL}/charge",
                          json={"order_id": order_id, "user": user, "amount": amount}, timeout=TIMEOUT)
    except requests.RequestException as e:
        print(f"order {order_id}: bank unavailable: {e}", flush=True)
        release(order_id)                                  # товар повертаємо на склад
        return fail(order_id, 503, "service_unavailable", started)
    if r.status_code == 402:
        release(order_id)                                  # грошей не вистачило — повертаємо товар
        return fail(order_id, 402, "insufficient_funds", started)
    if r.status_code == 404:
        release(order_id)
        return fail(order_id, 400, "unknown_user", started)
    if r.status_code != 200:
        release(order_id)
        return fail(order_id, 503, "service_unavailable", started)

    # 3) Обидві дії виконано: фіксуємо CONFIRMED у своїй базі і кладемо чек у S3
    set_status(order_id, "CONFIRMED", amount=amount)
    receipt = {"order_id": order_id, "user": user, "product": product, "qty": qty, "amount": amount,
               "status": "CONFIRMED", "confirmed_at": datetime.now(timezone.utc).isoformat()}
    try:
        s3.put_object(Bucket=BUCKET, Key=f"receipts/{order_id}.json", ContentType="application/json",
                      Body=json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8"))
    except Exception as e:                                 # замовлення вже підтверджене в БД — лише логуємо
        print(f"order {order_id}: receipt upload failed: {e}", flush=True)

    # 4) Відповідаємо покупцю
    print(f"order {order_id}: {user} {product} x{qty} CONFIRMED {amount} ({time.time() - started:.3f} s)", flush=True)
    return jsonify(order_id=order_id, status="CONFIRMED"), 201


@app.get("/orders/<order_id>")
def get_order(order_id):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT order_id, user_id, product, qty, status FROM orders WHERE order_id = %s", (order_id,))
            o = cur.fetchone()
    finally:
        conn.close()
    if o is None:
        return jsonify(error="not_found"), 404
    return jsonify(order_id=o["order_id"], user=o["user_id"], product=o["product"], qty=o["qty"],
                   status=o["status"]), 200


@app.get("/state")
def state():
    """Зведений стан системи: Магазин збирає його зі Складу і Банку через їхній API."""
    try:
        stock = requests.get(f"{WAREHOUSE_URL}/stock", timeout=TIMEOUT).json()
        balances = requests.get(f"{BANK_URL}/balances", timeout=TIMEOUT).json()
    except requests.RequestException:
        return jsonify(error="service_unavailable"), 503
    orders = {"CONFIRMED": 0, "FAILED": 0, "PENDING": 0}
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) AS n FROM orders GROUP BY status")
            for r in cur.fetchall():
                orders[r["status"]] = r["n"]
    finally:
        conn.close()
    return jsonify(stock=stock, balances=balances, orders=orders), 200


@app.post("/admin/reset")
def admin_reset():
    """Повертає всі сервіси до початкових даних."""
    try:
        for url in (WAREHOUSE_URL, BANK_URL):
            requests.post(f"{url}/admin/reset", timeout=TIMEOUT).raise_for_status()
    except requests.RequestException:
        return jsonify(error="service_unavailable"), 503
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM orders")
    finally:
        conn.close()
    print("admin reset: all services restored", flush=True)
    return jsonify(status="ok"), 200


@app.post("/admin/naive")
def admin_naive():
    """Передає Складу перемикач «наївного» резервування (лише для сценарію 1.2)."""
    try:
        r = requests.post(f"{WAREHOUSE_URL}/admin/naive", json=request.get_json(silent=True) or {}, timeout=TIMEOUT)
    except requests.RequestException:
        return jsonify(error="service_unavailable"), 503
    return jsonify(r.json()), r.status_code


@app.get("/health")
def health():
    return jsonify(status="ok", service="shop"), 200


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
