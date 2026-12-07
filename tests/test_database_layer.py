import os
import sqlite3
import tempfile
import unittest
import uuid
import click
from unittest.mock import patch

TEST_TEMP = tempfile.TemporaryDirectory()
os.environ.setdefault('TIFFIN_DB', os.path.join(TEST_TEMP.name, 'import-test.db'))
os.environ.setdefault('SECRET_KEY', 'database-layer-tests-secret')
import app as webapp
from scripts import migrate_sqlite_to_turso


class LocalDatabaseAdapterTests(unittest.TestCase):
    def test_local_sqlite_connection_supports_crud_rows_and_foreign_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            previous_db, previous_remote = webapp.DB, webapp.REMOTE_DATABASE
            webapp.DB = os.path.join(directory, 'adapter.db')
            webapp.REMOTE_DATABASE = False
            try:
                conn = webapp.connect_database()
                self.assertEqual(conn.execute('PRAGMA foreign_keys').fetchone()[0], 1)
                self.assertEqual(conn.execute('PRAGMA busy_timeout').fetchone()[0], 10000)
                conn.execute('CREATE TABLE adapter_parent(id INTEGER PRIMARY KEY, label TEXT NOT NULL)')
                conn.execute('CREATE TABLE adapter_child(id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES adapter_parent(id))')
                conn.execute('INSERT INTO adapter_parent(id,label) VALUES(?,?)', (7, 'parent'))
                conn.execute('INSERT INTO adapter_child(id,parent_id) VALUES(?,?)', (11, 7))
                conn.commit()
                parent = conn.execute('SELECT id,label FROM adapter_parent WHERE id=?', (7,)).fetchone()
                child = conn.execute('SELECT parent_id FROM adapter_child WHERE id=?', (11,)).fetchone()
                self.assertEqual((parent['id'], parent['label']), (7, 'parent'))
                self.assertEqual(child[0], 7)
                with self.assertRaises(webapp.sqlite3.IntegrityError):
                    conn.execute('INSERT INTO adapter_child(id,parent_id) VALUES(?,?)', (12, 999))
                conn.rollback()
                conn.close()
            finally:
                webapp.DB, webapp.REMOTE_DATABASE = previous_db, previous_remote

    def test_vercel_static_assets_are_served_from_public_directory(self):
        response = webapp.app.test_client().get('/static/app.css')
        try:
            self.assertEqual(response.status_code, 200)
            self.assertIn('text/css', response.content_type)
        finally:
            response.close()

    def test_migration_copies_ids_and_relationships_and_refuses_nonempty_target(self):
        class RemoteSQLiteConnection(sqlite3.Connection):
            """SQLite-backed fake that mirrors Turso's busy_timeout rejection."""
            def execute(self, sql, parameters=()):
                if str(sql).strip().lower().startswith('pragma busy_timeout'):
                    raise sqlite3.OperationalError('SQL not allowed statement: PRAGMA busy_timeout=10000')
                return super().execute(sql, parameters)

        class FakeTursoDriver:
            Row = sqlite3.Row
            def __init__(self, path):
                self.path = path
            def connect(self, _url, auth_token=None):
                self.assert_token = bool(auth_token)
                return sqlite3.connect(self.path, factory=RemoteSQLiteConnection)

        with tempfile.TemporaryDirectory() as directory:
            source_path = os.path.join(directory, 'source.sqlite3')
            previous_db, previous_remote, previous_driver = (
                webapp.DB, webapp.REMOTE_DATABASE, webapp.TURSO_DRIVER
            )
            try:
                webapp.DB = source_path
                webapp.REMOTE_DATABASE = False
                webapp.seed()
                source = sqlite3.connect(source_path)
                source.execute('PRAGMA foreign_keys=ON')
                source_ids = source.execute('SELECT id FROM foods ORDER BY id').fetchall()
                source_profile = source.execute('SELECT user_id,pg_name,room FROM profiles').fetchone()
                source.close()

                target_path = os.path.join(directory, 'target.sqlite3')
                webapp.REMOTE_DATABASE = True
                webapp.TURSO_DRIVER = FakeTursoDriver(target_path)
                with patch.object(webapp, 'TURSO_DATABASE_URL', 'libsql://test.invalid'), \
                     patch.object(webapp, 'TURSO_AUTH_TOKEN', 'test-token'):
                    migrate_sqlite_to_turso.migrate(source_path)

                target = sqlite3.connect(target_path)
                self.assertEqual(target.execute('SELECT id FROM foods ORDER BY id').fetchall(), source_ids)
                self.assertEqual(target.execute('SELECT user_id,pg_name,room FROM profiles').fetchone(), source_profile)
                self.assertEqual(target.execute('PRAGMA foreign_key_check').fetchall(), [])
                target.close()

                occupied_path = os.path.join(directory, 'occupied.sqlite3')
                occupied = sqlite3.connect(occupied_path)
                occupied.execute('CREATE TABLE keep_me(value TEXT)')
                occupied.execute("INSERT INTO keep_me VALUES('untouched')")
                occupied.commit(); occupied.close()
                webapp.TURSO_DRIVER = FakeTursoDriver(occupied_path)
                with patch.object(webapp, 'TURSO_DATABASE_URL', 'libsql://test.invalid'), \
                     patch.object(webapp, 'TURSO_AUTH_TOKEN', 'test-token'):
                    with self.assertRaisesRegex(click.ClickException, 'Target database is not empty'):
                        migrate_sqlite_to_turso.migrate(source_path)
                occupied = sqlite3.connect(occupied_path)
                self.assertEqual(occupied.execute('SELECT value FROM keep_me').fetchone()[0], 'untouched')
                self.assertEqual(occupied.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='foods'").fetchone()[0], 0)
                occupied.close()
                source = sqlite3.connect(source_path)
                self.assertEqual(source.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                source.close()
            finally:
                webapp.DB, webapp.REMOTE_DATABASE, webapp.TURSO_DRIVER = (
                    previous_db, previous_remote, previous_driver
                )


TURSO_TEST_URL = os.environ.get('TURSO_TEST_DATABASE_URL', '').strip()
TURSO_TEST_TOKEN = os.environ.get('TURSO_TEST_AUTH_TOKEN', '').strip()


@unittest.skipUnless(TURSO_TEST_URL and TURSO_TEST_TOKEN,
                     'Set TURSO_TEST_DATABASE_URL and TURSO_TEST_AUTH_TOKEN for an isolated real-Turso smoke test.')
class RealTursoIntegrationTests(unittest.TestCase):
    def test_real_turso_connection_crud_and_transaction_rollback(self):
        import turso_serverless

        conn = turso_serverless.connect(TURSO_TEST_URL, auth_token=TURSO_TEST_TOKEN)
        table = 'codex_smoke_' + uuid.uuid4().hex
        table_created = False
        try:
            conn.row_factory = turso_serverless.Row
            conn.execute(f'CREATE TABLE {table}(id INTEGER PRIMARY KEY, label TEXT NOT NULL)')
            table_created = True
            conn.execute(f'INSERT INTO {table}(id,label) VALUES(?,?)', (123, 'turso-ok'))
            conn.commit()
            row = conn.execute(f'SELECT id,label FROM {table} WHERE id=?', (123,)).fetchone()
            self.assertEqual((row['id'], row['label'], row[0]), (123, 'turso-ok', 123))
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(f'UPDATE {table} SET label=? WHERE id=?', ('rolled-back', 123))
            conn.rollback()
            self.assertEqual(conn.execute(f'SELECT label FROM {table} WHERE id=?', (123,)).fetchone()[0], 'turso-ok')
        finally:
            try:
                if table_created:
                    conn.execute(f'DROP TABLE {table}')
                    conn.commit()
            finally:
                conn.close()
