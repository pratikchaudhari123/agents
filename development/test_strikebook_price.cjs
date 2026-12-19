'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const js=fs.readFileSync(require('node:path').join(__dirname,'../static/dashboard.js'),'utf8');
const ctx={number:String,niftyExpiry:value=>value==='expired'?-1:value==='current'?1:null};
vm.createContext(ctx);
vm.runInContext(js.slice(js.indexOf('function strikebookRows('),js.indexOf('function strikebookPrice(')),ctx);
const now=Date.parse('2026-12-07T04:30:00Z');
ctx.snapshot={spot:26040,data_state:'LIVE',expiry:'current',exchange_time:new Date(now-4000).toISOString(),
 strikes:[{strike:26000,call_ltp:50,call_bid:49,call_ask:50,call_volume:0,call_oi:400,put_ltp:0,put_volume:null},
 {strike:26050,call_ltp:61,put_ltp:17,put_bid:18,put_ask:17}]};
const evaluate=s=>JSON.parse(JSON.stringify(vm.runInContext(s,ctx)));
assert.equal(evaluate('strikebookRows(snapshot)')[0][0],'26050');
assert.deepEqual(evaluate('strikebookRows(snapshot,"26000","CE")'),[['26000','CE','₹50.00','₹49.00','₹50.00','2.00%','0','400']]);
assert.deepEqual(evaluate('strikebookRows(snapshot,"26000","PE")'),[['26000','PE','—','—','—','—','—','—']]);
assert.equal(evaluate('strikebookRows(snapshot,"26050","PE")')[0][5],'—');
assert.deepEqual(evaluate('strikebookRows(snapshot,"99999")'),[]);
assert.match(evaluate('strikebookSnapshotStatus(snapshot,'+now+')'),/saved snapshot · not streaming/);
assert.match(evaluate('strikebookSnapshotStatus(snapshot,'+(now+240000)+')'),/not live/);
assert.match(evaluate('strikebookSnapshotStatus(snapshot,'+(now-5000)+')'),/invalid · not live/);
ctx.snapshot.expiry='expired';
assert.match(evaluate('strikebookSnapshotStatus(snapshot,'+now+')'),/historical/);
console.log('PASS strikebook filters, metric availability and timestamp labels');
