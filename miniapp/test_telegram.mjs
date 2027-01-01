import {test} from 'node:test'
import assert from 'node:assert/strict'
import {generateKeyPairSync,createHash,sign} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {DatabaseSync} from 'node:sqlite'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {fileURLToPath,pathToFileURL} from 'node:url'
import {execFileSync} from 'node:child_process'
import worker,{owner} from './telegram.mjs'
const {privateKey,publicKey}=generateKeyPairSync('ed25519')
const key=publicKey.export({type:'spki',format:'der'}).subarray(-32).toString('hex')
const check=createHash('sha256').update('lekza-tg-pilot-261216/11/22').digest('hex')
const env={PILOT_BOT_ID:'11',PILOT_OWNER_CHECK:check,PILOT_VERIFY_KEY:key}
test('live dashboard resumes in the current month, retains good totals on outages and clears on denial', async()=>{
 const events={},main={},dialog={},nodes={main,dialog,nav:{},aside:{},'meta[name="lekza-api"]':{}}
 let tick,calls=0,status=200
 const data={scope:'live-v1',stamp:1,companies:{TSK:'Alpha'},names:{a:'Site A'},parent:{a:'TSK'},rows:[]}
 const listen=(k,f)=>{events[k]=f}
 const ctx={window:{setInterval(fn,ms){tick=fn;assert.equal(ms,15000)},addEventListener:listen,scrollTo(){},
   Telegram:{WebApp:{initData:'synthetic',ready(){},onEvent:listen}}},
   document:{body:{classList:{add(){},remove(){}}},addEventListener:listen,querySelector:s=>nodes[s]},
   location:{search:''},URLSearchParams,fetch:async()=>{
     calls++
     return {ok:status===200,status,json:async()=>data}
   }}
 const script=readFileSync(new URL('./web/app.js',import.meta.url),'utf8').replace('const production=false','const production=true')
 runInNewContext(readFileSync(new URL('./web/ledger.js',import.meta.url),'utf8')+'\n'+script,ctx)
 await new Promise(resolve=>setImmediate(resolve))
 assert.equal(runInNewContext('period',ctx),'month')
 ctx.document.hidden=true
 await tick()
 ctx.document.hidden=false
 dialog.open=true
 await events.focus()
 dialog.open=false
 assert.equal(calls,2)
 data.rows.push({id:'abc',ref:'LK-00000001',date:new Date(Date.now()+7*3600000).toISOString().slice(0,8)+'01',
   confirmed:true,project:'a',amount:1234560,type:'expense',category:'labor'})
 await Promise.all([events.activated(),events.visibilitychange()])
 assert.equal(calls,3)
 assert.match(main.innerHTML,/฿12,345\.60/)
 status=503
 await tick()
 assert.match(main.innerHTML,/ยอดยังไม่อัปเดต/)
 assert.match(main.innerHTML,/฿12,345\.60/)
 status=200
 await tick()
 assert.doesNotMatch(main.innerHTML,/ยอดยังไม่อัปเดต/)
 dialog.innerHTML='Site A'
 dialog.open=true
 dialog.close=()=>{dialog.open=false}
 runInNewContext("current=source[0];page='list';query='Site A'",ctx)
 status=403
 await tick()
 await tick()
 assert.equal(calls,6)
 assert.equal(dialog.open,false)
 assert.equal(dialog.innerHTML,'')
 assert.equal(runInNewContext("source.length+rows.length+Object.keys(names).length+Object.keys(companies).length",ctx),0)
 assert.equal(runInNewContext("!!(current||query||version||lastSnapshot)",ctx),false)
 ctx.render()
 assert.doesNotMatch(main.innerHTML,/฿|Site A/)
 assert.match(main.innerHTML,/กรุณาเปิด Dashboard อีกครั้ง/)
})
test('isolated live build refuses pilot keys, QA and mixed-company data', async t=>{
 const dir=mkdtempSync(join(tmpdir(),'lekza-test-'))
 t.after(()=>rmSync(dir,{recursive:true,force:true}))
 execFileSync(process.execPath,[fileURLToPath(new URL('build.mjs',import.meta.url)),dir,'--live'],
   {env:{...process.env,LEKZA_LIVE_BOT_USERNAME:'example_live_bot'}})
 const {default:built}=await import(pathToFileURL(join(dir,'index.js')))
 const appText=await (await built.fetch(new Request('https://example.invalid/app.js'),{})).text()
 assert.match(appText,/t\.me\/example_live_bot/)
 assert.doesNotMatch(appText,/lekza_hermes_staging_bot/)
 const dialog={showModal(){}},main={}
 const nodes={main,dialog,nav:{},aside:{},'meta[name="lekza-api"]':{}}
 const ctx={window:{addEventListener(){},scrollTo(){},Telegram:{WebApp:{initData:'synthetic',ready(){}}}},
   document:{body:{classList:{add(){},remove(){}}},addEventListener(){},querySelector:s=>nodes[s]},
   location:{search:'?menu=list'},URLSearchParams,fetch:async()=>({ok:true,status:200,json:async()=>({
     scope:'live-v1',stamp:1,companies:{TSK:'Alpha'},names:{a:'Site A'},parent:{a:'TSK'},rows:[]})})}
 runInNewContext(readFileSync(new URL('./web/ledger.js',import.meta.url),'utf8')+'\n'+appText,ctx)
 await new Promise(resolve=>setImmediate(resolve))
 assert.match(ctx.settings(),/Alpha · Site A/)
 ctx.quickAction('slip')
 assert.match(dialog.innerHTML,/ส่งรูปสลิปของกิจการ/)
 assert.match(ctx.settings(),/โครงการของกิจการ/)
 assert.doesNotMatch(ctx.settings()+dialog.innerHTML,/สลิปทดสอบ|โครงการทดลอง|สมุดทดลอง/)
 const runtime={LIVE_BOT_ID:'33',LIVE_OWNER_CHECK:'mock',LIVE_VERIFY_KEY:key,
   LIVE_DB:{prepare(){return {bind(){return {run(){return {meta:{changes:1}}}}}}}}}
 const post=async (scope,companies,bindings=runtime,path='/api/snapshot')=>{
   const payload=JSON.stringify({scope,stamp:Math.floor(Date.now()/1000),rows:[],companies,parent:{}})
   const body=JSON.stringify({payload,signature:sign(null,Buffer.from(payload),privateKey).toString('base64url')})
   const response=await built.fetch(new Request('https://example.invalid'+path,{method:'POST',
     headers:{'Content-Type':'application/json','Content-Length':String(body.length)},body}),bindings)
   return response.status
 }
 assert.equal(await post('live-v1',{TSK:'Alpha'}),200)
 const separate={...runtime,LIVE_COMPANY:'TRM'}
 assert.equal(await post('live-v1',{TRM:'Beta'},separate),200)
 assert.equal(await post('live-v1',{TSK:'Alpha'},separate),403)
 assert.equal(await post('live-v1',{TRM:'Beta'},runtime),403)
 assert.equal(await post('live-v1',{TRM:'Beta',TSK:'Alpha'},separate),403)
 assert.equal(await post('live-v1',{other:'Beta'},{...runtime,LIVE_COMPANY:'other'}),403)
 assert.equal(await post('live-v1',{TSK:'Alpha'},env),403)
 assert.equal(await post('live-v1',{TSK:'Alpha',other:'Beta'}),403)
 assert.equal(await post('pilot-v1',{TSK:'Alpha'}),403)
 assert.equal(await post('qa-v1',{}),403)
 assert.equal(await post('live-v1',{},runtime,'/api/qa'),403)
})
test('direct visits stay outside the ledger and failed launches offer the right action',async()=>{
 const script=readFileSync(new URL('./web/app.js',import.meta.url),'utf8')
 for(const status of [0,403,503]){
   let calls=0
   const main={},window={addEventListener(){},Telegram:{WebApp:{
     initData:status?'synthetic':'',ready(){},close(){}
   }}}
   const document={body:{classList:{add(){}}},addEventListener(){},
     querySelector:s=>s==='main'?main:{}}
   runInNewContext(script,{window,document,Ledger:{},fetch:async()=>{
     calls++
     return {status,ok:false}
   }})
   await new Promise(resolve=>setImmediate(resolve))
   assert.equal(calls,status?1:0)
   assert.match(main.innerHTML,status===403?/data-action="close-app"/:
     status===503?/data-action="refresh"/:/href="https:\/\/t\.me\/lekza_hermes_staging_bot"/)
   assert.doesNotMatch(main.innerHTML,/฿|PILOT-0|<article/)
 }
})
test('six shortcuts use the authenticated snapshot without posting to chat',async()=>{
 const script=readFileSync(new URL('./web/app.js',import.meta.url),'utf8')
 const ledger=readFileSync(new URL('./web/ledger.js',import.meta.url),'utf8')
 let requests=0,closed=0,scrolled=false
 const main={},aside={},nav={},dialog={showModal(){this.open=true},close(){this.open=false}}
 const nodes={main,aside,nav,dialog,'.breakdown':{scrollIntoView(){scrolled=true}},'meta[name="lekza-api"]':{}}
 const document={body:{classList:{add(){},remove(){}}},addEventListener(){},querySelector:s=>nodes[s]}
 const window={addEventListener(){},scrollTo(){},Telegram:{WebApp:{initData:'synthetic',ready(){},close(){closed++}}}}
 const ctx={window,document,location:{search:'?menu=income'},URLSearchParams,fetch:async()=>{
   requests++
   return {ok:true,status:200,json:async()=>({stamp:1,names:{a:'A',b:'B'},parent:{a:'x',b:'y'},companies:{x:'X',y:'Y'},
     jobs:{a:{value:200,state:'active',canDelete:false},b:{value:75,state:'closed',canDelete:false}},
     rows:['income','expense'].map((type,i)=>({type,amount:100,confirmed:true,category:'<example>',project:i?'b':'a',date:new Date(Date.now()+7*3600000).toISOString().slice(0,10)}))})}
 }}
 runInNewContext(ledger+'\n'+script,ctx)
 await new Promise(resolve=>setImmediate(resolve))
 assert.match(main.innerHTML,/view:0/)
 assert.doesNotMatch(main.innerHTML,/view:1/)
 ctx.quickAction('expense')
 assert.match(main.innerHTML,/view:1/)
 assert.doesNotMatch(main.innerHTML,/view:0/)
 ctx.quickAction('list')
 assert.equal(main.innerHTML.match(/data-action="view:/g).length,2)
 ctx.quickAction('projects')
 assert.equal(scrolled,true)
 assert.equal(main.innerHTML.match(/data-action="quick:/g).length,6)
 ctx.quickAction('report')
 assert.match(main.innerHTML,/สรุปตามหมวด/)
 assert.doesNotMatch(main.innerHTML,/<example>/)
 ctx.jobDetail('a')
 assert.match(dialog.innerHTML,/ผลตามสัญญา .*>\+฿2 · 100.00%/)
 assert.match(dialog.innerHTML,/ต้นทุนยังไม่ครบ/)
 assert.match(dialog.innerHTML,/เหลือรับ <b>฿1/)
 assert.match(dialog.innerHTML,/doJob:close:a/)
 assert.doesNotMatch(dialog.innerHTML,/doJob:delete/)
 dialog.close()
 ctx.jobDetail('b')
 assert.match(dialog.innerHTML,/ผลตามสัญญา .*>฿-0.25 · -33.33%/)
 assert.match(dialog.innerHTML,/doJob:archive:b/)
 assert.doesNotMatch(dialog.innerHTML,/doJob:value/)
 dialog.close()
 let link
 nodes['#jobValue']={value:'123,450.01'}
 window.Telegram.WebApp.openTelegramLink=url=>{link=url}
 ctx.sendJob('value','a')
 assert.match(link,/\?start=job_value_a_12345001$/)
 assert.equal(closed,1)
 closed=0
 ctx.quickAction('slip')
 assert.match(dialog.innerHTML,/กลับไปส่งสลิปในแชท/)
 assert.match(dialog.innerHTML,/สลิปทดสอบ/)
 assert.match(ctx.settings(),/โครงการทดลอง/)
 assert.equal(closed,0)
 assert.equal(requests,1)
})

test('date filters agree across totals, graph, project, report and list without writes',async()=>{
 const events={},main={},plot={clientWidth:340},dialog={}
 const nodes={main,dialog,aside:{},nav:{},'#plot':plot,'meta[name="lekza-api"]':{}}
 const document={body:{classList:{add(){},remove(){}}},addEventListener(k,f){events[k]=f},querySelector:s=>nodes[s]}
 const window={addEventListener(){},scrollTo(){},Telegram:{WebApp:{initData:'synthetic',ready(){}}}}
 const row={date:'2026-12-19',recordedDate:'2027-01-01',confirmed:true,project:'a',category:'labor',amount:32125,type:'expense'}
 const rows=[row,{...row,recordedDate:null,amount:8100},{...row,project:'b',amount:1200}]
 const snapshot={stamp:1,names:{a:'Site A',b:'Site B'},companies:{x:'Alpha',y:'Beta'},parent:{a:'x',b:'y'},rows}
 const original=JSON.stringify(snapshot)
 let reads=0
 const ctx={window,document,location:{search:''},URLSearchParams,fetch:async path=>{
   assert.equal(path,'/api/pilot');reads++
   return {ok:true,status:200,json:async()=>snapshot}
 }}
 runInNewContext(['ledger','app'].map(n=>readFileSync(new URL('./web/'+n+'.js',import.meta.url),'utf8'))
   .join("\nLedger.today=()=>'2027-01-01'\n"),ctx)
 await new Promise(resolve=>setImmediate(resolve))
 const click=action=>events.click({target:{closest:()=>({dataset:{action}})}})
 const change=(id,value)=>events.change({target:nodes['#'+id]={id,value}})
 await change('company','x')
 click('report')
 assert.match(main.innerHTML,/ยืนยันแล้ว 0 รายการ/)
 click('basis:recordedDate')
 assert.match(main.innerHTML,/ยืนยันแล้ว 1 รายการ/)
 assert.match(main.innerHTML,/ไม่ทราบวันที่บันทึก 1 รายการ/)
 assert.match(main.innerHTML,/ค่าแรง.+จ่าย ฿321.25/)
 assert.match(main.innerHTML,/Site A.+จ่าย ฿321.25/)
 assert.doesNotMatch(main.innerHTML,/view:[12]/)
 click('home')
 assert.match(plot.innerHTML,/รายจ่าย ฿321.25/)
 assert.doesNotMatch(plot.innerHTML,/NaN|Infinity/)
 click('list')
 assert.match(main.innerHTML,/view:0/)
 click('view:0')
 assert.match(main.innerHTML,/วันที่บันทึก.*2570/)
 assert.match(main.innerHTML,/value="2026-12-19"/)
 click('back')
 await change('period','previous')
 assert.doesNotMatch(main.innerHTML,/view:0/)
 click('basis:date')
 assert.match(main.innerHTML,/ยืนยันแล้ว 2 รายการ/)
 await change('period','custom')
 nodes['#month']={value:'12'}
 await change('year','2026')
 click('report')
 assert.match(main.innerHTML,/จ่าย ฿402.25/)
 click('basis:recordedDate')
 await change('period','all')
 assert.match(main.innerHTML,/รวมในยอดสะสมแล้ว/)
 assert.match(main.innerHTML,/จ่าย ฿402.25/)
 click('home')
 assert.match(main.innerHTML,/กราฟไม่แสดง 1 รายการ/)
 assert.match(plot.innerHTML,/รายจ่าย ฿321.25/)
 assert.equal(JSON.stringify(snapshot),original)
 assert.equal(reads,1)
})

test('QA totals use the fixture date while the normal dashboard uses the Bangkok date',async()=>{
 const scripts=['ledger','app'].map(n=>readFileSync(new URL('./web/'+n+'.js',import.meta.url),'utf8'))
 for(const qa of [true,false]){
   const main={},nodes={main,nav:{},aside:{},'meta[name="lekza-api"]':{}}
   const document={body:{classList:{add(){},remove(){}}},addEventListener(){},querySelector:s=>nodes[s]}
   const window={addEventListener(){},scrollTo(){},Telegram:{WebApp:{initData:'synthetic',ready(){}}}}
   const snapshot={scope:qa?'qa-v1':'pilot-v1',stamp:1,names:{a:'Site A'},companies:{x:'Alpha'},
     parent:{a:'x'},rows:[{id:'1',ref:'LK-00000001',project:'a',type:'income',category:'installment',
       date:'2026-12-16',confirmed:true,amount:6000000}]}
   const ctx={window,document,location:{search:qa?'?qa=1':''},URLSearchParams,
     fetch:async()=>({ok:true,status:200,json:async()=>snapshot})}
   runInNewContext(scripts.join("\nLedger.today=()=>'2027-01-01'\n"),ctx)
   await new Promise(resolve=>setImmediate(resolve))
   for(const period of ['today','week','month']){
     const html=runInNewContext(`period='${period}'; dashboard(true)`,ctx)
     assert.ok(html.includes('ยืนยันแล้ว '+(qa?1:0)+' รายการ'),String(qa)+' '+period)
   }
 }
})

test('corrected slip, masked history and close totals in Telegram view',async()=>{
 const main={},dialog={showModal(){},close(){}}
 const nodes={main,aside:{},nav:{},dialog,'meta[name="lekza-api"]':{}}
 const document={body:{classList:{add(){},remove(){}}},addEventListener(){},querySelector:s=>nodes[s]}
 const window={addEventListener(){},scrollTo(){},Telegram:{WebApp:{initData:'synthetic',ready(){}}}}
 const rows=['expense','income'].map((type,i)=>({id:String(i),ref:'LK-0000000'+i,project:'b',type,
   date:'2026-12-16',category:i?'installment':'materials',confirmed:true,amount:i?6000000:7000000,
   history:i?[]:[{actor:'เจ้าของบัญชี',time:'2026-12-16T21:05:00+07:00',
     changes:[['company','Alpha','Beta'],['project','Site A','Site B'],['category','labor','materials']]}]}))
 const snapshot={stamp:1,names:{a:'Site A',b:'Site B'},companies:{x:'Alpha',y:'Beta'},parent:{a:'x',b:'y'},
   jobs:{a:{state:'active'},b:{value:10000000,state:'closed'}},rows}
 const ctx={window,document,location:{search:''},URLSearchParams,
   fetch:async()=>({ok:true,status:200,json:async()=>snapshot})}
 runInNewContext(['ledger','app'].map(n=>readFileSync(new URL('./web/'+n+'.js',import.meta.url),'utf8')).join('\n'),ctx)
 await new Promise(resolve=>setImmediate(resolve))
 ctx.jobDetail('b')
 for(const text of ['2 รายการ','+฿30,000','฿-10,000','฿40,000','฿60,000','฿70,000'])
   assert.ok(dialog.innerHTML.includes(text),text)
 ctx.review(rows[0])
 assert.match(main.innerHTML,/Alpha → Beta/)
 assert.match(main.innerHTML,/Site A → Site B/)
 assert.match(main.innerHTML,/ค่าแรง → ค่าวัสดุ/)
 assert.match(main.innerHTML,/เจ้าของบัญชี/)
 assert.match(main.innerHTML,/fieldset disabled/)
})
function proof(id=22){
 const user=JSON.stringify({id})
 const data='11:WebAppData\nauth_date=123456\nuser='+user
 return new URLSearchParams({user,auth_date:123456,signature:sign(null,Buffer.from(data),privateKey).toString('base64url')}).toString()
}
test('only a fresh signed proof for the expected bot and user',async()=>{
 assert.equal(await owner(proof(),env,123457,key),true)
 for(const p of [proof(23),proof()+'&user=2',proof().replace('123456','123455'),''])assert.equal(await owner(p,env,123457,key),false)
 assert.equal(await owner(proof(),env,123758,key),false)
 assert.equal(await owner(proof(),{...env,PILOT_BOT_ID:'12'},123457,key),false)
})
test('signed warnings retain good rows and original time, separately for QA and pilot',async()=>{
 const db=new DatabaseSync(':memory:')
 db.exec(readFileSync(new URL('./schema.sql',import.meta.url),'utf8'))
 const DB={prepare(sql){const stmt=db.prepare(sql);return {bind(...args){return {run(){return {meta:stmt.run(...args)}}}}}}}
 const stamp=Math.floor(Date.now()/1000)-5
 async function post(view){
   const payload=JSON.stringify(view),signature=sign(null,Buffer.from(payload),privateKey).toString('base64url')
   const body=JSON.stringify({payload,signature})
   const res=await worker.fetch(new Request('https://example.invalid/api/snapshot',{method:'POST',headers:{'Content-Type':'application/json','Content-Length':String(body.length)},body}),{...env,DB})
   assert.equal(res.status,200)
   return (await res.json()).updated
 }
 const read=table=>JSON.parse(db.prepare('SELECT payload FROM '+table+' WHERE slot=1').get().payload)
 for(const prefix of ['pilot','qa']){
   const view={scope:prefix+'-v1',stamp,rows:[{amount:250000}]},table=prefix+'_view'
   assert.ok(await post(view))
   const warning={scope:prefix+'-stale-v1',stamp:stamp+1}
   assert.ok(await post(warning))
   assert.deepEqual(read(table),{...view,stale:1})
   assert.equal(await post(view),false)
   assert.ok(await post({...view,stamp:stamp+2}))
   assert.equal(await post(warning),false)
   assert.equal(read(table).stale,undefined)
 }
 assert.equal(read('pilot_view').scope,'pilot-v1')
 db.close()
})
test('browser without Telegram, invalid proof and unsigned updates denied before DB access',async()=>{
 for(const path of ['/api/pilot','/api/qa','/api/snapshot']){
   const make=body=>new Request('https://example.invalid'+path,{method:'POST',headers:{'Content-Type':'application/json','Content-Length':'450'},body:JSON.stringify(body)})
   assert.equal((await worker.fetch(make({initData:proof(),payload:'{}'}),env)).status,403)
   assert.equal((await worker.fetch(new Request('https://example.invalid'+path),env)).status,403)
 }
})
