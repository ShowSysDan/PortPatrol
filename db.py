"""Small Postgres helpers: connect, create tables, run queries."""
import os

import psycopg
from psycopg.rows import dict_row

import config


def connect():
    return psycopg.connect(config.DATABASE_URL, row_factory=dict_row)


def init():
    """Create the tables if needed and add the seed switches to an empty database."""
    schema = open(os.path.join(os.path.dirname(__file__), "schema.sql")).read()
    with connect() as conn:
        conn.execute(schema)
        if conn.execute("SELECT count(*) AS n FROM switches").fetchone()["n"] == 0:
            for ip in config.SEED_SWITCHES:
                conn.execute("INSERT INTO switches (ip) VALUES (%s) ON CONFLICT DO NOTHING",
                             (ip.strip(),))


def query(sql, params=()):
    with connect() as conn:
        return conn.execute(sql, params).fetchall()


def execute(sql, params=()):
    with connect() as conn:
        conn.execute(sql, params)
