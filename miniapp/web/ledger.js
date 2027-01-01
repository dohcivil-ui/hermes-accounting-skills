'use strict'
const Ledger = (() => {
  const columns = 'transaction_id reference_no date payer payee project_id project type category amount note confidence submitted_by drive_file_id slip_url status created_at confirmed_at'.split(' ')
  const days = (iso,n=0) => new Date(Date.parse(iso)+86400000*n).toISOString().slice(0,10)
  const today = () => days(new Date(Date.now()+7*3600000).toISOString())
  function bangkokDay(stamp){
    if(!/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)$/.test(stamp) ||
       !Number.isFinite(Date.parse(stamp)) || days(stamp.slice(0,10))!==stamp.slice(0,10))return null
    return days(new Date(Date.parse(stamp)+7*3600000).toISOString())
  }
  const money = value => {
    const s=String(value).trim()
    if (!/^(?:\d{1,10}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,2})?$/.test(s)) throw Error('ตรวจจำนวนเงิน ใช้ทศนิยมได้ 2 ตำแหน่ง')
    const [baht,satang='']=s.replaceAll(',','').split('.')
    const n=Number(baht)*100+Number(satang.padEnd(2,'0'))
    if (n<=0 || n>999999999999) throw Error('กรุณากรอกจำนวนเงินมากกว่า 0 และไม่เกิน 9,999,999,999.99')
    return n
  }
  function validate(r) {
    if (!r.id || !r.project || !r.category || !r.payer || !r.payee || !r.ref ||
        !['income','expense'].includes(r.type) || !/^\d{4}-\d\d-\d\d$/.test(r.date) ||
        !Number.isFinite(Date.parse(r.date)) || days(r.date)!==r.date || money((r.amount/100).toFixed(2))!==r.amount)
      throw Error('กรุณาตรวจวันที่ โครงการ หมวด ผู้จ่าย ผู้รับ และเลขอ้างอิง')
  }
  const fields=['date','type','amount','project','category','payer','payee','ref','note','confirmed']
  function save(rows,next,actor) {
    validate(next)
    const previous=rows.find(r=>r.id===next.id)
    const normalize=s=>s.trim().toUpperCase().replace(/\s/g,'')
    if (rows.some(r=>r.id!==next.id && normalize(r.ref)===normalize(next.ref)))
      throw Error('มีเลขอ้างอิงนี้แล้ว จึงไม่บันทึกซ้ำ')
    const changes=fields.filter(k=>previous?.[k]!==next[k]).map(k=>[k,previous?.[k]??null,next[k]])
    if (!changes.length) throw Error('ไม่มีข้อมูลที่เปลี่ยนแปลง')
    const time=new Date().toISOString()
    const recordedDate=previous?.confirmed?previous.recordedDate:next.confirmed?bangkokDay(time):null
    const row={...next,recordedDate,history:[{actor,time,changes},...previous?.history||[]]}
    return [row,...rows.filter(r=>r.id!==row.id)]
  }
  function totals(rows) {
    const out={income:0,expense:0,count:0}
    for(const r of rows) if(r.confirmed){
      out[r.type]+=r.amount
      if(!Number.isSafeInteger(out[r.type])) throw Error('ยอดรวมสูงเกินขอบเขตที่รองรับ')
      out.count++
    }
    return {...out,net:out.income-out.expense}
  }
  function bounds(period,end,month){
    const first=end.slice(0,7)+'-01'
    if(period==='today')return [end,end]
    if(period==='week')return [days(end,-6),end]
    if(period==='month')return [first,end]
    if(period==='previous'){
      const last=days(first,-1)
      return [last.slice(0,7)+'-01',last]
    }
    if(period==='custom' && /^\d{4}-(0[1-9]|1[0-2])$/.test(month)){
      const start=month+'-01'
      const next=days(start,31).slice(0,7)+'-01'
      return [start,days(next,-1)]
    }
    if(period==='all')return [null,null]
    throw Error('กรุณาเลือกช่วงเวลา')
  }
  function range(rows,period,end=today(),basis='date',month){
    const [start,last]=bounds(period,end,month)
    return rows.filter(r=>!start || (r[basis]>=start && r[basis]<=last))
  }
  function csv(text){
    const records=[]
    let row=[],v='',quote=false
    const data=text.replace(/^\uFEFF/,'').replace(/\r\n?/g,'\n')+'\n'
    for(let i=0;i<data.length;i++){
      const c=data[i]
      if (c==='"'){
        if(quote && data[i+1]==='"'){v+='"'; i++}
        else quote=!quote
      } else if(!quote && (c===','||c==='\n')){
        row.push(v.trim()); v=''
        if(c==='\n'){if(row.some(Boolean)) records.push(row); row=[]}
      } else v+=c
    }
    if(quote || JSON.stringify(records.shift())!==JSON.stringify(columns))
      throw Error('ต้องใช้ CSV จากแท็บ Transactions ที่มีหัวตารางเดิมครบ 18 ช่อง')
    const ids=new Set(), rows=[]
    for(const a of records){
      if(a.length!==18 || !['confirmed','deleted'].includes(a[15])) throw Error('จำนวนช่องหรือสถานะไม่ถูกต้อง')
      if(a[15]==='deleted')continue
      const [id,ref,date,payer,payee,project,label,type,category,amount,note]=a
      if(!id || ids.has(id))throw Error('เลขรายการว่างหรือซ้ำ หยุดนำเข้า')
      ids.add(id)
      const r={id,ref:ref||id,date,payer:payer||'—',payee:payee||'—',project:project||label,label,type,
        category:category||'ไม่ระบุ',amount:money(amount),note,confirmed:true,recordedDate:bangkokDay(a[17])}
      validate(r); rows.push(r)
    }
    totals(rows)
    return rows
  }
  return {days,today,money,save,totals,range,bounds,csv,columns}
})()
if(typeof module!=='undefined')module.exports=Ledger
