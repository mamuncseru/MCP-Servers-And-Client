"""Seed a small SQLite database so the servers/demo have something real to query."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE customers (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL UNIQUE,
    country     TEXT NOT NULL,
    signed_up   TEXT NOT NULL
);

CREATE TABLE products (
    id          INTEGER PRIMARY KEY,
    sku         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    unit_price  REAL NOT NULL
);

CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    placed_at   TEXT NOT NULL,
    status      TEXT NOT NULL
);

CREATE TABLE order_items (
    id          INTEGER PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    product_id  INTEGER NOT NULL REFERENCES products(id),
    quantity    INTEGER NOT NULL
);

CREATE INDEX idx_orders_customer ON orders(customer_id);

CREATE VIEW order_totals AS
SELECT o.id            AS order_id,
       c.name          AS customer,
       o.status        AS status,
       SUM(oi.quantity * p.unit_price) AS total
FROM orders o
JOIN customers   c  ON c.id = o.customer_id
JOIN order_items oi ON oi.order_id = o.id
JOIN products    p  ON p.id = oi.product_id
GROUP BY o.id, c.name, o.status;
"""

CUSTOMERS = [
    (1, "Ada Lovelace", "ada@example.com", "UK", "2025-01-14"),
    (2, "Grace Hopper", "grace@example.com", "US", "2025-02-02"),
    (3, "Alan Turing", "alan@example.com", "UK", "2025-02-19"),
    (4, "Katherine Johnson", "katherine@example.com", "US", "2025-03-08"),
    (5, "Radia Perlman", "radia@example.com", "US", "2025-04-21"),
]

PRODUCTS = [
    (1, "KB-01", "Mechanical keyboard", "peripherals", 129.00),
    (2, "MS-02", "Trackball mouse", "peripherals", 79.50),
    (3, "MN-27", '27" 4K monitor', "displays", 449.00),
    (4, "DK-11", "Docking station", "peripherals", 219.00),
    (5, "CH-09", "Ergonomic chair", "furniture", 615.00),
]

ORDERS = [
    (1, 1, "2025-03-01", "shipped"),
    (2, 2, "2025-03-04", "shipped"),
    (3, 1, "2025-03-18", "pending"),
    (4, 3, "2025-04-02", "cancelled"),
    (5, 4, "2025-04-11", "shipped"),
    (6, 5, "2025-05-06", "pending"),
    (7, 2, "2025-05-19", "shipped"),
]

ORDER_ITEMS = [
    (1, 1, 1, 1),
    (2, 1, 2, 2),
    (3, 2, 3, 1),
    (4, 3, 5, 1),
    (5, 4, 4, 3),
    (6, 5, 1, 2),
    (7, 5, 3, 1),
    (8, 6, 2, 1),
    (9, 7, 4, 1),
    (10, 7, 5, 1),
]


def seed_demo_database(path: str | Path, *, overwrite: bool = True) -> Path:
    """Create (or recreate) the demo database at `path` and return the path."""
    target = Path(path)
    if target.exists():
        if not overwrite:
            return target
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(target)
    try:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?)", CUSTOMERS)
        conn.executemany("INSERT INTO products VALUES (?,?,?,?,?)", PRODUCTS)
        conn.executemany("INSERT INTO orders VALUES (?,?,?,?)", ORDERS)
        conn.executemany("INSERT INTO order_items VALUES (?,?,?,?)", ORDER_ITEMS)
        conn.commit()
    finally:
        conn.close()
    return target


if __name__ == "__main__":  # pragma: no cover - convenience entry point
    import sys

    out = seed_demo_database(sys.argv[1] if len(sys.argv) > 1 else "demo.db")
    print(f"seeded {out}")
