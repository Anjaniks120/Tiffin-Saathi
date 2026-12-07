# SQLite and Turso compatibility audit

Audited the existing Flask database calls in `app.py` before selecting a remote client. The project remains SQLite-compatible: local development uses Python `sqlite3`; Vercel uses the official `turso_serverless` DB-API driver over Turso's SQL-over-HTTP protocol. Turso's current Python guidance distinguishes this from `libsql`, which is intended for the separate legacy libSQL engine. Do not substitute `pyturso` here: it is the embedded/local database package, not the remote HTTP driver.

## Operations used by application requests

| Existing operation | Use in this app | Remote adaptation |
| --- | --- | --- |
| `?` placeholders and tuples | All parameterized queries and writes | DB-API `paramstyle="qmark"` is supported. |
| SQLite `SELECT` expressions | Joins, correlated subqueries, `CASE`, `COUNT`, `SUM`, `AVG`, `ROUND`, `COALESCE`, `INSTR`, `SUBSTR`, `LIKE`, `IN`, `IS NULL`, `GROUP BY`, `ORDER BY`, and `LIMIT` | SQLite-dialect SQL; no SQL rewriting is applied. |
| DML and schema constraints | `INSERT`, `UPDATE`, `DELETE`, `INSERT OR IGNORE`, unique/check/foreign-key constraints, `ON DELETE CASCADE` | These are standard SQLite operations. Foreign-key enforcement is explicitly enabled and checked for every remote connection. |
| `lastrowid` and `rowcount` | New user/order/item/review IDs and guarded state transitions | Exposed by the driver's DB-API cursor. |
| `fetchone`, `fetchall`, iteration, `dict(row)`, `row[0]`, `row['name']` | All endpoints and result serialization | Uses the driver's `Row`, which has `keys()` plus numeric and named access; it does not pass `sqlite3.Row` to an incompatible API. |
| Explicit transactions | Checkout, cancellation, admin order updates, delivery actions and saved-address changes use `BEGIN IMMEDIATE`, then commit or rollback | The selected driver supports interactive transactions across its HTTP stream and maps `BEGIN IMMEDIATE` directly. A connection is request-scoped; closing a failed request rolls back an open transaction. Do not split one workflow across connections. |
| DB errors | Integrity conflicts and transaction failures | Driver `IntegrityError` and `Error` are added to the existing SQLite exception handling tuples. |

## SQLite-only operations

These calls are deliberately limited to local startup, local backup, and the source side of the migration; they are not executed by Vercel request startup:

- `PRAGMA table_info`, `PRAGMA foreign_key_list`, `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, and `sqlite_master` schema inspection in the existing compatibility migrations / backup / migration utility.
- `executescript(SCHEMA)`, `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=FULL`, and `PRAGMA busy_timeout` in the local demo bootstrap.
- The `sqlite3.Connection.backup()` API for local-file backups.

Remote Turso startup does not seed demo accounts, run compatibility migrations, create tables, or run local backup code. A Vercel process without both remote DB variables fails at import instead of silently falling back to ephemeral local storage. The deployed database must be migrated before traffic is sent to the app. Remote connections set and verify `PRAGMA foreign_keys=ON` and set a 10-second busy timeout; a server that cannot enforce foreign keys fails closed at connection setup.

## Migration guarantees and limits

`scripts/migrate_sqlite_to_turso.py` opens the source with SQLite URI `mode=ro`, begins a consistent read snapshot, runs source integrity and foreign-key checks, and refuses any destination with existing application tables. It recreates table DDL from the source schema, copies explicit columns/IDs and hidden rowids where applicable, restores AUTOINCREMENT sequence values, creates indexes/views/triggers after copying data, and compares per-table row counts plus data digests before reporting success. It never deletes or writes the source.

Copying a database over HTTP is not a single atomic operation for arbitrarily large databases. Each table is copied in a transaction. If a failure leaves a partial destination, do not point the app at it; provision a new empty Turso database and repeat from the untouched local source. Current app schema has no triggers or views. The migration utility will attempt to preserve them if present, but custom SQL extensions or unsupported schema objects require a separate review.

## Verification status

The local SQLite adapter and full workflow suite are tested in this workspace. The optional remote test uses a separate `TURSO_TEST_DATABASE_URL` and `TURSO_TEST_AUTH_TOKEN`; it is skipped unless those values are supplied. This workspace has no Turso URL/token, so the remote driver's actual network connection, PRAGMA behavior, SQL operations and transaction behavior have **not** been exercised against a real Turso database. Do not call the deployment verified or ready until that integration test and a staged end-to-end COD order/cancellation check pass against the exact Turso database engine that will be used in production.
