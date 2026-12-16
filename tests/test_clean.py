"""Cleaning: only old, low-score, untouched offers are deleted, and compacting loses nothing."""
from datetime import datetime, timedelta, timezone

import pytest

from job_radar import __main__ as cli, radar, store, tracker
from job_radar.normalize import build_job


@pytest.fixture
def path(tmp_path, profile, monkeypatch):
    path = tmp_path / "jobs.duckdb"
    conn = store.connect(path)
    job = lambda title, source="lever": build_job(title=title, company=title, location="Madrid", description="x",
                                                  source=source, source_id=title, url=f"https://x.com/{title}", complete=True)
    low = ["Lawyer", "Nurse", "Published", "Marked", "Noted"]
    store.save(conn, [job(t) for t in low] + [job("QA Automation Engineer")], "lever")
    store.save(conn, [job("Mine", "manual")], "manual")
    radar.refresh(conn)
    old = datetime.now(timezone.utc) - timedelta(days=20)
    conn.execute("UPDATE jobs SET last_seen_at = ? WHERE title <> 'Published'", [old])
    ids = dict(conn.execute("SELECT title, id_hash FROM jobs").fetchall())
    tracker.set_status(conn, ids["Marked"], "descartada")
    conn.execute("UPDATE jobs SET notes = 'call them' WHERE title = 'Noted'")
    conn.close()
    real = store.connect
    monkeypatch.setattr(store, "connect", lambda p=path, wait=0: real(p, wait))
    return path


def titles(path):
    conn = store.connect(path)
    try:
        return {t for (t,) in conn.execute("SELECT title FROM jobs").fetchall()}
    finally:
        conn.close()


def test_prune_only_old_low_untouched(path):
    conn = store.connect(path)
    assert {row[3] for row in store.stale(conn, 5, 14)} == {"Lawyer", "Nurse"}
    assert store.prune(conn, 5, 14) == 2 and store.prune(conn, 5, 14) == 0
    assert conn.execute("SELECT count(*) FROM job_scores WHERE id_hash NOT IN (SELECT id_hash FROM jobs)").fetchone() == (0,)
    conn.close()
    assert titles(path) == {"Published", "Marked", "Noted", "Mine", "QA Automation Engineer"}


def test_nothing_is_stale_if_the_ingest_was_off(path):
    conn = store.connect(path)
    conn.execute("UPDATE ingest_runs SET run_at = run_at - INTERVAL 20 DAY")
    assert store.stale(conn, 5, 14) == []
    conn.close()


def test_compact_keeps_everything_and_gives_space_back(path):
    conn = store.connect(path)
    conn.execute("CREATE TABLE junk AS SELECT md5(i::VARCHAR) AS t FROM range(300000) r(i)")
    conn.execute("CHECKPOINT")
    conn.execute("CREATE TABLE tail AS SELECT md5(i::VARCHAR) AS t FROM range(50000) r(i)")     # keeps the hole inside
    conn.execute("CHECKPOINT")
    conn.execute("DROP TABLE junk")
    before = conn.execute("SELECT * FROM jobs ORDER BY n").fetchall()
    conn.close()
    assert store.compact(path) is None                                  # small: left alone
    old, new = store.compact(path, min_mb=0)
    assert new < old
    conn = store.connect(path)
    assert conn.execute("SELECT * FROM jobs ORDER BY n").fetchall() == before
    assert conn.execute("SELECT nextval('job_number')").fetchone()[0] == len(before) + 1
    with pytest.raises(Exception):                                      # the primary key is still there
        conn.execute("INSERT INTO jobs SELECT * FROM jobs LIMIT 1")
    conn.close()


def test_a_bad_copy_never_replaces_the_original(path, monkeypatch):
    marks = iter([1, 2])
    monkeypatch.setattr(store, "_fingerprint", lambda *_: next(marks))
    content = titles(path)
    with pytest.raises(RuntimeError):
        store.compact(path, min_mb=0)
    assert titles(path) == content and not list(path.parent.glob("*.compact"))


def test_after_the_digest_it_only_deletes_if_you_asked(path, profile, monkeypatch):
    from job_radar import scoring
    monkeypatch.setattr(store.compact, "__defaults__", (path, 100))
    cli._tidy()
    assert "Lawyer" in titles(path)
    scoring.PROFILE_FILE.write_text(scoring.PROFILE_FILE.read_text() + "forget_days: 14\n")
    cli._tidy()
    assert "Lawyer" not in titles(path) and "Published" in titles(path)
