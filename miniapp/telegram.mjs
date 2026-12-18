const tgKey='e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d'
const production=false
const encode=s=>new TextEncoder().encode(s)
function fromHex(s) {
  if(!/^[0-9a-f]{64}$/.test(s))throw Error()
  return Uint8Array.from(s.match(/../g),b=>parseInt(b,16))
}
async function signed(key,message,signature) {
  if(!/^[A-Za-z0-9_-]{86}(==)?$/.test(signature))return false
  const sig=Uint8Array.from(atob(signature.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0))
  const pk=await crypto.subtle.importKey('raw',fromHex(key),'Ed25519',false,['verify'])
  return crypto.subtle.verify('Ed25519',pk,sig,encode(message))
}
async function owner(proof,env,now,telegramKey=tgKey) {
  if(typeof proof!=='string'||proof.length>8192||!/^\d+$/.test(env.PILOT_BOT_ID))return false
  const params=new URLSearchParams(proof)
  const keys=[...params.keys()]
  if(keys.length!==new Set(keys).size||keys.some(k=>!/^[a-zA-Z0-9_]+$/.test(k)||/[\r\n]/.test(params.get(k))))return false
  const stamp=Number(params.get('auth_date'))
  if(!Number.isSafeInteger(stamp)||stamp>now+15||now-stamp>300)return false
  const check=keys.filter(k=>!['hash','signature'].includes(k)).sort().map(k=>k+'='+params.get(k)).join('\n')
  if(!await signed(telegramKey,env.PILOT_BOT_ID+':WebAppData\n'+check,params.get('signature')))return false
  const uid=JSON.parse(params.get('user')).id
  if(!Number.isSafeInteger(uid)||uid<=0)return false
  const prefix=production?'lekza-live-v1/':'lekza-tg-pilot-261216/'
  const digest=await crypto.subtle.digest('SHA-256',encode(prefix+env.PILOT_BOT_ID+'/'+uid))
  return Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('')===env.PILOT_OWNER_CHECK
}
const headers={'Cache-Control':'private, no-store','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff','X-Robots-Tag':'noindex, nofollow'}
const deny=()=>new Response('Access denied',{status:403,headers})
function belongsTo(view,company){
  return Object.keys(view.companies).join()===company&&
    Object.entries(view.parent).every(([id,c])=>c===company&&id.startsWith(company+'-'))&&
    Object.keys(view.names||{}).every(id=>view.parent[id]===company)&&
    Object.keys(view.jobs||{}).every(id=>view.parent[id]===company)&&
    view.rows.every(r=>view.parent[r.project]===company)
}
function asset(data,type) {
  return new Response(data,{headers:{...headers,'content-type':type+'; charset=utf-8','Content-Security-Policy':"default-src 'none'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'"}})
}
const worker={
 async fetch(req,env){
   const path=new URL(req.url).pathname
   if(req.method==='GET'){
     if(path==='/')return asset(page,'text/html')
     if(path==='/ui.css')return asset(css,'text/css')
     if(path==='/ledger.js')return asset(ledger,'text/javascript')
     if(path==='/app.js')return asset(app,'text/javascript')
   }
   if(req.method!=='POST'||!req.headers.get('content-type')?.startsWith('application/json'))return deny()
   const now=Math.floor(Date.now()/1000)
   try{
     const company=env.LIVE_COMPANY??'TSK'
     if(production){
       if(!['TSK','TRM'].includes(company))return deny()
       if(path==='/api/qa'||!env.LIVE_DB||!env.LIVE_BOT_ID||!env.LIVE_VERIFY_KEY||!env.LIVE_OWNER_CHECK)return deny()
       env={DB:env.LIVE_DB,PILOT_BOT_ID:env.LIVE_BOT_ID,PILOT_OWNER_CHECK:env.LIVE_OWNER_CHECK,PILOT_VERIFY_KEY:env.LIVE_VERIFY_KEY}
     }
     const reading=path==='/api/pilot'||path==='/api/qa'
     const limit=reading?12288:250000
     if(!req.headers.has('content-length')||Number(req.headers.get('content-length'))>limit)return deny()
     const body=await req.json()
     if(reading&&await owner(body.initData,env,now)){
       const table=path==='/api/qa'?'qa_view':'pilot_view'
       const entry=await env.DB.prepare(`SELECT payload FROM ${table} WHERE slot=1`).first()
       if(!entry)return new Response('Waiting for staging',{status:503,headers})
       const saved=JSON.parse(entry.payload)
       if(saved.scope!==(production?'live-v1':path==='/api/qa'?'qa-v1':'pilot-v1'))return deny()
       if(production&&!belongsTo(saved,company))return deny()
       return Response.json(saved,{headers})
     }
     if(path==='/api/snapshot'&&typeof body.payload==='string'&&await signed(env.PILOT_VERIFY_KEY,body.payload,body.signature)){
       const view=JSON.parse(body.payload)
       if(production){
         if(!['live-v1','live-stale-v1'].includes(view.scope))return deny()
         if(view.scope==='live-v1'&&!belongsTo(view,company))return deny()
       }else if(['live-v1','live-stale-v1'].includes(view.scope))return deny()
       if(!Number.isSafeInteger(view.stamp)||Math.abs(now-view.stamp)>120)return deny()
       const qa=view.scope==='qa-v1'||view.scope==='qa-stale-v1'
       const table=qa?'qa_view':'pilot_view'
       if(view.scope==='pilot-stale-v1'||view.scope==='qa-stale-v1'||view.scope==='live-stale-v1'){
         // Preserve the verified data and its original display time. Only advance the event clock.
         const result=await env.DB.prepare(`UPDATE ${table} SET stamp=?,payload=json_set(payload,'$.stale',1) WHERE slot=1 AND stamp<=?`).bind(view.stamp,view.stamp).run()
         return Response.json({updated:result.meta.changes===1},{headers})
       }
       if(!['pilot-v1','qa-v1','live-v1'].includes(view.scope)||!Array.isArray(view.rows))return deny()
       const result=await env.DB.prepare(`INSERT INTO ${table}(slot,stamp,payload) VALUES(1,?,?) ON CONFLICT(slot) DO UPDATE SET stamp=excluded.stamp,payload=excluded.payload WHERE excluded.stamp>${table}.stamp`).bind(view.stamp,body.payload).run()
       return Response.json({updated:result.meta.changes===1},{headers})
     }
   }catch{}
   return deny()
 }
}
export {owner, signed}
export default worker
