---
description: Pull sample types, assays and their links from NExtSEEK (Phase 0b)
---

Pull NExtSEEK's current definitions into this project's `context/`. Read only.

```bash
uv run --script <PLUGIN>/scripts/definitions.py
```

It uses the NExtSEEK login in `.env` and writes `context/sampletypes_db.json`,
`context/assays_db.json` and `context/neo4j_assay-sample-conn.json`, which
`/curate-sample-tree`, `/curate-build`, `/curate-qa` and `/curate-sampletype`
read. `NEXTSEEK_BASE_URL` points it at a server other than production.

Run it after `/curate-init`, and again whenever the definitions may have moved.
The steps that read these files refuse copies this command did not write.
Report its one-line result. If it says `NOT LIVE`, tell the user the date it
names before going on. If it stops with an error, stop: never read the same-named
files under `<PLUGIN>/context/` instead.
