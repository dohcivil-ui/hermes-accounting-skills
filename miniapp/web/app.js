'use strict'
const $=q=>document.querySelector(q), main=$('main'), dlg=$('dialog')
const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const icons={
 grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
 camera:'M3 6h4l2-3h6l2 3h4v14H3zM16 13a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
 home:'M3 10 12 3l9 7v11h-6v-7H9v7H3z',
 list:'M5 3h14v18l-3-2-4 2-4-2-3 2z M9 8h6M9 12h6M9 16h3',
 pending:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2',
 setting:'M4 6h8m4 0h4M4 12h2m4 0h10M4 18h10m4 0h2M12 4h4v4h-4zM6 10h4v4H6zM14 16h4v4h-4z',
 add:'M12 5v14M5 12h14', back:'M20 12H4m7 7-7-7 7-7',arrow:'m9 6 6 6-6 6',
 income:'M4 13v7h16v-7M12 3v12m-5-5 5 5 5-5',expense:'M4 13v7h16v-7M12 15V3M7 8l5-5 5 5',
 net:'M4 20v-4m5 4V11m5 9V7m5 13V3',
 search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0m-2 5 6 6',
 menu:'M5 12h.1m6.9 0h.1m6.9 0h.1',check:'m4 12 5 5L20 6',
 report:'M5 3h10l5 5v13H5zM14 3v6h6M9 13h7M9 17h5',
 send:'M2 11 22 3l-5 18-6-6-4 3v-5zM7 13l10-6-6 8',
 project:'M3 20V7l10-4v17M13 10l8-2v12M1 20h22M7 9h2m-2 4h2m-2 4h2',
 close:'M6 6l12 12M6 18 18 6'
}
const icon=k=>`<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${k==='menu'?4:2}" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[k]}"/></svg>`
const logo=`<svg aria-hidden="true" class="mark" viewBox="0 0 44 48"><path fill="currentColor" d="M3 13 13 8v27h29l-8 10H3zM17 6 27 1v19l-10 6z"/><path fill="#70a9ff" d="m17 31 14-9 11 6-3 3z"/></svg>`
const fmt=n=>(n/100).toLocaleString('en-US',{minimumFractionDigits:n%100?2:0,maximumFractionDigits:2})
const dateTH=(s,year=true)=>new Date(s).toLocaleDateString('th-TH',{day:'numeric',month:'short',year:year?'numeric':undefined,timeZone:'Asia/Bangkok'})
const now=()=>qa&&source.length?source.flatMap(r=>[r.date,r.recordedDate]).filter(Boolean).sort().at(-1):Ledger.today()
const cats=['ค่าวัสดุ','ค่าแรง','ค่าน้ำมัน','ค่าขนส่ง','ค่าจ้างเหมา','รับเงินงวด','อื่น ๆ']
const live=!!document.querySelector('meta[name="lekza-api"]')
const names=live?{}:{'PILOT-01':'โครงการทดลอง 01','PILOT-02':'โครงการทดลอง 02'}
const labels={company:'กิจการ',income:'รายรับ',expense:'รายจ่าย',net:'คงเหลือสุทธิ',date:'วันที่รายการ',amount:'จำนวนเงิน',type:'ประเภท',ref:'เลขอ้างอิง',project:'โครงการ',category:'หมวด',payer:'ผู้จ่าย',payee:'ผู้รับ',note:'หมายเหตุ',confirmed:'สถานะ'}
const status=b=>b?'ยืนยันแล้ว':'รอยืนยัน'
const sample=()=>{
  const rows=[]
  const add=(day,i,e,cat,project,pending=false)=>{
    const id='DEMO-'+String(rows.length+1).padStart(3,'0')
    rows.push({id,ref:id,date:Ledger.days(now(),-day),amount:(i||e)*100,type:i?'income':'expense',category:cats[cat],
      project:'PILOT-0'+project,recordedDate:pending?null:Ledger.days(now(),-day),confirmed:!pending,payer:i?'ลูกค้าตัวอย่าง':'ฝ่ายจัดซื้อ',payee:i?'ฝ่ายการเงิน':['ร้านวัสดุตัวอย่าง','ทีมงานตัวอย่าง','สถานีตัวอย่าง','ขนส่งตัวอย่าง','ผู้รับเหมาทดลอง'][cat],note:'ตัวอย่างสำหรับทดสอบ'})
  }
  add(0,0,12500,0,1,true);add(0,125000,0,5,2);add(0,0,18500,3,1)
  add(0,0,9750,2,2);add(0,233200,0,5,1);add(0,0,193200,4,1)
  ;[180000,314000,240000,385500,172300,96000].forEach((n,j)=>{
    add(j+1,n,0,5,1+j%2);add(j+1,0,[148500,198000,112000,245000,85000,56000][j],j%4,2-j%2)
  })
  return rows
}
let mode='demo',page='home',period='today',filter='all',project='',query='',current,source=[],asof=''
let basis='date', chosenMonth='', chartDaysOverride=0
const dateLabels={date:'วันที่รายการ',recordedDate:'วันที่บันทึก'}
const periods={today:'วันนี้',week:'7 วันล่าสุด',month:'เดือนนี้',previous:'เดือนก่อน',custom:'เลือกเดือนและปี',all:'ยอดสะสมทั้งหมด'}
const selected=items=>Ledger.range(items,period,now(),basis,chosenMonth)
const production=false
if(live&&production)period='month'
const viewerCopy=production
  ? {slip:'ส่งรูปสลิปของกิจการ',projects:'โครงการของกิจการ',hint:'ตรวจสอบโครงการและยอดเงินก่อนยืนยันในแชทบอต'}
  : {slip:'ส่งรูปสลิปทดสอบ',projects:'โครงการทดลอง',hint:(live?'แต่ละกิจการมีสมุดทดลองแยกกัน':'ทั้งสองโครงการใช้สมุดทดลองร่วมกัน')+' กรุณาใช้สลิปทดสอบเท่านั้น'}
const qa=!production&&live&&typeof location!=='undefined'&&new URLSearchParams(location.search).get('qa')==='1'
let stale=false
const notice=()=>stale?'<div class="panel" role="alert">ยอดยังไม่อัปเดต · กำลังแสดงยอดล่าสุดที่ตรวจผ่าน กรุณาตรวจสอบการซิงก์ก่อนใช้ยอด</div>':''
const key=()=> 'lekza.v1.'+mode

function read(){
  if(mode==='file'||mode==='telegram') return source
  const stored=localStorage.getItem(key())
  if(!stored) localStorage.setItem(key(),JSON.stringify(mode==='demo'?sample():[]))
  return JSON.parse(localStorage.getItem(key()))
}
let rows=live?[]:read(),version=JSON.stringify(rows)
const locked=()=>mode==='file'||mode==='telegram'
let company='',companies={},owners={},jobs={},showArchive=false
const projectNames=()=>live ? Object.fromEntries(Object.entries(names).filter(([id])=>!company||owners[id]===company)
  .map(([id,n])=>[id,company?n:companies[owners[id]]+' · '+n])) :
  {...names,...Object.fromEntries(rows.map(r=>[r.project,r.label||names[r.project]||r.project]))}
const getRows=()=>rows.filter(r=>(!company||owners[r.project]===company)&&(!project||r.project===project)).sort((a,b)=>(b[basis]||'').localeCompare(a[basis]||''))
const button=(action,body,cls='',attr='')=>`<button type="button" class="${cls}" data-action="${esc(action)}" ${attr}>${body}</button>`
const options=(obj,val)=>Object.entries(obj).map(([k,v])=>`<option value="${esc(k)}" ${k===val?'selected':''}>${esc(v)}</option>`).join('')
const sections=live?{home:'ภาพรวม',list:'รายการ',grid:'เมนู',report:'รายงาน',setting:'ตั้งค่า'}:
  {home:'ภาพรวม',list:'รายการ',pending:'รอยืนยัน',setting:'ตั้งค่า'}
const title=()=>({demo:'ข้อมูลตัวอย่าง',pilot:'ทดลองในเครื่อง',file:'CSV · อ่านอย่างเดียว',telegram:(qa?'สมุดทดลอง QA · อ่านอย่างเดียว':'Staging')+' · ข้อมูล ณ '+asof})[mode]
const brand=`<strong class="brand">${logo} <span>LekzaWorks<small>ผู้ช่วยที่ไม่เคยหลับ</small></span></strong>`
const addBtn=()=>button('add',icon('add')+' เพิ่มรายการ','primary')
const botURL='https://t.me/lekza_hermes_staging_bot'
const tg=(txt='')=>qa?'':`<a class="tg" rel="noopener noreferrer" target="_blank" href="${botURL}?text=${encodeURIComponent(txt)}">${icon('send')} ${txt||'เปิดแชท Staging'}</a>`
const shortcuts=[
  ['slip','camera','ส่งสลิป'],['income','income','รายรับ'],['expense','expense','รายจ่าย'],
  ['projects','project','โครงการ'],['list','list','รายการ'],['report','report','รายงาน']
]
function richMenu(){
  return `<div class="richMenu" role="group" aria-label="เมนูด่วน">${shortcuts.map(([key,glyph,label])=>
    button('quick:'+key,`<span>${icon(glyph)}</span>${label}`,'quick-'+key)).join('')}</div>`
}
function quickAction(key){
  if(!shortcuts.some(([id])=>id===key))return
  if(dlg.open)dlg.close()
  if(key==='slip'){
    modal(`<h2>ส่งสลิป</h2><p>กลับไปที่แชทบอต กดปุ่มแนบไฟล์แล้ว${viewerCopy.slip}พร้อมคำบรรยาย เช่น</p>
      <blockquote>ชื่อกิจการ | โครงการ ถนน A | ค่าวัสดุ</blockquote>
      <p>ตรวจยอดและเลขอ้างอิงก่อนกดยืนยัน</p>${button('close-app',icon('send')+' กลับไปส่งสลิปในแชท','primary')}`)
  }else if(key==='income'||key==='expense'){
    go('list',key)
  }else if(key==='projects'){
    go('home')
    $('.breakdown').scrollIntoView({block:'start'})
  }else go(key)
}
function nav(){
  const items=Object.entries(sections).map(([k,v])=>button(k,icon(k)+v+(k==='pending'&&getRows().some(r=>!r.confirmed)?'<i></i>':''),page===k?'chosen':''))
  $('aside').innerHTML=brand+'<section>'+items.join('')+'</section>'+tg()
  if(!locked())items.splice(2,0,button('add',icon('add'),'fab','aria-label="เพิ่มรายการ"'))
  $('nav').innerHTML=items.join('')
}
let timer
function toast(s){$('#toast').textContent=s;clearTimeout(timer);timer=setTimeout(()=>$('#toast').textContent='',3700)}
function heading(){
  return `<header><div><div class="mobile">${brand}</div><h1 class="${page==='home'?'homeTitle':''}">${({home:'ภาพรวมบัญชี',list:'รายการธุรกรรม',pending:'รายการรอยืนยัน',setting:'ตั้งค่าและข้อมูล',report:'รายงานรับจ่าย'})[page]}</h1>
    <small>${dateTH(now())} · ${title()}</small></div><div class="actions">
    ${page!=='setting'&&!live?`<label class="selector">${icon('project')}<select aria-label="เลือกโครงการ" id="project">${options({'':'ทุกโครงการ',...projectNames()},project)}</select></label>`:''}
    ${locked()||page==='setting'?'':addBtn()}${button('setting',icon('menu'),'more','aria-label="ตัวเลือก"')}</div></header>
    ${live&&page!=='setting'?`<div class="scope"><label>กิจการ<select id="company" aria-label="เลือกกิจการ">${options({'':'ทุกกิจการ',...companies},company)}</select></label>
    <label>โครงการ<select id="project" aria-label="เลือกโครงการ">${options({'':'ทุกโครงการ',...projectNames()},project)}</select></label>
    ${button('refresh','↻','plain','aria-label="อัปเดตยอด"')}</div>`:''}`
}
const states={active:'เปิดงาน',closed:'ปิดงานแล้ว',archived:'ในคลัง'}
function outcome(net,base){
  const percent=base?' · '+(100*net/base).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})+'%':''
  return `<b class="${net<0?'loss':net?'gain':''}">${net>0?'+':''}฿${fmt(net)}${percent}</b>`
}
function lifetime(id){
  const t=Ledger.totals(rows.filter(r=>r.project===id)), value=jobs[id]?.value
  const balance=value-t.income
  return `<div class="jobTotals"><strong>ตลอดโครงการ · ยืนยันแล้ว ${t.count} รายการ</strong>
  <div>รับจริง <b>฿${fmt(t.income)}</b></div><div>รายจ่าย <b>฿${fmt(t.expense)}</b></div>
  <div>เงินสดสุทธิ <b>฿${fmt(t.net)}</b></div>
  ${names[id]==='ส่วนกลาง'?'':`<div>ค่างานตามสัญญา <b>${value?'฿'+fmt(value):'ยังไม่ระบุ'}</b></div>
  ${value?`<div>${balance<0?'รับเกิน':'เหลือรับ'} <b>฿${fmt(Math.abs(balance))}</b></div>
  <div class="contract">ผลตามสัญญา ${outcome(value-t.expense,value)}</div>
  <small>ค่างานหักรายจ่ายที่บันทึกแล้ว · ผลอาจเปลี่ยนหากต้นทุนยังไม่ครบ</small>`:''}`}</div>`
}
function breakdown(subset){
  const all=Object.entries(projectNames()).filter(([id])=>!project||id===project)
  const count=all.filter(([id])=>jobs[id]?.state==='archived').length
  return `<div class="panel breakdown"><div class="row"><h2>เงินสดสุทธิรายโครงการ</h2>${!qa&&!stale&&Object.keys(jobs).length?button('createJob','+ สร้าง','link'):''}</div>
  <small>รับหักจ่ายที่ยืนยันแล้วในช่วงที่เลือก · แตะชื่อเพื่อดูตลอดโครงการ</small>
  ${count&&!project?button('archiveList',showArchive?'ซ่อนคลัง':'แสดงคลัง ('+count+')','link'):''}
  ${all.filter(([id])=>project||showArchive||jobs[id]?.state!=='archived').map(([id,label])=>{
    const t=Ledger.totals(subset.filter(r=>r.project===id)), j=jobs[id]
    return button((j?'job:':'project:')+id,`<span>${esc(label)} ${j?'›':''}<small>${j?states[j.state]+' · ':''}รับ ฿${fmt(t.income)} · จ่าย ฿${fmt(t.expense)}</small>
      ${j?.value?`<small>ค่างาน ฿${fmt(j.value)}</small>`:''}</span>${outcome(t.net,t.income)}`,'projectRow')
  }).join('')}${project&&jobs[project]?lifetime(project):''}</div>`
}
function jobDetail(id){
  const j=jobs[id], active=j.state==='active'
  if(qa||stale)return modal(`<small>${title()}</small>${notice()}<h2>${esc(companies[owners[id]])} · ${esc(names[id])}</h2>
    <small>${states[j.state]}</small>${lifetime(id)}${button('project:'+id,'ดูรายการของโครงการ','primary')}`)
  const act=(op,label,cls='')=>button('doJob:'+op+':'+id,label,cls)
  modal(`<small>${esc(companies[owners[id]])}</small><h2>${esc(names[id])}</h2>
    <small>${states[j.state]} ${j.closed?'· ปิดเมื่อ '+dateTH(j.closed):''}</small>
    ${lifetime(id)}<div class="jobActions">
    ${names[id]==='ส่วนกลาง'?'<small>ส่วนกลางใช้รับรายการที่ไม่ได้ระบุโครงการ</small>':active?`
      <label>ค่างานตามสัญญา (บาท)<input id="jobValue" inputmode="decimal" placeholder="0.00" value="${j.value?fmt(j.value):''}"></label>
      ${act('value','บันทึกค่างาน','primary')}${act('customer','แก้ชื่อลูกค้า')}
      ${j.value?act('close','ปิดงาน'):'<small>กรอกและยืนยันค่างานก่อนปิดงาน</small>'}
      ${j.canDelete?act('delete','ลบโครงการที่ไม่มีประวัติ','loss'):'<small>มีประวัติแล้ว เมื่อปิดงานสามารถเก็บเข้าคลังได้</small>'}`:
      j.state==='closed'?act('archive','เก็บเข้าคลัง')+act('reopen','เปิดงานอีกครั้ง'):act('restore','นำออกจากคลัง')}
    ${act('pdf','รับ PDF สรุปโครงการ') }
    ${button('project:'+id,'ดูรายการของโครงการ','link')}
    <small id="jobHint" role="status">ตรวจสอบและยืนยันการเปลี่ยนแปลงในแชทบอต</small></div>`)
}
function sendJob(op,id){
  const app=window.Telegram.WebApp
  let url
  try{
    if(op==='create'||op==='customer'){
      const val=$('#jobText').value.trim()
      if(!val)throw Error('กรุณากรอกชื่อ')
      url=botURL+'?text='+encodeURIComponent('/job '+op+' '+(op==='create'?$('#jobCompany').value:id)+' '+val)
    }else{
      const amount=op==='value'?'_'+Ledger.money($('#jobValue').value):''
      url=botURL+'?start=job_'+op+'_'+id+amount
    }
    app.openTelegramLink(url)
    app.close()
  }catch(err){$('#jobHint').textContent=err.message}
}
function dateControls(list,subset){
  const end=now(), [first,last]=Ledger.bounds(period,end,chosenMonth)
  const span=!first?'ทุกวันที่มีข้อมูล':first===last?dateTH(first):dateTH(first)+' – '+dateTH(last)
  const unknown=basis==='recordedDate'?list.filter(r=>r.confirmed&&!r.recordedDate).length:0
  let custom=''
  if(period==='custom'){
    const year=Number(end.slice(0,4)), years=new Set([year,year-1,Number(chosenMonth.slice(0,4))])
    for(const row of list)for(const day of [row.date,row.recordedDate])if(day)years.add(Number(day.slice(0,4)))
    const months=Array.from({length:12},(_,i)=>String(i+1).padStart(2,'0'))
    const monthName=new Intl.DateTimeFormat('th-TH',{month:'long',timeZone:'Asia/Bangkok'})
    custom=`<div class="monthPicker"><select id="month" aria-label="เดือน">${months.map(m=>
      `<option value="${m}" ${chosenMonth.endsWith('-'+m)?'selected':''}>${monthName.format(new Date('2000-'+m+'-01'))}</option>`).join('')}</select>
      <select id="year" aria-label="ปี พ.ศ.">${[...years].sort((a,b)=>b-a).map(y=>
        `<option value="${y}" ${chosenMonth.startsWith(y+'-')?'selected':''}>พ.ศ. ${y+543}</option>`).join('')}</select></div>`
  }
  return `<section class="dates" aria-label="กรองตามวันที่">
    <div class="switch" role="group" aria-label="ใช้วันที่">${Object.entries(dateLabels).map(([k,v])=>
      button('basis:'+k,v,k===basis?'active':'',`aria-pressed="${k===basis}"`)).join('')}</div>
    <select id="period" aria-label="ช่วงเวลา">${options(periods,period)}</select>${custom}
    <small aria-live="polite">${span} · ยืนยันแล้ว ${subset.filter(r=>r.confirmed).length} รายการ</small>
    ${basis==='recordedDate'?'<small>ใช้วันที่ยืนยันตามเวลาไทย · บัญชียังลงตามวันที่รายการ</small>':''}
    ${unknown?`<small class="missingDate" role="alert">ไม่ทราบวันที่บันทึก ${unknown} รายการ · ${first?'ไม่รวมในช่วงนี้ ดูได้ที่ยอดสะสมทั้งหมด':'รวมในยอดสะสมแล้ว'}</small>`:''}
    </section>`
}
function dashboard(summaryOnly=false){
  const list=getRows(), subset=selected(list), total=Ledger.totals(subset)
  const undated=period==='all'&&basis==='recordedDate'?list.filter(r=>r.confirmed&&!r.recordedDate).length:0
  const pending=list.filter(r=>!r.confirmed).length
  return `${dateControls(list,subset)}
   <div class="cards">${['income','expense','net'].map(k=>`<article class="${k}"><div class="tile">${icon(k)}</div><div><span>${labels[k]}</span><b class="${fmt(total[k]).length>9?'long':''}">฿${fmt(total[k])}</b></div></article>`).join('')}</div>
   ${live?`<div class="cashResult">รับหักจ่ายในช่วงนี้ ${outcome(total.net,total.income)}</div>`:''}
   ${summaryOnly?categoryReport(subset):live?richMenu():''}
   ${live?breakdown(subset):''}
   ${summaryOnly?'<div class="panel"><h2>รายการในช่วงนี้</h2>'+table(subset)+'</div>':`
   <div class="panel chart"><div class="row"><h2>แนวโน้มรายรับ - รายจ่าย</h2><select id="days" aria-label="ระยะเวลากราฟ">${options({0:'ตามช่วงที่เลือก',7:'7 วันล่าสุด',14:'14 วันล่าสุด',30:'30 วันล่าสุด'},String(chartDaysOverride))}</select></div>
   <div class="legend"><span>รายรับ</span><span>รายจ่าย</span></div><div id="plot"></div>
   ${undated?`<small>กราฟไม่แสดง ${undated} รายการที่ไม่ทราบวันที่บันทึก แต่ยอดสะสมรวมไว้แล้ว</small>`:''}</div>
   ${pending?button('pending',icon('pending')+' รอตรวจสอบ '+pending+' รายการ <span>ตรวจรายการ '+icon('arrow')+'</span>','banner'):''}
   <div class="panel"><div class="row"><div><h2>รายการล่าสุด</h2><small>ทุกช่วงเวลา · ${dateLabels[basis]}</small></div>${button('allRows','ดูทั้งหมด '+icon('arrow'),'link')}</div>${table(list.slice(0,5))}</div>`}`
}
function categoryReport(subset){
  const categories=new Map()
  for(const r of subset)if(r.confirmed){
    const key=r.category||'ไม่ระบุ'
    if(!categories.has(key))categories.set(key,[])
    categories.get(key).push(r)
  }
  return `<section class="panel categoryReport"><h2>สรุปตามหมวด</h2>${[...categories].map(([key,list])=>{
    const t=Ledger.totals(list)
    return `<div><strong>${esc(key)}</strong> · ${t.count} รายการ<small>รับ ฿${fmt(t.income)} · จ่าย ฿${fmt(t.expense)}</small></div>`
  }).join('')||'<p>ไม่มีรายการในช่วงที่เลือก</p>'}</section>`
}
function plot(){
  if(!$('#plot'))return
  const el=$('#plot'), w=el.clientWidth,h=w<550?156:191
  const end=now(), list=getRows()
  const monthly=!chartDaysOverride&&period==='all'
  const [start,last]=chartDaysOverride?[Ledger.days(end,1-chartDaysOverride),end]:Ledger.bounds(period,end,chosenMonth)
  const groups=new Map()
  const series=chartDaysOverride?list.filter(r=>r[basis]>=start&&r[basis]<=last):selected(list)
  for(const r of series){
    const date=r[basis]
    if(!date||!r.confirmed)continue
    const key=monthly?date.slice(0,7)+'-01':date
    if(!groups.has(key))groups.set(key,[])
    groups.get(key).push(r)
  }
  const dates=monthly?[...groups.keys()].sort():[]
  if(!monthly){
    for(let d=start;d<=last;d=Ledger.days(d,1))dates.push(d)
  }
  const n=dates.length
  if(!n){el.textContent='ไม่มีรายการที่ระบุวันที่ได้';return}
  const points=dates.map(d=>Ledger.totals(groups.get(d)||[]))
  const label=d=>monthly?d.slice(5,7)+'/'+String(Number(d.slice(0,4))+543).slice(-2):Number(d.slice(-2))
  const fullLabel=d=>monthly?new Date(d).toLocaleDateString('th-TH',{month:'short',year:'numeric',timeZone:'Asia/Bangkok'}):dateTH(d)
  const high=Math.max(400,...points.flatMap(p=>[p.income,p.expense]))
  const step=10**Math.floor(Math.log10(high/4))
  const max=Math.ceil(high/4/step)*4*step
  const tick=n=>n>=1e8?+(n/1e8).toFixed(2)+'M':n>=1e5?+(n/1e5).toFixed(2)+'k':fmt(n)
  const x=i=>n===1?w/2:54+(w-80)*i/(n-1), y=n=>12+(h-42)*(1-n/max)
  const paths=['income','expense'].map((k,j)=>{
    const color=j?'#ea6685':'#0aaf82'
    const line=points.map((p,i)=>`${x(i)},${y(p[k])}`).join(' ')
    return `<defs><linearGradient id="g${k}" x2="0" y2="1"><stop stop-color="${color}" stop-opacity=".20"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs><polygon fill="url(#g${k})" points="${x(0)},${y(0)} ${line} ${x(n-1)},${y(0)}"/><polyline fill="none" stroke="${color}" stroke-width="2.7" stroke-linejoin="round" points="${line}"/>${points.map((p,i)=>`<circle cx="${x(i)}" cy="${y(p[k])}" r="${n>14?2:4}" stroke="${color}" stroke-width="2" fill="white"><title>${fullLabel(dates[i])} ${labels[k]} ฿${fmt(p[k])}</title></circle>`).join('')}`
  }).join('')
  el.innerHTML=`<svg role="img" aria-label="ยอดยืนยันตาม${dateLabels[basis]} ${monthly?'รายเดือนที่มีรายการ':n+' วัน'}" width="100%" height="${h}">${[0,1,2,3,4].map(i=>`<path d="M54 ${y(i*max/4)}H${w-16}" stroke="#dce5f3" stroke-dasharray="4 4"/><text x="46" y="${y(i*max/4)+4}" text-anchor="end">${tick(i*max/4)}</text>`).join('')}${paths}${dates.map((d,i)=>i%Math.ceil(n/(monthly?4:w<510?7:15))?'':`<text x="${x(i)}" y="${h-6}" text-anchor="middle">${label(d)}</text>`).join('')}</svg>`
}
function table(data){
  const projects=projectNames()
  const projectName=id=>projects[id]||id
  if(!data.length)return `<div class="empty">${icon('list')} ไม่พบรายการ</div>`
  const key=page==='pending'?'date':basis
  return `<div class="table"><div class="record th"><span>${dateLabels[key]}</span><span>จำนวนเงิน</span><span>โครงการ</span><span>หมวด</span><span>สถานะ</span></div>
    ${data.map(r=>button('view:'+rows.indexOf(r),`<span>${r[key]?dateTH(r[key]):'ไม่ทราบ'}</span><b class="${r.type}">${r.type==='income'?'+':'−'}${fmt(r.amount)}</b><span title="${esc(projectName(r.project))}">${esc(projectName(r.project))}</span><span>${esc(r.category)}</span><span><em class="${r.confirmed?'done':''}">${status(r.confirmed)}</em></span>`,'record')).join('')}</div>`
}
function results(){
  const projects=projectNames()
  const projectName=id=>projects[id]||id
  const list=getRows()
  return table((page==='pending'?list:selected(list)).filter(r=>(page!=='pending'||!r.confirmed)&&(filter==='all'||r.type===filter||filter===(r.confirmed?'confirmed':'pending'))&&
    [r.id,r.date,r.recordedDate,r.ref,r.category,r.project,projectName(r.project),r.payer,r.payee,r.note,fmt(r.amount),r.amount/100].join(' ').toLowerCase().includes(query.trim().toLowerCase())))
}
function listing(){
  const list=getRows()
  return `${page==='pending'?'':dateControls(list,selected(list))}<label class="search">${icon('search')}<input id="search" type="search" placeholder="ค้นหารายการ" aria-label="ค้นหารายการ" value="${esc(query)}"></label>
    <div class="filters">${Object.entries({all:'ทั้งหมด',...page==='pending'?{}:{pending:'รอยืนยัน',confirmed:'ยืนยันแล้ว'},income:'รายรับ',expense:'รายจ่าย'}).map(([k,v])=>button('filter:'+k,v,filter===k?'active':'')).join('')}</div>
    <div class="panel" id="results">${results()}</div>`
}
function settings(){
  return `<div class="settings">
    <section class="panel"><h2>แหล่งข้อมูล</h2><p>${title()} · ${rows.length} รายการ</p>
    ${live?button('refresh','อ่านยอดจาก Staging อีกครั้ง','primary'):`<div class="switch">${button('mode:demo','ข้อมูลตัวอย่าง',mode==='demo'?'active':'')}${button('mode:pilot','ทดลองในเครื่อง',mode==='pilot'?'active':'')}</div>
    <p>สองชุดแยกกัน เก็บในเบราว์เซอร์นี้เท่านั้น ใช้ข้อมูลสมมติ ไม่ส่งไปยัง Telegram หรือ Google Sheets</p>
    <label>ชื่อผู้ตรวจในประวัติ<input id="actor" maxlength="60" value="${esc(localStorage.getItem('lekza.actor')||'ผู้ทดลอง')}"></label>
    <h3>ดูข้อมูลจาก Google Sheets</h3>
    <p>เลือก CSV ของแท็บ Transactions จาก Staging เพื่อดูยอดในหน่วยความจำชั่วคราว ปิดหรือโหลดหน้าใหม่เพื่อล้างข้อมูล ไม่มีการเขียนกลับ</p>
    <label class="file">เลือกไฟล์ CSV<input type="file" id="import" accept=".csv,text/csv"></label>`}</section>
    <section class="panel"><h2>${viewerCopy.projects}</h2>
    ${Object.entries(projectNames()).map(([id,n])=>button('project:'+id,`<span>${esc(n)}<small>${esc(id)}</small></span>${icon('arrow')}`,'projectRow')).join('')}
    <p>${viewerCopy.hint}</p>
    ${live?'':button('welcome','กลับหน้าต้อนรับ','plain')}
    <h3>รายงาน</h3>${button('print',icon('report')+' พิมพ์สรุป / บันทึก PDF','plain')}
    <p>พิมพ์ยอดยืนยันแยกตามโครงการของทุกวันที่มีข้อมูลในชุดนี้</p>
    <h3>ส่งสลิปหรือถามยอดทาง Telegram</h3>${tg()}${tg('ยอดวันนี้')}${tg('รายงานเดือนนี้ pdf')}
    <p>ลิงก์เปิดแชทกับบอต Staging ให้กดส่งใน Telegram เอง ยอดในแชทอาจต่างจากข้อมูลในเครื่อง</p></section></div>`
}
function report(){
  return `<div class="print"><h1>LekzaWorks · รายงานโครงการ</h1><p>${esc(companies[company])} ${title()} · ทุกวันที่มีข้อมูล · พิมพ์เมื่อ ${dateTH(now())}</p>${Object.entries(projectNames()).map(([id,name])=>{
    const t=Ledger.totals(rows.filter(r=>r.project===id))
    return project&&id!==project?'':`<h2>${esc(name)}</h2>${lifetime(id)}<p>รับหักจ่าย · ${outcome(t.net,t.income)}</p>`
  }).join('')}</div>`
}
function render(){
  if(denied)return
  nav()
  main.innerHTML=notice()+heading()+(page==='home'||page==='report'?dashboard(page==='report'):page==='setting'?settings():listing())+report()
  plot()
}
function modal(s){
  dlg.innerHTML=button('close',icon('close'),'close','aria-label="ปิด"')+s
  dlg.showModal()
}
function slip(r){
  return `<div class="slip"><strong>ใบรายการจำลอง</strong><small>${dateTH(r.date)}</small><hr>
    ผู้จ่าย <b>${esc(r.payer)}</b>ผู้รับ <b>${esc(r.payee)}</b><hr>
    <strong>฿${fmt(r.amount)}</strong><small>${esc(r.ref)}</small></div>`
}
const categoryLabels={materials:'ค่าวัสดุ',labor:'ค่าแรง',transport:'ค่าขนส่ง',contractor:'ผู้รับเหมา',other:'อื่น ๆ',installment:'รับงวดงาน',advance_refund:'ทดรอง/คืนเงิน'}
const categoryLabel=v=>Object.hasOwn(categoryLabels,v)?categoryLabels[v]:v
function history(r){
  const display=(k,v)=>{
    if(v===null)return '—'
    if(k==='category'&&live)return categoryLabel(v)||'—'
    if(k==='confirmed')return status(v)
    if(k==='amount')return fmt(v)
    if(k==='type')return labels[v]
    return v||'—'
  }
  return (r.history||[]).map(h=>`<section class="log"><b>${esc(h.actor)}</b> · ${new Date(h.time).toLocaleString('th-TH',{timeZone:'Asia/Bangkok'})}
    ${h.changes.map(([k,a,b])=>`<div>${labels[k]} · ${esc(display(k,a))} → ${esc(display(k,b))}</div>`).join('')}</section>`).join('')
}
function review(r){
  current=r
  const fresh=!r.id, editable=!locked(), original=r.original||r
  const field=(k,extra='',value=r[k])=>`<label>${labels[k]}<input name="${k}" value="${esc(value)}" maxlength="140" ${extra} ${k==='note'?'':'required'}></label>`
  const suggestions=Array.from(new Set(rows.filter(x=>x.payee&&x.payee===r.payee&&x.confirmed).map(x=>x.category).concat(cats)))
  const projects=projectNames()
  const suggested=project||rows.find(x=>x.confirmed&&x.payee===r.payee)?.project
  main.innerHTML=notice()+`<div class="review"><header>${button('back',icon('back'),'more','aria-label="กลับ"')}<div><h1>${fresh?'เพิ่มรายการ':r.confirmed?'รายละเอียดรายการ':'ตรวจสอบรายการ'}</h1>
    <small>${title()} · ${editable?'ตรวจข้อมูลก่อนบันทึก':'อ่านอย่างเดียว'}</small></div></header>
    <div class="reviewGrid"><section>
    ${mode==='demo'&&!fresh?`<div class="panel preview">${slip(original)}<div>${icon('list')}<h3>ต้นฉบับจำลอง</h3><p>ตรวจเทียบข้อมูลก่อนยืนยัน</p>${button('expand','ดูภาพเต็ม','plain')}</div></div>`:`<div class="panel"><h2>${fresh?'กรอกข้อมูลทดสอบ':esc(r.ref)}</h2><p>${editable?'รายการนี้บันทึกในเบราว์เซอร์ ส่งสลิปให้บอตหากต้องการใช้ OCR ของ Staging':'นำเข้าเฉพาะข้อมูลรายการ ไม่มีภาพสลิป'}</p>${tg()}</div>`}
    ${!fresh&&(editable||r.history?.length)?`<div class="panel"><h2>ประวัติการแก้ไข</h2>${history(r)||'<p>ยังไม่มีการแก้ไข</p>'}</div>`:''}</section>
    <form class="panel"><fieldset ${editable?'':'disabled'}>
    <label>ประเภท<select name="type">${options({expense:'รายจ่าย',income:'รายรับ'},r.type)}</select></label>
    ${field('amount','inputmode="decimal" placeholder="0.00"',r.amount?(r.amount/100).toFixed(2):'')}
    ${field('date','type="date"')+field('ref')}
    ${r.confirmed?`<label class="wide">วันที่บันทึก (เวลาไทย)<strong>${r.recordedDate?dateTH(r.recordedDate):'ไม่ทราบ'}</strong></label>`:''}
    ${field('payer')+field('payee')}
    <label class="wide">โครงการ<select name="project" required>${options({'':'เลือกโครงการ',...projects},r.project||suggested||'')}</select></label>
    ${field('category','list="cats" placeholder="เลือกหรือพิมพ์หมวด"')+field('note')}<datalist id="cats">${suggestions.map(c=>`<option value="${esc(c)}"></option>`).join('')}</datalist>
    </fieldset><div role="alert"></div>
    ${editable?`<div class="save">${r.confirmed?'':'<button class="plain" value="draft">เก็บร่าง</button>'}<button class="primary" value="confirm">${icon('check')} ${r.confirmed?'บันทึกการแก้ไข':'ยืนยันรายการ'}</button></div>`:button('back','กลับไปยังรายการ','plain')}</form></div></div>`
  $('nav').hidden=true
  window.scrollTo(0,0)
}
function persist(next){
  if(locked())throw Error('อ่านอย่างเดียว')
  if(localStorage.getItem(key())!==version)throw Error('มีข้อมูลใหม่จากหน้าต่างอื่น กรุณาโหลดหน้าใหม่ก่อนแก้ไข')
  const updated=Ledger.save(rows,next,localStorage.getItem('lekza.actor')||'ผู้ทดลอง')
  Ledger.totals(updated)
  localStorage.setItem(key(),JSON.stringify(updated))
  rows=updated; version=JSON.stringify(updated)
  if(project)project=next.project
  go(next.confirmed?'home':'pending'); period='today';render()
  toast(next.confirmed?'บันทึกแล้ว · '+fmt(next.amount)+' บาท':'เก็บไว้ในรายการรอยืนยันแล้ว')
}
document.addEventListener('submit',async e=>{
  e.preventDefault()
  if(!current||locked())return
  const err=$('[role=alert]')
  try{
    const data=Object.fromEntries([...new FormData(e.target)].map(([k,v])=>[k,v.trim()]))
    const original=current.original||Object.fromEntries(Object.entries(current).filter(([k])=>k!=='history'))
    const next={...current,...data,id:current.id||crypto.randomUUID(),amount:Ledger.money(data.amount),confirmed:current.confirmed||e.submitter?.value==='confirm'}
    if(mode==='demo')next.original=current.id?original:{...next}
    if(navigator.locks)await navigator.locks.request(key(),()=>persist(next))
    else persist(next)
  }catch(error){err.textContent=error.message}
})
function go(k,initialFilter='all'){
  document.body.classList.remove('welcome')
  current=null;page=k;filter=initialFilter;query='';$('nav').hidden=false;render();window.scrollTo(0,0)
}
function dataset(k){
  mode=k;project='';rows=read();version=JSON.stringify(rows);go('home')
}
document.addEventListener('click',e=>{
  const el=e.target.closest('[data-action]')
  if(!el)return
  const [k,...parts]=el.dataset.action.split(':'),v=parts.join(':')
  if(denied&&k!=='close-app')return
  if(k==='welcome')welcome()
  if(k==='guide')modal('<h2>เริ่มทดลองใน 3 ขั้น</h2><p>1. เลือกโครงการที่มุมขวาบนเพื่อดูยอดแยกกัน</p><p>2. เปิดรายการรอยืนยัน ตรวจยอดและหมวดก่อนยืนยัน</p><p>3. ลองเพิ่มรายการ 1 บาทด้วยเลขอ้างอิงใหม่ แล้วค้นหาเลขเดิมเพื่อดูประวัติ</p><p>ข้อมูลตัวอย่างเก็บในเบราว์เซอร์ หากต้องการเริ่มจากศูนย์ เลือก ตั้งค่า → ทดลองในเครื่อง</p>')
  if(k==='features')modal('<h2>ความสามารถ</h2><p>กรองตามโครงการ ดูยอดรายวัน สัปดาห์ เดือน ค้นรายการ ตรวจและแก้ข้อมูลตัวอย่าง ดูประวัติและพิมพ์รายงาน</p><p>การอ่านสลิป OCR และบันทึกใน Staging ทำผ่านบอตแยกต่างหาก</p>'+tg())
  if(k==='chat')modal('<h2>Telegram Staging</h2><p>ส่งเฉพาะสลิปจำลองในห้องทดสอบ แล้วตรวจยอดก่อนยืนยัน</p>'+tg())
  if(live&&k==='grid')return modal('<h2>เมนูด่วน</h2>'+richMenu())
  if(live&&k==='quick')return quickAction(v)
  if(Object.hasOwn(sections,k))go(k)
  if(k==='add'&&!locked())review({date:now(),type:'expense',project,confirmed:false})
  if(k==='back'){current=null;$('nav').hidden=false;render();window.scrollTo(0,0)}
  if(k==='basis'&&Object.hasOwn(dateLabels,v)){basis=v;chartDaysOverride=0;render()}
  if(k==='allRows'){period='all';chartDaysOverride=0;go('list')}
  if(k==='filter'){filter=v;render()}
  if(k==='view')review(rows[Number(v)])
  if(k==='expand')modal(slip(current.original||current))
  if(k==='close')dlg.close()
  if(live&&k==='archiveList'){showArchive=!showArchive;render()}
  if(live&&k==='job'&&jobs[v])jobDetail(v)
  if((qa||stale)&&['doJob','createJob','draftJob','print'].includes(k))return toast('อ่านอย่างเดียว')
  if(live&&(k==='doJob'||k==='createJob')){
    const [op,id]=k==='createJob'?['create','']:parts
    if(op==='create'||op==='customer'){
      if(dlg.open)dlg.close()
      modal(`<h2>${op==='create'?'สร้างโครงการ':'แก้ชื่อลูกค้า'}</h2><div class="jobActions">
        ${op==='create'?`<label>กิจการ<select id="jobCompany">${options(companies,company)}</select></label>`:esc(names[id])}
        <label>${op==='create'?'ชื่อโครงการ':'ชื่อลูกค้า'}<input id="jobText" maxlength="${op==='create'?60:80}"></label>
        <small id="jobHint">กดส่งข้อความในแชท แล้วตรวจข้อมูลก่อนยืนยัน</small>
        ${button('draftJob:'+op+':'+id,'ไปที่แชทบอต','primary')}</div>`)
    }else sendJob(op,id)
  }
  if(live&&k==='draftJob')sendJob(...parts)
  if(k==='project'){if(dlg.open)dlg.close();project=v;if(live){company=owners[v];period='all';chartDaysOverride=0}go(live?'list':'home')}
  if(k==='mode'&&!live)dataset(v)
  if(k==='print')window.print()
  if(k==='refresh'&&live)connect()
  if(k==='close-app'&&live)window.Telegram.WebApp.close()
})
document.addEventListener('input',e=>{
  if(e.target.id==='search'){query=e.target.value;$('#results').innerHTML=results()}
})
document.addEventListener('change',async e=>{
  const el=e.target
  if(el.id==='company'){company=el.value;project='';render()}
  if(el.id==='project'){project=el.value;render()}
  if(el.id==='period'){
    period=el.value
    if(period==='custom'&&!chosenMonth)chosenMonth=now().slice(0,7)
    chartDaysOverride=0
    render()
  }
  if(el.id==='month'||el.id==='year'){
    chosenMonth=$('#year').value+'-'+$('#month').value
    chartDaysOverride=0
    render()
  }
  if(el.id==='days'){chartDaysOverride=Number(el.value);plot()}
  if(el.id==='actor')localStorage.setItem('lekza.actor',el.value.trim()||'ผู้ทดลอง')
  if(el.id==='import'&&el.files.length){
    try{
      if(el.files[0].size>2000000)throw Error('ไฟล์เกิน 2 MB')
      source=Ledger.csv(await el.files[0].text()); dataset('file')
    }catch(err){toast(err.message);el.value=''}
  }
})
window.addEventListener('resize',plot)
function showEntry(reason){
  const [title,message]={
    direct:['เปิด Dashboard ใน Telegram','เปิดแชท <b>Lekza Hermes Staging</b> ด้วยบัญชีที่ได้รับสิทธิ์ แล้วกดปุ่ม <b>Dashboard</b> ที่ด้านล่างของแชท'],
    denied:['กรุณาเปิด Dashboard อีกครั้ง','สิทธิ์อาจหมดอายุหรือบัญชีนี้ยังไม่ได้รับสิทธิ์ ปิด Mini App แล้วกด <b>Dashboard</b> ในแชทบอตด้วยบัญชีที่ได้รับสิทธิ์'],
    offline:['ยังโหลดข้อมูลไม่ได้','ตรวจการเชื่อมต่ออินเทอร์เน็ตแล้วลองอีกครั้ง หากยังไม่ได้ ให้ปิด Mini App แล้วเปิดใหม่จากแชทบอต']
  }[reason]
  const open=`<a class="primary" href="${botURL}" rel="noreferrer">${icon('send')}เปิดบอตใน Telegram</a>`
  const close=reason==='denied'&&typeof window.Telegram?.WebApp?.close==='function'
  const action=reason==='offline'?button('refresh','ลองอีกครั้ง','primary'):close?button('close-app','กลับไปที่แชทบอต','primary'):open
  main.innerHTML=`<section class="entry" aria-labelledby="entryTitle">
    <div class="entryArt">${brand}<span class="stage">Staging</span>
      <svg viewBox="0 0 480 90" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.5">
        <path fill="#234c79" d="M0 88V63h33V42h21v46h15V55h43v33h20V34h38v54h27V68h41v20h162V48h34v40h6V27h32v64H0Z"/>
        <path d="M8 74h15m52-9h30m-30 10h30m35-31h21m-21 10h21m-21 10h21m-21 10h21M262 88V34h90V10l-65 16h128l-63-16m-90 24h160v-8H262zM344 34v54h16V34m-16 4 16 15-16 15 16 15m-54-49v20m-5 8 5-8 5 8M422 48h12m-12 11h12m-12 11h12"/>
        <path stroke="#ffaf5b" stroke-width="5" d="M290 65h32"/><path fill="#326993" d="M226 89V77h85v12m52 0V63h29v26"/>
      </svg>
    </div>
    <div class="entryBody"><h1 id="entryTitle">${title}</h1><p>${message}</p>${action}
      <small>${reason==='direct'?'ค้นหาใน Telegram ด้วยชื่อ <bdi>@lekza_hermes_staging_bot</bdi>':'Lekza Hermes Staging'}</small>
    </div></section>`
}
let loading=false, lastSnapshot='', lastDate='', denied=false
function clearViewer(){
  denied=true
  if(dlg.open)dlg.close()
  dlg.innerHTML=$('aside').innerHTML=$('nav').innerHTML=''
  const toastNode=$('#toast')
  if(toastNode)toastNode.textContent=''
  current=null
  rows=[];source=[];companies={};owners={};jobs={}
  for(const k of Object.keys(names))delete names[k]
  company=project=query=asof=version=lastSnapshot=lastDate=''
  document.body.classList.add('entryMode')
  showEntry('denied')
}
function autoRefresh(){
  const app=window.Telegram?.WebApp
  if(document.hidden||app?.isActive===false||mode!=='telegram'||denied)return
  if(!app?.initData)return clearViewer()
  // Refresh authorization even during review. A successful read leaves editors alone.
  return connect(true)
}
async function connect(background=false){
  const tgApp=window.Telegram?.WebApp
  if(loading||denied)return
  if(!background){
    document.body.classList.add('entryMode')
    main.innerHTML='<div class="panel">กำลังตรวจสิทธิ์ Telegram…</div>'
    $('aside').innerHTML=$('nav').innerHTML=''
  }
  if(!tgApp?.initData)return showEntry('direct')
  loading=true
  try{
    if(!background)tgApp.ready()
    const res=await fetch(qa?'/api/qa':'/api/pilot',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({initData:tgApp.initData}),cache:'no-store',redirect:'error',
      signal:typeof AbortSignal!=='undefined'?AbortSignal.timeout?.(12000):undefined})
    if(denied)return
    if(res.status===403||res.status===401)return clearViewer()
    if(!res.ok)throw Error()
    const snapshot=await res.json()
    if(denied)return
    if(background&&(current||dlg.open||!['home','report'].includes(page)))return
    if(production?snapshot.scope!=='live-v1':qa?snapshot.scope!=='qa-v1':['live-v1','qa-v1'].includes(snapshot.scope))throw Error()
    if(!snapshot.companies||!snapshot.parent||!snapshot.names)throw Error()
    const fingerprint=JSON.stringify(snapshot)
    if(background&&!stale&&lastSnapshot===fingerprint&&lastDate===now())return
    const next=snapshot.rows.map(r=>({...r,category:categoryLabel(r.category)}))
    Ledger.totals(next)
    stale=!!snapshot.stale
    companies=snapshot.companies;owners=snapshot.parent
    jobs=snapshot.jobs||{}
    if(project&&!owners[project])project=''
    for(const k of Object.keys(names))delete names[k]
    Object.assign(names,snapshot.names)
    asof=new Date(snapshot.stamp*1000).toLocaleString('th-TH',{timeZone:'Asia/Bangkok',dateStyle:'short',timeStyle:'short'})
    source=next
    lastSnapshot=fingerprint
    lastDate=now()
    document.body.classList.remove('entryMode')
    if(mode==='telegram'){rows=source;render()}
    else{
      dataset('telegram')
      if(qa){
        const id=Object.keys(jobs).find(id=>jobs[id].state==='closed'&&names[id]==='Site B')
        if(id){company=owners[id];render();jobDetail(id)}
        return
      }
      quickAction(new URLSearchParams(location.search).get('menu'))
    }
  }catch{
    if(background){
      stale=true
      if(!current&&!dlg.open&&['home','report'].includes(page))render()
      return
    }
    document.body.classList.add('entryMode')
    showEntry('offline')
  }finally{
    loading=false
  }
}
function welcome(){
  document.body.classList.add('welcome')
  const start=button('home','เริ่มใช้งาน →','start')
  main.innerHTML=`<div class="cover"><header>${brand}<section>${button('welcome','หน้าแรก')}${button('features','ความสามารถ')}${button('guide','วิธีใช้งาน')}${button('chat','Telegram')}</section>${start}</header>
  <h2>Lekza<span>Works</span></h2><p class="sub">ระบบจัดการสลิปและงานรับเหมา</p>
  <figure><img src="hero.png" alt="LekzaWorks แชทส่งสลิปและแดชบอร์ดงานรับเหมา"></figure>
  <div class="launch"><h1>ผู้ช่วยที่ไม่เคยหลับ</h1><div>${button('guide',icon('list')+' วิธีใช้งาน','guide')}${start}</div></div></div>
  <div class="foot">เว็บทดลองส่วนตัว · ใช้ข้อมูลจำลองเท่านั้น ${button('chat','เปิด Telegram Staging ↗')}</div>`
  window.scrollTo(0,0)
}
if(live){
  if(production&&window.Telegram?.WebApp?.initData){
    document.addEventListener('visibilitychange',autoRefresh)
    window.addEventListener('focus',autoRefresh)
    window.Telegram.WebApp.onEvent?.('activated',autoRefresh)
    window.setInterval?.(autoRefresh,15000)
  }
  connect()
}
else welcome()
