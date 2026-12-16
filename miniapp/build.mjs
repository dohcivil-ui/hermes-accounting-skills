import {readFileSync,writeFileSync,mkdirSync} from 'node:fs'
import {resolve} from 'node:path'
const read=name=>readFileSync(new URL(name,import.meta.url),'utf8')
if(!process.argv[2])throw Error('Provide a new output directory')
const out=resolve(process.argv[2])
mkdirSync(out,{recursive:true})
const page=read('web/index.html').replace('<head>','<head><meta name="lekza-api" content="pilot"><script src="https://telegram.org/js/telegram-web-app.js?65"></script>')
const contents={page,app:read('web/app.js'),ledger:read('web/ledger.js'),css:read('web/ui.css')}
const code=read('telegram.mjs')+'\n'+Object.entries(contents).map(([name,data])=>'const '+name+'='+JSON.stringify(data)).join('\n')
writeFileSync(resolve(out,'index.js'),code,{flag:'wx'})
