"""Copy every table of a SQLite or DuckDB file into one schema of the local Postgres DB `cnms`, then check row counts.
    cd ~/Desktop/OX && uv run python ~/cnms-agent/migrate_to_postgres.py <file.sqlite|file.duckdb> <schema> [--replace]
The source is opened read-only. An existing schema is refused unless --replace (drops only that schema).
"""
import hashlib
import os
import sqlite3
import sys
import duckdb

src, schema = sys.argv[1], sys.argv[2]
if not schema.isidentifier():
    sys.exit("schema must be a plain name")
kind = "sqlite" if open(src, "rb").read(16) == b"SQLite format 3\x00" else "duckdb"
c = duckdb.connect()
c.execute(f"ATTACH '{src.replace("'", "''")}' AS s (TYPE {kind}, READ_ONLY)")
c.execute("ATTACH 'dbname=cnms' AS pg (TYPE postgres)")
if c.execute("select 1 from duckdb_schemas() where database_name = 'pg' and schema_name = ?", [schema]).fetchall():
    if "--replace" not in sys.argv:
        sys.exit(f"schema {schema} exists in cnms; pass --replace to rebuild it")
    c.execute(f"DROP SCHEMA pg.{schema} CASCADE")
c.execute(f"CREATE SCHEMA pg.{schema}")
tables = [r[0] for r in c.execute("select table_name from information_schema.tables where table_catalog = 's' "
                                  "and table_type = 'BASE TABLE'").fetchall()]
bad = []
for t in tables:
    c.execute(f'CREATE TABLE pg.{schema}."{t}" AS SELECT * FROM s."{t}"')
    b = c.execute(f'select count(*) from pg.{schema}."{t}"').fetchone()[0]
    if kind == "sqlite":  # DuckDB cannot count a WITHOUT ROWID table ("no such column: rowid")
        lite = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        a = lite.execute(f'select count(*) from "{t}"').fetchone()[0]
        lite.close()
    else:
        a = c.execute(f'select count(*) from s."{t}"').fetchone()[0]
    lost = []
    if kind == "sqlite":  # DuckDB's SQLite reader skips generated columns; recreate them by hand (see database/views_postgres.sql)
        with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as lite:
            lost = [r[1] for r in lite.execute(f'PRAGMA table_xinfo("{t}")') if r[6] in (2, 3)]
    print(f"{'ok ' if a == b else 'BAD'} {t}: {a} -> {b}" + (f"  NOT COPIED (generated): {', '.join(lost)}" if lost else ""))
    bad += [t] if a != b else []
if bad:  # no _source: the agent keeps using SQLite until a clean copy exists
    sys.exit(f"{len(bad)} tables mismatched, copy not marked usable: {', '.join(bad)}")
# provenance: the agent uses this copy only while it was made from the exact release file
h = hashlib.sha256()
with open(src, "rb") as f:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
c.execute(f"CREATE TABLE pg.{schema}._source AS SELECT ? AS file, ? AS sha256", [os.path.basename(os.path.realpath(src)), h.hexdigest()])
print(f"{len(tables)} tables copied into cnms.{schema}, row counts match")
