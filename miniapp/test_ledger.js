const {test}=require('node:test')
const assert=require('node:assert/strict')
const L=require('./web/ledger')
const r={id:'one',ref:'A-1',date:'2026-12-16',project:'PILOT-01',payer:'a',payee:'b',category:'วัสดุ',amount:100,type:'expense',confirmed:false}
test('draft, confirmation, duplicate prevention and history',()=>{
  const draft=L.save([],r,'demo')
  assert.equal(L.totals(draft).count,0)
  const rows=L.save(draft,{...r,confirmed:true},'review')
  assert.deepEqual(L.totals(rows),{count:1,income:0,expense:100,net:-100})
  assert.throws(()=>L.save(rows,{...r,id:'two',ref:' a-1 '},'demo'),/ซ้ำ/)
  assert.throws(()=>L.save(rows,rows[0],'demo'),/ไม่มีข้อมูล/)
  const changed=L.save(rows,{...rows[0],amount:110},'edit')
  assert.equal(changed[0].history.length,3)
  assert.deepEqual(changed[0].history[0].changes,[['amount',100,110]])
  assert.equal(changed[0].history[0].actor,'edit')
  assert.equal(L.totals(changed).net,-110)
})
test('money and dates',()=>{
  for(const v of ['0','-1','1.123','1e2','1,1',''])assert.throws(()=>L.money(v))
  assert.equal(L.money('1,200.05'),120005)
  assert.throws(()=>L.save([],{...r,date:'2026-02-29'},'demo'))
  const rows=[r,{...r,date:'2026-12-13'},{...r,date:'2026-12-14'},{...r,date:'2026-11-30'}]
  for(const [period,count] of [['today',1],['week',3],['month',3]])assert.equal(L.range(rows,period,r.date).length,count)
  assert.equal(L.range(['09','10'].map(d=>({...r,date:'2026-12-'+d})),'week',r.date)[0].date,'2026-12-10')
})
test('strict frozen import and omitted sensitive columns',()=>{
  const head=L.columns.join(',')+'\r\n'
  const line='id,A,2026-12-16,a,b,PILOT-01,project,income,cat,1.01,"ทดสอบ,\nสองบรรทัด",,demo,private,hidden,confirmed,,\n'
  const rows=L.csv('\uFEFF'+head+line+line.replace('confirmed','deleted'))
  assert.equal(L.totals(rows).net,101)
  assert.doesNotMatch(JSON.stringify(rows),/private|hidden/)
  assert.throws(()=>L.csv(head+line+line))
  assert.throws(()=>L.csv(head.replace('amount','total')+line))
})
