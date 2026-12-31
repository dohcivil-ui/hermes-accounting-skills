import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "skills/accounting/scheduled-project-report/scripts/scheduled_reporting.py"


def load_module():
    name = "lekza_scheduled_reporting_delivery"
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class ReadOnlySheetsSession:
    def __init__(self, reporting):
        self.reporting = reporting
        self.calls = []
        self.schemas = {
            "Transactions": list(reporting.TRANSACTIONS_SCHEMA),
            "Projects": list(reporting.PROJECTS_SCHEMA),
        }
        self.transactions = [
            list(reporting.TRANSACTIONS_SCHEMA),
            ["tx-1", "ref", "2026-09-03", "ผู้จ่าย", "ผู้รับ", "p1", "บ้าน", "income", "", 500, "", 0.9, "u1", "", "", "confirmed", "", ""],
        ]
        self.projects = [
            list(reporting.PROJECTS_SCHEMA),
            ["p1", "บ้าน", "ลูกค้า", "active", "2026-01-01", "u1", ""],
            ["p2", "โกดัง", "ลูกค้า", "active", "2026-02-01", "u1", ""],
        ]

    def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        encoded_range = url.split("/values/", 1)[1]
        if encoded_range.startswith("Transactions!1%3A1"):
            return FakeResponse(200, {"values": [self.schemas["Transactions"]]})
        if encoded_range.startswith("Projects!1%3A1"):
            return FakeResponse(200, {"values": [self.schemas["Projects"]]})
        if encoded_range.startswith("Transactions!A%3AR"):
            return FakeResponse(200, {"values": self.transactions})
        if encoded_range.startswith("Projects!A%3AG"):
            return FakeResponse(200, {"values": self.projects})
        raise AssertionError(url)

    def post(self, *args, **kwargs):
        raise AssertionError("reporting path must never write Google Sheets")


class FakeSender:
    def __init__(self):
        self.sent = []
        self.fail_once = False
        self.ambiguous_once = False

    def send_text(self, destination, text):
        self.sent.append(("text", destination, text))
        if self.fail_once:
            self.fail_once = False
            raise reporting.DefinitiveDeliveryError("synthetic rejected request")
        if self.ambiguous_once:
            self.ambiguous_once = False
            raise OSError("synthetic connection loss after send")
        return f"message-{len(self.sent)}"

    def send_document(self, destination, path, caption):
        self.sent.append(("document", destination, Path(path).suffix, caption))
        return f"document-{len(self.sent)}"


class FakeArtifacts:
    def __init__(self, root):
        self.root = Path(root)

    def build_html(self, report):
        path = self.root / f"{report.report_type}-{report.period.key}.html"
        path.write_bytes(reporting.render_html(report))
        return path

    def build_monthly_pdf(self, report, *, destination):
        path = self.root / f"{report.period.key}.pdf"
        path.write_bytes(b"%PDF-1.4 synthetic")
        return path

    def build_transient_pdf(self, report, request_identity):
        path = self.root / f"manual-{report.period.key}.pdf"
        path.write_bytes(b"%PDF-1.4 synthetic manual")
        return path


reporting = load_module()


class ReportingSheetsReaderTests(unittest.TestCase):
    def test_validates_frozen_schemas_then_reads_without_writes(self):
        session = ReadOnlySheetsSession(reporting)
        reader = reporting.ReportingSheetsReader(
            "sheet-1", lambda: "token", session=session
        )
        projects, transactions = reader.read()
        self.assertEqual([row["project_name"] for row in projects], ["บ้าน", "โกดัง"])
        self.assertEqual(transactions[0]["amount"], 500)
        self.assertTrue(all(method == "get" for method, _, _ in session.calls))

    def test_incompatible_schema_fails_before_data_read(self):
        session = ReadOnlySheetsSession(reporting)
        session.schemas["Transactions"][9] = "wrong_amount"
        reader = reporting.ReportingSheetsReader("sheet-1", lambda: "token", session=session)
        with self.assertRaises(reporting.MalformedSheetRowError):
            reader.read()
        self.assertEqual(len(session.calls), 1)

    def test_numeric_text_amount_from_sheet_reaches_report_delivery(self):
        session = ReadOnlySheetsSession(reporting)
        session.transactions[1][9] = "363.00"
        reader = reporting.ReportingSheetsReader("sheet-1", lambda: "token", session=session)
        sender = FakeSender()
        with tempfile.TemporaryDirectory() as directory:
            runner = reporting.ReportRunner(
                reader,
                sender,
                reporting.DeliveryLedger(Path(directory) / "ledger.sqlite3"),
                FakeArtifacts(directory),
                destination="telegram:synthetic-chat",
            )
            runner.run("daily", datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(len(sender.sent), 1)
        self.assertIn("363.00", sender.sent[0][2])

    def test_duplicate_confirmed_id_stops_delivery_before_any_message(self):
        session = ReadOnlySheetsSession(reporting)
        session.transactions.append(list(session.transactions[1]))
        reader = reporting.ReportingSheetsReader("sheet-1", lambda: "token", session=session)
        sender = FakeSender()
        with tempfile.TemporaryDirectory() as directory:
            runner = reporting.ReportRunner(
                reader, sender, reporting.DeliveryLedger(Path(directory) / "ledger.sqlite3"),
                FakeArtifacts(directory), destination="telegram:synthetic-chat",
            )
            with self.assertRaisesRegex(reporting.MalformedSheetRowError, "duplicate"):
                runner.run("daily", datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc))
            self.assertEqual(sender.sent, [])
            session.transactions.pop()
            self.assertEqual(runner.run(
                "daily", datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc)
            ).delivered, 1)

    def test_two_projects_and_both_directions_survive_scheduled_replay(self):
        session = ReadOnlySheetsSession(reporting)
        session.transactions[1][2] = "2026-05-31"  # Sunday and the last day of May.
        for tx_id, project_id, name, amount in (
            ("tx-2", "p1", "บ้าน", "10.25"), ("tx-3", "p2", "โกดัง", "40.75")
        ):
            expense = list(session.transactions[1])
            expense[:2] = [tx_id, "ref-" + tx_id]
            expense[5:10] = [project_id, name, "expense", "materials", amount]
            session.transactions.append(expense)
        reader = reporting.ReportingSheetsReader("sheet-1", lambda: "token", session=session)
        sender = FakeSender()
        now = datetime(2026, 5, 31, 14, 20, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            runner = reporting.ReportRunner(
                reader, sender, reporting.DeliveryLedger(Path(directory) / "ledger.sqlite3"),
                FakeArtifacts(directory), destination="telegram:synthetic-chat",
            )
            for kind, expected in (("daily", 1), ("weekly", 2), ("monthly", 3)):
                before = len(sender.sent)
                self.assertEqual(runner.run(kind, now).delivered, expected)
                message = sender.sent[before][2]
                for value in ("บ้าน", "โกดัง", "489.75", "-40.75", "449.00"):
                    self.assertIn(value, message)
                self.assertEqual(runner.run(kind, now).skipped, expected)
                self.assertEqual(len(sender.sent), before + expected)

    def test_malformed_confirmed_sheet_row_fails_before_delivery(self):
        session = ReadOnlySheetsSession(reporting)
        session.transactions[1][9] = "not-a-number"
        reader = reporting.ReportingSheetsReader("sheet-1", lambda: "token", session=session)
        sender = FakeSender()
        with tempfile.TemporaryDirectory() as directory:
            runner = reporting.ReportRunner(
                reader,
                sender,
                reporting.DeliveryLedger(Path(directory) / "ledger.sqlite3"),
                FakeArtifacts(directory),
                destination="telegram:synthetic-chat",
            )
            with self.assertRaises(reporting.MalformedSheetRowError):
                runner.run("daily", datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(sender.sent, [])


class TelegramSenderTests(unittest.TestCase):
    def test_gateway_timeout_does_not_allow_blind_retry(self):
        class Session:
            def post(self, *args, **kwargs):
                return FakeResponse(504, {})

        sender = reporting.TelegramSender("example", "123", session=Session())
        with self.assertRaises(reporting.AmbiguousDeliveryError):
            sender.send_text(sender.destination, "test")

    def test_sends_text_and_document_to_configured_destination(self):
        class Session:
            def __init__(self):
                self.calls = []

            def post(inner_self, url, **kwargs):
                inner_self.calls.append((url, kwargs))
                return FakeResponse(200, {"ok": True, "result": {"message_id": len(inner_self.calls)}})

        session = Session()
        sender = reporting.TelegramSender(
            "synthetic-token", "-100123", thread_id="7", session=session
        )
        with tempfile.TemporaryDirectory() as directory:
            document = Path(directory) / "report.html"
            document.write_text("รายงาน", encoding="utf-8")
            sender.send_text(sender.destination, "สรุป")
            sender.send_document(sender.destination, document, "รายงาน HTML")
        self.assertTrue(session.calls[0][0].endswith("/sendMessage"))
        self.assertTrue(session.calls[1][0].endswith("/sendDocument"))
        self.assertEqual(session.calls[0][1]["data"]["message_thread_id"], "7")

    def test_http_rejection_is_a_definitive_failure(self):
        class Session:
            def post(self, url, **kwargs):
                return FakeResponse(400, {"ok": False})

        sender = reporting.TelegramSender("synthetic-token", "123", session=Session())
        with self.assertRaises(reporting.DefinitiveDeliveryError):
            sender.send_text(sender.destination, "สรุป")


class DeliveryLedgerLeaseTests(unittest.TestCase):
    def test_expired_unattempted_lease_is_reclaimed_but_attempted_item_is_not(self):
        with tempfile.TemporaryDirectory() as directory:
            ticks = [100.0]
            ledger = reporting.DeliveryLedger(
                Path(directory) / "ledger.sqlite3",
                lease_seconds=10,
                clock=lambda: ticks[0],
            )
            key = ledger.ensure("daily", "2026-09-03", "telegram:1", "telegram_text", 0)
            first = ledger.claim(key)
            self.assertIsNotNone(first)
            ticks[0] = 111.0
            second = ledger.claim(key)
            self.assertIsNotNone(second)
            ledger.mark_external_attempt(second)
            ticks[0] = 122.0
            self.assertIsNone(ledger.claim(key))

    def test_delivered_item_is_never_reclaimed(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = reporting.DeliveryLedger(Path(directory) / "ledger.sqlite3")
            key = ledger.ensure("monthly", "2026-09", "telegram:1", "pdf_attachment", 0)
            claim = ledger.claim(key)
            ledger.mark_external_attempt(claim)
            ledger.mark_delivered(claim, "message-1")
            self.assertIsNone(ledger.claim(key))


class ReportRunnerDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger_path = Path(self.temp.name) / "delivery.sqlite3"
        self.sender = FakeSender()
        session = ReadOnlySheetsSession(reporting)
        self.reader = reporting.ReportingSheetsReader("sheet-1", lambda: "token", session=session)
        self.artifacts = FakeArtifacts(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def runner(self, *, telegram_limit=4096):
        return reporting.ReportRunner(
            self.reader,
            self.sender,
            reporting.DeliveryLedger(self.ledger_path, lease_seconds=30),
            self.artifacts,
            destination="telegram:synthetic-chat",
            telegram_limit=telegram_limit,
        )

    def test_late_sunday_month_end_issues_two_revisions_only_once(self):
        rows = self.reader._session.transactions
        slip = rows.pop()
        close = datetime.fromisoformat("2027-01-31T21:20+07:00")
        check = datetime.fromisoformat("2027-02-01T00:10+07:00")
        for kind in ("daily", "weekly", "monthly"):
            self.runner().run(kind, close)
        slip[2], slip[17] = "2027-01-31", "2027-01-31T21:35+07:00"
        rows.append(slip)
        before = len(self.sender.sent)
        with self.assertRaises(reporting.ScheduleGateError):
            self.runner().run("reconcile", check.replace(minute=9))
        self.assertEqual(self.runner().run("reconcile", check).delivered, 6)
        changes = self.sender.sent[before:]
        self.assertEqual([m[2] for m in changes if m[0]=="document"], [".html", ".pdf"] * 2)
        for text in [m[2] for m in changes if m[0]=="text"]:
            self.assertIn("ฉบับปรับปรุง 1", text)
            self.assertIn("500.00", text)
        self.assertEqual(self.runner().run("reconcile", check).delivered, 0)
        self.assertEqual(self.runner().run("daily", check.replace(hour=21)).delivered, 1)
        self.assertIn("ยืนยันย้อนหลัง", self.sender.sent[-1][2])
        rows[1][9] = "500.00"
        self.reader._session.projects.append(["p3","Unused","customer","active","","",""])
        self.assertEqual(self.runner().run("reconcile", check.replace(day=4)).delivered, 0)
        rows[1][5:7] = ["p2", "โกดัง"]
        self.assertEqual(self.runner().run("reconcile", check.replace(month=4)).delivered, 6)
        self.assertIn("ฉบับปรับปรุง 2", self.sender.sent[-3][2])
        rows[1][15] = "deleted"
        self.assertEqual(self.runner().run("reconcile", check.replace(month=5)).delivered, 6)
        self.assertIn("ฉบับปรับปรุง 3", self.sender.sent[-3][2])
        self.assertNotIn("500.00", self.sender.sent[-3][2])

    def test_previous_year_manual_history_is_separate_and_read_only(self):
        now = datetime.fromisoformat("2027-01-01T00:20+07:00")
        for code in ("m:2026-09", "w:2026-09-06"):
            self.assertEqual(self.runner().run_history(now, code, code).delivered, 3)
            self.assertIn("500.00", self.sender.sent[-3][2])
            self.assertEqual(self.runner().run_history(now, code, code).delivered, 0)
        for code in ("m:2027-01", "w:2027-01-03", "m:2026-13", "w:2026-09-05", "m:../file"):
            with self.assertRaises(ValueError):
                self.runner().run_history(now, code, "test")
        self.assertEqual(self.runner().run("reconcile", now).delivered, 0)
        self.assertEqual(len(self.sender.sent), 6)

    def test_interrupted_revision_reuses_frozen_totals_then_issues_next_change(self):
        row = self.reader._session.transactions[1]
        row[2] = "2026-09-03"
        self.runner().run("monthly", datetime.fromisoformat("2026-09-30T21:20+07:00"))
        now = datetime.fromisoformat("2026-10-01T00:10+07:00")
        row[9] = "600.01"
        send = self.sender.send_document

        def reject(*args):
            self.sender.send_document = send
            raise reporting.DefinitiveDeliveryError("rejected")

        self.sender.send_document = reject
        with self.assertRaises(reporting.DefinitiveDeliveryError):
            self.runner().run("reconcile", now)
        self.assertIn("600.01", self.sender.sent[-1][2])
        row[9] = "700.02"
        rendered = []
        build = self.artifacts.build_html

        def capture(report):
            rendered.append(str(report.income))
            return build(report)

        self.artifacts.build_html = capture
        self.assertEqual(self.runner().run("reconcile", now).delivered, 5)
        self.assertEqual(rendered, ["600.01", "700.02"])
        self.assertEqual(self.runner().run("reconcile", now).delivered, 0)
        self.assertEqual(len([m for m in self.sender.sent if m[0]=="text"]), 3)

    def test_ambiguous_revision_is_blocked_without_blocking_other_period(self):
        row = self.reader._session.transactions[1]
        row[2] = "2027-01-31"
        for kind in ("monthly", "weekly"):
            self.runner().run(kind, datetime.fromisoformat("2027-01-31T21:20+07:00"))
        row[9] = 501
        self.sender.ambiguous_once = True
        now = datetime.fromisoformat("2027-02-01T00:10+07:00")
        for _ in range(2):
            with self.assertRaises(reporting.AmbiguousDeliveryError):
                self.runner().run("reconcile", now)
            self.assertEqual(len(self.sender.sent), 5 + 1 + 3)

    @staticmethod
    def record_legacy(ledger, kind, key, artifacts, dest="telegram:synthetic-chat"):
        for artifact in artifacts:
            slot = ledger.ensure(kind, key, dest, artifact, 0)
            claim = ledger.claim(slot)
            ledger.mark_external_attempt(claim)
            ledger.mark_delivered(claim, "ok")

    def test_legacy_confirmation_during_pdf_and_same_day_rerun(self):
        before = datetime.fromisoformat("2026-09-30T21:20+07:00")
        ledger = reporting.DeliveryLedger(self.ledger_path, clock=before.timestamp)
        self.record_legacy(ledger, "monthly", "2026-09", ("telegram_text",))
        with self.assertRaises(reporting.ReportingError):
            self.runner().run("monthly", before)
        later = before.replace(minute=22)
        ledger = reporting.DeliveryLedger(self.ledger_path, clock=later.timestamp)
        self.record_legacy(ledger, "monthly", "2026-09", ("html_attachment", "pdf_attachment"))
        self.reader._session.transactions[1][17] = "2026-09-30T21:21+07:00"
        self.assertEqual(self.runner().run("monthly", later).skipped, 3)
        self.assertFalse(self.sender.sent)
        check = datetime.fromisoformat("2026-10-01T00:10+07:00")
        self.assertEqual(self.runner().run("reconcile", check).delivered, 3)
        self.assertIn("500.00", self.sender.sent[0][2])
        self.assertEqual(self.runner().run("reconcile", check).delivered, 0)

    def test_invalid_legacy_week_still_checks_month(self):
        ledger = reporting.DeliveryLedger(self.ledger_path)
        self.record_legacy(ledger, "weekly", "2026-08-31_2026-09-06",
                           ("telegram_text", "html_attachment"))
        self.runner().run("monthly", datetime.fromisoformat("2026-09-30T21:20+07:00"))
        check = datetime.fromisoformat("2026-10-01T00:10+07:00")
        row = self.reader._session.transactions[1]
        row[9] = "900.00"
        for stamp in ("invalid", "2026-09-03T12:00"):
            row[17] = stamp
            with self.assertRaisesRegex(reporting.MalformedSheetRowError, "w:2026-09-06"):
                self.runner().run("reconcile", check)
            self.assertEqual(len(self.sender.sent), 6)
            self.assertIn("900.00", self.sender.sent[3][2])

    def test_renamed_project_and_unlisted_payee_do_not_resend(self):
        session = self.reader._session
        rows = session.transactions
        for i in range(3):
            row = rows[1].copy()
            row[0], row[4] = f"out-{i}", f"recipient-{i}"
            row[7:10] = ["expense", "labor", str(300 - 100 * i)]
            rows.append(row)
        self.runner().run("monthly", datetime.fromisoformat("2026-09-30T21:20+07:00"))
        session.projects[1][1] = "Renamed"
        for row in rows[1:]:
            row[6] = "Renamed"
        rows[-1][4] = "another"
        check = datetime.fromisoformat("2026-10-01T00:10+07:00")
        self.assertEqual(self.runner().run("reconcile", check).delivered, 0)
        rows[2][4] = "new top"
        self.assertEqual(self.runner().run("reconcile", check).delivered, 3)

    def test_legacy_delivered_week_discovers_only_later_confirmations(self):
        row = self.reader._session.transactions[1]
        row[2], row[17] = "2026-09-03", "2026-09-06T21:11+07:00"
        before = datetime.fromisoformat("2026-09-06T21:10+07:00")
        ledger = reporting.DeliveryLedger(self.ledger_path, clock=before.timestamp)
        for dest in ("telegram:synthetic-chat", "telegram:other"):
            self.record_legacy(ledger, "weekly", "2026-08-31_2026-09-06",
                               ("telegram_text", "html_attachment"), dest)
        now = datetime.fromisoformat("2026-09-07T00:10+07:00")
        self.assertEqual(self.runner().run("reconcile", now).delivered, 3)
        self.assertFalse(ledger.latest_editions("telegram:other"))
        self.assertIn("500.00", self.sender.sent[0][2])
        self.assertEqual(self.runner().run("reconcile", now).delivered, 0)

    def test_two_scans_cannot_issue_duplicate_or_stale_revision(self):
        now = datetime.fromisoformat("2026-09-30T21:20+07:00")
        self.runner().run("monthly", now)
        ledger = reporting.DeliveryLedger(self.ledger_path)
        dest = "telegram:synthetic-chat"
        head = ledger.latest_editions(dest)["m:2026-09"]
        self.reader._session.transactions[1][9] = "502.01"
        report = reporting.aggregate_report("monthly", reporting.reporting_period("monthly", now),
                                            *self.reader.read())
        entry = ledger.save_edition(dest, report, 4096, head)
        self.assertEqual(entry["revision"], 1)
        self.assertIsNone(ledger.save_edition(dest, report, 4096, head))
        self.assertEqual(self.runner().run("reconcile", datetime.fromisoformat(
            "2026-10-01T00:10+07:00")).delivered, 3)
        self.assertIsNone(ledger.save_edition(dest, report, 4096, head))

    def test_history_replay_cannot_append_changed_chunks(self):
        now = datetime.fromisoformat("2027-01-01T00:20+07:00")
        self.runner().run_history(now, "m:2026-09", "first")
        self.reader._session.transactions[1][9] = "6500"
        with self.assertRaises(reporting.ReportingError):
            self.runner(telegram_limit=80).run_history(now, "m:2026-09", "first")
        self.assertEqual(len(self.sender.sent), 3)
        self.assertEqual(self.runner().run_history(now, "m:2026-09", "second").delivered, 3)
        self.assertIn("6,500.00", self.sender.sent[-3][2])

    def test_legacy_unchanged_and_incomplete_periods_do_not_send(self):
        row = self.reader._session.transactions[1]
        row[17] = "2026-09-04T12:00+07:00"
        ledger = reporting.DeliveryLedger(self.ledger_path,
            clock=datetime.fromisoformat("2026-09-30T21:20+07:00").timestamp)
        for kind, key, artifacts in [("monthly","2026-09",("telegram_text","html_attachment","pdf_attachment")),
                                     ("weekly","2026-08-31_2026-09-06",("telegram_text",))]:
            self.record_legacy(ledger, kind, key, artifacts)
        now = datetime.fromisoformat("2026-10-01T00:10+07:00")
        self.assertEqual(self.runner().run("reconcile", now).delivered, 0)
        self.assertEqual(list(ledger.latest_editions("telegram:synthetic-chat")), ["m:2026-09"])
        row[9] = "500.01"
        self.assertEqual(self.runner().run("reconcile", now).delivered, 3)
        self.assertIn("500.01", self.sender.sent[0][2])

    def test_unchanged_reordered_rows_and_month_without_week_change(self):
        rows = self.reader._session.transactions
        rows[1][2] = "2027-01-31"
        for kind in ("weekly","monthly"):
            self.runner().run(kind, datetime.fromisoformat("2027-01-31T21:20+07:00"))
        self.reader._session.projects[1:] = reversed(self.reader._session.projects[1:])
        now = datetime.fromisoformat("2027-02-01T00:10+07:00")
        self.assertEqual(self.runner().run("reconcile", now).delivered, 0)
        extra = list(rows[1])
        extra[0], extra[2], extra[7:10] = "later", "2027-01-01", ["expense", "labor", "39.10"]
        rows.append(extra)
        self.assertEqual(self.runner().run("reconcile", now).delivered, 3)
        self.assertIn("460.90", self.sender.sent[-3][2])
        extra[8] = "rent"
        self.assertEqual(self.runner().run("reconcile", now).delivered, 3)
        self.assertIn("ค่าเช่า", self.sender.sent[-3][2])

    def test_duplicate_across_months_or_invalid_status_stops_revision(self):
        rows = self.reader._session.transactions
        self.runner().run("monthly", datetime.fromisoformat("2026-09-30T21:20+07:00"))
        now = datetime.fromisoformat("2026-10-01T00:10+07:00")
        rows.append(rows[1].copy())
        rows[1][2] = "2026-08-02"
        for state in ("confirmed", "unknown"):
            rows[1][15] = state
            with self.assertRaises(reporting.MalformedSheetRowError):
                self.runner().run("reconcile", now)
            self.assertEqual(len(self.sender.sent), 3)

    def test_daily_restart_suppresses_duplicate_text_chunks(self):
        now = datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc)
        first = self.runner().run("daily", now)
        second = self.runner().run("daily", now)
        self.assertEqual(first.delivered, 1)
        self.assertEqual(second.delivered, 0)
        self.assertEqual([item[0] for item in self.sender.sent], ["text"])

    def test_late_month_end_appears_only_in_next_daily_note(self):
        row = self.reader._session.transactions[1]
        row[2], row[17] = "2026-12-31", "2026-12-31T14:05:00Z"
        for day in ("2026-12-31", "2027-01-01", "2027-01-02"):
            now = datetime.fromisoformat(day+"T21:12:00+07:00")
            self.runner().run("daily", now)
            message = self.sender.sent[-1][2]
            self.assertIn("ยอด ณ 21:00", message)
            self.assertEqual("ยืนยันย้อนหลัง" in message, day=="2027-01-01")
            self.assertNotIn("500.00", message.split("ยืนยันย้อนหลัง")[0])
            if day=="2027-01-01":
                self.assertIn("500.00", message)
                self.assertEqual(0,self.runner(telegram_limit=100).run("daily",now).delivered)
        self.assertEqual(len(self.sender.sent),3)

    def test_pre_cutoff_write_visible_only_after_freeze(self):
        day = datetime.fromisoformat("2026-12-31T21:01:00+07:00")
        row = self.reader._session.transactions.pop(1)
        self.runner().run("daily", day)
        row[2], row[17] = "2026-12-31", "2026-12-31T20:59:59+07:00"
        self.reader._session.transactions.append(row)
        self.assertEqual(self.runner().run("daily", day).delivered, 0)
        for date in ("2027-01-01", "2027-01-02"):
            self.runner().run("daily", datetime.fromisoformat(date+"T21:01:00+07:00"))
            text = self.sender.sent[-1][2]
            self.assertNotIn("500.00", text.split("ยืนยันย้อนหลัง")[0])
            self.assertEqual(text.count("500.00"), int(date == "2027-01-01"))

    def test_daily_gap_carries_late_and_missed_day_once(self):
        row = self.reader._session.transactions[1]
        row[2], row[17] = "2026-12-31", "2026-12-31T14:05:00Z"
        missed = row.copy()
        missed[0], missed[2], missed[17] = "missed", "2027-01-01", "2027-01-01T08:00:00Z"
        self.reader._session.transactions.append(missed)
        for day in ("2026-12-31", "2027-01-02", "2027-01-03"):
            self.runner().run("daily", datetime.fromisoformat(day+"T21:00:00+07:00"))
            message = self.sender.sent[-1][2]
            self.assertNotIn("500.00", message.split("ยืนยันย้อนหลัง")[0])
            self.assertEqual(message.count("500.00"), 2 if day=="2027-01-02" else 0)

    def test_partial_day_is_not_a_watermark_or_shared_across_chats(self):
        ledger = reporting.DeliveryLedger(self.ledger_path)
        ledger.freeze_daily("2026-12-15", "qa", ["one", "two"])
        for index in range(2):
            key = ledger.ensure("daily", "2026-12-15", "qa", "telegram_text", index)
            claim = ledger.claim(key)
            ledger.mark_external_attempt(claim)
            ledger.mark_delivered(claim, str(index))
            self.assertEqual(ledger.previous_daily("2026-12-16","qa") is not None, index == 1)
            self.assertIsNone(ledger.previous_daily("2026-12-16","other"))

    def test_exact_bangkok_cutoff_and_malformed_timestamp(self):
        row = self.reader._session.transactions[1]
        row[17] = "2026-09-03T21:00:00+07:00"
        self.runner().run("daily",datetime.fromisoformat("2026-09-03T21:01:00+07:00"))
        self.assertIn("500.00",self.sender.sent[-1][2])
        row[17] = "2026-09-03T21:05:00"
        with self.assertRaises(reporting.MalformedSheetRowError):
            self.runner().run("daily",datetime.fromisoformat("2026-09-04T21:00:00+07:00"))
        self.assertEqual(len(self.sender.sent),1)

    def test_weekly_sends_summary_and_html_once(self):
        now = datetime(2026, 9, 6, 14, 10, tzinfo=timezone.utc)
        self.runner().run("weekly", now)
        self.runner().run("weekly", now)
        self.assertEqual([item[0] for item in self.sender.sent], ["text", "document"])
        self.assertEqual(self.sender.sent[1][2], ".html")

    def test_monthly_sends_html_and_pdf_once(self):
        now = datetime(2028, 2, 29, 14, 20, tzinfo=timezone.utc)
        self.runner().run("monthly", now)
        self.runner().run("monthly", now)
        self.assertEqual([item[0] for item in self.sender.sent], ["text", "document", "document"])
        self.assertEqual([item[2] for item in self.sender.sent[1:]], [".html", ".pdf"])

    def test_manual_pdf_replay_is_suppressed_without_colliding_with_month_end(self):
        manual_now = datetime(2026, 9, 30, 16, 59, tzinfo=timezone.utc)
        first = self.runner().run_current_month_pdf(manual_now, "telegram-message:77")
        replay = self.runner().run_current_month_pdf(
            datetime(2026, 9, 30, 17, 1, tzinfo=timezone.utc),
            "telegram-message:77",
        )

        self.assertEqual((first.delivered, replay.delivered), (1, 0))
        self.assertEqual((first.period_key, replay.period_key), ("2026-09", "2026-10"))
        self.assertEqual([item[0] for item in self.sender.sent], ["document"])

        scheduled_now = datetime(2026, 9, 30, 14, 20, tzinfo=timezone.utc)
        scheduled = self.runner().run("monthly", scheduled_now)
        self.assertEqual(scheduled.delivered, 3)
        self.assertEqual(
            [item[0] for item in self.sender.sent],
            ["document", "text", "document", "document"],
        )

    def test_definitive_failure_returns_item_to_pending_for_retry(self):
        now = datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc)
        self.sender.fail_once = True
        with self.assertRaises(reporting.DefinitiveDeliveryError):
            self.runner().run("daily", now)
        self.runner().run("daily", now)
        self.assertEqual([item[0] for item in self.sender.sent], ["text", "text"])

    def test_ambiguous_attempt_is_not_replayed_after_restart(self):
        now = datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc)
        self.sender.ambiguous_once = True
        with self.assertRaises(reporting.AmbiguousDeliveryError):
            self.runner().run("daily", now)
        result = self.runner().run("daily", now)
        self.assertEqual(result.delivered, 0)
        self.assertEqual(len(self.sender.sent), 1)

    def test_each_text_chunk_has_its_own_durable_identity(self):
        now = datetime(2026, 9, 3, 14, 0, tzinfo=timezone.utc)
        first = self.runner(telegram_limit=100).run("daily", now)
        second = self.runner(telegram_limit=100).run("daily", now)
        text_calls = [item for item in self.sender.sent if item[0] == "text"]
        self.assertGreater(first.delivered, 1)
        self.assertEqual(second.delivered, 0)
        self.assertEqual(len(text_calls), first.delivered)


if __name__ == "__main__":
    unittest.main()
