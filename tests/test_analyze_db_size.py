import importlib.util
import mmap
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "analyze_db_size.py"
spec = importlib.util.spec_from_file_location("analyze_db_size", SCRIPT)
size_script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(size_script)


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "sample.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            "CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b TEXT);"
            "CREATE INDEX ix_a ON t (a); CREATE UNIQUE INDEX uq_ab ON t (a, b); CREATE INDEX ix_b ON t (b);"
            "CREATE TABLE gone (x TEXT);")
        # Sizes around every overflow threshold, for table rows and for index entries.
        sizes = [0, 1, 480, 495, 1000, 1010, 2000, 4040, 4055, 4056, 4070, 8200, 50_000]
        db.executemany("INSERT INTO t (a, b) VALUES (?, ?)", [(f"{i}-" + "x" * n, "y" * (i % 7)) for i in range(60) for n in sizes])
        db.executemany("INSERT INTO gone VALUES (?)", [("z" * 3000,)] * 400)
        db.commit()
        db.execute("DROP TABLE gone")
        db.execute("DELETE FROM t WHERE id % 5 = 0")
        db.commit()
    return path


def test_every_page_is_accounted_for(database):
    with closing(sqlite3.connect(database)) as db, database.open("rb") as handle:
        with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            pages = size_script.measure_pages(db, buf)
        assert pages["unaccounted"] == 0
        assert pages["page_count"] == db.execute("PRAGMA page_count").fetchone()[0]
        assert pages["free"] == db.execute("PRAGMA freelist_count").fetchone()[0] > 0
        assert {r["name"] for r in pages["objects"]} == {"sqlite_schema", "t", "ix_a", "uq_ab", "ix_b"}
        assert sum(r["overflow"] for r in pages["objects"]) > 0


def test_only_the_covered_index_is_redundant(database):
    with closing(sqlite3.connect(database)) as db:
        assert size_script.redundant_indexes(db) == [("ix_a", "uq_ab")]


def test_report_leaves_the_file_unchanged(database, capsys):
    before = database.read_bytes()
    size_script.main(database)
    assert "Database unchanged: True" in capsys.readouterr().out
    assert database.read_bytes() == before
    assert [p.name for p in database.parent.iterdir()] == ["sample.db"]


def test_wal_database_is_refused(tmp_path):
    path = tmp_path / "wal.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t (x)")
    with pytest.raises(SystemExit, match="WAL"):
        size_script.main(path)
