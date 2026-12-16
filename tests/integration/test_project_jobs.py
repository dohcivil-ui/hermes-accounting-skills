"""Isolated project lifecycle and monetary calculations, without live requests."""
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from .test_company_pilot import load, routes, google, BOOKS

jobs = load('project_jobs')
CO = 'PILOT-01'
PID = routes.project_id(CO, 'Site A')


class ProjectTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / 'mock.db'
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE transaction_state (project_id TEXT, current_state TEXT)")
        self.item = dict(id=PID, name="Site A", value=10000000, customer="", index=1,
                         rev=1, closed="", state="active")
        self.rows = [dict(project_id=PID, status="confirmed", amount=a, type=t)
                     for a,t in (("60000.00","income"),("70000","expense"))]
        self.s = jobs.Jobs(routes, google, dict(books=BOOKS, owner="actor"), Mock(), self.path, Mock())
        self.s.read = Mock(side_effect=lambda co: ({PID: self.item}, self.rows, {}))
        self.s.write = Mock()
        lock = patch.object(routes, 'serialize_writes', return_value=nullcontext())
        lock.start()
        self.addCleanup(lock.stop)

    def test_contract_cash_and_remaining(self):
        other = dict(self.rows[0], project_id=routes.project_id('PILOT-02', 'Site A'))
        totals = jobs.calculate(self.item, self.rows + [other, dict(other, project_id=PID, status="cancelled")])
        self.assertEqual(totals, dict(income=6000000, expense=7000000, net=-1000000, count=2,
                         cash_margin=-16.67, result=3000000, margin=30, remaining=4000000))
        self.assertEqual(jobs.summary_row(self.item, self.rows)[3:12],
                         [100000,60000,70000,-10000,-16.67,30000,30,40000,2])

    def test_loss_zero_cash_and_overpaid(self):
        x = jobs.calculate(dict(self.item,value=5000000), self.rows)
        self.assertEqual((x['margin'], x['result'], x['remaining']), (-40,-2000000,-1000000))
        x = jobs.calculate(dict(self.item,value=None), [])
        self.assertIsNone(x['cash_margin'])
        self.assertIsNone(x['margin'])
        self.assertIsNone(x['result'])
        self.assertEqual(jobs.cents("1,234.01"), 123401)
        for bad in ('1,2', '1.001', '-50', '0', 'NaN', '1e3', '10000000000'):
            with self.assertRaises(jobs.Reject):
                jobs.cents(bad)

    def test_transitions_and_required_value(self):
        for item, action, history, pending in ((dict(self.item,value=None),'close',False,False),
            (self.item,'close',True,True),(self.item,'delete',True,False),
            (dict(self.item,name='ส่วนกลาง'),'close',False,False)):
            with self.assertRaises(jobs.Reject):
                jobs.plan(item,action,'',history,pending,'stamp')
        item = self.item
        for action,state in [('close','closed'),('archive','archived'),('restore','closed'),('reopen','active')]:
            item = jobs.plan(item,action,'',True,False,'stamp')
            self.assertEqual(item['state'], state)
            self.assertEqual(item['closed'], '' if state == 'active' else 'stamp')
        self.assertIsNone(jobs.plan(item,'delete','',False,False,'stamp'))

    def preview(self, command):
        result = self.s.command(command, 'actor')
        self.s.write.assert_not_called()
        return result['buttons'][0]['callback_data']

    def test_value_actor_replay(self):
        payload = self.preview('/start job_value_'+PID+'_12345001')
        with self.assertRaises(jobs.Reject):
            self.s.confirm(payload, 'another')
        self.s.confirm(payload, 'actor')
        self.assertEqual(self.s.write.call_args.args[6]['value'], 12345001)
        with self.assertRaises(jobs.Reject):
            self.s.confirm(payload, 'actor')
        self.s.write.assert_called_once()
        self.s.publish.assert_called_once()

    def test_stale_or_cancelled(self):
        payload = self.preview('/job close '+PID)
        self.rows[0]['amount'] = '1.50'
        with self.assertRaises(jobs.Reject):
            self.s.confirm(payload,'actor')
        payload = self.preview('/job close '+PID)
        self.s.confirm(payload.replace(':yes:',':no:'),'actor')
        with self.assertRaises(jobs.Reject):
            self.s.confirm(payload,'actor')
        self.s.write.assert_not_called()

    def test_deleted_slip_history_blocks_delete(self):
        self.rows.clear()
        payload = self.preview('/job delete '+PID)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO transaction_state VALUES (?, 'cancelled')", (PID,))
        with self.assertRaises(jobs.Reject):
            self.s.confirm(payload, 'actor')
        self.s.write.assert_not_called()

    def test_batch_separates_project_and_summary(self):
        service = jobs.Jobs(routes, google, self.s.settings, Mock(), self.path, Mock())
        sheet = Mock(API='test', spreadsheet_id='mock', _cell=google.GoogleSheetsAdapter._cell)
        sheet._request.return_value.status_code = 200
        service.sheet = lambda co: sheet
        new = jobs.plan(self.item, 'close','',True,False,'stamp')
        service.write(CO,{PID:new},self.rows,{'Projects':1,'Transactions':2},'close',self.item,new,'test')
        actions = sheet._request.call_args.kwargs['json']['requests']
        self.assertEqual([a['addSheet']['properties']['title'] for a in actions if 'addSheet' in a],
                         ['Project_Summary','Project_Audit'])
        self.assertNotIn("'sheetId': 2,", str(actions))
        self.assertIn('closed',str(actions))

    def test_create_and_expired_confirmation(self):
        payload = self.preview('/job create PILOT-01 New Site')
        with patch.object(jobs.time, 'time', return_value=0), self.assertRaises(jobs.Reject):
            self.s.confirm(payload, 'actor')
        self.s.write.assert_not_called()
