const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const a=fs.readFileSync(process.argv[2]||'static/dashboard.js','utf8');
const c={};vm.createContext(c);vm.runInContext(a.slice(a.indexOf('const premiumUIState='),a.indexOf('function liveOptionsContent(')),c);
vm.runInContext(`this.result=(()=>{const at=10000;
 const row=(strike,side,change,percent,exchange_ms=9500)=>({strike,side,exchange_ms,windows:{'5':{change,percent}}});
 const r=[row(100,'CE',5,30), row(200,'CE',20,12),row(300,'PE',70,80),row(400,'CE',100,100,1000)];
 return [premiumViewRows(r,'CE','change',at,true).map(x=>x.strike),premiumViewRows(r,'CE','percent',at,true).map(x=>x.strike),
 premiumViewRows(r,'CE','percent',at,false).length,premiumViewRows(r,'CE','percent',at,false,'400').length];
 })()`,c);
assert.deepEqual(JSON.parse(JSON.stringify(c.result)),[[200,100],[100,200],0,1]);
console.log('PASS REPLAY: sorting per side, stale/closed ranking exclusion, exact strike search');

assert.equal(vm.runInContext('premiumAgeLabel({exchange_ms:9000},10000)',c),'1.0s old');
assert.equal(vm.runInContext('premiumAgeLabel({exchange_ms:11000},10000)',c),'Clock mismatch');
assert.equal(vm.runInContext('premiumAgeLabel({},10000)',c),'Awaiting tick');
