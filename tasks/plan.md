# Plan: SPEC.md steps 1-2 (agent views, tests, Postgres search with SQLite fallback)

Dependency order: T1 views -> T2 tests (red) -> T3 provenance stamp -> T4 Postgres connect (green) -> checkpoint.
Findings that shaped it: materials_service.py has ~14 queries, all through `connect()`, using `?` placeholders,
one `PRAGMA table_info`, and `sqlite3.Error` catches. No SQLite-only functions in the queries or in the 5 views.

- T1 Views: copy the 5 view definitions from sqlite_master into `cnms.agent` (database/views_postgres.sql).
  Accept: each view's row count equals SQLite's. Verify: count query on both.
- T2 Tests first (tests/test_agent.py): (a) search_materials_db gives the same top hits on Postgres and on SQLite;
  (b) with the DSN pointing at a dead port it falls back to SQLite and still answers; (c) a stale Postgres copy
  (different release file) is not used. Skip the Postgres half, saying so, if Postgres is down. Accept: red before T4.
- T3 Provenance: migrate_to_postgres.py writes `<schema>._source(file, bytes)` so the service can tell whether the
  Postgres copy matches the current SQLite release. Accept: row present after re-running on agent.
- T4 connect(): returns a psycopg connection (search_path=agent) wrapped so `?` -> `%s` and PRAGMA table_info ->
  information_schema, when DSN is set (default `dbname=cnms`, `off` disables), Postgres answers, and `_source`
  matches the release; otherwise SQLite as today. Catches widened to psycopg errors. Accept: T2 green, old tests green.
- Checkpoint: test_agent.py + test_expert.py pass with Postgres up and with it stopped; then /agent-skills:ship.
