'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const js=fs.readFileSync(path.join(__dirname,'../static/dashboard.js'),'utf8');
const range=js.slice(js.indexOf('function liveOptionsContent('),js.indexOf('function liveOptionsPanel('));
const now=Date.parse("2026-12-07T04:30:00Z"), dt=new Date(now);
const ctx={
 optionStreamStates:{}, optionStreamAction:{}, watchedStates:['receiving','waiting'],
 Date:class extends Date {static now(){return now;}}, optionTimeIST:{format:()=>'10:00:00'},
 number:n=>String(n), el:(...args)=>args, p:text=>text, note:text=>text, actions:(...x)=>x,
 button:text=>text, link:text=>text, table:(columns,rows)=>({columns,rows})
};
vm.createContext(ctx);
vm.runInContext(range,ctx);
const row=(strike,age)=>({strike,ltp:80,side:'CE',change:-20,percent:-20,exchange_ms:+dt-age});
const recorded={state:'receiving',protocol:'dual-v1',summary_version:1,updated_ms:now-100,
 markets:{nifty:{state:'receiving',expiry:'TESTEXPIRY',expected:250,selected:200,requested:200,received:190,fresh:180,comparable:100,direction:{CE:{up:7,down:9,flat:45},PE:{up:4,down:11,flat:24}},movers:[row(26000,200),row(27000,6000)]},
  sensex:{state:'receiving',expiry:'TESTEXPIRY',expected:250,selected:250,requested:250,received:245,fresh:230,comparable:120,movers:[row(86000,200)]}}};
const render=key=>JSON.stringify(vm.runInContext('liveOptionsContent("'+key+'")',ctx));
ctx.optionStreamStates={nifty:recorded,sensex:recorded};
assert.match(render('nifty'),/200\/250 requested.*26000.*−₹20.00/);
assert.doesNotMatch(render('nifty'),/27000|86000/);
assert.match(render('sensex'),/86000/);
assert.match(render('nifty'),/Partial subscription/);
assert.match(render('nifty'),/CE 7 up \/ 9 down \/ 45 unchanged.*PE 4 up/);
recorded.updated_ms=now-5000;
assert.doesNotMatch(render('nifty'),/26000/);
assert.match(render('nifty'),/No ranking yet/);
recorded.updated_ms=now;
recorded.state='stopped';
assert.match(render('nifty'),/No live ranking/);
assert.doesNotMatch(render('nifty'),/26000/);
ctx.Date=class extends Date {static now(){return Date.parse('2026-12-06T04:30:00Z');}};
assert.match(render('nifty'),/Outside the live watch window/);
console.log('PASS compact market dashboard: scope, cap indication, stale and stopped rows withheld');
