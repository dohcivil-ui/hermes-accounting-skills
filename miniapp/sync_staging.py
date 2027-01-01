"""Owner-scoped export. No secrets, personal names or slip links in output."""
import base64
from copy import copy
from datetime import datetime
from zoneinfo import ZoneInfo
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from urllib.parse import urlsplit
from contextlib import closing

import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def guard(value):
    if not value:
        raise ValueError("staging export rejected")


def _confirmation_time(value):
    """Export only the Bangkok day, never infer it from the slip or sync time."""
    try:
        stamp = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        if stamp.utcoffset() is not None:
            return stamp.astimezone(ZoneInfo("Asia/Bangkok"))
    except (ValueError, OverflowError):
        pass
    return None


def summarize(projects, transactions, owned, reporting, *, live=False, company="TSK"):
    companies = {p["company_id"]: p["company_name"] for p in projects}
    guard(not live or company in ("TSK", "TRM"))
    guard(set(companies) == ({company} if live else {"PILOT-01", "PILOT-02"}))
    names = {p["project_id"]: p["job_name"] for p in projects}
    parent = {p["project_id"]: p["company_id"] for p in projects}
    guard(len(names) == len(projects) and all(k.startswith(v + "-") for k,v in parent.items()))
    rows = []
    order = {}
    seen = set()
    for t in transactions:
        status = str(t["status"]).strip()
        identity = str(t["transaction_id"] or "").strip()
        guard(identity and status in ("confirmed", "deleted"))
        if status == "deleted":
            continue
        code = t["project_id"]
        guard(code in parent and parent[code] == t["company_id"])
        guard(identity not in seen)
        seen.add(identity)
        cents = reporting._amount(t["amount"]) * 100
        guard(0 < cents <= 999999999999 and cents % 1 == 0 and t["type"] in ("income", "expense"))
        guard(owned.get(identity) == (parent[code], code, t["date"], t["type"], t["category"], int(cents)))
        short_id = hashlib.sha256(identity.encode()).hexdigest()[:16]
        stamp = _confirmation_time(t.get("confirmed_at"))
        if stamp:
            order[short_id] = (stamp, len(rows))
        rows.append(dict(id=short_id, ref="LK-" + short_id[:8], project=code,
                         date=reporting._transaction_date(t["date"]).isoformat(),
                         recordedDate=stamp.date().isoformat() if stamp else None,
                         amount=int(cents), category=t["category"] or "-", type=t["type"],
                         confirmed=True, note="", payer="-", payee="-"))
    guard(seen == set(owned))
    # Stable day sorting in the viewer preserves this order for same-day ties.
    rows.sort(key=lambda row: order.get(row["id"], ()), reverse=True)
    return dict(scope="live-v1" if live else "pilot-v1", stamp=int(time.time()), rows=rows, names=names,
                companies=companies, parent=parent)


def add_changes(view, conn, uid, history=None):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='slip_changes'").fetchone():
        return
    records = {r["id"]: r for r in view["rows"]}
    for tid, stamp, old, new, done in conn.execute("""SELECT tid, stamp, before_json, after_json, done
            FROM slip_changes WHERE actor=? ORDER BY rowid DESC""", (uid,)):
        guard(done)
        a, b = json.loads(old), json.loads(new)
        if history is not None:
            history.update((a["project_id"], b["project_id"]))
        row = records.get(hashlib.sha256(tid.encode()).hexdigest()[:16])
        if row:
            changes = [[k, a[k], b[k]] for k in ("company", "project", "category") if a[k] != b[k]]
            row.setdefault("history", []).append(dict(time=stamp, actor="เจ้าของบัญชี", changes=changes))


def add_jobs(view, reader, settings, history, job_module):
    jobs = {}
    for co, book in settings["books"].items():
        scoped = copy(reader)
        scoped.spreadsheet_id = book["sheet"]
        data = scoped._get("Project_Summary!A:N")
        guard(data and tuple(data[0]) == job_module.SUMMARY)
        for row in data[1:]:
            if not row:
                continue
            pid, name, state, value = row[:4]
            guard(pid not in jobs and view["parent"][pid] == co and view["names"][pid] == name)
            guard(state in job_module.STATES)
            jobs[pid] = dict(state=state, value=job_module.cents(value) if value != "" else None,
                             closed=row[13] if len(row) > 13 else "",
                             canDelete=state == "active" and name != "ส่วนกลาง" and pid not in history)
    guard(jobs.keys() == view["names"].keys())
    view["jobs"] = jobs


def _publish(payload, signing_key):
    origin_file = signing_key.with_name("dashboard-origin.txt")
    guard(origin_file.resolve(strict=True) == origin_file)
    origin = origin_file.read_text(encoding="ascii").strip()
    url = urlsplit(origin)
    guard(url.hostname and origin == "https://" + url.hostname)
    live = payload["scope"] in ("live-v1", "live-stale-v1")
    guard(live == (os.environ["LEKZA_RUNTIME_ENV"] == "production"))
    is_pilot = hashlib.sha256(origin.encode()).hexdigest() == "7b5dabf21f391df9ee32c91f54dbc4a1a68a5f4840f5f0a3ec1bded3a5e27967"
    guard(is_pilot != live)
    if live:
        guard(hashlib.sha256(origin.encode()).hexdigest() == os.environ["LEKZA_LIVE_DASHBOARD_SHA256"])
    view = json.dumps(payload, ensure_ascii=True)
    sig = Ed25519PrivateKey.from_private_bytes(signing_key.read_bytes()).sign(view.encode())
    res = requests.post(origin + "/api/snapshot",
                        json=dict(payload=view, signature=base64.urlsafe_b64encode(sig).decode()),
                        timeout=20, allow_redirects=False)
    guard(res.status_code == 200 and res.json().get("updated") is True)


def sync(settings=None):
    e = os.environ
    if e.get("LEKZA_RUNTIME_ENV") == "production":
        company = e.get("LEKZA_LIVE_COMPANY")
        guard(company in ("TSK", "TRM") and company == e.get("LEKZA_TENANT_ID"))
        guard(settings and settings.get("scope") == "live-v1")
        guard(set(settings["books"]) == {company} and settings["owner"] == e["LEKZA_REPORT_TELEGRAM_CHAT_ID"])
        guard(settings["bot"] == e["TELEGRAM_BOT_TOKEN"].split(":")[0])
        return _export(settings, Path("/data/lekza-live"), settings["owner"], live=True)
    root = Path("/data/lekza-staging")
    guard(e["LEKZA_RUNTIME_ENV"] == "staging" and e["LEKZA_STAGING_DATA_ROOT"] == str(root))
    guard(root.resolve(strict=True) == root)
    uid = e["LEKZA_STAGING_TELEGRAM_USER_IDS"]
    guard(uid.isdecimal() and uid == e["LEKZA_STAGING_TELEGRAM_CHAT_IDS"])
    guard(settings and uid == settings["owner"] and e["LEKZA_STAGING_TELEGRAM_BOT_IDS"] == settings["bot"])
    digest = hashlib.sha256(("lekza-tg-pilot-261216/" + settings["bot"] + "/" + uid).encode())
    guard(digest.hexdigest() == settings["owner_check"])
    return _export(settings, root, uid, live=False)


def _export(settings, root, uid, *, live):
    guard(root.resolve(strict=True) == root)
    db = root / "state/transactions.db"
    signing_key = root / "state/mini-dashboard-signing.key"
    guard(str(db) == os.environ["LEKZA_TRANSACTION_STATE_DB"] and db.resolve(strict=True) == db)
    guard(signing_key.resolve(strict=True) == signing_key)
    started = int(time.time())
    try:
        payload = _collect(settings, db, uid)
    except Exception:
        # No partial ledger or identifiers may leave the host on failure.
        _publish(dict(scope="live-stale-v1" if live else "pilot-stale-v1", stamp=started), signing_key)
        raise
    payload["stamp"] = started
    _publish(payload, signing_key)


def _collect(settings, db, uid):
    sys.path.insert(0, "/data/skills/accounting/conversational-accounting-agent/scripts")
    import query_accounting as q
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import company_pilot
    import project_jobs
    generation = company_pilot.audit_generation(db)
    reader = q.build_reader()
    projects, tx = reader.read()
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        owned = company_pilot.confirmed_index(conn, uid)
        history = {r[0] for r in conn.execute("SELECT DISTINCT project_id FROM transaction_state")}
    history.update(t["project_id"] for t in tx)
    live = settings.get("scope") == "live-v1"
    payload = summarize(projects, tx, owned, q._reporting_module(), live=live,
                        company=next(iter(settings["books"])) if live else None)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        add_changes(payload, conn, uid, history)
    add_jobs(payload, reader, settings, history, project_jobs)
    guard(company_pilot.audit_generation(db) == generation)
    return payload


if __name__ == "__main__":
    try:
        import company_pilot
        sync(company_pilot.config(os.environ))
    except Exception:
        sys.exit("Staging sync failed")
