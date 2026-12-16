"""No network or live records."""
from datetime import date
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

from miniapp.sync_staging import summarize, sync, add_jobs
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
