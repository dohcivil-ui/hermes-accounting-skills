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
        if t["project_id"] != job["id"] or t["status"] != "confirmed":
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
            "รับหักจ่าย  " + money(t["net"]) + "  (" + cash_margin + ")",
            ("รับเกินสัญญา  " if (t["remaining"] or 0) < 0 else "เหลือรับตามสัญญา  ")
            + money(None if t["remaining"] is None else abs(t["remaining"])),
            ("ขาดทุน" if (amount or 0) < 0 else "กำไร" if amount else "ผลต่าง")
            + " ตามมูลค่างานหักรายจ่าย  " + money(None if amount is None else abs(amount)),
            "อัตรากำไรตามสัญญา  " + margin,
            "คำนวณจากรายจ่ายที่บันทึกแล้วเท่านั้น"] + (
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

    @staticmethod
    def get(sheet, tab, cols):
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

    def read(self, co):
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
        for r in raw[1:]:
            if not r:
                continue
            t = dict(zip(raw[0], r))
            require(t["transaction_id"] not in seen and t["project_id"] in jobs and
                    t["project"] == jobs[t["project_id"]]["name"] and t.get("status"))
            seen.add(t["transaction_id"])
            rows.append(t)
        return jobs, rows, ids

    def flags(self, pid):
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)) as db:
            states = [r[0] for r in db.execute(
                "SELECT current_state FROM transaction_state WHERE project_id=?", (pid,))]
        return bool(states), any(s not in ("cancelled", "confirmed") for s in states)

    def write(self, co, jobs, rows, ids, action=None, old=None, new=None, ticket=None):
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
        token = secrets.token_hex(12)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS job_previews(
                token TEXT PRIMARY KEY, owner TEXT, created REAL, digest TEXT, command TEXT, used INTEGER)""")
            db.execute("DELETE FROM job_previews WHERE created<?", (time.time()-86400,))
            db.execute("INSERT INTO job_previews VALUES (?,?,?,?,?,0)",
                       (token, actor, time.time(), digest, json.dumps([co,pid,action,arg])))
        return {"text": "ตรวจสอบก่อน" + ACTIONS[action] + "\n" + "\n".join(description) +
                "\nยังไม่มีการเปลี่ยนแปลง · ยืนยันได้ภายใน 5 นาที",
                "buttons": [dict(label="ยืนยัน"+ACTIONS[action], callback_data="job:yes:"+token),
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
            message = self.propose(*json.loads(row["command"]), actor, ticket=row)
            try:
                self.publish()
            except Exception:
                return message + "\nDashboard ยังไม่อัปเดต กรุณาตรวจสอบการซิงก์"
            return message + "\nเปิด Dashboard แล้วกดอัปเดตยอด"

    def command(self, text, actor):
        require(actor == self.settings["owner"])
        if text in ("/job", "/job list"):
            lines = ["เลือกโครงการใน Dashboard เพื่อกรอกค่างานและปิดงาน"]
            for co, book in self.settings["books"].items():
                lines.append(co + " · " + book["name"])
                for item in self.catalog(co).values():
                    lines.append(item["name"] + " · " + STATES[item["state"]] + "\n" + item["id"])
            lines.append("/job create PILOT-01 ชื่อโครงการ\n/job value รหัสโครงการ ค่างาน\n"
                         "/job customer รหัสโครงการ ชื่อลูกค้า\n/job pdf รหัสโครงการ")
            return {"text": "\n".join(lines)[:4000]}
        # Value links carry integer satang. Revalidate the amount before a preview.
        match = re.fullmatch(r"/start job_(close|reopen|archive|restore|delete|pdf|value)_(PILOT-0[12]-[0-9a-f]{16})(?:_(\d{1,12}))?", text)
        if match:
            op, pid, amount = match.groups()
            require(bool(amount) == (op == "value"))
            arg = str(Decimal(amount) / 100) if amount else ""
        else:
            parts = text.split(maxsplit=3)
            require(len(parts) >= 3 and parts[0] == "/job", "ใช้ /job create PILOT-01 ชื่อโครงการ")
            op, pid = parts[1:3]
            arg = parts[3].strip() if len(parts) == 4 else ""
            require(op in ACTIONS or op == "pdf")
            if op == "create":
                co = pid
                pid = self.pilot.project_id(co, self.pilot.name(arg))
                require(co in self.settings["books"])
        return self.propose(pid.rsplit("-",1)[0], pid, op, arg, actor)
