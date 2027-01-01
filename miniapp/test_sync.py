"""No network or live records."""
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from miniapp.sync_staging import summarize, sync, add_jobs, _collect, _export
from types import SimpleNamespace


class Reporting:
    _amount = Decimal
    _transaction_date = date.fromisoformat


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.projects = [dict(project_id=n+'-a', company_id=n, company_name=n, job_name='A')
                         for n in ('PILOT-01', 'PILOT-02')]
        self.ids = {'private-identifier': ('PILOT-01','PILOT-01-a','2026-12-16','expense','materials',100)}
        self.row = dict(project_id='PILOT-01-a', company_id='PILOT-01', project='A', transaction_id='private-identifier',
                        reference_no='private-ref', status='confirmed', date='2026-12-16',
                        amount='1.00', type='expense', category='materials', payer='private-payer',
                        payee='private-payee', slip_url='private-link', note='private-note')

    def test_recording_day_is_confirmation_in_bangkok_only(self):
        for value, day in (("2026-12-31T16:59:59Z", "2026-12-31"),
                           ("2026-12-31T17:00:00.111111+00:00", "2027-01-01"),
                           ("2027-01-01T00:00:00+07:00", "2027-01-01"),
                           ("2027-01-01T00:00:00", None), ("invalid", None), ("", None)):
            with self.subTest(value=value):
                row = dict(self.row, confirmed_at=value, created_at="2026-12-17T00:00:00Z")
                result = summarize(self.projects, [row], self.ids, Reporting)["rows"][0]
                self.assertEqual(result["recordedDate"], day)
                self.assertEqual(result["date"], self.row["date"])
                self.assertNotIn("confirmed_at", result)
                self.assertNotIn("created_at", result)
                self.assertNotIn("private", json.dumps(result))

    def test_recent_five_keep_latest_confirmation_without_exposing_times(self):
        stamps = ["07:00:00+07:00", "00:03:00Z", "00:02:00Z", "00:04:00Z",
                  "00:05:00Z", "00:05:00Z"]
        source = [dict(self.row, transaction_id=str(i), amount=str(i+1),
                       confirmed_at="2027-01-01T"+stamp) for i, stamp in enumerate(stamps)]
        expected = {str(i): self.ids["private-identifier"][:-1] + ((i+1)*100,) for i in range(6)}
        rows = summarize(self.projects, source, expected, Reporting)["rows"]
        self.assertEqual([r["amount"] for r in rows[:5]], [600, 500, 400, 200, 300])
        self.assertEqual(sum(r["amount"] for r in rows), 2100)
        self.assertNotIn("T00:", json.dumps(rows))

    def test_scoped_read(self):
        result = summarize(self.projects, [self.row, dict(self.row, status='deleted')], self.ids, Reporting)
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual([100], [item['amount'] for item in result['rows']])

    def test_empty_second_book_rejects_foreign_projects_and_receipts(self):
        project = dict(project_id="TRM-a", company_id="TRM", company_name="Beta", job_name="General")
        second = dict(live=True, company="TRM")
        result = summarize([project], [], {}, Reporting, **second)
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["companies"], {"TRM": "Beta"})
        for foreign in (dict(project, company_id="TSK"), dict(project, project_id="TSK-a")):
            with self.assertRaises(ValueError):
                summarize([foreign], [], {}, Reporting, **second)
        with self.assertRaises(ValueError):
            summarize([project], [self.row], self.ids, Reporting, **second)

    def test_live_view_rejects_pilot_books_and_mixed_snapshots(self):
        projects = [dict(project_id="TSK-a", company_id="TSK", company_name="Alpha", job_name="A")]
        row = dict(self.row, project_id="TSK-a", company_id="TSK")
        ids = {"private-identifier": ("TSK", "TSK-a","2026-12-16","expense","materials",100)}
        self.assertEqual(summarize(projects, [row], ids, Reporting, live=True)["scope"], "live-v1")
        for rejected in (self.projects, projects + self.projects):
            with self.assertRaises(ValueError):
                summarize(rejected, [row], ids, Reporting, live=True)
        with self.assertRaises(ValueError):
            summarize(projects, [row], ids, Reporting)

    def test_confirmed_ids_must_match_in_both_directions(self):
        extra = dict(self.row, transaction_id='missing', amount='2500.00')
        owned = dict(self.ids, missing=('PILOT-01','PILOT-01-a','2026-12-16','expense','materials',250000))
        for rows, ids in (([self.row], owned),
                          ([self.row, dict(extra, status='deleted')], owned),
                          ([self.row, extra], self.ids),
                          ([extra], self.ids)):
            with self.subTest(count=len(rows), ids=len(ids)), self.assertRaises(ValueError):
                summarize(self.projects, rows, ids, Reporting)
        self.assertEqual(250000, summarize(self.projects, [self.row, extra], owned, Reporting)['rows'][1]['amount'])

    def test_job_snapshot_restricts_delete_and_hides_private_fields(self):
        result = summarize(self.projects, [self.row], self.ids, Reporting)
        schema = SimpleNamespace(SUMMARY=("id",), STATES={"active"}, cents=lambda v:int(Decimal(v)*100))
        class Reader:
            def _get(self, data_range):
                return [['id'], [self.spreadsheet_id+'-a','A','active','2500.25','private']]
        settings = dict(books={co:dict(sheet=co) for co in result['companies']})
        add_jobs(result, Reader(), settings, {'PILOT-01-a'}, schema)
        self.assertFalse(result['jobs']['PILOT-01-a']['canDelete'])
        self.assertTrue(result['jobs']['PILOT-02-a']['canDelete'])
        self.assertEqual(result['jobs']['PILOT-02-a']['value'], 250025)
        self.assertNotIn('private', json.dumps(result))

    def test_sqlite_confirmed_expense_missing_from_sheet_and_inverse(self):
        entries = []
        reader = SimpleNamespace(read=lambda: (self.projects, entries))
        query = SimpleNamespace(build_reader=lambda: reader, _reporting_module=lambda: Reporting)
        with tempfile.TemporaryDirectory() as folder, patch('sys.path', list(sys.path)), \
                patch.dict('sys.modules', query_accounting=query, project_jobs=SimpleNamespace()), \
                patch('miniapp.sync_staging.add_jobs') as jobs:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"plugins/accounting-slip-bridge"))
            path = Path(folder) / 'synthetic.db'
            db = sqlite3.connect(path)
            try:
                db.execute("""CREATE TABLE transaction_state (transaction_id,company_id,project_id,
                           telegram_user_id,chat_id,current_state,ocr_fields_json,transaction_type,category)""")
                db.execute("""INSERT INTO transaction_state VALUES
                           ('private-identifier','PILOT-01','PILOT-01-a','qa','qa','confirmed',
                           '{"amount":2500,"date":"2026-12-16"}','expense','materials')""")
                db.commit()
                with self.assertRaises(ValueError):
                    _collect({}, path, 'qa')
                jobs.assert_not_called()
                entries.append(dict(self.row, amount='2500.00'))
                self.assertEqual(_collect({}, path, 'qa')['rows'][0]['amount'], 250000)
                for field, changed in (("amount","2499.99"),("amount","2500.001"),("date","2026-12-15"),
                                       ("type","income"),("category","labor")):
                    with self.subTest(field=field), patch.dict(entries[0], {field:changed}), self.assertRaises(ValueError):
                        _collect({},path,'qa')
                db.execute("UPDATE transaction_state SET current_state='waiting_review'")
                db.commit()
                with self.assertRaises(ValueError):
                    _collect({}, path, 'qa')
                jobs.assert_called_once()
            finally:
                db.close()

    def test_mismatch_publishes_only_a_stale_notice(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            state = root / "state"
            state.mkdir()
            (state/"transactions.db").touch()
            (state/"mini-dashboard-signing.key").touch()
            for live, scope in ((True,"live-stale-v1"),(False,"pilot-stale-v1")):
                with patch.dict("os.environ", LEKZA_TRANSACTION_STATE_DB=str(state/"transactions.db")), \
                     patch("miniapp.sync_staging._collect", side_effect=ValueError("mismatch")), \
                     patch("miniapp.sync_staging._publish") as publish, self.assertRaises(ValueError):
                    _export({}, root, "qa", live=live)
                publish.assert_called_once()
                notice = publish.call_args.args[0]
                self.assertEqual(set(notice), {"scope","stamp"})
                self.assertEqual(notice["scope"],scope)

    def test_wrong_owner_duplicate_or_bad_amount(self):
        for rows, ids in (([self.row], {}), ([self.row, self.row], self.ids),
                          ([dict(self.row, company_id='PILOT-02')], self.ids),
                          ([dict(self.row, amount='1.011')], self.ids)):
            with self.assertRaises(ValueError):
                summarize(self.projects, rows, ids, Reporting)

    @patch.dict('os.environ', {'LEKZA_RUNTIME_ENV': 'production'}, clear=True)
    def test_production_rejected(self):
        with self.assertRaises(ValueError):
            sync()
