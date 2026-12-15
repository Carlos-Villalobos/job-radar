"""Línea de comandos.

    python -m job_radar ingest --source all|linkedin_email|ats [--days 3]   # leer, normalizar, deduplicar, guardar
                                                                    # y recalcular el radar
    python -m job_radar radar [--days 30] [--top 10] [--role qa_sdet] # skills más pedidas por familia de roles
    python -m job_radar digest [--dry-run]                          # digest por Telegram (o en pantalla)
    python -m job_radar bot                                         # bot de Telegram (long polling)
    python -m job_radar profile --from-cv RUTA/cv.md                # skills de tu CV -> config/profile.yaml
    python -m job_radar validate                                    # Great Expectations (código 1 si falla)
    python -m job_radar stats                                       # conteos y verificación de duplicados
    python -m job_radar export                                      # copia en Parquet
"""
import argparse
import fcntl
import sys

from job_radar import radar, store
from job_radar.config import DATA_DIR, env
from job_radar.sources import ats, boards, linkedin_email

# Cada fuente devuelve (ofertas, errores parciales). Orden: primero el correo, luego los ATS, que completan
# con descripción las ofertas que LinkedIn trajo incompletas.
SOURCES = {
    "linkedin_email": lambda args: (linkedin_email.fetch(days=args.days), {}),
    "ats": lambda args: ats.fetch(known_urls=store.known_urls()),
    "boards": lambda args: boards.fetch(),
}


def ingest(args) -> int:
    # Una sola ingesta a la vez (el timer y /buscar podrían coincidir)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(DATA_DIR / "ingest.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Ya hay una ingesta en marcha.")
        if args.notify:
            _notify("🔎 Ya había una búsqueda en marcha: te aviso cuando termine el timer o vuelve a probar luego.")
        return 0
    before = _with_db(_job_ids) if args.notify else set()
    code = _ingest(args)
    if args.notify:
        _notify(_with_db(lambda conn: search_summary(conn, before)) + (" ⚠️ Alguna fuente falló." if code else ""))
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
    """«71 ofertas nuevas, 4 para ti»: para ti = las nuevas que salen en /pendientes (mismos filtros y nota)."""
    from job_radar import digest
    new = _job_ids(conn) - before
    if not new:
        return "🔎 Búsqueda terminada: 0 ofertas nuevas."
    text = f"🔎 Búsqueda terminada: {len(new)} oferta{'s' if len(new) != 1 else ''} nueva{'s' if len(new) != 1 else ''}"
    try:
        mine = len(new & {job["id_hash"] for job in digest.pending(conn)})
    except Exception as e:      # p. ej. un YAML roto: el aviso sale igual, sin ese dato
        print(f"[aviso] ⚠️ {type(e).__name__}: {e}")
        return text + "."
    return text + (f", {mine} para ti. /pendientes para verlas." if mine else ", ninguna para ti.")


def _notify(text: str) -> None:
    client, chat_id = _telegram()
    client.send_message(chat_id, text)


def _ingest(args) -> int:
    # Primero se leen todas las fuentes (red, minutos) y solo después se abre la base: DuckDB admite un solo
    # proceso escritor y así el bot casi nunca la encuentra ocupada.
    fetched = []
    for name in (list(SOURCES) if args.source == "all" else [args.source]):
        try:
            jobs, partial = SOURCES[name](args)
            error = "; ".join(f"{k}: {v}" for k, v in partial.items()) or None
        except Exception as e:  # la corrida queda registrada aunque la fuente falle
            jobs, error = [], f"{type(e).__name__}: {e}"
        fetched.append((name, jobs, error))
    conn = store.connect(wait=120)
    failed = False
    for name, jobs, error in fetched:
        summary = store.save(conn, jobs, name, error)
        failed = failed or (error is not None and not jobs)
        print(f"[{name}] leídas: {summary['fetched']} · únicas en el lote: {summary['unique_in_batch']} · "
              f"nuevas: {summary['inserted']} · ya existían: {summary['updated']}" + (f" · ⚠️ {error}" if error else ""))
    try:
        r = radar.refresh(conn)
        print(f"[radar] ofertas: {r['jobs']} · en el radar: {r['in_radar']} · con skills: {r['with_skills']} · "
              f"menciones: {r['mentions']} · nota ≥ umbral: {r['passing']}")
    except Exception as e:  # un YAML roto no debe impedir guardar la ingesta, pero la corrida queda como fallida
        print(f"[radar] ⚠️ {type(e).__name__}: {e}")
        failed = True
    if args.alerts and not failed:
        try:
            from job_radar import digest
            client, chat_id = _telegram()
            sent = digest.send_alerts(conn, client, chat_id)
            print(f"[avisos] ofertas con nota alta enviadas: {sent}")
        except Exception as e:  # un fallo de Telegram no invalida la ingesta
            print(f"[avisos] ⚠️ {type(e).__name__}: {e}")
    store.export_parquet(conn)
    if args.validate and validate_report(conn) != 0:
        failed = True
    return 1 if failed else 0


def validate_report(conn) -> int:
    from job_radar.validate import validate  # importa Great Expectations solo cuando hace falta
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
    print(f"Ofertas: {total} · id_hash distintos: {distinct} · URLs repetidas: {urls_dup}")
    for row in conn.execute("SELECT work_mode, schedule, count(*) FROM jobs GROUP BY ALL ORDER BY 3 DESC").fetchall():
        print(f"  {row[0]:8} {row[1]:10} {row[2]}")
    print("Últimas corridas:")
    for r in conn.execute("SELECT run_at, source, fetched, unique_in_batch, inserted, updated, error "
                          "FROM ingest_runs ORDER BY run_at DESC LIMIT 5").fetchall():
        print(f"  {r[0]:%Y-%m-%d %H:%M} {r[1]} leídas={r[2]} únicas={r[3]} nuevas={r[4]} existían={r[5]}"
              + (f" error={r[6]}" if r[6] else ""))
    return 0 if total == distinct and urls_dup == 0 else 1


def radar_report(args) -> int:
    conn = store.connect()
    radar.refresh(conn)   # siempre con los YAML actuales: si cambiaste roles o skills, se ve al momento
    print(f"Radar de skills · ofertas vistas en los últimos {args.days} días")
    for r in radar.report(conn, days=args.days, top=args.top, role=args.role):
        warn = "" if r["reliable"] else f" · ⚠️ menos de {radar.MIN_SAMPLE}, poco fiable"
        print(f"\n{r['label']} — {r['jobs']} ofertas · {r['described']} con descripción{warn}")
        for s in r["skills"]:
            print(f"  {s['skill']:22} {s['pct']:>4.0%}  ({s['count']})")
    return 0


def _telegram():
    from job_radar.telegram import Telegram
    chat_id = env("TELEGRAM_CHAT_ID")
    if not chat_id:
        raise SystemExit("Falta TELEGRAM_CHAT_ID en .env")
    return Telegram(env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_THREAD_ID")), chat_id


def digest_cmd(args) -> int:
    from job_radar import digest
    conn = store.connect(wait=120)
    if args.dry_run:   # no envía ni marca nada: para revisar el mensaje
        result = digest.send_daily(conn, None, None, dry_run=True)
        print(result["message"] or "(nada que enviar)")
        return 0
    client, chat_id = _telegram()
    result = digest.send_daily(conn, client, chat_id)
    print(f"[digest] enviadas: {result['sent']} · esperando: {result['waiting']}")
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
        raise SystemExit("Falta config/profile.yaml: cópialo de config/profile.example.yaml")
    skills, added, removed = scoring.update_profile_skills(Path(args.from_cv).expanduser())
    print(f"{len(skills)} skills en config/profile.yaml: {', '.join(skills)}")
    print(f"  añadidas: {', '.join(added) or '—'} · quitadas: {', '.join(removed) or '—'}")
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
    p.add_argument("--no-validate", dest="validate", action="store_false", help="No correr Great Expectations")
    p.add_argument("--notify", action="store_true", help="Avisar por Telegram al terminar (lo usa /buscar)")
    p.add_argument("--alerts", action="store_true", help="Enviar por Telegram las nuevas con nota alta (timer)")
    sub.add_parser("validate")
    sub.add_parser("stats")
    sub.add_parser("export")
    p = sub.add_parser("digest")
    p.add_argument("--dry-run", action="store_true", help="Mostrar el mensaje sin enviarlo ni marcar nada")
    sub.add_parser("bot")
    p = sub.add_parser("profile")
    p.add_argument("--from-cv", required=True, help="CV en texto o Markdown (se lee en local; no se guarda)")
    p = sub.add_parser("radar")
    p.add_argument("--days", type=int, default=30, help="Ofertas vistas en los últimos N días")
    p.add_argument("--top", type=int, default=10, help="Skills por familia")
    p.add_argument("--role", help="Solo una familia (key de config/roles.yaml)")
    args = parser.parse_args(argv)
    commands = {"ingest": ingest, "stats": stats, "export": export, "radar": radar_report, "digest": digest_cmd, "bot": bot_cmd, "profile": profile_cmd,
                "validate": lambda _a: validate_report(store.connect())}
    return commands[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
