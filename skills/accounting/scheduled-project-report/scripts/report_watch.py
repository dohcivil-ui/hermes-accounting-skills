"""Read-only overnight verification for the dedicated TSK installation."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

import run_report
import scheduled_reporting as sr


SCHEDULE = {
    "daily": "0 21 * * *", "weekly": "10 21 * * 0",
    "monthly": "20 21 28-31 * *", "reconcile": "10 0 * * *",
}


def require(condition):
    if not condition:
        raise ValueError("inconsistent report evidence")


def readonly(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5))


def due(now):
    today = now.astimezone(sr.BANGKOK).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)
    yield "reconcile", today + timedelta(minutes=10), today.date().isoformat()
    yield "daily", yesterday.replace(hour=21), yesterday.date().isoformat()
    if yesterday.weekday() == 6:
        yield "weekly", yesterday.replace(hour=21, minute=10), sr.reporting_period("weekly", yesterday).key
    if today.day == 1:
        yield "monthly", yesterday.replace(hour=21, minute=20), yesterday.strftime("%Y-%m")


def check_cron(folder, now):
    jobs = json.loads((folder / "jobs.json").read_text(encoding="utf8"))["jobs"]
    active = {}
    for kind, expr in SCHEDULE.items():
        script = f"lekza_tsk_{kind}.py"
        job, = [j for j in jobs if j.get("enabled") and Path(j.get("script") or "").name == script]
        require(Path(job["id"]).name == job["id"] and job["id"] not in ("", ".", ".."))
        require(job["script"] == script and job["schedule"]["expr"] == expr
                and job["timezone"] == "Asia/Bangkok" and job["no_agent"] and job["deliver"] == "local")
        active[kind] = job
    results = {}
    with readonly(folder / "executions.db") as db:
        for kind, scheduled, period in due(now):
            job = active[kind]
            stamp = scheduled.astimezone(timezone.utc).isoformat()
            row, = db.execute("""SELECT source, status, started_at, finished_at FROM executions
                                 WHERE job_id=? AND scheduled_instant=?""", (job["id"], stamp))
            require(row[:2] == ("builtin", "completed") and job["last_status"] == "ok")
            start, finish = map(datetime.fromisoformat, row[2:])
            recorded = datetime.fromisoformat(job["last_run_at"])
            require(scheduled <= start <= finish <= now and abs((finish - recorded).total_seconds()) < 3)
            name = recorded.astimezone(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S.md")
            output = (folder / "output" / job["id"] / name).read_text(encoding="utf8")
            result, = [json.loads(s) for s in output.splitlines() if s.startswith("{") and '"report_type"' in s]
            require(result["status"] == "complete" and result["report_type"] == kind
                    and result["period"] == period and type(result["delivered"]) is int
                    and result["delivered"] >= 0)
            results[kind] = (start, finish, result["delivered"])
    return results


class DeliveryWarning(Exception):
    """Only fixed, non-sensitive strings can reach the owner."""


def inspect_ledger(db, destination, now, results):
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    rows = db.execute("SELECT * FROM report_deliveries").fetchall()
    groups = defaultdict(set)
    ids = set()
    for row in rows:
        if row["state"] != "delivered":
            raise DeliveryWarning("ยังมีรายการค้างหรือไม่ทราบผลส่ง")
        require(row["destination"] == destination)
        mid = row["external_id"]
        require(mid)
        key = row["report_type"], row["period_key"]
        part = row["artifact_type"], row["chunk_index"]
        if mid in ids or part in groups[key]:
            raise DeliveryWarning("พบรหัสข้อความหรือรายการส่งซ้ำ")
        if row["attempt_count"] != 1:
            raise DeliveryWarning("พบจำนวนครั้งส่งผิดปกติ โปรดตรวจประวัติ")
        ids.add(mid)
        groups[key].add(part)

    for (kind, key), parts in groups.items():
        count = sum(k == "telegram_text" for k, _ in parts)
        expected = {("telegram_text", i) for i in range(count)}
        require(kind in {"weekly", "monthly", "daily", "weekly_revision", "monthly_revision",
                         "manual_history", "manual_monthly_pdf"})
        require(count or kind == "manual_monthly_pdf")
        if kind == "manual_monthly_pdf":
            require(not count)
        elif kind != "daily":
            expected.add(("html_attachment", 0))
        if kind not in ("weekly", "daily"):
            expected.add(("pdf_attachment", 0))
        require(expected == parts)

    for kind, _, key in due(now):
        if kind != "reconcile":
            require((kind, key) in groups)
        if kind == "daily":
            frozen, = db.execute("SELECT chunks FROM daily_text WHERE day=? AND destination=?", (key, destination))
            require(len(json.loads(frozen[0])) == len(groups[kind, key]))
        if results:
            start, finish, sent = results[kind]
            types = ("weekly_revision", "monthly_revision") if kind == "reconcile" else (kind,)
            actual = sum(r["report_type"] in types and (kind == "reconcile" or r["period_key"] == key)
                         and start.timestamp() <= r["updated_at"] <= finish.timestamp() for r in rows)
            require(sent == actual)

    heads = {}
    covered = set()
    for row in db.execute("SELECT * FROM report_editions ORDER BY revision"):
        code, rev = row["code"], row["revision"]
        require(row["destination"] == destination and row["complete"] == 1)
        period = sr.history_period(code, now)
        if rev:
            require(code in heads and heads[code]["revision"] + 1 == rev
                    and heads[code]["digest"] != row["digest"])
        kind = period.report_type + ("_revision" if rev else "")
        key = f"{period.key}/r{rev}" if rev else period.key
        require((kind, key) in groups)
        frozen = sr._restore(period, row["payload"], rev)
        require(sr._snapshot(frozen)[0] == row["digest"])
        chunks = sr.chunk_telegram_text(sr.render_telegram(frozen), limit=row["chunk_limit"])
        require(len(chunks) == sum(k == "telegram_text" for k, _ in groups[kind, key]))
        heads[code] = row
        covered.add((kind, key))
    require(covered == {k for k in groups if k[0].startswith(("monthly", "weekly"))})
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_requests'").fetchone():
        requests = {r[0] for r in db.execute("SELECT identity FROM history_requests WHERE destination=?",
                                            (destination,))}
        require(requests == {key for kind, key in groups if kind == "manual_history"})
    return heads


def account_summary(reader, now, heads):
    # The production reader checks the complete owner index against Sheets in both directions.
    projects, rows = reader.read()
    confirmed = [t for t in rows if t["status"] == "confirmed"]
    require(all(t["company_id"] == "TSK" for t in confirmed))
    day = now.astimezone(sr.BANGKOK) - timedelta(days=1)
    report = sr.aggregate_report("daily", sr.reporting_period("daily", day), projects, rows)
    lines = [f"SQLite ตรงกับ Sheets · ยืนยันทั้งหมด {len(confirmed)} รายการ",
             f"วันที่ {day:%d/%m/%Y} ตามสลิป ณ เวลาตรวจ",
             f"รับ {report.income:,.2f} · จ่าย {report.expense:,.2f} บาท",
             f"สุทธิ {report.income - report.expense:,.2f} บาท"]
    if heads is not None:
        for code, row in heads.items():
            period = sr.history_period(code, now)
            current = sr.aggregate_report(period.report_type, period, projects, rows)
            if sr._snapshot(current)[0] != row["digest"]:
                lines.append(f"⚠️ ยอดงวด {period.key} ต่างจากฉบับล่าสุด ตรวจรายการหลังรอบด้วย")
                return lines, False
        lines.append(f"ยอดงวดปิดตรงกัน {len(heads)} งวด")
    return lines, True


def summary(now, cron, ledger, sender, read_accounts):
    lines = []
    ok = True
    results = heads = None
    try:
        results = check_cron(cron, now)
        lines.append(f"Cron ผ่าน {len(results)} งานที่ถึงรอบ · 00.10 น. ส่งเพิ่ม {results['reconcile'][2]} ชิ้น")
    except Exception:
        lines.append("⚠️ Cron ไม่ครบหรือยืนยันผลรันอัตโนมัติไม่ได้ ตรวจประวัติ Hermes")
        ok = False
    try:
        with readonly(ledger) as db:
            heads = inspect_ledger(db, sender.destination, now, results)
        lines.append("ไม่พบรายการซ้ำหรือค้างในประวัติส่ง")
    except DeliveryWarning as exc:
        lines.append(f"⚠️ {exc}")
        ok = False
    except Exception:
        lines.append("⚠️ ตรวจประวัติส่ง พบความผิดปกติหรือหลักฐานไม่ครบ")
        ok = False
    try:
        amounts, match = read_accounts(now, heads)
        lines.extend(amounts)
        ok = ok and match
    except Exception:
        lines.append("⚠️ บัญชีไม่ตรงหรืออ่านข้อมูลไม่ครบ กรุณาตรวจ SQLite และ Sheets")
        ok = False
    status = "✅ ผ่าน" if ok else "⚠️ ต้องตรวจสอบ"
    return "\n".join([f"ไทสกล · ตรวจระบบ {now.astimezone(sr.BANGKOK):%d/%m/%Y %H:%M} · {status}", *lines]), ok


def notify(path, sender, day, text):
    # Reserve one Bangkok date before any network call. Never replay an uncertain send.
    ledger = sr.DeliveryLedger(path)
    key = ledger.ensure("watch", day, sender.destination, "telegram_text", 0)
    claim = ledger.claim(key)
    if claim is None:
        require(ledger.delivered(key))
        return False
    ledger.mark_external_attempt(claim)
    try:
        message = sender.send_text(sender.destination, text)
    except sr.DefinitiveDeliveryError:
        ledger.mark_definitive_failure(claim)
        raise
    ledger.mark_delivered(claim, message)
    return True


def main(argv):
    require(argv in ([], ["--preview"]))
    os.umask(0o077)
    base = Path("/data")
    bridge = base / "plugins/accounting-slip-bridge"
    sys.path.insert(0, str(bridge))
    import company_pilot
    env = os.environ
    require(env["LEKZA_LIVE_COMPANY"] == "TSK")
    settings = company_pilot.live_config(env)
    sender = sr.TelegramSender(env["LEKZA_REPORT_TELEGRAM_BOT_TOKEN"], settings["owner"])
    now = datetime.now(sr.BANGKOK)
    require(argv or (now.hour, now.minute) >= (0, 17))

    def read_accounts(stamp, heads):
        google = run_report._load_google_module(base / "plugins")
        provider = google.RefreshingTokenProvider.from_environment(env)
        reader = sr.ReportingSheetsReader(env["LEKZA_ACCOUNTING_SPREADSHEET_ID"], provider)
        return account_summary(reader, stamp, heads)

    path = Path(env["LEKZA_REPORT_LEDGER_DB"])
    text, ok = summary(now, base / "cron", path, sender, read_accounts)
    if argv:
        print(text)
    else:
        sent = notify(path.with_name("watch.db"), sender, now.date().isoformat(), text)
        print(json.dumps(dict(checks_passed=ok, sent=sent, day=now.date().isoformat())))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:
        sys.exit("Report watch unavailable or delivery uncertain. Check locally before retry.")
