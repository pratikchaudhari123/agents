"""Consistent SQLite backups and read-only integrity verification."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _table_counts(conn):
    names = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: conn.execute('SELECT count(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
            for name in names}


def _schema_digest(conn):
    schema = conn.execute("""SELECT type,name,tbl_name,coalesce(sql,'') FROM sqlite_master
        WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name""").fetchall()
    return hashlib.sha256(json.dumps(schema,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()


def _logical_digest(conn):
    digest = hashlib.sha256()
    for statement in conn.iterdump():
        digest.update(statement.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def verify_backup(path, expected_sha256=None):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError("SQLite backup file does not exist")
    digest = _digest(path)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("SQLite backup checksum mismatch")
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError("SQLite backup failed integrity_check")
        counts = _table_counts(conn)
        schema_sha256 = _schema_digest(conn)
        logical_sha256 = _logical_digest(conn)
    return {"path": str(path), "sha256": digest, "integrity": integrity,
            "table_counts": counts, "schema_sha256": schema_sha256,
            "logical_sha256": logical_sha256}


def backup_database(source_path, destination_dir, *, minimum_free_bytes=2 * 1024**3):
    source_path = Path(source_path).expanduser().resolve()
    destination_dir = Path(destination_dir).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError("Refusing to back up a missing SQLite database")
    if shutil.disk_usage(destination_dir.parent if destination_dir.parent.exists() else source_path.parent).free < minimum_free_bytes:
        raise OSError("Insufficient free space for a durable SQLite backup")
    directory_preexisted = destination_dir.is_dir()
    destination_dir.mkdir(parents=True, exist_ok=True)
    if not directory_preexisted:
        parent_fd = os.open(destination_dir.parent, os.O_RDONLY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    fd, temporary = tempfile.mkstemp(prefix=".btc-snapshot-", suffix=".sqlite3", dir=destination_dir)
    os.close(fd)
    final = destination_dir / f"specialists-{stamp}.sqlite3"
    try:
        source_uri = source_path.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source_uri, uri=True, timeout=15)) as source, \
                closing(sqlite3.connect(temporary, timeout=15)) as destination:
            source.backup(destination, pages=256, sleep=0.01)
            destination.commit()
            if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite backup failed integrity_check")
        with open(temporary, "rb") as snapshot:
            os.fsync(snapshot.fileno())
        os.link(temporary, final)
        os.unlink(temporary)
        directory_fd = os.open(destination_dir, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return verify_backup(final)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def restore_verify(backup_path, verification_dir):
    """Restore a backup into isolated test storage and verify its row counts."""
    report = verify_backup(backup_path)
    verification_dir = Path(verification_dir).expanduser().resolve()
    verification_dir.mkdir(parents=True, exist_ok=True)
    fd, restored = tempfile.mkstemp(prefix=".btc-restore-check-", suffix=".sqlite3", dir=verification_dir)
    os.close(fd)
    try:
        with closing(sqlite3.connect(Path(backup_path).resolve().as_uri()+"?mode=ro", uri=True)) as source, \
                closing(sqlite3.connect(restored)) as destination:
            source.backup(destination, pages=256, sleep=0.01)
            destination.commit()
        restored_report = verify_backup(restored)
        if restored_report["table_counts"] != report["table_counts"] or \
                restored_report["schema_sha256"] != report["schema_sha256"] or \
                restored_report["logical_sha256"] != report["logical_sha256"]:
            raise ValueError("Restored SQLite backup differs in schema or logical database contents")
        return {"verified": True, "source_sha256": report["sha256"],
                "tables_verified": len(report["table_counts"])}
    finally:
        try:
            os.unlink(restored)
        except FileNotFoundError:
            pass
