import {readFileSync,writeFileSync,mkdirSync} from 'node:fs'
import {resolve} from 'node:path'
const read=name=>readFileSync(new URL(name,import.meta.url),'utf8')
if(!process.argv[2])throw Error('Provide a new output directory')
const out=resolve(process.argv[2])
mkdirSync(out,{recursive:true})
const page=read('web/index.html').replace('<head>','<head><meta name="lekza-api" content="pilot"><script src="https://telegram.org/js/telegram-web-app.js?65"></script>')
const production=process.argv[3]==='--live'
if(process.argv[3]&&!production)throw Error('Unknown viewer mode')
let app=read('web/app.js')
if(production){
 const name=process.env.LEKZA_LIVE_BOT_USERNAME
 if(!/^[a-zA-Z0-9_]{2,29}bot$/i.test(name||'')||/staging/i.test(name))throw Error('Expected live bot username')
 app=app.replaceAll('lekza_hermes_staging_bot',name).replaceAll('Lekza Hermes Staging','Lekza')
   .replaceAll('Staging','Lekza').replace('const production=false','const production=true')
}
const contents={page,app,ledger:read('web/ledger.js'),css:read('web/ui.css')}
const code=read('telegram.mjs').replace('const production=false','const production='+production)+'\n'+Object.entries(contents).map(([name,data])=>'const '+name+'='+JSON.stringify(data)).join('\n')
writeFileSync(resolve(out,'index.js'),code,{flag:'wx'})
