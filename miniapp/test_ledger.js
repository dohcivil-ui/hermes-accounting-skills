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
test('six periods, Bangkok year boundary, leap day and unknown confirmation',()=>{
  const end='2027-01-01'
  const rows=['2026-12-01','2026-12-25','2026-12-26','2026-12-31','2027-01-01','2027-01-02'].map((date,i)=>
    Object.freeze({...r,id:String(i),date,confirmed:true,recordedDate:i===3?end:i===0?null:date}))
  for(const [period,slips,recorded] of [['today','4','34'],['week','234','234'],['month','4','34'],
    ['previous','0123','12'],['custom','0123','12'],['all','012345','012345']]){
    for(const [basis,expected] of [['date',slips],['recordedDate',recorded]]){
      const result=L.range(rows,period,end,basis,'2026-12')
      assert.equal(result.map(r=>r.id).join(''),expected)
      assert.equal(L.totals(result).expense,expected.length*100)
    }
  }
  assert.deepEqual(L.bounds('previous','2028-03-01'),['2028-02-01','2028-02-29'])
  assert.deepEqual(L.bounds('custom',end,'2027-02'),['2027-02-01','2027-02-28'])
  assert.throws(()=>L.bounds('custom',end,'2027-13'))
  assert.equal(rows[3].date,'2026-12-31')
})
test('first confirmation survives edits, and imports only use timezone-aware confirmed_at',()=>{
  const [draft]=L.save([],r,'demo')
  assert.equal(draft.recordedDate,null)
  const [saved]=L.save([draft],{...draft,confirmed:true},'demo')
  assert.equal(saved.recordedDate,L.today())
  const prior={...saved,recordedDate:'2025-02-03'}
  assert.equal(L.save([prior],{...prior,category:'new'},'demo')[0].recordedDate,prior.recordedDate)
  const csv=L.columns.join(',')+'\n'+'id,A,2026-12-16,a,b,PILOT-01,project,income,cat,1.01,,,,,,confirmed,,'
  assert.equal(L.csv(csv+'2026-12-31T17:00:00Z')[0].recordedDate,'2027-01-01')
  assert.equal(L.csv(csv+'2026-12-31T17:00:00')[0].recordedDate,null)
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
