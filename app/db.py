from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SCHEMA = Path(__file__).with_name("schema.sql")


def create_pool(url: str) -> ConnectionPool:
    pool = ConnectionPool(
        url,
        min_size=1,
        max_size=10,
        kwargs={"row_factory": dict_row, "options": "-c timezone=UTC"},
        open=True,
    )
    pool.wait(timeout=60)
    with pool.connection() as conn:
        conn.execute(SCHEMA.read_text())
    return pool


def count(conn, name: str) -> None:
    conn.execute(
        "INSERT INTO counters (name, value) VALUES (%s, 1) "
        "ON CONFLICT (name) DO UPDATE SET value = counters.value + 1",
        (name,),
    )
