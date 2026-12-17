"""Synthetic company books and real SQLite. No network or customer fixtures."""
from contextlib import nullcontext
from datetime import datetime
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from .test_company_pilot import BOOKS, routes, flow, google, wiring, load
from .test_scheduled_report_delivery import reporting
from miniapp.sync_staging import summarize, add_jobs, add_changes

jobs = load("project_jobs")
A, B = BOOKS
PID = routes.project_id(B, "Site B")


class Book:
    """Apply emitted Sheets cell batches so all consumers read the resulting cells."""
    API = "mock"
    _cell = staticmethod(google.GoogleSheetsAdapter._cell)

    def __init__(self, co):
        self.spreadsheet_id = BOOKS[co]["sheet"]
        self.data = {"Projects": [list(google.PROJECTS_SCHEMA)],
                     "Transactions": [list(google.TRANSACTIONS_SCHEMA)]}
        for name in [routes.GENERAL, "Site A" if co == A else "Site B"]:
            self.data["Projects"].append([routes.project_id(co,name),name,"","active"])
        self.ids = {1:"Projects", 2:"Transactions"}
        self.fail_after = False

    def _request(self, method, url, **kwargs):
        reply = Mock(status_code=200)
        if "/values/" in url:
            reply.json.return_value = dict(values=self._get(url.split("/values/")[1]))
        elif method=="get":
            reply.json.return_value = dict(sheets=[dict(properties=dict(sheetId=i,title=t))
                                                   for i,t in self.ids.items()])
        else:
            for op in kwargs["json"]["requests"]:
                if "addSheet" in op:
                    prop = op["addSheet"]["properties"]
                    self.ids[prop["sheetId"]] = prop["title"]
                    self.data[prop["title"]] = []
                    continue
                action, spec = next(iter(op.items()))
                loc = spec.get("start",spec.get("range",spec))
                tab = self.data[self.ids[loc["sheetId"]]]
                start = loc.get("rowIndex",loc.get("startRowIndex",len(tab)))
                column = loc.get("columnIndex",0)
                if "range" in spec:
                    del tab[start:]
                for i, row in enumerate(spec["rows"],start):
                    if len(tab)==i:
                        tab.append([])
                    values = [next(iter(v["userEnteredValue"].values())) for v in row["values"]]
                    tab[i][column:column+len(values)] = values
            if self.fail_after:
                self.fail_after = False
                raise OSError("lost response")
        return reply

    def _get(self, area):
        title, cols = area.split("!")
        values = self.data[title]
        return values[:1] if cols=="1:1" else values


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.path = root/"state/transactions.db"
        self.store = flow.SQLiteStateStore(self.path)
        self.addCleanup(self.store.close)
        self.db = self.store._connection
        settings = dict(owner="owner",books=BOOKS)
        self.books = {co:Book(co) for co in BOOKS}
        self.settings = settings
        self.service = jobs.Jobs(routes,google,settings,Mock(),self.path,Mock())
        self.service.sheet = self.books.__getitem__
        for p in (patch.object(routes,"serialize_writes",side_effect=lambda _:nullcontext()),
                  patch.object(routes,"ROOT",root),patch.dict(os.environ,{"LEKZA_TENANT_ID":"qa"})):
            p.start()
            self.addCleanup(p.stop)
        self.drive = patch.object(google.GoogleDriveAdapter, "relocate")
        self.move = self.drive.start()
        self.addCleanup(self.drive.stop)
        self.actor = dict(platform="telegram",chat_id="owner",telegram_user_id="owner")
        pipeline = flow.TransactionFlow(self.store,allowed_source_roots=[root])
        self.ctrl = routes.controller(wiring,google,pipeline,Mock(),[],Mock(),settings,Mock())
        for co, amount, label in [(A,70000,"ค่าแรง"),(B,60000,"รับงวดงาน")]:
            file = root/(co+".jpg")
            file.write_bytes(b"\xff\xd8\xff"+co.encode())
            project = self.books[co].data["Projects"][2][1]
            tid = self.ctrl.begin_from_ocr(chat_id="owner",telegram_user_id="owner",
                source_image_path=file, session_id="s",tenant_id="qa",handoff_id=co,thread_id=None,
                ocr_result={"parsed":dict(reference_no="QA"+co,date="2026-12-16",amount=amount)},
                caption=f'{BOOKS[co]["name"]} | โครงการ {project} | {label}')["transaction_id"]
            with self.db:
                self.db.execute("""UPDATE transaction_state SET current_state='confirmed',
                    drive_file_id='file', slip_url='mock' WHERE transaction_id=?""",(tid,))
            r = pipeline.get_transaction(tid,**self.actor)
            self.books[co].data["Transactions"].append(google.GoogleSheetsAdapter._transaction_row(r))
            self.service.refresh(co)
            if co==A:
                self.tid = tid
                self.ref = "LK-"+hashlib.sha256(tid.encode()).hexdigest()[:8]
        self.command = "/job correct "+self.ref+" "+PID+" ค่าวัสดุ"
        self.act("/job value "+PID+" 100000")

    def preview(self, text):
        return self.service.command(text,"owner")["buttons"][0]["callback_data"]

    def act(self, text):
        return self.service.confirm(self.preview(text),"owner")

    def report_rows(self):
        books = {b.spreadsheet_id:b for b in self.books.values()}
        class Reader(reporting.ReportingSheetsReader):
            def _get(self, area):
                return books[self.spreadsheet_id]._get(area)
        reader = Reader("qa",Mock(),session=Mock())
        return reader, routes.read_books(reader,self.settings)

    def view(self):
        reader, (projects, rows) = self.report_rows()
        owned = routes.confirmed_index(self.db, "owner")
        view = summarize(projects,rows,owned,reporting)
        history = set()
        add_changes(view,self.db,"owner",history)
        add_jobs(view,reader,self.settings,history,jobs)
        return view, projects, rows

    def test_drift_does_not_freeze_or_send_daily_message(self):
        self.act(self.command)
        sheet = self.books[B].data["Transactions"]
        ledger = reporting.DeliveryLedger(self.path.parent/"synthetic-deliveries.db")
        reader, sender = Mock(), Mock()
        reader.read.side_effect = lambda: self.report_rows()[1]
        runner = reporting.ReportRunner(reader, sender, ledger, Mock(), destination="telegram:fixture")
        now = datetime.fromisoformat("2026-12-16T21:00+07:00")
        for amount in (7000, 70000.01):
            sheet[-1][9] = amount
            with self.assertRaises(ValueError):
                runner.run("daily", now)
        original = sheet.pop()
        with self.assertRaises(ValueError):
            runner.run("daily", now)
        sender.send_text.assert_not_called()
        with ledger._connection() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM sqlite_master WHERE name='daily_text'").fetchone())
            self.assertFalse(conn.execute("SELECT 1 FROM report_deliveries").fetchone())
        original[9] = 70000
        sheet.append(original)
        for row in sheet[1:]:
            row[17] = "2026-12-16T20:00:00+07:00"
        sender.send_text.return_value = "mock-id"
        self.assertEqual(runner.run("daily", now).delivered,1)
        self.assertIn("70,000",sender.send_text.call_args.args[1])
        self.assertEqual(runner.run("daily", now).delivered,0)
        sender.send_text.assert_called_once()

    def test_inconsistent_books_block_reports_pdf_and_close(self):
        self.act(self.command)
        sheet = self.books[B].data["Transactions"]
        original = sheet[-1]
        token = self.preview("/job close "+PID)
        for mutation in ("missing","extra","amount","date","type","project","category","submitted_by"):
            with self.subTest(mutation=mutation):
                if mutation == "missing":
                    sheet.pop()
                elif mutation == "extra":
                    sheet.append(["unexpected"] + original[1:])
                else:
                    sheet[-1] = list(original)
                    sheet[-1][sheet[0].index(mutation)] = dict(
                        amount=7000, date="2026-12-15", type="income", project="Wrong",
                        category="labor", submitted_by="other")[mutation]
                try:
                    with self.assertRaises(ValueError):
                        self.view()
                    for action in ("close", "pdf"):
                        with self.assertRaises(ValueError):
                            self.service.command("/job "+action+" "+PID,"owner")
                    if mutation=="missing":
                        with self.assertRaises(ValueError):
                            self.service.confirm(token,"owner")
                    self.assertEqual(self.books[B].data["Project_Summary"][2][2], "active")
                finally:
                    sheet[2:] = [original]
        self.assertEqual(len(self.view()[0]["rows"]), 2)
        self.assertIn("+30,000.00",self.act("/job close "+PID))

    def test_extra_active_copy_in_source_rejects_destination_close(self):
        self.act(self.command)
        self.books[A].data["Transactions"][1][15] = "confirmed"
        with self.assertRaises(jobs.Reject):
            self.preview("/job close "+PID)

    def test_wrong_book_correct_reconcile_close(self):
        self.assertEqual(2,len(self.view()[0]["rows"]))
        preview = self.service.command(self.command,"owner")
        self.assertIn("เดิม  Alpha",preview["text"])
        self.assertIn("ใหม่  Beta",preview["text"])
        payload = preview["buttons"][0]["callback_data"]
        with self.assertRaises(jobs.Reject):
            self.service.confirm(payload,"other")
        self.service.confirm(payload,"owner")
        with self.assertRaises(jobs.Reject):
            self.service.confirm(payload,"owner")
        self.move.assert_called_once()
        view, projects, rows = self.view()
        self.assertEqual(len(view["rows"]),2)
        slip = next(t for t in view["rows"] if t["ref"]==self.ref)
        self.assertEqual((slip["project"],slip["category"],slip["amount"]),(PID,"materials",7000000))
        self.assertEqual(len(slip["history"][0]["changes"]),3)
        self.assertEqual(self.books[A].data["Transactions"][1][15],"deleted")
        for book in self.books.values():
            event = book.data["Project_Audit"][-1]
            self.assertIn(self.tid,event[2])
            self.assertEqual(event[3],"owner")
            self.assertTrue(datetime.fromisoformat(event[4]).tzinfo)
        period = reporting.current_month_period(datetime.fromisoformat("2026-12-16T21:00+07:00"))
        report = reporting.aggregate_report("monthly",period,projects,rows)
        self.assertEqual((report.income,report.expense,report.net,report.count),(60000,70000,-10000,2))
        self.assertIn("70,000",reporting.render_telegram(report))
        message = self.act("/job close "+PID)
        self.assertIn("+30,000.00",message)
        self.assertIn("-10,000.00",message)
        self.assertIn("40,000.00",message)
        self.assertEqual(self.books[B].data["Project_Summary"][2][2:12],
                         ["closed",100000,60000,70000,-10000,-16.67,30000,30,40000,2])
        self.assertEqual(self.view()[0]["jobs"][PID]["state"],"closed")
        with self.assertRaises(jobs.Reject):
            self.preview(self.command.replace("ค่าวัสดุ","ค่าแรง"))
        font = Path(__file__).resolve().parents[2]/"fonts/THSarabunNew.ttf"
        with patch.dict(os.environ,{"LEKZA_REPORT_THAI_FONT_PATH":str(font)}):
            with patch.object(jobs,"pdf",return_value=b"test") as renderer:
                self.service.command("/job pdf "+PID,"owner")
                self.assertEqual("\n".join(renderer.call_args.args[0]),message.split("\n",1)[1].rsplit("\n",1)[0])
            if font.exists():
                from pypdf import PdfReader
                doc = self.service.command("/job pdf "+PID,"owner")
                text = PdfReader(io.BytesIO(doc)).pages[0].extract_text()
                for value in ("+30,000.00","-10,000.00","40,000.00","70,000.00","60,000.00"):
                    self.assertIn(value,text)

    def test_recover_lost_response_and_return_to_previous_company(self):
        self.books[B].fail_after = True
        with self.assertRaisesRegex(jobs.Reject,"resume"):
            self.act(self.command)
        with self.assertRaises(ValueError):
            self.view()
        self.service.command("/job resume","owner")
        self.assertEqual(len(self.view()[0]["rows"]),2)
        self.assertEqual(len(self.books[B].data["Transactions"]),3)
        self.assertEqual(len(self.books[B].data["Project_Audit"]),3)
        self.act(self.command.replace(PID,routes.project_id(A,"Site A")))
        self.assertEqual(len(self.books[A].data["Transactions"]),2)
        self.assertEqual(len(self.view()[0]["rows"]),2)

    def test_same_company_and_stale_confirmation(self):
        old = self.preview(self.command)
        self.act(self.command.replace(PID,routes.project_id(A,routes.GENERAL)))
        with self.assertRaises(jobs.Reject):
            self.service.confirm(old,"owner")
        self.move.assert_not_called()
        self.assertEqual(len(self.view()[0]["rows"]),2)
        original = routes.project_id(A, "Site A")
        self.assertFalse(self.view()[0]["jobs"][original]["canDelete"])
        with self.assertRaises(jobs.Reject):
            self.service.propose(A, original, "delete", "", "owner")

    def test_extra_column_outside_data_range_rejects_job(self):
        book = self.books[A]
        original = book._get
        for tab in ("Projects", "Transactions", "Project_Summary"):
            def wider(area):
                if area == tab + "!1:1":
                    return [original(area)[0] + ["unexpected"]]
                return original(area)
            with patch.object(book, "_get", side_effect=wider), self.assertRaises(jobs.Reject):
                self.service.read(A)

    def test_drive_recovery_checks_tag_and_parent(self):
        self.drive.stop()
        drive = google.GoogleDriveAdapter("A",Mock())
        dest = google.GoogleDriveAdapter("B",Mock())
        def response(folder, tag):
            return Mock(status_code=200,json=lambda:dict(id="file",parents=[folder],webViewLink="mock",
                        appProperties={"lekza_transaction_id":tag}))
        drive._request = Mock(side_effect=[response("A",self.tid),response("B",self.tid),
                                           response("B",self.tid),response("B","wrong")])
        drive.relocate(self.tid,"file",dest)
        drive.relocate(self.tid,"file",dest)
        with self.assertRaises(google.IdempotencyCollisionError):
            drive.relocate(self.tid,"file",dest)
        self.assertEqual([call.args[0] for call in drive._request.mock_calls],["get","patch","get","get"])

    def test_malformed_sheet_stops_rollup(self):
        row = self.books[A].data["Transactions"][1]
        row[15] = "confirmed "
        self.assertEqual(len(self.view()[0]["rows"]),2)
        row[15] = "unknown"
        with self.assertRaises(ValueError):
            self.view()
        row[15], row[0] = "confirmed", "  "
        with self.assertRaises(ValueError):
            self.service.read(A)
