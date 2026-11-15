# Read-only live catalog inspection (separately authorized)

This runbook is for a human operator with a **read-only** login on the Supabase
**Session** pooler (port 5432) for project `pjwwdqlchncvhssbndwz`. It does not
apply Proposal 0006, change grants, or write any row.

## Redaction

- Never paste the DSN, password, or connection string into chat, a commit, a
  log, or this repository.
- Share only `/tmp/live_catalog.json` (structure: names, ACLs, constraint text;
  no rows) and the printed SHA-256.
- The CLI redacts the DSN from connection-error messages. Do not override that.

## Commands

```bash
export CHROME_AI_SCHEMA_DSN='<session-pooler URI of a read-only role, sslmode=require>'
python -m chrome_ai.ledger_schema fingerprint --out /tmp/live_catalog.json
python -m chrome_ai.ledger_schema diff-expected
python -m chrome_ai.ledger_schema verify-security
unset CHROME_AI_SCHEMA_DSN
```

All three are read-only (`conn.read_only = True`, catalog queries only).

## How to read the results

| Exit | Meaning |
|---|---|
| `fingerprint` 0 | SHA-256 printed. Compare with `infra/sql/expected_schema.json`. A difference is drift, not by itself a failure. |
| `diff-expected` 0 | Catalog matches the pinned reconstruction **and** required objects are present. |
| `diff-expected` 1 | Drift, or `incomplete` is non-empty (missing tables, pgcrypto, or the writer role). Do not treat as compatible. |
| `verify-security` 0 | No posture violations and required objects are present. |
| `verify-security` 1 | Violations or incomplete catalog. `writer_can_set_server_assigned_column` means the writer can INSERT a database-assigned column. |
| any command 2 | DSN missing, connection failed, or query error. The message does not contain the DSN. |

`incomplete` is a hard stop: an empty or partial catalog cannot return pass.

## What this does not prove

A matching fingerprint proves the live catalog equals the reconstruction. It
does not authorize applying Proposal 0006. That remains a separate decision
after this inspection.
