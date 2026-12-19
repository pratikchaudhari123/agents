import assert from 'node:assert/strict';
import {decodePremium,retainPremium,summarizePremium} from '../premium_mover_math.mts';
const at=Date.parse('2026-12-07T05:00:00Z');
const ce={token:'123',expiry:'08DEC2026',side:'CE',strike:26000},pe={token:'124',expiry:'08DEC2026',side:'PE',strike:26000},later={token:'125',expiry:'15DEC2026',side:'PE',strike:26000};
const selected=new Map([[ce.token,ce],[pe.token,pe]]);
const frame=(token,ts,b,a,v)=>{
 const f=Buffer.alloc(379); f[0]=3; f[1]=2; f.write(token,2); f.writeBigInt64LE(BigInt(ts),35);
 f.writeBigInt64LE(BigInt(Math.round(b*100)),43); f.writeBigInt64LE(BigInt(v),67);
 for(const [off,flag,price] of [[147,1,b],[247,0,a]]){
  f.writeUInt16LE(flag,off);f.writeBigInt64LE(1n,off+2);f.writeBigInt64LE(BigInt(Math.round(price*100)),off+10);
 }
 return f;
};
const tick=(token,ts,b,a,v)=>decodePremium(frame(token,ts,b,a,v),2,selected,at);
assert.equal(decodePremium(frame('123',at,50,51,4),4,selected,at),null);
assert.equal(tick('123',at+5000,50,51,4),null);
assert.equal(tick('123',at,60,40,4).bid,null);
const samples=new Map();
for(const c of [ce,pe]){
 const h=new Map();samples.set(c.token,h);
 for(const [n,b,a,v] of [[5,9.9,10.1,10],[3,13.9,14.1,14],[1,17.9,18.1,18]]){
  retainPremium(h,tick(c.token,at-n*60000,b,a,v));
 }
}
const quotes=new Map([['123',tick('123',at,19.9,20.1,20)],['124',tick('124',at-6000,29.9,30.1,27)]]);
const run=(time=at,live=true)=>summarizePremium([ce,pe,later],selected,quotes,samples,true,time,live);
let p=run();
assert.deepEqual(p.coverage.map(x=>[x.total,x.requested,x.received,x.fresh]),[[2,2,2,1],[1,0,0,0]]);
assert.equal(p.leaders.CE.windows[5].percent,100);
assert.equal(p.leaders.CE.windows[3].change,6);
assert.equal(p.leaders.CE.windows[1].change,2);
assert.equal(p.leaders.CE.one_positive,true);
assert.equal(p.leaders.CE.movement.scenario_mid,22);
assert.equal(p.leaders.CE.movement.peak_mid,20);
assert.equal(run(at,false).rows[0].movement,undefined);
const history=samples.get('123');
retainPremium(history,tick('123',at-120000,43.9,44.1,16));
retainPremium(history,tick('123',at-20000,1,999,19)); // Wide, excluded from sampled high.
quotes.set('123',tick('123',at,15.9,16.1,22));
const collapse=run().rows[0].movement;
assert.equal(collapse.peak_mid,44);
assert.equal(collapse.hero,true);
assert.equal(collapse.scenario_mid,undefined);
quotes.set('123',tick('123',at,19.9,20.1,20));
assert.equal(p.leaders.PE,null);
assert.equal(p.rows[1].stale,true);
assert.equal(run(at,false).leaders.CE,null);
assert.equal(run(at+5001).leaders.CE,null);
assert.equal(summarizePremium([ce],selected,quotes,new Map(),true,at,true).rows[0].windows[5],null);
quotes.set('123',tick('123',at,5,18,20));
p=run();assert.equal(p.leaders.CE,null);assert.equal(p.rows[0].wide,true);
console.log('REPLAY PASS: decode, 1/3/5 minute ranking, crossed book, stale/reconnect gating, liquidity and expiry coverage');
