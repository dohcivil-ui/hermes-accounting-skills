"""Owner-only staging projects. Sheets batches share the slip writer lock."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time

SUMMARY = ("project_id", "project", "status", "contract_thb", "income_thb", "expense_thb",
           "cash_net_thb", "cash_margin_pct", "contract_result_thb", "contract_margin_pct",
           "remaining_thb", "confirmed_count", "revision", "closed_at")
AUDIT = ("action_id", "project_id", "action", "actor", "at", "previous", "current")
STATES = {"active": "เปิดงาน", "closed": "ปิดงานแล้ว", "archived": "เก็บเข้าคลัง"}
ACTIONS = {"create": "สร้างโครงการ", "value": "แก้มูลค่างาน", "customer": "แก้ชื่อลูกค้า",
           "close": "ปิดงาน", "reopen": "เปิดงานอีกครั้ง", "archive": "เก็บเข้าคลัง",
           "restore": "นำออกจากคลัง", "delete": "ลบโครงการที่ไม่มีประวัติ"}
TRANSITIONS = {("active", "close"): "closed", ("closed", "reopen"): "active",
               ("closed", "archive"): "archived", ("archived", "restore"): "closed"}
BANGKOK = timezone(timedelta(hours=7))


class Reject(ValueError):
    pass


def require(ok, message="ข้อมูลเปลี่ยนแปลง กรุณาเปิดโครงการใหม่"):
    if not ok:
        raise Reject(message)


def cents(value):
    raw = str(value).strip()
    require(re.fullmatch(r"(?:[0-9]{1,10}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,2})?", raw),
            "กรอกจำนวนเงินเป็นบาท ทศนิยมไม่เกิน 2 ตำแหน่ง")
    n = int(Decimal(raw.replace(",", "")) * 100)
    require(0 < n <= 999999999999, "มูลค่างานต้องมากกว่า 0 และไม่เกิน 9,999,999,999.99 บาท")
    return n


def ratio(net, base):
    if not base:
        return None
    return float((Decimal(net) * 100 / base).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def calculate(job, rows):
    total = {"income": 0, "expense": 0}
    count = 0
    for t in rows:
        status = t["status"].strip()
        require(status in ("confirmed", "deleted"))
        if t["project_id"] != job["id"] or status != "confirmed":
            continue
        require(t["type"] in total)
        total[t["type"]] += cents(t["amount"])
        count += 1
    income, expense = total["income"], total["expense"]
    net, value = income - expense, job["value"]
    result = value - expense if value is not None else None
    return dict(**total, net=net, count=count, cash_margin=ratio(net, income),
                result=result, margin=ratio(result, value),
                remaining=value - income if value is not None else None)


def summary_row(job, rows):
    t = calculate(job, rows)
    def baht(n):
        return n / 100 if n is not None else ""
    return [job["id"], job["name"], job["state"], baht(job["value"]),
            baht(t["income"]), baht(t["expense"]), baht(t["net"]),
            t["cash_margin"] if t["cash_margin"] is not None else "",
            baht(t["result"]), t["margin"] if t["margin"] is not None else "",
            baht(t["remaining"]), t["count"], job["rev"], job["closed"]]


def plan(job, action, arg, has_history, pending, stamp):
    require(job["name"] != "ส่วนกลาง", "ส่วนกลางใช้รับรายการทั่วไป ปิดหรือลบไม่ได้")
    updated = dict(job, rev=job["rev"] + 1)
    if action == "delete":
        require(not has_history and not pending and job["state"] == "active",
                "ลบไม่ได้เมื่อมีประวัติหรือรายการค้าง ให้ใช้เก็บเข้าคลังหลังปิดงาน")
        return None
    if action == "value":
        require(job["state"] == "active", "กรุณาเปิดงานก่อนแก้ไข")
        updated["value"] = cents(arg)
    elif action == "customer":
        require(job["state"] == "active" and 0 < len(arg) <= 80 and arg[0] not in "+-=@"
                and arg.isprintable(), "ตรวจชื่อลูกค้าและสถานะโครงการ")
        updated["customer"] = arg
    else:
        target = TRANSITIONS.get((job["state"], action))
        require(target, "คำสั่งไม่ตรงกับสถานะปัจจุบัน")
        if action == "close":
            require(not pending, "มีรายการค้าง กรุณาตรวจรายการก่อนปิดงาน")
            require(job["value"], "กรอกมูลค่างานตามสัญญาก่อนปิดงาน")
            updated["closed"] = stamp
        elif action == "reopen":
            updated["closed"] = ""
        updated["state"] = target
    return updated


def money(n):
    return "ยังไม่ระบุ" if n is None else f"{Decimal(n)/100:,.2f} บาท"


def details(book, job, rows):
    t = calculate(job, rows)
    amount = t["result"]
    margin = "—" if t["margin"] is None else f'{t["margin"]:,.2f}%'
    cash_margin = "—" if t["cash_margin"] is None else f'{t["cash_margin"]:,.2f}%'
    return [book, job["name"] + " · " + STATES[job["state"]],
            "ลูกค้า  " + (job["customer"] or "—"),
            f'ตลอดโครงการ · ยืนยันแล้ว {t["count"]} รายการ',
            "มูลค่างานตามสัญญา  " + money(job["value"]),
            "รับเงินจริง  " + money(t["income"]), "รายจ่ายที่บันทึก  " + money(t["expense"]),
            "เงินสดสุทธิ  " + money(t["net"]) + "  (" + cash_margin + ")",
            ("รับเกินสัญญา  " if (t["remaining"] or 0) < 0 else "เหลือรับตามสัญญา  ")
            + money(None if t["remaining"] is None else abs(t["remaining"])),
            "ผลตามสัญญา  " + ("+" if amount and amount > 0 else "") + money(amount),
            "ผลต่างเทียบค่างาน  " + margin,
            "หักเฉพาะต้นทุนที่ลงแล้ว ผลอาจเปลี่ยนหากต้นทุนยังไม่ครบ"] + (
                ["ปิดงานเมื่อ  " + job["closed"][:10]] if job["closed"] else [])


def pdf(lines, font_path):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.utils import simpleSplit
    from reportlab.lib.colors import HexColor
    font = TTFont("JobThai", str(font_path))
    require(all(ord(c) in font.face.charToGlyph for c in "".join(lines) if not c.isspace()),
            "แบบอักษรไม่รองรับข้อความในโครงการ")
    pdfmetrics.registerFont(font)
    stream = BytesIO()
    doc = Canvas(stream, pagesize=(595, 842))
    doc.setTitle("LekzaWorks - Project Summary")
    doc.setFillColor(HexColor("#132b4b"))
    doc.rect(0, 738, 595, 104, fill=1, stroke=0)
    doc.setFillColorRGB(1, 1, 1)
    doc.setFont("Helvetica-Bold", 16)
    doc.drawString(40, 800, "LekzaWorks")
    doc.setFont("JobThai", 22)
    doc.drawString(40, 760, "สรุปผลโครงการ    /    " + datetime.now(BANGKOK).strftime("%d/%m/%Y"))
    y = 695
    for i, line in enumerate(lines):
        size = 20 if i < 2 or i in (9, 10) else 16
        doc.setFont("JobThai", size)
        doc.setFillColor(HexColor("#0a6360" if i in (9, 10) else "#183250"))
        for segment in simpleSplit(line, "JobThai", size, 510):
            while segment:
                end = len(segment)
                while end and doc.stringWidth(segment[:end], "JobThai", size) > 510:
                    end -= 1
                require(end and y > 45)
                doc.drawString(40, y, segment[:end])
                segment = segment[end:]
                y -= 25
        y -= 9
    doc.showPage()
    doc.save()
    return stream.getvalue()


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Jobs:
    def __init__(self, pilot, google, settings, provider, db_path, publish):
        self.pilot, self.google, self.settings = pilot, google, settings
        self.provider, self.path, self.publish = provider, db_path, publish

    def sheet(self, co):
        return self.google.GoogleSheetsAdapter(self.settings["books"][co]["sheet"], self.provider)

    def get(self, sheet, tab, cols):
        if cols != "1:1":
            header = self.get(sheet, tab, "1:1")
            require(header and tuple(header[0]) == {
                "Projects": self.google.PROJECTS_SCHEMA,
                "Transactions": self.google.TRANSACTIONS_SCHEMA,
                "Project_Summary": SUMMARY,
                "Project_Audit": AUDIT,
            }[tab])
        reply = sheet._request("get", f"{sheet.API}/{sheet.spreadsheet_id}/values/{tab}!{cols}",
                               params={"valueRenderOption": "UNFORMATTED_VALUE"})
        require(reply.status_code == 200)
        return reply.json().get("values", [])

    def catalog(self, co):
        raw = self.get(self.sheet(co), "Projects", "A:G")
        require(raw and tuple(raw[0]) == self.google.PROJECTS_SCHEMA)
        result = {}
        for i, r in enumerate(raw[1:], 1):
            if not r:
                continue
            require(len(r) >= 4 and r[0] == self.pilot.project_id(co, r[1]) and
                    r[0] not in result and r[3] in STATES)
            result[r[0]] = dict(id=r[0], name=r[1], customer=r[2], state=r[3], index=i,
                                value=None, rev=0, closed="")
        require(self.pilot.project_id(co, self.pilot.GENERAL) in result)
        return result

    def read(self, co, *, moving=None):
        if moving is None:
            generation = self.pilot.audit_generation(self.path)
        sheet = self.sheet(co)
        jobs = self.catalog(co)
        response = sheet._request("get", f"{sheet.API}/{sheet.spreadsheet_id}",
                                  params={"fields": "sheets.properties(sheetId,title)"})
        require(response.status_code == 200)
        ids = {s["properties"]["title"]: s["properties"]["sheetId"] for s in response.json()["sheets"]}
        if "Project_Summary" in ids:
            summary = self.get(sheet, "Project_Summary", "A:N")
            require(summary and tuple(summary[0]) == SUMMARY)
            seen = set()
            for row in summary[1:]:
                if not row:
                    continue
                require(len(row) >= 13 and row[0] in jobs and row[0] not in seen)
                seen.add(row[0])
                job = jobs[row[0]]
                require(row[1:3] == [job["name"], job["state"]])
                job.update(value=cents(row[3]) if row[3] != "" else None,
                           rev=int(row[12]), closed=row[13] if len(row) > 13 else "")
        if "Project_Audit" in ids:
            header = self.get(sheet, "Project_Audit", "1:1")
            require(header and tuple(header[0]) == AUDIT)
        raw = self.get(sheet, "Transactions", "A:R")
        require(raw and tuple(raw[0]) == self.google.TRANSACTIONS_SCHEMA)
        rows, seen = [], set()
        for index, r in enumerate(raw[1:], 1):
            if not r:
                continue
            t = dict(zip(raw[0], ("" if v is None else v for v in r)), index=index)
            t["transaction_id"], t["status"] = self.pilot.transaction_key(t)
            require(t["transaction_id"] not in seen and t["project_id"] in jobs and
                    t["project"] == jobs[t["project_id"]]["name"] and t.get("status"))
            seen.add(t["transaction_id"])
            rows.append(t)
        try:
            self.pilot.reconcile(self.path, self.settings["owner"], rows, company=co, moving=moving)
        except ValueError as exc:
            raise Reject("รายการในสมุดไม่ตรงกับข้อมูลยืนยัน กรุณาตรวจสอบก่อนใช้ยอด") from exc
        if moving is None:
            require(generation == self.pilot.audit_generation(self.path))
        return jobs, rows, ids

    def flags(self, pid):
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)) as db:
            states = [r[0] for r in db.execute(
                "SELECT current_state FROM transaction_state WHERE project_id=?", (pid,))]
            historical = False
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='slip_changes'").fetchone():
                historical = any(json.loads(location)["project_id"] == pid
                                 for pair in db.execute("SELECT before_json, after_json FROM slip_changes")
                                 for location in pair)
        return bool(states) or historical, any(s not in ("cancelled", "confirmed") for s in states)

    def write(self, co, jobs, rows, ids, action=None, old=None, new=None, ticket=None, *, correction=None):
        sheet = self.sheet(co)
        batch = []
        def cells(values):
            return {"values": [sheet._cell(v) for v in values]}
        def update(title, index, start, values):
            batch.append({"updateCells": {"start": {"sheetId": ids[title], "rowIndex": index,
                          "columnIndex": start}, "rows": [cells(values)], "fields": "userEnteredValue"}})
        for title, schema in (("Project_Summary", SUMMARY), ("Project_Audit", AUDIT)):
            if title not in ids:
                sid = secrets.randbelow(2000000000)+1
                require(sid not in ids.values())
                ids[title] = sid
                batch.append({"addSheet": {"properties": {"title": title, "sheetId": sid,
                              "gridProperties": {"frozenRowCount": 1}}}})
                update(title, 0, 0, schema)
        if correction:
            record, event = correction
            values = [record.get(k, "") for k in self.google.TRANSACTIONS_SCHEMA]
            if record.get("index"):
                update("Transactions", record["index"], 0, values)
            else:
                batch.append({"appendCells": {"sheetId": ids["Transactions"],
                    "fields": "userEnteredValue", "rows": [cells(values)]}})
            batch.append({"appendCells": {"sheetId": ids["Project_Audit"],
                "fields": "userEnteredValue", "rows": [cells(event)]}})
        if action:
            stamp = datetime.now(BANGKOK).isoformat()
            if action == "create":
                update("Projects", new["index"], 0, [new["id"], new["name"], "", "active",
                       stamp[:10], self.settings["owner"], stamp])
            elif action == "delete":
                batch.append({"updateCells": {"range": {"sheetId": ids["Projects"],
                    "startRowIndex": old["index"], "endRowIndex": old["index"]+1,
                    "startColumnIndex": 0, "endColumnIndex": 7}, "fields": "userEnteredValue"}})
            else:
                update("Projects", old["index"], 2, [new["customer"], new["state"]])
            batch.append({"appendCells": {"sheetId": ids["Project_Audit"], "fields": "userEnteredValue",
                "rows": [cells([ticket, (old or new)["id"], action, self.settings["owner"], stamp,
                                json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False)])]}})
        batch.append({"updateCells": {"range": {"sheetId": ids["Project_Summary"],
                      "startRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": len(SUMMARY)},
                      "rows": [cells(summary_row(j, rows)) for j in jobs.values()],
                      "fields": "userEnteredValue"}})
        reply = sheet._request("post", f"{sheet.API}/{sheet.spreadsheet_id}:batchUpdate",
                               json={"requests": batch}, allow_redirects=False)
        require(reply.status_code == 200, "ตรวจสถานะโครงการก่อนลองใหม่")

    def refresh(self, co):
        jobs, rows, ids = self.read(co)
        self.write(co, jobs, rows, ids)

    def propose(self, co, pid, action, arg, actor, ticket=None):
        require(actor == self.settings["owner"] and co in self.settings["books"])
        if action in ("close", "pdf"):
            # Also reject a second active copy in another book.
            for other in self.settings["books"]:
                if other != co:
                    self.read(other)
        jobs, rows, ids = self.read(co)
        old = jobs.get(pid)
        stamp = datetime.now(BANGKOK).isoformat()
        if action == "create":
            label = self.pilot.name(arg)
            require(not old and pid == self.pilot.project_id(co, label) and label != self.pilot.GENERAL,
                    "มีโครงการชื่อนี้แล้ว")
            new = dict(id=pid, name=label, customer="", state="active", value=None, rev=1, closed="",
                       index=max(j["index"] for j in jobs.values())+1)
        else:
            require(old)
            if action == "pdf":
                return pdf(details(self.settings["books"][co]["name"], old, rows),
                           os.environ["LEKZA_REPORT_THAI_FONT_PATH"])
            history, pending = self.flags(pid)
            new = plan(old, action, arg, history or any(t["project_id"] == pid for t in rows), pending, stamp)
        current = [t for t in rows if t["project_id"] == pid]
        digest = fingerprint([co, pid, action, arg, old, current, self.settings["books"][co]["sheet"]])
        if ticket:
            require(ticket["digest"] == digest)
            if new:
                jobs[pid] = new
            else:
                del jobs[pid]
            self.write(co, jobs, rows, ids, action, old, new, ticket["token"])
            return ACTIONS[action] + "เรียบร้อย\n" + "\n".join(
                details(self.settings["books"][co]["name"], new or old, rows))
        description = details(self.settings["books"][co]["name"], new or old, rows)
        return self.preview(actor, [co,pid,action,arg], digest, ACTIONS[action], description)

    def preview(self, actor, command, digest, label, description):
        token = secrets.token_hex(12)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS job_previews(
                token TEXT PRIMARY KEY, owner TEXT, created REAL, digest TEXT, command TEXT, used INTEGER)""")
            db.execute("DELETE FROM job_previews WHERE created<?", (time.time()-86400,))
            db.execute("INSERT INTO job_previews VALUES (?,?,?,?,?,0)",
                       (token, actor, time.time(), digest, json.dumps(command)))
        return {"text": "ตรวจสอบก่อน" + label + "\n" + "\n".join(description) +
                "\nยังไม่มีการเปลี่ยนแปลง · ยืนยันได้ภายใน 5 นาที",
                "buttons": [dict(label="ยืนยัน"+label, callback_data="job:yes:"+token),
                            dict(label="ยกเลิก", callback_data="job:no:"+token)]}

    def confirm(self, payload, actor):
        require(actor == self.settings["owner"])
        match = re.fullmatch(r"job:(yes|no):([0-9a-f]{24})", payload)
        require(match)
        decision, token = match.groups()
        with self.pilot.serialize_writes(self.path):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                require(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_previews'").fetchone())
                row = db.execute("SELECT * FROM job_previews WHERE token=? AND owner=? AND used=0",
                                 (token, actor)).fetchone()
                require(row and 0 <= time.time()-row["created"] <= 300, "คำขอหมดอายุหรือใช้ไปแล้ว")
                require(db.execute("UPDATE job_previews SET used=1 WHERE token=? AND used=0",
                                   (token,)).rowcount == 1)
            if decision == "no":
                return "ยกเลิกแล้ว ไม่มีการเปลี่ยนแปลง"
            command = json.loads(row["command"])
            if command[0] == "correct":
                try:
                    message = self.correct(actor, *command[1:], ticket=row)
                except Exception:
                    with closing(sqlite3.connect(self.path)) as db:
                        if (db.execute("SELECT 1 FROM sqlite_master WHERE name='slip_changes'").fetchone()
                                and db.execute("SELECT 1 FROM slip_changes WHERE done=0").fetchone()):
                            # The exporter rejects pending moves and flags the previous view.
                            try:
                                self.publish()
                            except Exception:
                                pass
                            raise Reject("แก้ไขค้างอยู่ ใช้ /job resume เพื่อตรวจและทำต่อ ห้ามส่งสลิปซ้ำ") from None
                    raise
            else:
                message = self.propose(*command, actor, ticket=row)
            try:
                self.publish()
            except Exception:
                return message + "\nDashboard ยังไม่อัปเดต กรุณาตรวจสอบการซิงก์"
            return message + "\nเปิด Dashboard แล้วกดอัปเดตยอด"

    def correct(self, actor, ref, pid, category, ticket=None):
        require(actor == self.settings["owner"] and re.fullmatch("LK-[0-9a-f]{8}", ref))
        books = self.settings["books"]
        dest = pid.rsplit("-", 1)[0]
        require(dest in books)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            matches = [r for r in db.execute("""SELECT * FROM transaction_state WHERE
                current_state='confirmed' AND platform='telegram' AND chat_id=? AND telegram_user_id=?
                AND tenant_id=?""", (actor, actor, os.environ.get("LEKZA_TENANT_ID") or actor))
                if hashlib.sha256(r["transaction_id"].encode()).hexdigest()[:8] == ref[3:]]
        require(len(matches) == 1, "ไม่พบรหัสที่ตรงเพียงรายการเดียว")
        record = matches[0]
        tid, source = record["transaction_id"], record["company_id"]
        require(source in books and not self.pilot.on_hold(self.settings, json.loads(record["ocr_fields_json"])))
        data = {code: self.read(code) for code in books}
        found = [(co, t) for co, (_, rows, _) in data.items() for t in rows
                 if t["transaction_id"] == tid and t["status"] == "confirmed"]
        require(len(found) == 1 and found[0][0] == source)
        row = found[0][1]
        require(str(row["submitted_by"]) == actor and row["drive_file_id"] == record["drive_file_id"]
                and row["reference_no"] == record["reference_no"] and row["type"] == record["transaction_type"]
                and row["project_id"] == record["project_id"] and row["category"] == record["category"]
                and row["project"] == record["project"])
        fields = json.loads(record["ocr_fields_json"])
        require(cents(row["amount"]) == cents(fields["amount"]) and row["date"] == fields["date"])
        previous, target = data[source][0][row["project_id"]], data[dest][0].get(pid)
        require(target and previous["state"] == target["state"] == "active",
                "ต้องเปิดทั้งสองโครงการก่อนแก้รายการ")
        allowed = self.pilot.EXPENSE if row["type"] == "expense" else self.pilot.INCOME
        if category in {"อื่นๆ", "อื่น ๆ"}:
            category = "other"
        for key, words in allowed.items():
            if category in words:
                category = key
        require(category in allowed or category in {"other", row["category"]}, "หมวดไม่ตรงประเภทรายการ")
        def location(co, project, cat):
            return dict(company_id=co, company=books[co]["name"], project_id=project["id"],
                        project=project["name"], category=cat)
        old, new = location(source, previous, row["category"]), location(dest, target, category)
        require(old != new, "ข้อมูลเหมือนเดิม")
        bindings = fingerprint(books)
        digest = fingerprint([row, previous, target, new, record["version"], bindings])
        display = lambda x: " · ".join(x[k] for k in ("company", "project", "category"))
        if ticket is None:
            return self.preview(actor, ["correct", ref, pid, category], digest, "แก้รายการ",
                [ref + " · " + row["date"] + " · " + money(cents(row["amount"])),
                 "เดิม  " + display(old), "ใหม่  " + display(new), "คงยอด วันที่ และประเภทรายการเดิม"])
        require(ticket["digest"] == digest)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS slip_changes(
                token TEXT PRIMARY KEY, tid TEXT, actor TEXT, stamp TEXT, before_json TEXT,
                after_json TEXT, original_hash TEXT, version INTEGER, bindings TEXT, done INTEGER)""")
            require(not db.execute("SELECT 1 FROM slip_changes WHERE done=0").fetchone())
            db.execute("INSERT INTO slip_changes VALUES(?,?,?,?,?,?,?,?,?,0)",
                       (ticket["token"], tid, actor, datetime.now(BANGKOK).isoformat(),
                        json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False),
                        fingerprint(dict(row, status="confirmed")), record["version"], bindings))
        return self.finish_change(actor)

    def finish_change(self, actor):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            require(db.execute("SELECT 1 FROM sqlite_master WHERE name='slip_changes'").fetchone())
            change = db.execute("SELECT * FROM slip_changes WHERE done=0 AND actor=?", (actor,)).fetchone()
            require(change and actor == self.settings["owner"], "ไม่มีรายการแก้ไขค้าง")
            tid = change["tid"]
            require(db.execute("""SELECT 1 FROM transaction_state WHERE transaction_id=? AND version=?
                AND current_state='confirmed' AND telegram_user_id=? AND chat_id=? AND tenant_id=?""",
                (tid, change["version"], actor, actor, os.environ.get("LEKZA_TENANT_ID") or actor)).fetchone())
        books = self.settings["books"]
        require(change["bindings"] == fingerprint(books))
        old, new = (json.loads(change[k]) for k in ("before_json", "after_json"))
        src, dst = old["company_id"], new["company_id"]
        def write_side(co, location, remove):
            jobs, rows, ids = self.read(co, moving=tid)
            pid = location["project_id"]
            require(jobs[pid]["state"] == "active" and jobs[pid]["name"] == location["project"])
            current = next((t for t in rows if t["transaction_id"] == tid), None)
            event = [change["token"], pid, ("move_out:" if remove else "correct:") + tid, actor, change["stamp"],
                     change["before_json"], change["after_json"]]
            audit = self.get(self.sheet(co), "Project_Audit", "A:G") if "Project_Audit" in ids else []
            prior = [e for e in audit if e and e[0] == change["token"]]
            if co == src:
                require(current)
                original = dict(current, status="confirmed", project=old["project"],
                                project_id=old["project_id"], category=old["category"])
                require(fingerprint(original) == change["original_hash"])
                if not prior:
                    require(current == original)
            else:
                original = source_row
                require(not current or prior or current["status"] == "deleted")
                if current:
                    require(all(current[k] == original[k] for k in self.google.TRANSACTIONS_SCHEMA
                                if k not in {"project", "project_id", "category", "status"}))
            updated = dict(original, project_id=pid, project=location["project"],
                           category=location["category"], status="deleted" if remove else "confirmed",
                           index=current["index"] if current else None)
            if prior:
                require(prior == [event] and current == updated)
            else:
                revised = [t for t in rows if t["transaction_id"] != tid] + [updated]
                self.write(co, jobs, revised, ids, correction=(updated, event))
            return updated
        # Remove from totals first. Each book writes row, audit and summary in one batch.
        source_row = write_side(src, old if src != dst else new, src != dst)
        if src != dst:
            def drive(co):
                return self.google.GoogleDriveAdapter(books[co]["folder"], self.provider)
            drive(src).relocate(tid, source_row["drive_file_id"], drive(dst))
            write_side(dst, new, False)
        active = []
        for co in books:
            values = self.get(self.sheet(co), "Transactions", "A:R")
            require(values and tuple(values[0]) == self.google.TRANSACTIONS_SCHEMA)
            for index, cells in enumerate(values[1:], 1):
                if not cells:
                    continue
                row = dict(zip(values[0],cells), index=index)
                if self.pilot.transaction_key(row) == (tid, "confirmed"):
                    active.append((co, row))
        require(len(active) == 1 and active[0][0] == dst)
        saved = active[0][1]
        require(all(saved[k] == new[k] for k in ("project_id", "project", "category")))
        require(all(saved[k] == source_row[k] for k in self.google.TRANSACTIONS_SCHEMA
                    if k not in {"project","project_id","category","status"}))
        number = saved["index"] + 1
        with closing(sqlite3.connect(self.path)) as db, db:
            require(db.execute("""UPDATE transaction_state SET company_id=?, project_id=?, project=?,
                category=?, version=version+1, updated_at=?, sheets_row_identity=?, new_project=0
                WHERE transaction_id=? AND version=? AND current_state='confirmed'""",
                (dst, new["project_id"], new["project"], new["category"], change["stamp"],
                 f"Transactions!A{number}:R{number}", tid, change["version"])).rowcount == 1)
            require(db.execute("UPDATE slip_changes SET done=1 WHERE token=? AND done=0",
                               (change["token"],)).rowcount == 1)
        return "แก้รายการแล้ว · " + new["company"] + " · " + new["project"] + " · " + new["category"]

    def command(self, text, actor):
        require(actor == self.settings["owner"])
        if text.startswith("/job correct "):
            parts = text.split(maxsplit=4)
            require(len(parts) == 5, "ใช้ /job correct LK-xxxxxxxx รหัสโครงการ หมวด")
            return self.correct(actor, *parts[2:])
        if text == "/job resume":
            with self.pilot.serialize_writes(self.path):
                result = self.finish_change(actor)
                self.publish()
                return {"text": result}
        if text in ("/job", "/job list"):
            lines = ["เลือกโครงการใน Dashboard เพื่อกรอกค่างานและปิดงาน"]
            for co, book in self.settings["books"].items():
                lines.append(co + " · " + book["name"])
                for item in self.catalog(co).values():
                    lines.append(item["name"] + " · " + STATES[item["state"]] + "\n" + item["id"])
            lines.append(f"/job create {next(iter(self.settings['books']))} ชื่อโครงการ\n/job value รหัสโครงการ ค่างาน\n"
                         "/job customer รหัสโครงการ ชื่อลูกค้า\n/job pdf รหัสโครงการ")
            lines.append("/job correct LK-xxxxxxxx รหัสโครงการ หมวด\nดูรหัส LK จากรายละเอียดใน Dashboard")
            return {"text": "\n".join(lines)[:4000]}
        # Value links carry integer satang. Revalidate the amount before a preview.
        match = re.fullmatch(r"/start job_(close|reopen|archive|restore|delete|pdf|value)_((?:PILOT-0[12]|TSK|TRM)-[0-9a-f]{16})(?:_(\d{1,12}))?", text)
        if match:
            op, pid, amount = match.groups()
            require(bool(amount) == (op == "value"))
            arg = str(Decimal(amount) / 100) if amount else ""
        else:
            parts = text.split(maxsplit=3)
            require(len(parts) >= 3 and parts[0] == "/job", "ใช้ /job create รหัสกิจการ ชื่อโครงการ")
            op, pid = parts[1:3]
            arg = parts[3].strip() if len(parts) == 4 else ""
            require(op in ACTIONS or op == "pdf")
            if op == "create":
                co = pid
                pid = self.pilot.project_id(co, self.pilot.name(arg))
                require(co in self.settings["books"])
        company = pid.rsplit("-",1)[0]
        require(company in self.settings["books"])
        return self.propose(company, pid, op, arg, actor)
