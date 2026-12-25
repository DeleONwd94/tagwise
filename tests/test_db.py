from mlo import db


def test_migrate_idempotent(conn):
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "files", "tags_original"} <= names
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
