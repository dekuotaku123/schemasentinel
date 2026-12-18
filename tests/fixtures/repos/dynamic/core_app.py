import sqlalchemy as sa
from sqlalchemy import Column, Integer, MetaData, String, Table

metadata = MetaData()

accounts = Table(
    "accounts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("handle", String(40), nullable=False),
    Column("score", Integer),
)

TABLE_NAME = "accounts"


def by_handle(conn, handle):
    return conn.execute(sa.select(accounts.c.id).where(accounts.c.handle == handle))


def raw_const(conn):
    return conn.exec_driver_sql(f"SELECT score FROM {TABLE_NAME} WHERE score > 3")


def build_columns(conn, cols):
    sql = "SELECT " + ", ".join(cols) + " FROM accounts"
    return conn.execute(sa.text(sql))


def totally_dynamic(conn, query):
    return conn.execute(query)


def dynamic_setattr(**kw):
    class Dyn:
        pass
    for k in kw:
        setattr(Dyn, k, 1)
