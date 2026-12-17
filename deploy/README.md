# CNMS expert stack: VM bundle

What this folder installs, on an Ubuntu VM, without sudo:

| Part | Where |
|---|---|
| PostgreSQL 17, database `cnms` (agent, oxides, universe, catalog, computed) | data on the share (`pgdata/`), socket `~/.cnms_pg`, no TCP |
| DFT & catalog expert MCP server | 127.0.0.1:8765 |
| Instrument expert MCP server | 127.0.0.1:8766 |
| Open WebUI, connected to Nemotron | 127.0.0.1:3000 |
| Quantum ESPRESSO (conda-forge) + PseudoDojo PBE standard pseudopotentials | `~/miniforge3/envs/cnms`, `~/cnms-agent/data` |

Install (from this folder on the share; needs internet for conda-forge and PyPI):

    sha256sum -c SHA256SUMS
    bash install_vm.sh          # NEMOTRON_URL comes from vm.env

The database restore takes the longest (hours on network storage). Afterwards:

    cd ~/cnms-agent && ./manage_experts.sh status     # start | stop | status (also starts/stops Postgres)

Open WebUI from your laptop: `ssh -N -L 3000:127.0.0.1:3000 modalfit`, then http://localhost:3000. Add tool servers
`http://127.0.0.1:8765/mcp` and `http://127.0.0.1:8766/mcp` (MCP Streamable HTTP) and paste
`docs/orchestrator_prompt.md` as the model's system prompt.

Known limits:
- PostgreSQL's data is on NFS. Check that the share is mounted `hard` (not `soft`); a soft mount can corrupt the
  database on a network hiccup. A local disk of 50+ GB would be faster and safer.
- No Ollama on the VM: expert document search uses exact words only and says so in its warnings.
- Anyone with a login as this user can reach the database; other VM users cannot (socket folder is mode 700).
