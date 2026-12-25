"""Command line.

    python -m job_radar ingest --source all|linkedin_email|ats|boards [--days 3]   # read, normalise, deduplicate, save
                                                                    # and rebuild the radar
    python -m job_radar radar [--days 30] [--top 10] [--role qa_sdet] # most requested skills per role family
    python -m job_radar digest [--dry-run]                          # digest by Telegram (or on screen)
    python -m job_radar bot                                         # Telegram bot (long polling)
    python -m job_radar profile --from-cv PATH/cv.md                # skills of your CV -> config/profile.yaml
    python -m job_radar validate                                    # Great Expectations (exit code 1 on failure)
    python -m job_radar stats                                       # counts and duplicate check
    python -m job_radar clean [--days 14] [--apply]                 # old low-score offers: list them, or delete and compact
    python -m job_radar export                                      # Parquet copy
"""
import argparse
import fcntl
import sys

from job_radar import radar, store
from job_radar.config import DATA_DIR, env
from job_radar.sources import ats, boards, linkedin_email

# Each source returns (offers, partial errors). Order: email first, then the ATS, which complete with a
# description the offers LinkedIn brought without one.
SOURCES = {
    "linkedin_email": lambda args: (linkedin_email.fetch(days=args.days), {}),
    "ats": lambda args: ats.fetch(known_urls=store.known_urls()),
    "boards": lambda args: boards.fetch(),
}


def ingest(args) -> int:
    # One ingest at a time (the timer and /update could overlap)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(DATA_DIR / "ingest.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("An ingest is already running.")
        if args.notify:
            _notify("🔎 A search was already running: wait for it to finish or try again later.")
        return 0
    before = _with_db(_job_ids) if args.notify else set()
    code = _ingest(args)
    if args.notify:
        _notify(_with_db(lambda conn: search_summary(conn, before)) + (" ⚠️ Some source failed." if code else ""))
    return code


def _with_db(fn):
    conn = store.connect(wait=120)
    try:
        return fn(conn)
    finally:
        conn.close()


def _job_ids(conn) -> set[str]:
    return {i for (i,) in conn.execute("SELECT id_hash FROM jobs").fetchall()}


def search_summary(conn, before: set[str]) -> str:
    """"71 new offers, 4 for you": for you = the new ones listed in /pending (same filters and score)."""
    from job_radar import digest
    new = _job_ids(conn) - before
    if not new:
        return "🔎 Search finished: 0 new offers."
    text = f"🔎 Search finished: {len(new)} new offer{'s' if len(new) != 1 else ''}"
    try:
        mine = len(new & {job["id_hash"] for job in digest.pending(conn)})
    except Exception as e:      # e.g. a broken YAML: the notice still goes out, without that figure
        print(f"[notice] ⚠️ {type(e).__name__}: {e}")
        return text + "."
    return text + (f", {mine} for you. /pending to see them." if mine else ", none for you.")


def _notify(text: str) -> None:
    client, chat_id = _telegram()
    client.send_message(chat_id, text)


def _ingest(args) -> int:
    # First every source is read (network, minutes) and only then the database is opened: DuckDB allows a single
    # writer process, so the bot hardly ever finds it busy.
    fetched, portals = [], None
    for name in (list(SOURCES) if args.source == "all" else [args.source]):
        try:
            jobs, partial = SOURCES[name](args)
            if name == "ats":
                portals = jobs, partial
            error = "; ".join(f"{k}: {v}" for k, v in partial.items()) or None
        except Exception as e:  # the run is recorded even if the source fails
            jobs, error = [], f"{type(e).__name__}: {e}"
        fetched.append((name, jobs, error))
    conn = store.connect(wait=120)
    failed = False
    for name, jobs, error in fetched:
        summary = store.save(conn, jobs, name, error)
        failed = failed or (error is not None and not jobs)
        print(f"[{name}] read: {summary['fetched']} · unique in the batch: {summary['unique_in_batch']} · "
              f"new: {summary['inserted']} · already known: {summary['updated']}" + (f" · ⚠️ {error}" if error else ""))
    if portals:
        closed, back = store.archive_closed(conn, *portals)
        print(f"[ats] no longer listed, archived: {closed} · listed again: {back}")
    try:
        r = radar.refresh(conn)
        print(f"[radar] offers: {r['jobs']} · on the radar: {r['in_radar']} · with skills: {r['with_skills']} · "
              f"menciones: {r['mentions']} · score ≥ threshold: {r['passing']}")
    except Exception as e:  # a broken YAML must not stop the ingest from being saved, but the run counts as failed
        print(f"[radar] ⚠️ {type(e).__name__}: {e}")
        failed = True
    if args.alerts and not failed:
        try:
            from job_radar import digest
            client, chat_id = _telegram()
            sent = digest.send_alerts(conn, client, chat_id)
            print(f"[alerts] high-score offers sent: {sent}")
        except Exception as e:  # a Telegram failure does not invalidate the ingest
            print(f"[alerts] ⚠️ {type(e).__name__}: {e}")
    store.export_parquet(conn)
    if args.validate and validate_report(conn) != 0:
        failed = True
    return 1 if failed else 0


def validate_report(conn) -> int:
    from job_radar.validate import validate  # imports Great Expectations only when needed
    rows = validate(conn)
    bad = [r for r in rows if not r["success"]]
    print(f"Validaciones: {len(rows) - len(bad)}/{len(rows)} correctas")
    for r in bad:
        print(f"  ❌ [{r['suite']}] {r['expectation']} ({r['column_name']}): "
              f"{r['unexpected_count'] if r['unexpected_count'] is not None else ''} {r['detail'] or ''}")
    return 1 if bad else 0


def stats(_args) -> int:
    conn = store.connect()
    total, distinct = conn.execute("SELECT count(*), count(DISTINCT id_hash) FROM jobs").fetchone()
    urls_dup = conn.execute("SELECT count(*) FROM (SELECT url FROM jobs GROUP BY url HAVING count(*) > 1)").fetchone()[0]
    print(f"Offers: {total} · distinct id_hash: {distinct} · repeated URLs: {urls_dup}")
    for row in conn.execute("SELECT work_mode, schedule, count(*) FROM jobs GROUP BY ALL ORDER BY 3 DESC").fetchall():
        print(f"  {row[0]:8} {row[1]:10} {row[2]}")
    print("Latest runs:")
    for r in conn.execute("SELECT run_at, source, fetched, unique_in_batch, inserted, updated, error "
                          "FROM ingest_runs ORDER BY run_at DESC LIMIT 5").fetchall():
        print(f"  {r[0]:%Y-%m-%d %H:%M} {r[1]} read={r[2]} unique={r[3]} new={r[4]} known={r[5]}"
              + (f" error={r[6]}" if r[6] else ""))
    return 0 if total == distinct and urls_dup == 0 else 1


def radar_report(args) -> int:
    conn = store.connect()
    radar.refresh(conn)   # always with the current YAML files: if you changed roles or skills, it shows right away
    print(f"Skills radar · offers seen in the last {args.days} days")
    for r in radar.report(conn, days=args.days, top=args.top, role=args.role):
        warn = "" if r["reliable"] else f" · ⚠️ fewer than {radar.MIN_SAMPLE}, not reliable"
        print(f"\n{r['label']} — {r['jobs']} offers · {r['described']} with description{warn}")
        for s in r["skills"]:
            print(f"  {s['skill']:22} {s['pct']:>4.0%}  ({s['count']})")
    return 0


def _telegram():
    from job_radar.telegram import Telegram
    chat_id = env("TELEGRAM_CHAT_ID")
    if not chat_id:
        raise SystemExit("TELEGRAM_CHAT_ID is missing in .env")
    return Telegram(env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_THREAD_ID")), chat_id


def digest_cmd(args) -> int:
    from job_radar import digest
    conn = store.connect(wait=120)
    if args.dry_run:   # sends and marks nothing: to check the message
        result = digest.send_daily(conn, None, None, dry_run=True)
        print(result["message"] or "(nothing to send)")
        return 0
    client, chat_id = _telegram()
    result = digest.send_daily(conn, client, chat_id)
    print(f"[digest] sent: {result['sent']} · waiting: {result['waiting']}")
    conn.close()
    try:
        _tidy()
    except Exception as e:      # the digest is already sent: the next one tries again
        print(f"[clean] ⚠️ {type(e).__name__}: {e}")
    return 0


def _tidy() -> None:
    """After the digest: deletes the old low-score offers (only with `forget_days` in your profile) and compacts."""
    from job_radar import scoring
    profile = scoring.load_profile() or {}
    if profile.get("forget_days"):
        deleted = _with_db(lambda conn: store.prune(conn, profile["min_score"], int(profile["forget_days"])))
        print(f"[clean] old offers deleted: {deleted}")
    if sizes := store.compact():
        print(f"[clean] database compacted: {sizes[0] / 1e6:.0f} → {sizes[1] / 1e6:.0f} MB")


def clean(args) -> int:
    from job_radar import scoring
    profile = scoring.load_profile()
    if not profile:
        raise SystemExit("Without config/profile.yaml there is no score: nothing to clean")
    if args.days < 1:
        raise SystemExit("--days must be 1 or more")
    below = profile["min_score"]
    if not args.apply:
        rows = _with_db(lambda conn: store.stale(conn, below, args.days))
        for _, n, score, title, company in rows:
            print(f"#{n} · {score} · {title} · {company}")
        print(f"{len(rows)} offers with score < {below} not seen for {args.days} days. Delete them for good: add --apply")
        return 0
    print(f"Deleted: {_with_db(lambda conn: store.prune(conn, below, args.days))}")
    before, after = store.compact(min_mb=0)
    print(f"Database: {before / 1e6:.1f} → {after / 1e6:.1f} MB")
    return 0


def bot_cmd(_args) -> int:
    from job_radar import api, bot
    client, chat_id = _telegram()
    api.start()
    try:
        bot.run(client, chat_id)
    except KeyboardInterrupt:
        pass
    return 0


def profile_cmd(args) -> int:
    from pathlib import Path

    from job_radar import scoring
    if not scoring.PROFILE_FILE.exists():
        raise SystemExit("config/profile.yaml is missing: copy it from config/profile.example.yaml")
    skills, added, removed = scoring.update_profile_skills(Path(args.from_cv).expanduser())
    print(f"{len(skills)} skills in config/profile.yaml: {', '.join(skills)}")
    print(f"  added: {', '.join(added) or '—'} · removed: {', '.join(removed) or '—'}")
    return 0


def export(_args) -> int:
    print("\n".join(store.export_parquet(store.connect())))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="job_radar")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest")
    p.add_argument("--source", choices=["all", *SOURCES], default="all")
    p.add_argument("--days", type=int, default=3)
    p.add_argument("--no-validate", dest="validate", action="store_false", help="Skip Great Expectations")
    p.add_argument("--notify", action="store_true", help="Notify by Telegram when done (used by /update)")
    p.add_argument("--alerts", action="store_true", help="Send the new high-score offers by Telegram (timer)")
    sub.add_parser("validate")
    sub.add_parser("stats")
    sub.add_parser("export")
    p = sub.add_parser("clean")
    p.add_argument("--days", type=int, default=14, help="Not seen in any source for N days")
    p.add_argument("--apply", action="store_true", help="Delete them for good and compact the database")
    p = sub.add_parser("digest")
    p.add_argument("--dry-run", action="store_true", help="Show the message without sending it or marking anything")
    sub.add_parser("bot")
    p = sub.add_parser("profile")
    p.add_argument("--from-cv", required=True, help="CV as text or Markdown (read locally; not stored)")
    p = sub.add_parser("radar")
    p.add_argument("--days", type=int, default=30, help="Offers seen in the last N days")
    p.add_argument("--top", type=int, default=10, help="Skills per family")
    p.add_argument("--role", help="Only one family (key in config/roles.yaml)")
    args = parser.parse_args(argv)
    commands = {"ingest": ingest, "stats": stats, "export": export, "clean": clean, "radar": radar_report, "digest": digest_cmd, "bot": bot_cmd, "profile": profile_cmd,
                "validate": lambda _a: validate_report(store.connect())}
    return commands[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
