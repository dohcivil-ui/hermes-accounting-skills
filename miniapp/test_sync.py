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

from miniapp.sync_staging import summarize, sync, add_jobs, _collect
from types import SimpleNamespace


class Reporting:
    _amount = Decimal
    _transaction_date = date.fromisoformat


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.projects = [dict(project_id=n+'-a', company_id=n, company_name=n, job_name='A')
                         for n in ('PILOT-01', 'PILOT-02')]
        self.ids = {'private-identifier': ('PILOT-01','PILOT-01-a')}
        self.row = dict(project_id='PILOT-01-a', company_id='PILOT-01', project='A', transaction_id='private-identifier',
                        reference_no='private-ref', status='confirmed', date='2026-12-16',
                        amount='1.00', type='expense', category='materials', payer='private-payer',
                        payee='private-payee', slip_url='private-link', note='private-note')

    def test_scoped_read(self):
        result = summarize(self.projects, [self.row, dict(self.row, status='deleted')], self.ids, Reporting)
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual([100], [item['amount'] for item in result['rows']])

    def test_live_view_rejects_pilot_books_and_mixed_snapshots(self):
        projects = [dict(project_id="TSK-a", company_id="TSK", company_name="Alpha", job_name="A")]
        row = dict(self.row, project_id="TSK-a", company_id="TSK")
        ids = {"private-identifier": ("TSK", "TSK-a")}
        self.assertEqual(summarize(projects, [row], ids, Reporting, live=True)["scope"], "live-v1")
        for rejected in (self.projects, projects + self.projects):
            with self.assertRaises(ValueError):
                summarize(rejected, [row], ids, Reporting, live=True)
        with self.assertRaises(ValueError):
            summarize(projects, [row], ids, Reporting)

    def test_confirmed_ids_must_match_in_both_directions(self):
        extra = dict(self.row, transaction_id='missing', amount='2500.00')
        owned = dict(self.ids, missing=('PILOT-01','PILOT-01-a'))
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
            path = Path(folder) / 'synthetic.db'
            db = sqlite3.connect(path)
            try:
                db.execute("""CREATE TABLE transaction_state (transaction_id,company_id,project_id,
                           telegram_user_id,chat_id,current_state,amount)""")
                db.execute("""INSERT INTO transaction_state VALUES
                           ('private-identifier','PILOT-01','PILOT-01-a','qa','qa','confirmed',2500)""")
                db.commit()
                with self.assertRaises(ValueError):
                    _collect({}, path, 'qa')
                jobs.assert_not_called()
                entries.append(dict(self.row, amount='2500.00'))
                self.assertEqual(_collect({}, path, 'qa')['rows'][0]['amount'], 250000)
                db.execute("UPDATE transaction_state SET current_state='waiting_review'")
                db.commit()
                with self.assertRaises(ValueError):
                    _collect({}, path, 'qa')
                jobs.assert_called_once()
            finally:
                db.close()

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
