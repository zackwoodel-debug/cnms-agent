- [x] T1 recreate 5 views in cnms.agent, counts match
- [x] T2 tests: same results PG vs SQLite, fallback on dead DSN, stale copy ignored (red)
- [x] T3 migrate script writes <schema>._source; re-run agent
- [x] T4 psycopg install + connect() Postgres path with fallback (green)
- [x] Checkpoint: both test files pass, Postgres up and down; ship review

## MCP server (SPEC 2)
- [x] M1 tests/test_mcp.py written, red
- [x] M2 search_materials green
- [x] M3 run_scf refusals green
- [x] M4 real BeO SCF green (low cutoff)
- [x] M5 MCP protocol: list_tools + call_tool green; stdio smoke run
- [ ] Checkpoint: test_mcp + test_agent + test_expert pass; push
