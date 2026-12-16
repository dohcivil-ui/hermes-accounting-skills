import {test} from 'node:test'
import assert from 'node:assert/strict'
import {generateKeyPairSync,createHash,sign} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {DatabaseSync} from 'node:sqlite'
import worker,{owner} from './telegram.mjs'
const {privateKey,publicKey}=generateKeyPairSync('ed25519')
const key=publicKey.export({type:'spki',format:'der'}).subarray(-32).toString('hex')
const check=createHash('sha256').update('lekza-tg-pilot-261216/11/22').digest('hex')
const env={PILOT_BOT_ID:'11',PILOT_OWNER_CHECK:check,PILOT_VERIFY_KEY:key}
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
 assert.equal(closed,0)
 assert.equal(requests,1)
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
