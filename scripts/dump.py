"""dump.py — SQL-дамп указаних баз MySQL у стандартний вивід (використовується backup.sh).

Для кожної бази виводить CREATE DATABASE, CREATE TABLE і INSERT для всіх рядків.
Підключення — через ті самі змінні середовища, що й сервіси (DB_HOST, DB_USER, DB_PASS).
Використовується PyMySQL (вже встановлений для сервісів), тож окремий клієнт MySQL не потрібен.
"""
import os
import sys
from datetime import datetime, timezone

import pymysql

conn = pymysql.connect(host=os.environ["DB_HOST"], user=os.environ["DB_USER"], password=os.environ["DB_PASS"])
out = sys.stdout
out.write(f"-- LR6 backup {datetime.now(timezone.utc).isoformat()}\n")
with conn.cursor() as cur:
    for database in sys.argv[1:]:
        out.write(f"\nCREATE DATABASE IF NOT EXISTS `{database}`;\nUSE `{database}`;\n")
        cur.execute(f"SHOW TABLES FROM `{database}`")
        for (table,) in cur.fetchall():
            cur.execute(f"SHOW CREATE TABLE `{database}`.`{table}`")
            out.write(f"\nDROP TABLE IF EXISTS `{table}`;\n{cur.fetchone()[1]};\n")
            cur.execute(f"SELECT * FROM `{database}`.`{table}`")
            for row in cur.fetchall():
                values = ", ".join("NULL" if v is None else conn.escape(v if not isinstance(v, datetime) else str(v))
                                   for v in row)
                out.write(f"INSERT INTO `{table}` VALUES ({values});\n")
conn.close()
