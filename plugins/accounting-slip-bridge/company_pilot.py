"""Opt-in, single-owner routing. No external writes before confirmation."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata

ROOT = Path("/data/lekza-staging")
CONFIG = ROOT / "state/company-books.json"
LIVE_ROOT = Path("/data/lekza-live")
GENERAL = "ส่วนกลาง"
EXPENSE = {"materials": ("ค่าวัสดุ", "วัสดุก่อสร้าง"), "labor": ("ค่าแรง",),
           "transport": ("ค่าขนส่ง",), "contractor": ("ค่าผู้รับเหมา", "ค่าจ้างเหมา"),
           "ทำบุญ/บริจาค": ("ร่วมบุญ", "ทำบุญ", "บริจาค", "ถวายปัจจัย")}
INCOME = {"installment": ("รับเงินงวด", "รับงวดงาน", "รับค่างวด"),
          "advance_refund": ("รับเงินคืน", "เงินทดรอง")}
SAVE_LOCK = threading.Lock()


def check(ok):
    if not ok:
        raise ValueError("ตรวจสอบบริษัทและโครงการอีกครั้ง")


def normalize(value):
    return " ".join(unicodedata.normalize("NFC", str(value or "")).casefold().split())


def name(value):
    result = " ".join(value.split())
    check(1 <= len(result) <= 60 and result[0] not in "=+-@/" and
          not any(unicodedata.category(c).startswith("C") or c in "|•" for c in result))
    return result


def project_id(company, project):
    return company + "-" + hashlib.sha256(normalize(project).encode()).hexdigest()[:16]


def validate_names(settings, *, live=False):
    watched = settings.get("watch_names", [])
    check(not live or watched)
    groups = [watched]
    for book in settings["books"].values():
        groups.extend(([book["name"]], book.get("aliases", []), book.get("bank_names", [])))
    for group in groups:
        check(isinstance(group, list) and all(isinstance(s, str) and party_key(s) for s in group))


def live_config(env):
    """Dedicated owner, fresh state and one writable company. No pilot defaults."""
    company = env["LEKZA_LIVE_COMPANY"]
    check(env["LEKZA_RUNTIME_ENV"] == "production" and company in ("TSK", "TRM"))
    path = LIVE_ROOT / "state/company-books.json"
    check(path.resolve(strict=True) == path)
    data = json.loads(path.read_text(encoding="utf8"))
    check(data["scope"] == "live-v1" and set(data["books"]) == {company})
    book = data["books"][company]
    check(data["owner"].isdecimal() and data["owner"] == env["LEKZA_REPORT_TELEGRAM_CHAT_ID"]
          == env["LEKZA_REPORT_TELEGRAM_USER_IDS"] == env["TELEGRAM_ALLOWED_USERS"])
    check(data["bot"].isdecimal() and data["bot"] == env["TELEGRAM_BOT_TOKEN"].split(":")[0]
          and env["TELEGRAM_BOT_TOKEN"] == env["LEKZA_REPORT_TELEGRAM_BOT_TOKEN"])
    check(not env.get("LEKZA_REPORT_TELEGRAM_THREAD_ID") and env["LEKZA_TENANT_ID"] == company)
    check(book["sheet"] == env["LEKZA_ACCOUNTING_SPREADSHEET_ID"] and book["sheet"])
    check(book["folder"] == env["LEKZA_SLIP_FOLDER_ID"] and book["folder"])
    validate_names(data, live=True)
    # A watched account must never also identify the writable book.
    watched = {party_key(s) for s in data["watch_names"]}
    check(not watched.intersection(party_key(s) for s in (
        company, book["name"], *book.get("aliases", []), *book.get("bank_names", []))))
    for key, filename in (("LEKZA_TRANSACTION_STATE_DB", "transactions.db"),
                          ("LEKZA_REPORT_LEDGER_DB", "deliveries.db")):
        db = LIVE_ROOT / "state" / filename
        check(Path(env[key]) == db and db.resolve() == db)
    digest = hashlib.sha256(("lekza-live-v1/" + data["bot"] + "/" + data["owner"]).encode())
    check(data["owner_check"] == digest.hexdigest())
    return data


def config(env):
    if env.get("LEKZA_RUNTIME_ENV") == "production" and ("LEKZA_LIVE_COMPANY" in env or LIVE_ROOT.exists()):
        return live_config(env)
    if env.get("LEKZA_RUNTIME_ENV") != "staging" or env.get("LEKZA_STAGING_DATA_ROOT") != str(ROOT):
        return None
    if not CONFIG.exists():
        check(not CONFIG.with_name("mini-dashboard-signing.key").exists())
        return None
    check(CONFIG.resolve() == CONFIG and Path(env["LEKZA_TRANSACTION_STATE_DB"]).resolve() == ROOT/"state/transactions.db")
    data = json.loads(CONFIG.read_text(encoding="utf8"))
    check(data.get("scope", "pilot-v1") == "pilot-v1")
    check(data["owner"] == env["LEKZA_STAGING_TELEGRAM_USER_IDS"] == env["LEKZA_STAGING_TELEGRAM_CHAT_IDS"])
    check(data["bot"] == env["LEKZA_STAGING_TELEGRAM_BOT_IDS"] == env["TELEGRAM_BOT_TOKEN"].partition(":")[0])
    books = data["books"]
    check(set(books) == {"PILOT-01", "PILOT-02"})
    validate_names(data)
    for key, forbidden in (("sheet", ("LEKZA_ACCOUNTING_SPREADSHEET_ID", "LEKZA_PRODUCTION_ACCOUNTING_SPREADSHEET_ID")),
                           ("folder", ("LEKZA_SLIP_FOLDER_ID", "LEKZA_PRODUCTION_SLIP_FOLDER_ID"))):
        ids = {b[key] for b in books.values()}
        check(len(ids) == len(books) and all(ids) and ids.isdisjoint(env[k] for k in forbidden))
    return data


def unique(values):
    values = set(values)
    return next(iter(values)) if len(values) == 1 else None


def satang(value):
    text = str(value).strip()
    check(re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,2})?", text))
    amount = int(Decimal(text) * 100)
    check(amount > 0)
    return amount


def confirmed_index(conn, owner, company=None):
    """Canonical owner ledger. Legacy unscoped records stay outside company reports."""
    expected = {}
    for tid, co, pid, raw, direction, category in conn.execute("""
            SELECT transaction_id, company_id, project_id, ocr_fields_json, transaction_type, category
            FROM transaction_state WHERE telegram_user_id=? AND chat_id=? AND current_state='confirmed'
            AND (company_id IS NOT NULL OR project_id LIKE 'PILOT-%'
                 OR project_id LIKE 'TSK-%' OR project_id LIKE 'TRM-%')""",
            (owner, owner)):
        check(co and pid and pid.startswith(co + "-"))
        if company is not None and co != company:
            continue
        fields = json.loads(raw)
        check(tid and tid not in expected and direction in ("income", "expense") and category)
        expected[tid] = (co, pid, fields["date"], direction, category, satang(fields["amount"]))
    return expected


def reconcile(path, owner, rows, *, company=None, moving=None):
    """Reject missing, extra, duplicated or altered confirmed entries before using totals."""
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as conn:
        expected = confirmed_index(conn, owner, company)
    if moving is not None:
        # Recovery verifies this one row against its original hash and audit ticket.
        expected.pop(moving, None)
    for row in rows:
        tid, status = transaction_key(row)
        if status == "deleted" or tid == moving:
            continue
        check(str(row["submitted_by"]) == owner)
        check(expected.pop(tid, None) == (company or row["company_id"], row["project_id"],
              row["date"], row["type"], row["category"], satang(row["amount"])))
    check(not expected)


def read_books(reader, settings):
    """Combine owner reports only, preserving each book's canonical project IDs."""
    from copy import copy
    path = (LIVE_ROOT if settings.get("scope") == "live-v1" else ROOT)/"state/transactions.db"
    generation = audit_generation(path)
    projects, transactions, seen = [], [], set()
    for code, book in settings["books"].items():
        scoped = copy(reader)
        scoped.spreadsheet_id = book["sheet"]
        project_rows, entries = scoped._read_book()
        catalog = {}
        for p in project_rows:
            pid = p["project_id"]
            check(pid == project_id(code, p["project_name"]) and pid not in catalog)
            catalog[pid] = p["project_name"]
            projects.append(dict(p, company_id=code, company_name=book["name"],
                                 job_name=p["project_name"], project_name=book["name"]+" • "+p["project_name"]))
        check(project_id(code, GENERAL) in catalog)
        for t in entries:
            tid, status = transaction_key(t)
            if status == "confirmed":
                check(tid not in seen)
                seen.add(tid)
            check(t["project_id"] in catalog and t["project"] == catalog[t["project_id"]])
            transactions.append(dict(t, transaction_id=tid, status=status, company_id=code,
                                     project=book["name"]+" • "+t["project"]))
    reconcile(path, settings["owner"], transactions)
    check(generation == audit_generation(path))
    return projects, transactions


def audit_generation(path):
    """Never expose an in-flight relocation or a mixed two-book snapshot."""
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='slip_changes'").fetchone():
            return 0
        count, pending = db.execute("SELECT count(*),sum(done=0) FROM slip_changes").fetchone()
        check(not pending)
        return count


def transaction_key(t):
    tid = str(t.get("transaction_id") or "").strip()
    status = str(t.get("status") or "").strip()
    check(tid and status in {"deleted", "confirmed"})
    return tid, status


def on_hold(settings, fields):
    # A watched company has no writable book here, even for third-party slips.
    watched = {party_key(s) for s in settings.get("watch_names", [])}
    return (any(party_key(fields.get(k)) in watched for k in ("payer", "payee"))
            or transfer(settings["books"], fields))


def transfer(books, fields):
    def matches(field):
        party = party_key(fields.get(field))
        return {code for code, book in books.items() if party and party in
                {party_key(a) for a in (code, book["name"], *book.get("aliases", []),
                                        *book.get("bank_names", []))}}
    return bool(matches("payer") and matches("payee"))


def party_key(value):
    """Bank display names vary in spacing, legal prefix and punctuation."""
    text = normalize(unicodedata.normalize("NFKC", str(value or "")))
    text = re.sub(r"[\s.\-(),\u200b]+", "", text)
    return re.sub(r"^(?:ห้างหุ้นส่วนจำกัด|ห้างหุ้นส่วนจํากัด|หจก|หสจก)", "", text)


_HOSPITAL = re.compile(r"(?<![a-z])(?:โรงพยาบาล|ร\s*\.?\s*พ\.?|sw)(?![a-z])\s*", re.I)
_SITE = re.compile(_HOSPITAL.pattern + r"([ก-๎]{2,60})", re.I)


def _close_site(a, b):
    """At most two OCR edits in a long, explicitly labelled Thai site name."""
    if min(len(a), len(b)) < 6 or abs(len(a)-len(b)) > 2 or a[-3:] != b[-3:]:
        return False
    limit = 2 if max(len(a), len(b)) >= 9 else 1
    row = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        prev, row = row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(prev[j]+1, row[-1]+1, prev[j-1]+(x != y)))
    return row[-1] <= limit


def site_hint(text, projects):
    text = normalize(text)
    locations = _SITE.findall(text)
    if len(set(locations)) > 1:
        return None, True
    tokens = set(re.findall(r"[ก-๎]+", text))
    matches = set()
    facilities = set()
    for project in projects - {GENERAL}:
        parts = _HOSPITAL.split(normalize(project), maxsplit=1)
        if len(parts) != 2 or not parts[1]:
            continue
        facility, place = (x.strip() for x in parts)
        if len(facility) >= 6 and facility in tokens and facility not in {"อาคาร", "ก่อสร้าง"}:
            facilities.add(project)
        if (not locations and len(place) >= 5 and place in tokens
                or any(place == word or _close_site(place, word) for word in locations)):
            matches.add(project)
    if facilities:
        if locations or matches:
            return unique(matches & facilities), True
        return unique(facilities), True
    return unique(matches), bool(matches or _HOSPITAL.search(text))


def active_projects(catalog):
    return {j["name"] for j in catalog.values() if j["state"] == "active"}


def project_hint(text, projects):
    if len(set(_SITE.findall(normalize(text)))) > 1 or (GENERAL in text and _HOSPITAL.search(text)):
        return None, True
    marked = re.findall(r"(?:^|[|;\s])(?:โครงการ|project\b|ไซต์งาน)[ \t]*[:=]?[ \t]*([^|;\n]+)", text, re.I)
    if marked:
        names = []
        for raw in marked:
            raw = re.split(r"\s+(?=ค่าวัสดุ|ค่าแรง|ค่าขนส่ง|รายจ่าย|รายรับ|รับงวดงาน)", raw.strip())[0]
            try:
                project = name(raw.strip())
            except ValueError:
                return None, True
            exact = next((p for p in projects if normalize(p) == normalize(project)), None)
            alias, hinted = site_hint(project, projects)
            if not exact and hinted and not alias:
                return None, True
            names.append(exact or alias or project)
        return unique(names), True
    text = normalize(text)
    matches = {p for p in projects | {GENERAL}
               if len(normalize(p)) >= 4 and re.search(
                   r"(?<![a-z0-9ก-๎])" + re.escape(normalize(p)) + r"(?![a-z0-9ก-๎])", text)}
    if matches:
        alias, hinted = site_hint(text, projects)
        if hinted and not any(_HOSPITAL.search(p) for p in matches) and alias not in matches:
            return None, True
        return unique(matches), True
    return site_hint(text, projects)


def memo_project(note, catalog):
    """Offer a name, never infer a cost category or create a job from the memo."""
    text = str(note or "").strip()
    if (not text or GENERAL in text or len(text) > 120
            or re.search(r"[\r\n|;/+&=:@#\\]|\d{5}|(?:\s|^)และ(?:\s|$)", text)):
        return None
    match = re.fullmatch(
        r"(?:(?:เบิก|จ่าย|ชำระ)?(?:ค่าแรง|ค่าจ้างเหมา|ค่าวัสดุ|ค่า)?\s*)"
        r"(?P<job>งาน[ก-๎]{2,24}\s+[\wก-๎ .()-]+)|"
        r"(?:โครงการ|ไซต์งาน)\s*(?P<named>[\wก-๎ .()-]+)", text)
    if not match:
        return None
    raw = re.sub(r"\s+งวด(?:ที่)?\s*\d+$", "", match["job"] or match["named"])
    if (len(raw) < 4 or len(raw) > 60 or re.search(
            r"โครงการ|ไซต์งาน|ชำระ|โอนเงิน|ค่าแรง|ค่าวัสดุ|มัดจำ|งวด|บาท|\sงาน[ก-๎]|\d[,.]\d", raw)
            or not re.search(r"[ก-ฮa-zA-Z]", raw.split(maxsplit=1)[-1])):
        return None
    try:
        proposed = name(raw)
    except ValueError:
        return None
    return checked_project(proposed, catalog)


def checked_project(proposed, catalog):
    # An archived/closed job cannot be recreated by changing whitespace.
    matches = [j for j in catalog.values() if normalize(j["name"]).replace(" ", "")
               == normalize(proposed).replace(" ", "")]
    if matches:
        return matches[0]["name"] if len(matches) == 1 and matches[0]["state"] == "active" else None
    # A spelling difference may be a different site. Let the user choose
    # from the existing list or type a new name instead of creating a twin.
    key = normalize(proposed)
    for job in catalog.values():
        other = normalize(job["name"])
        if len(key) >= 10 and len(other) == len(key) and sum(a != b for a, b in zip(key, other)) == 1:
            return None
    existing, hinted = site_hint(proposed, {j["name"] for j in catalog.values()})
    if hinted:
        return existing if existing in active_projects(catalog) else None
    return proposed


def payer_key(fields, books):
    """Only compare complete display strings, including any bank masking."""
    text = normalize(fields.get("payer"))
    key = re.sub(r"\s+", "", text)
    display = re.sub(r"^(นาย|นางสาว|นาง|น\.ส\.|mr\.?|mrs\.?|ms\.?)", "", key)
    if (len(key) > 100 or len(re.findall(r"[a-zก-ฮ]", display)) < 4
            or not display.strip("x*.-") or key in {party_key(c) for c in books}
            or key in {"unknown", "ไม่ระบุ", "ไม่มีข้อมูล", "ไม่ทราบ", "ไม่พบข้อมูล"}
            or any(unicodedata.category(c).startswith("C") for c in key)):
        return None
    for book in books.values():
        if party_key(text) in {party_key(n) for n in (book["name"], *book.get("aliases", []),
                                                      *book.get("bank_names", []))}:
            return None
    return key


def remembered_companies(books, fields, history):
    key = payer_key(fields, books)
    if not key:
        return set()
    decisions = {}
    for row in history:  # newest confirmed decision per book, scoped by history()
        code, choice = row["company_id"], row.get("payer_choice")
        if (code in books and choice in (code, "-" + code)
                and row["transaction_type"] == "expense"
                and key == payer_key(row["ocr_fields"], books)):
            decisions.setdefault(code, choice == code)
    return {code for code, remembered in decisions.items() if remembered}


def suggest(books, fields, caption, history, *, catalog=None):
    """Only classify from unambiguous evidence. Money/date/reference never come from hints."""
    caption = re.sub(r"\[(?:photo|image|file|media)[^\]]*\]", "", caption or "", flags=re.I).strip()
    note = str(fields.get("note") or "")
    text = normalize(caption + "\n" + note)
    payer, payee = (normalize(fields.get(k)) for k in ("payer", "payee"))
    parties, mentioned = set(), set()
    for code, book in books.items():
        aliases = {normalize(s) for s in (book["name"], code, *book.get("aliases", [])) if s}
        if any(re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])", text)
               for a in aliases if a):
            mentioned.add(code)
        keys = {party_key(a) for a in aliases | set(book.get("bank_names", []))} - {""}
        if party_key(payer) in keys:
            parties.add((code, "expense"))
        if party_key(payee) in keys:
            parties.add((code, "income"))
    if len(parties) > 1 or len(mentioned) > 1:
        return {}
    if not parties:
        remembered = remembered_companies(books, fields, history)
        if len(remembered) == 1 and not mentioned - remembered:
            parties.add((next(iter(remembered)), "expense"))
    company = unique(mentioned | {c for c, _ in parties})
    if not company:
        return {}
    result = {"company_id": company}
    categories = {k for k, words in {**EXPENSE, **INCOME}.items() if any(word in text for word in words)}
    types = {kind for _, kind in parties}
    types.update("income" if k in INCOME else "expense" for k in categories)
    for word, kind in (("รายรับ", "income"), ("รายจ่าย", "expense")):
        if word in text:
            types.add(kind)
    kind = unique(types)
    prior = []
    if kind:
        result["transaction_type"] = kind
        partner = payee if kind == "expense" else payer
        if partner and partner not in {"-", "unknown", "ไม่ระบุ"}:
            prior = [r for r in history if r["company_id"] == company and r["transaction_type"] == kind
                     and normalize(r["ocr_fields"].get("payee" if kind == "expense" else "payer")) == partner]
        category = unique(categories) if categories else None
        if not categories and len(prior) >= 2:
            category = unique(r["category"] for r in prior)
        if category:
            result["category"] = category
    projects = {r["project"] for r in history if r["company_id"] == company}
    if catalog is not None:
        projects = active_projects(catalog)
    project, hinted = project_hint(caption + "\n" + note, projects)
    if (catalog is not None and project and project not in projects
            and not project_hint(caption, projects)[1]):
        project = checked_project(project, catalog)
    if not hinted and memo_project(note, {}):
        # Show the explicit choice even if payee history normally picks a job.
        hinted = True
    if hinted and not project:
        result["project"] = None
    if not hinted and len(prior) >= 2 and "ทำบุญ/บริจาค" not in categories:
        project = unique(r["project"] for r in prior)
        if project not in projects or project == GENERAL:
            project = None
    if project:
        result.update(project=project, project_id=project_id(company, project), new_project=int(project not in projects and project != GENERAL))
    return result


def review_proposal(books, fields, caption, history, *, catalog=None):
    """Only offer defaults inside an identified book with a known direction."""
    result = suggest(books, fields, caption, history, catalog=catalog)
    if result.get("transaction_type"):
        code = result["company_id"]
        if "project" not in result and catalog is None:
            result.update(project=GENERAL, project_id=project_id(code, GENERAL), new_project=0)
        result.setdefault("category", "other")
    return result


@contextmanager
def serialize_writes(path):
    """Fence same-project creation across gateway workers, including retries."""
    import fcntl
    with SAVE_LOCK, Path(path).with_suffix(".company.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def publish_confirmed(publish):
    """Retry only the reconciled dashboard export, never a ledger or summary write."""
    try:
        publish()
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Retrying dashboard export after %s", type(exc).__name__)
        # The viewer rejects a replacement stamped in the same second.
        time.sleep(2)
        publish()


_FIELD_LABELS = {"reference_no": "เลขอ้างอิง", "amount": "ยอดเงิน", "date": "วันที่",
                 "payer": "ผู้โอน", "payee": "ผู้รับ", "note": "บันทึกช่วยจำ"}


def _ocr_receipt(meter):
    lines = [f"เรียก OCR {meter['calls']} ครั้ง"]
    attempts = meter.get("attempts", [])
    if len(attempts) == 2:
        labels = ", ".join(_FIELD_LABELS[k] for k in meter["missing"])
        lines.append(f"อ่านรอบสองเพราะรอบแรกไม่พบหรืออ่านไม่ชัด · {labels}")
        left = ", ".join(_FIELD_LABELS[k] for k in meter["unresolved"])
        lines.append("ยังอ่านไม่ได้ · " + left if left else "รอบสองอ่านส่วนที่ขาดได้ครบ")
    if attempts:
        costs = [a.get("credits") for a in attempts]
        estimates = [a.get("estimated") for a in attempts]
        parts = [("ประมาณ " if est else "") + value if value else "ไม่ทราบ"
                 for value, est in zip(costs, estimates)]
        total = ""
        if len(costs) > 1 and all(costs):
            total = (" รวมประมาณ " if any(estimates) else " รวม ") + str(sum(map(Decimal, costs)))
        lines.append("เครดิต " + " + ".join(parts) + total)
    if meter.get("estimated_thb"):
        lines.append(f"ประมาณ {meter['estimated_thb']} บาท")
    return "\n".join(lines)


def controller(wiring, google, flow, fallback, projects, provider, settings, publish, jobs=None):
    books = settings["books"]
    refresh = threading.local()
    pipelines = {code: google.ProductionSavePipeline(
        flow, google.GoogleDriveAdapter(book["folder"], provider),
        google.GoogleSheetsAdapter(book["sheet"], provider), expected_company_id=code)
        for code, book in books.items()}

    class Router:
        def save(self, transaction_id, **actor):
            r = flow.get_transaction(transaction_id, **actor)
            code = r.get("company_id")
            check(not on_hold(settings, r["ocr_fields"]))
            check(code in books and actor["telegram_user_id"] == actor["chat_id"] == settings["owner"])
            check(project_id(code, name(r["project"])) == r["project_id"])
            with serialize_writes(flow._store.path):
                try:
                    audit_generation(flow._store.path)
                except ValueError as exc:
                    # A correction began after the callback preflight. Preserve
                    # a retryable checkpoint instead of stranding confirmed_intent.
                    raise RuntimeError("Correction recovery in progress") from exc
                if jobs and r["current_state"] != "confirmed":
                    existing = jobs.catalog(code).get(r["project_id"])
                    check(existing["state"] == "active" if existing else r["new_project"])
                saved = pipelines[code].save(transaction_id, **actor)
                if saved["current_state"] == "confirmed":
                    refresh.failed = None
                    if getattr(refresh, "receipt", None):
                        try:
                            refresh.receipt()
                        except Exception:
                            logging.getLogger(__name__).warning("Early receipt unavailable")
                    try:
                        try:
                            if jobs:
                                jobs.refresh(code)
                        finally:
                            # The exporter independently reconciles both books and
                            # marks the last good view stale if a row is missing.
                            publish_confirmed(publish)
                    except Exception as exc:
                        refresh.failed = transaction_id
                        logging.getLogger(__name__).warning(
                            "Dashboard refresh failed after confirmation (%s)", type(exc).__name__)
                return saved

    class Pilot(wiring.TelegramTransactionController):
        company_pilot = True
        job_service = jobs

        def history(self, r):
            with closing(sqlite3.connect(flow._store.path.as_uri()+"?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                records = db.execute("""SELECT company_id,project,transaction_type,category,ocr_fields_json,payer_choice
                    FROM transaction_state WHERE current_state='confirmed' AND company_id IS NOT NULL
                    AND platform=? AND chat_id=? AND telegram_user_id=? AND tenant_id=?
                    ORDER BY payer_order DESC, rowid DESC""",
                    tuple(r[k] for k in ("platform", "chat_id", "telegram_user_id", "tenant_id")))
                return [dict(item, ocr_fields=json.loads(item["ocr_fields_json"])) for item in records]

        def begin_from_ocr(self, **handoff):
            caption = handoff.pop("caption", "")
            check(str(handoff["telegram_user_id"]) == str(handoff["chat_id"]) == settings["owner"])
            view = super().begin_from_ocr(require_company=True, **handoff)
            actor = self._actor("telegram", handoff["chat_id"], handoff["telegram_user_id"])
            r = flow.get_transaction(view["transaction_id"], **actor)
            if (r.get("company_id") is None or r["version"] != 1 or
                    r["current_state"] != "waiting_project" or r.get("initial_prompt_message_id")):
                return view
            history = self.history(r)
            proposed = review_proposal(books, r["ocr_fields"], caption, history)
            proposed.setdefault("company_id", "")
            if jobs and proposed["company_id"]:
                try:
                    catalog = jobs.catalog(proposed["company_id"])
                    proposed = review_proposal(books, r["ocr_fields"], caption, history, catalog=catalog)
                    existing = catalog.get(proposed.get("project_id"))
                    if existing and existing["state"] == "active":
                        proposed.update(project=existing["name"], new_project=0)
                    elif existing or not proposed.get("new_project"):
                        proposed.update(project=None, project_id=None, new_project=0)
                    if proposed.get("project_id") and not project_hint(caption or "", active_projects(catalog))[1]:
                        proposed["project_suggested"] = 1
                except Exception:
                    proposed.update(project=None, project_id=None, new_project=0)
            try:
                return self.advance(r, actor, proposed)
            except Exception as exc:
                if type(exc).__name__ != "StaleStateError":
                    raise
                return flow._view(flow.get_transaction(view["transaction_id"], **actor))

        def advance(self, r, actor, changes):
            if "project_id" in changes:
                changes.setdefault("project_suggested", 0)
            draft = {**r, **changes}
            if draft.get("entry_mode") or not draft.get("project_id"):
                state = "waiting_project"
            elif not draft.get("transaction_type"):
                state = "waiting_type"
            elif not draft.get("category"):
                state = "waiting_category"
            else:
                state = "waiting_review"
            changes.update(current_state=state, selected_user_id=actor["telegram_user_id"], history_json="[]")
            return flow._view(flow._store.transition(r["transaction_id"], expected_version=r["version"],
                allowed_from={r["current_state"]}, changes=changes, **actor))

        def choices(self, r):
            if not r["company_id"]:
                return {wiring._project_token("company/"+code): (book["name"], {"company_id": code})
                        for code, book in books.items()}
            code = r["company_id"]
            if jobs:
                catalog = jobs.catalog(code)
            else:
                names = {GENERAL} | {x["project"] for x in self.history(r) if x["company_id"] == code}
                catalog = {project_id(code, p): dict(name=p, state="active") for p in names}
            available = active_projects(catalog)
            hint = memo_project(r["ocr_fields"].get("note"), catalog)
            choices = {}
            if hint:
                pid = project_id(code, hint)
                label = ("ใช้โครงการเดิม · " if hint in available else "สร้างจากหมายเหตุ · ") + hint
                choices[wiring._project_token("memo/" + pid)] = (label, dict(
                    project=hint, project_id=pid, new_project=int(hint not in available),
                    project_suggested=1, entry_mode=None))
            if not r["entry_mode"]:
                for p in sorted(available):
                    pid = project_id(code, p)
                    choices[wiring._project_token(pid)] = (p, dict(project=p, project_id=pid, new_project=0))
            return choices

        def payer_option(self, r):
            if (r["transaction_type"] != "expense" or not payer_key(r["ocr_fields"], books)
                    or on_hold(settings, r["ocr_fields"])):
                return None
            code = r["company_id"]
            known = code in remembered_companies(books, r["ocr_fields"], self.history(r))
            selected = r["payer_choice"] == code if r["payer_choice"] else known
            return known, selected

        def date_choices(self, r):
            # Anchor choices to the draft so midnight never changes an existing button.
            received = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
            day = received.astimezone(timezone(timedelta(hours=7))).date()
            return {wiring._project_token("date/" + d.isoformat()): d
                    for d in (day, day - timedelta(days=1))}

        def handle_callback(self, payload, *, feedback=None, **actor):
            try:
                ident = wiring.decode_callback(payload)
                r = flow.get_transaction(ident.transaction_id, **actor)
                state, action = r["current_state"], ident.action
                if action != "cancel":
                    check(not on_hold(settings, r["ocr_fields"]))
                if action in ("confirm", "retry") and state != "confirmed":
                    try:
                        audit_generation(flow._store.path)
                    except ValueError:
                        return dict(ok=False, error_code="correction_pending",
                                    message="กรุณาใช้ /job resume ให้เสร็จก่อน แล้วกดปุ่มเดิมอีกครั้ง")
                    if (feedback and ident.expected_version == r["version"] and
                            (action, state) in {("confirm", "waiting_review"), ("retry", "failed")}):
                        try:
                            feedback("saving")
                        except Exception:
                            logging.getLogger(__name__).warning("Busy indicator unavailable")
                if r.get("company_id") is None or action in ("cancel","select_manual","retry","confirm"):
                    if r.get("company_id") is not None and action == "confirm" and state == "waiting_review":
                        check(r["company_id"] in books and r["project_id"] == project_id(r["company_id"], name(r["project"])))
                        check(r["transaction_type"] in ("income","expense") and r["category"])
                        if jobs:
                            existing = jobs.catalog(r["company_id"]).get(r["project_id"])
                            if not (existing["state"] == "active" if existing else r["new_project"]):
                                flow._require_current_version(r, ident.expected_version)
                                self.advance(r, actor, dict(project=None, project_id=None, new_project=0))
                                return self._success(r["transaction_id"], actor)
                    # The router and callback run in the same worker, scoped to this press.
                    refresh.receipt = (lambda: feedback(self.render(ident.transaction_id, **actor))) if feedback else None
                    try:
                        result = super().handle_callback(payload, **actor)
                    finally:
                        refresh.receipt = None
                    if (result.get("error_code") == "external_save_failed" and result.get("prompt")
                            and action in ("confirm", "retry")):
                        try:
                            audit_generation(flow._store.path)
                        except ValueError:
                            # A move began between preflight and the write lock.
                            result["prompt"]["text"] += "\nใช้ /job resume ให้เสร็จก่อน แล้วกดลองใหม่"
                    return result
                flow._require_current_version(r, ident.expected_version)
                check(state in ("waiting_project","waiting_type","waiting_category","waiting_review"))
                if state == "waiting_project" and r["entry_mode"] == "date" and action == "select_project":
                    chosen = self.date_choices(r)[ident.value_token]
                    return self.handle_manual_input(r["transaction_id"], r["version"], chosen.isoformat(), **actor)
                check(not r["needs_reference"] and not r["needs_amount"] and r["entry_mode"] != "date")
                if state == "waiting_review" and action in ("remember_payer", "forget_payer"):
                    check(not r["entry_mode"] and r["company_id"] in books)
                    option = self.payer_option(r)
                    check(option is not None)
                    changes = dict(payer_choice=("-" if action == "forget_payer" else "") + r["company_id"])
                elif r["entry_mode"] == "note":
                    check(action == "back")
                    changes = dict(entry_mode=None)
                elif state in ("waiting_review","waiting_project") and action == "manual_note":
                    check(r["company_id"] in books and not r["entry_mode"])
                    changes = dict(entry_mode="note")
                elif state == "waiting_review" and action == "manual_project":
                    changes = dict(project=None, project_id=None, new_project=0)
                elif state == "waiting_review" and action == "manual_category":
                    changes = dict(category=None)
                elif action == "back" and r["entry_mode"] == "new_project":
                    changes = dict(entry_mode=None)
                elif action == "back":
                    changes = dict(entry_mode=None, company_id="", project=None, project_id=None,
                                   category=None, transaction_type=None, new_project=0, payer_choice=None)
                elif state == "waiting_project" and r["entry_mode"] in (None, "new_project") and action == "select_project":
                    changes = self.choices(r)[ident.value_token][1]
                elif state == "waiting_project" and r["company_id"] and action == "new_project":
                    changes = {"entry_mode": "new_project"}
                elif state == "waiting_type" and action in ("income","expense"):
                    changes = dict(transaction_type=action, category=None)
                elif state == "waiting_category":
                    return super().handle_callback(payload, **actor)
                else:
                    raise ValueError("Invalid selection")
                self.advance(r, actor, changes)
                if r["entry_mode"] == "new_project":
                    flow.clear_manual_selection(r["transaction_id"], **actor)
                return self._success(r["transaction_id"], actor)
            except wiring.CallbackPayloadError:
                return self._error("malformed_callback")
            except Exception as exc:
                return self._flow_error(exc)

        @staticmethod
        def reply_key(row):
            return hashlib.sha256(f'{row["transaction_id"]}/{row["version"]}'.encode()).hexdigest()[:12]

        def handle_project_reply(self, key, text, **actor):
            matches = [row for row in flow._store.list_manual_pending(**actor)
                       if row.get("company_id") in books and row["current_state"] == "waiting_project"
                       and row["entry_mode"] == "new_project" and self.reply_key(row) == key]
            if len(matches) != 1:
                return dict(ok=False, message="คำขอชื่อนี้หมดอายุแล้ว กรุณาเปิดรายการที่ต้องการอีกครั้ง")
            row = matches[0]
            return self.handle_manual_input(row["transaction_id"], row["version"], text, **actor)

        def handle_manual_input(self, transaction_id, expected_version, text, *, pending_manual_input=None, **actor):
            try:
                r = flow.get_transaction(transaction_id, **actor)
                check(not on_hold(settings, r["ocr_fields"]))
                if r.get("company_id") is None:
                    return super().handle_manual_input(transaction_id, expected_version, text,
                        pending_manual_input=pending_manual_input, **actor)
                flow._require_current_version(r, expected_version)
                if r["entry_mode"] == "note":
                    check(r["current_state"] == "waiting_project" and pending_manual_input is None)
                    note = " ".join(text.split())
                    check(0 < len(note) <= 240 and note[0] not in "=+-@" and
                          not any(unicodedata.category(c).startswith("C") for c in note))
                    fields = dict(r["ocr_fields"], note="" if note == "ล้างหมายเหตุ" else note)
                    changes = dict(entry_mode=None)
                    if jobs and (not r.get("project_id") or r.get("project_suggested")):
                        active = active_projects(jobs.catalog(r["company_id"]))
                        project, _ = project_hint(fields["note"], active)
                        changes.update(project=None, project_id=None, new_project=0)
                        if project in active:
                            changes.update(project=project, project_id=project_id(r["company_id"], project))
                            changes["project_suggested"] = 1
                    changes["ocr_fields_json"] = json.dumps(fields, ensure_ascii=False)
                    self.advance(r, actor, changes)
                    flow.clear_manual_selection(transaction_id, **actor)
                elif r["entry_mode"] == "new_project":
                    check(r["company_id"] in books and r["current_state"] == "waiting_project")
                    project = name(text)
                    code = project_id(r["company_id"], project)
                    option = self.choices(dict(r, entry_mode=None)).get(wiring._project_token(code))
                    if jobs and not option:
                        check(code not in jobs.catalog(r["company_id"]))
                    self.advance(r, actor, dict(project=option[0] if option else project, project_id=code,
                                                new_project=int(not option), entry_mode=None))
                    flow.clear_manual_selection(transaction_id, **actor)
                else:
                    result = super().handle_manual_input(transaction_id, expected_version, text,
                        pending_manual_input=pending_manual_input, **actor)
                    if not result.get("ok") or r["entry_mode"] not in ("reference","amount","date"):
                        return result
                    updated = flow.get_transaction(transaction_id, **actor)
                    if not updated.get("entry_mode") and updated["current_state"] == "waiting_project":
                        self.advance(updated, actor, {})
                return self._success(transaction_id, actor)
            except Exception as exc:
                result = self._flow_error(exc)
                result["prompt"] = self._manual_error_prompt(result)
                return result

        def render(self, transaction_id, **actor):
            prompt = super().render(transaction_id, **actor)
            r = flow.get_transaction(transaction_id, **actor)
            prompt = self._company_prompt(prompt, r, transaction_id)
            if r["current_state"] == "confirmed" or r["current_state"].startswith("waiting_"):
                try:
                    with closing(sqlite3.connect(flow._store.path.as_uri()+"?mode=ro", uri=True)) as db:
                        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ocr_ingress'").fetchone():
                            return prompt
                        # The first card can be rendered before ingress completion. Bind by
                        # tenant and image so a later duplicate never changes the receipt.
                        row = db.execute("""
                            SELECT ocr_result_json FROM ocr_ingress
                            WHERE tenant_id=? AND content_sha256=? AND state IN ('ready','completed')
                            AND (transaction_id IS NULL OR transaction_id=?)
                        """, (r["tenant_id"], r.get("source_image_sha256"), transaction_id)).fetchone()
                    receipt = json.loads(row[0]) if row else {}
                    meter = receipt.get("ocr_meter")
                    if receipt.get("reused_after_cancel"):
                        prompt["text"] += "\nใช้ผล OCR เดิมจากร่างที่ยกเลิก · ไม่เสียเครดิตเพิ่ม"
                    elif meter:
                        prompt["text"] += "\n" + _ocr_receipt(meter)
                except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
                    prompt["text"] += "\nยังตรวจเครดิต OCR ไม่ได้"
            return prompt

        def _company_prompt(self, prompt, r, transaction_id):
            code = r.get("company_id")
            if r["current_state"].startswith("waiting_") and on_hold(settings, r["ocr_fields"]):
                prompt["text"] = "รอตรวจ · พบการโอนระหว่างบัญชีของกิจการหรือกิจการที่เฝ้าระวัง งดลงรายรับหรือรายจ่ายจนกว่าจะตรวจสอบ"
                prompt["buttons"] = [dict(label="ยกเลิก", callback_data=wiring.encode_callback(
                    transaction_id, r["version"], "cancel"))]
                return prompt
            if code is not None and r["entry_mode"] == "date" and r["current_state"] == "waiting_project":
                check(prompt["version"] == r["version"])
                prompt["text"] = ("⚠️ อาจซ้ำกับสลิปเดิม โปรดตรวจสอบ\n" if prompt.get("duplicate_candidate") else "") + (
                    "อ่านวันที่ได้ไม่ชัดเจน เลือกวันที่ที่ตรงกับสลิป หรือพิมพ์ YYYY-MM-DD")
                prompt["buttons"][:0] = [
                    dict(label=f"ใช้วันที่ {day:%d/%m/%Y}", callback_data=wiring.encode_callback(
                        transaction_id, r["version"], "select_project", token))
                    for token, day in self.date_choices(r).items()]
            if code and r["entry_mode"] == "note":
                prompt["text"] = ("พิมพ์หมายเหตุใหม่ไม่เกิน 240 ตัวอักษร หรือพิมพ์ ล้างหมายเหตุ"
                                  "\nตรวจโครงการและหมวดอีกครั้งก่อนยืนยัน")
                prompt["buttons"] = [dict(label="กลับโดยไม่แก้ไข", callback_data=wiring.encode_callback(
                    transaction_id,r["version"],"back"))]
                return prompt
            if code and r["entry_mode"] == "new_project" and r["current_state"] == "waiting_project":
                prompt["ask_project_name"] = True
                prompt["reply_key"] = self.reply_key(r)
                prompt["text"] += "ในช่องข้อความข้างคลิปหนีบกระดาษ แล้วกดส่ง"
                for token, (label, _) in self.choices(r).items():
                    prompt["text"] += "\nหรือกดปุ่มด้านล่างเพื่อใช้ชื่อจากหมายเหตุ"
                    prompt["buttons"].insert(0, dict(label=label, callback_data=wiring.encode_callback(
                        transaction_id, r["version"], "select_project", token)))
                return prompt
            if code is None or r.get("entry_mode"):
                return prompt
            if prompt["version"] != r["version"]:
                raise ValueError("Review changed")
            if r["current_state"] == "waiting_project":
                if not code:
                    prompt["text"] = ("⚠️ อาจซ้ำกับสลิปเดิม โปรดตรวจสอบ\n" if prompt.get("duplicate_candidate") else "") + "เลือกกิจการสำหรับสลิปนี้"
                buttons = []
                def add(label, action, token=None):
                    buttons.append(dict(label=label,callback_data=wiring.encode_callback(
                        transaction_id,r["version"],action,token)))
                for token,(label,_) in self.choices(r).items():
                    add(label,"select_project",token)
                if code:
                    prompt["text"] = ("⚠️ อาจซ้ำกับสลิปเดิม โปรดตรวจสอบ\n" if prompt.get("duplicate_candidate") else "") + (
                        "เลือกโครงการสำหรับสลิปนี้\nหมายเหตุ: " + str(r["ocr_fields"].get("note") or "ไม่ระบุ")[:240])
                    add("✏️ แก้หมายเหตุ","manual_note")
                    add("➕ สร้างโครงการใหม่","new_project")
                    add("เปลี่ยนกิจการ","back")
                add("❌ ยกเลิก","cancel")
                prompt["buttons"] = buttons
            if code:
                prompt["text"] = "กิจการ · " + books[code]["name"] + "\n" + prompt["text"]
            if r["current_state"] == "waiting_review":
                option = self.payer_option(r)
                if option is not None:
                    known, selected = option
                    if known:
                        prompt["text"] += "\nชื่อตรงกับผู้จ่ายแทนที่จำไว้ โปรดตรวจผู้โอนก่อนยืนยัน"
                    if r["payer_choice"]:
                        prompt["text"] += "\nเมื่อยืนยันจะ" + ("จำ" if selected else "ไม่จำ") + "ชื่อผู้จ่ายแทนกิจการนี้"
                    prompt["buttons"].insert(1, dict(
                        label="ไม่จำผู้จ่ายแทนคนนี้" if selected else "จำผู้โอนเป็นผู้จ่ายแทน",
                        callback_data=wiring.encode_callback(transaction_id, r["version"],
                            "forget_payer" if selected else "remember_payer")))
                if r["project"] == GENERAL:
                    prompt["text"] += "\nส่วนกลางจะไม่ถูกนับเป็นต้นทุนหรือรายรับของหน้างานเฉพาะ"
                prompt["buttons"][1:1] = [
                    dict(label=label, callback_data=wiring.encode_callback(
                        transaction_id, r["version"], action))
                    for label, action in (("🏗 เปลี่ยนโครงการ", "manual_project"),
                                          ("🏷 เปลี่ยนหมวด", "manual_category"),
                                          ("✏️ แก้หมายเหตุ", "manual_note"))]
                if r["new_project"]:
                    prompt["text"] += "\nเมื่อยืนยันจะสร้างโครงการนี้ในสมุดของกิจการด้วย"
                for button in prompt["buttons"]:
                    if "กลับ" in button["label"]:
                        button["label"] = "✏️ แก้ไขกิจการและรายการ"
            if r["current_state"] == "confirmed":
                prompt["text"] += "\nLK-" + hashlib.sha256(transaction_id.encode()).hexdigest()[:8]
                if getattr(refresh, "failed", None) == transaction_id:
                    prompt["text"] += "\nบันทึกแล้ว แต่ Dashboard ยังไม่อัปเดต ไม่ต้องส่งซ้ำ"
            return prompt

    return Pilot(flow, Router(), projects=projects)
