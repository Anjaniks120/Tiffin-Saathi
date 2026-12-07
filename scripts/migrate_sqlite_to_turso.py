"""Copy a local SQLite database into a new, empty Turso database.

The source is opened read-only and is never modified or removed. A failed copy
may leave a partial destination; use a new empty Turso database before retrying.
"""
import os
import hashlib
import pickle
import sqlite3
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import click
import app as webapp


def quote_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def ordered_tables(source, tables):
    """Return a stable parent-before-child order for enabled foreign keys."""
    parents = {}
    for table in tables:
        quoted = quote_identifier(table)
        parents[table] = {
            row[2] for row in source.execute(f'PRAGMA foreign_key_list({quoted})')
            if row[2] in tables and row[2] != table
        }
    ordered = []
    remaining = set(tables)
    while remaining:
        ready = [table for table in tables if table in remaining and not (parents[table] & remaining)]
        if not ready:
            raise click.ClickException('The source schema has cyclic foreign keys; migration stopped before writing data.')
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered


def table_digest(connection, table, selected_columns):
    quoted = quote_identifier(table)
    projections = ', '.join(
        '_rowid_ AS "__preserved_rowid"' if name == '_rowid_' else quote_identifier(name)
        for name in selected_columns
    )
    order_by = '_rowid_' if '_rowid_' in selected_columns else ', '.join(
        quote_identifier(name) for name in selected_columns
    )
    cursor = connection.execute(f'SELECT {projections} FROM {quoted} ORDER BY {order_by}')
    digest = hashlib.sha256()
    count = 0
    for row in cursor:
        digest_values = tuple(row['__preserved_rowid' if name == '_rowid_' else name]
                              for name in selected_columns)
        digest.update(pickle.dumps(digest_values, protocol=4))
        count += 1
    return count, digest.hexdigest()


def migrate(source_path):
    if not webapp.REMOTE_DATABASE:
        raise click.ClickException('Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN before running this command.')
    source_path = os.path.abspath(source_path)
    if not os.path.isfile(source_path):
        raise click.ClickException(f'Source SQLite file not found: {source_path}')

    source = sqlite3.connect(Path(source_path).as_uri() + '?mode=ro', uri=True, timeout=30)
    target = None
    try:
        source.row_factory = sqlite3.Row
        source.execute('BEGIN')  # Hold a consistent, read-only source snapshot.
        integrity = source.execute('PRAGMA integrity_check').fetchone()[0]
        if integrity != 'ok':
            raise click.ClickException(f'Source integrity check failed: {integrity}')
        violations = source.execute('PRAGMA foreign_key_check').fetchall()
        if violations:
            raise click.ClickException(f'Source contains {len(violations)} foreign-key violation(s); fix these before migrating.')

        schema_rows = source.execute(
            "SELECT type,name,sql FROM sqlite_master "
            "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 WHEN 'view' THEN 2 ELSE 3 END, rowid"
        ).fetchall()
        tables = [row['name'] for row in schema_rows if row['type'] == 'table']
        table_ddl = {row['name']: row['sql'] for row in schema_rows if row['type'] == 'table'}
        if not tables:
            raise click.ClickException('The source database contains no application tables.')

        target = webapp.connect_database()
        existing = target.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        if existing:
            names = ', '.join(row[0] for row in existing[:5])
            raise click.ClickException(
                f'Target database is not empty ({names}). No target data was changed. Use a new empty Turso database.'
            )

        # Create the exact source tables first. Copy rows before indexes/triggers
        # to avoid index overhead and trigger side effects during the transfer.
        for table in ordered_tables(source, tables):
            target.execute(table_ddl[table])

        row_counts = {}
        digest_columns = {}
        for table in ordered_tables(source, tables):
            quoted = quote_identifier(table)
            info = source.execute(f'PRAGMA table_info({quoted})').fetchall()
            columns = [row['name'] for row in info]
            has_integer_pk = any(row['pk'] and row['type'].strip().upper() == 'INTEGER' for row in info)
            table_sql = table_ddl[table].upper()
            preserve_hidden_rowid = 'WITHOUT ROWID' not in table_sql and not has_integer_pk
            select_columns = (['_rowid_'] if preserve_hidden_rowid else []) + columns
            digest_columns[table] = select_columns
            placeholders = ','.join('?' for _ in select_columns)
            insert_columns = ','.join(quote_identifier(name) for name in select_columns)
            cursor = source.execute(
                f'SELECT {", ".join(quote_identifier(name) for name in select_columns)} FROM {quoted}'
            )
            target.execute('BEGIN IMMEDIATE')
            try:
                count = 0
                while rows := cursor.fetchmany(500):
                    target.executemany(
                        f'INSERT INTO {quoted} ({insert_columns}) VALUES ({placeholders})',
                        [tuple(row) for row in rows]
                    )
                    count += len(rows)
                target.commit()
            except Exception:
                target.rollback()
                raise
            row_counts[table] = count

        # Preserve AUTOINCREMENT high-water marks (which can exceed MAX(id)).
        if source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'").fetchone():
            for sequence in source.execute('SELECT name,seq FROM sqlite_sequence'):
                changed = target.execute('UPDATE sqlite_sequence SET seq=? WHERE name=?',
                                         (sequence['seq'], sequence['name']))
                if changed.rowcount == 0:
                    target.execute('INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)',
                                   (sequence['name'], sequence['seq']))

        for row in schema_rows:
            if row['type'] in ('index', 'view', 'trigger'):
                target.execute(row['sql'])
        target.commit()

        mismatches = []
        for table, expected in row_counts.items():
            expected_digest = table_digest(source, table, digest_columns[table])
            actual_digest = table_digest(target, table, digest_columns[table])
            if actual_digest != expected_digest or actual_digest[0] != expected:
                mismatches.append(f'{table}: row count or data digest differs')
        if mismatches:
            raise click.ClickException('Destination verification failed: ' + '; '.join(mismatches))
        fk_violations = target.execute('PRAGMA foreign_key_check').fetchall()
        if fk_violations:
            raise click.ClickException(f'Destination has {len(fk_violations)} foreign-key violation(s).')
        click.echo(f'Migration complete. Verified data digests for {len(row_counts)} tables and {sum(row_counts.values())} rows.')
        click.echo(f'Source kept unchanged: {source_path}')
    except webapp.DB_ERRORS as exc:
        raise click.ClickException(f'Database migration failed: {exc}. The source remains unchanged; a partial target must be replaced with a new empty database.') from exc
    finally:
        source.close()
        if target:
            target.close()


@click.command()
@click.option('--source', 'source_path', default=lambda: os.environ.get('TIFFIN_DB', os.path.join(ROOT, 'tiffin.db')),
              type=click.Path(path_type=str), show_default='TIFFIN_DB or ./tiffin.db',
              help='Existing local SQLite database. Opened read-only; never overwritten or deleted.')
def main(source_path):
    """Safely copy an existing local SQLite DB into an empty Turso DB."""
    migrate(source_path)


if __name__ == '__main__':
    main()
