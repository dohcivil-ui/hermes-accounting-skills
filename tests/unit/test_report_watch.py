"""Synthetic tests only. No connection to Google, Telegram or a live book."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "skills/accounting/scheduled-project-report/scripts"))
import report_watch as watch
sys.path.pop(0)
sr = watch.sr


class ReportWatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = datetime(2027, 2, 1, 0, 17, tzinfo=sr.BANGKOK)
        self.sender = Mock(destination="telegram:123")
        self.sender.send_text.return_value = "123"
        self.path = self.root / "watch.db"
        self.report = self.root / "reports.db"
        self.ledger = sr.DeliveryLedger(self.report)
        self.jobs = []
        self.reader = Mock()
        self.rows = [dict(transaction_id="a", status="confirmed", date="2027-01-31",
                          company_id="TSK", project_id="TSK-a", project="test",
                          confirmed_at="2027-01-31T12:00:00+07:00",
                          type="expense", category="labor", payee="test", amount="2500.50")]
        self.reader.read.return_value = ([dict(project_id="TSK-a", project_name="test")], self.rows)
        with closing(sqlite3.connect(self.root / "executions.db")) as db:
            db.execute("CREATE TABLE executions(job_id,source,status,started_at,finished_at,scheduled_instant)")
            for kind, stamp, period in watch.due(self.now):
                utc = stamp.astimezone(timezone.utc)
                finish = utc.replace(second=30)
                self.jobs.append(dict(id=kind, script=f"lekza_tsk_{kind}.py", enabled=True,
                                      last_run_at=finish.isoformat(), last_status="ok", no_agent=True,
                                      deliver="local", timezone="Asia/Bangkok",
                                      schedule=dict(expr=watch.SCHEDULE[kind])))
                db.execute("INSERT INTO executions VALUES (?,?,?,?,?,?)",
                           (kind, "builtin", "completed", utc.isoformat(), finish.isoformat(), utc.isoformat()))
                out = self.root / "output" / kind
                out.mkdir(parents=True)
                calls = Mock()
                self.ledger._clock = lambda: utc.timestamp() + 1
                calls.send_text.side_effect = calls.send_document.side_effect = self.message
                runner = sr.ReportRunner(self.reader, calls, self.ledger, Mock(), destination=self.sender.destination)
                result = runner.run(kind, stamp)
                (out / utc.strftime("%Y-%m-%d_%H-%M-30.md")).write_text(json.dumps(
                    dict(status="complete", report_type=kind, period=period, delivered=result.delivered)))
            db.commit()
        self.save_jobs()

    def message(self, *args):
        self.seq = getattr(self, "seq", 0) + 1
        return str(self.seq)

    def save_jobs(self):
        (self.root / "jobs.json").write_text(json.dumps(dict(jobs=self.jobs)))

    def check(self):
        return watch.summary(self.now, self.root, self.report, self.sender,
                             lambda now, heads: watch.account_summary(self.reader, now, heads))

    def mutate(self, sql, database=None):
        with closing(sqlite3.connect(database or self.report)) as db:
            db.execute(sql)
            db.commit()

    def test_sunday_month_end(self):
        before = self.report.read_bytes()
        text, ok = self.check()
        self.assertTrue(ok, text)
        self.assertIn("4 งาน", text)
        self.assertIn("-2,500.50", text)
        self.assertEqual(before, self.report.read_bytes())

    def test_ordinary_day(self):
        stamp = self.now.replace(day=2)
        self.assertEqual([k for k, *_ in watch.due(stamp)], ["reconcile", "daily"])

    def test_direct_or_duplicate_is_not_a_scheduled_success(self):
        path = self.root / "executions.db"
        self.mutate("UPDATE executions SET source='direct' WHERE job_id='reconcile'", path)
        self.assertFalse(self.check()[1])
        self.mutate("UPDATE executions SET source='builtin'", path)
        self.mutate("INSERT INTO executions SELECT * FROM executions", path)
        self.assertFalse(self.check()[1])

    def test_missing_output_and_duplicate_schedule(self):
        self.jobs.append(self.jobs[0])
        self.save_jobs()
        self.assertFalse(self.check()[1])
        self.jobs.pop()
        self.save_jobs()
        next((self.root / "output/reconcile").glob("*.md")).write_text("{}")
        self.assertFalse(self.check()[1])

    def test_pending_extra_or_missing_part_fails(self):
        self.mutate("UPDATE report_deliveries SET state='delivering' WHERE artifact_type='pdf_attachment'")
        self.assertFalse(self.check()[1])
        self.mutate("DELETE FROM report_deliveries WHERE artifact_type='pdf_attachment'")
        self.assertFalse(self.check()[1])

    def test_duplicate_message_id(self):
        self.mutate("UPDATE report_deliveries SET external_id='9'")
        self.assertFalse(self.check()[1])

    def test_late_confirmation_revises_both_periods_once(self):
        self.rows.append(dict(self.rows[0], transaction_id="late", amount="1.25",
                              confirmed_at="2027-01-31T21:25:00+07:00"))
        stamp = self.now.replace(minute=10)
        self.ledger._clock = lambda: stamp.timestamp() + 5
        calls = Mock()
        calls.send_text.side_effect = calls.send_document.side_effect = self.message
        runner = sr.ReportRunner(self.reader, calls, self.ledger, Mock(), destination=self.sender.destination)
        self.assertEqual(runner.run("reconcile", stamp).delivered, 6)
        self.assertEqual(runner.run("reconcile", stamp).delivered, 0)
        self.assertFalse(self.check()[1])  # stale cron output
        out = next((self.root / "output/reconcile").glob("*.md"))
        result = json.loads(out.read_text())
        result["delivered"] = 6
        out.write_text(json.dumps(result))
        text, passed = self.check()
        self.assertTrue(passed, text)
        self.assertIn("2,501.75", text)

    def test_history_requests_are_distinct_from_automatic_reports(self):
        calls = Mock()
        calls.send_text.side_effect = calls.send_document.side_effect = self.message
        runner = sr.ReportRunner(self.reader, calls, self.ledger, Mock(), destination=self.sender.destination)
        for identity in ("manual1", "manual2"):
            self.assertEqual(runner.run_history(self.now, "m:2027-01", identity).delivered, 3)
            self.assertEqual(runner.run_history(self.now, "m:2027-01", identity).delivered, 0)
        self.assertTrue(self.check()[1])

    def test_changed_total(self):
        self.rows[0]["amount"] = "500.00"
        self.assertFalse(self.check()[1])

    def test_google_error_is_redacted(self):
        self.reader.read.side_effect = ValueError("private details")
        text, passed = self.check()
        self.assertFalse(passed)
        self.assertNotIn("private", text)
        self.assertNotIn("2,500", text)

    def test_wrong_company_fails(self):
        self.rows[0]["company_id"] = "TRM"
        self.assertFalse(self.check()[1])

    def test_replay_after_restart(self):
        self.assertTrue(watch.notify(self.path, self.sender, "one", "hello"))
        self.assertFalse(watch.notify(self.path, self.sender, "one", "hello"))
        self.sender.send_text.assert_called_once()
        self.assertTrue(watch.notify(self.path, self.sender, "two", "hello"))

    def test_unknown_send_is_not_repeated(self):
        self.sender.send_text.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            watch.notify(self.path, self.sender, "one", "hello")
        with self.assertRaises(ValueError):
            watch.notify(self.path, self.sender, "one", "hello")
        self.sender.send_text.assert_called_once()

    def test_wrong_binding_blocks_sender(self):
        with patch.dict(sys.modules, {"company_pilot": Mock()}), \
                patch.dict(watch.os.environ, LEKZA_LIVE_COMPANY="TRM"), \
                patch.object(watch.os, "umask"), patch.object(sr, "TelegramSender") as send:
            with self.assertRaises(ValueError):
                watch.main([])
            send.assert_not_called()
