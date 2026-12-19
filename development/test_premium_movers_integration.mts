import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {mkdtempSync,readFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {liveOptionStream} from '../angel_one_options_stream.mts';
import {advancePremiumLedger} from '../premium_mover_ledger.mts';
class Socket extends EventEmitter{
 static OPEN=1;
 static all=[];
 readyState=1;
 constructor(){super();Socket.all.push(this);}
 send(line,cb){this.sent=line;cb?.();}
 terminate(){this.emit('close');}
}
const at=Date.parse('2026-12-07T04:30:00Z');
let clock=at;
const real=Date.now;
const file=mkdtempSync(join(tmpdir(),'premium-mover-replay-'));
const state=join(file,'state.json'),paper=join(file,'paper.json');
const get=()=>JSON.parse(readFileSync(state,'utf8'));
const entry={token:'100',expiry:'08DEC2026',strike:25800,side:'CE'};
const frame=(ts,b,a,vol)=>{
 const f=Buffer.alloc(379);f[0]=3;f[1]=2;f.write('100',2);f.writeBigInt64LE(BigInt(ts),35);
 f.writeBigInt64LE(BigInt(b),43);f.writeBigInt64LE(BigInt(vol),67);
 for(const [offset,side,p] of [[147,1,b],[247,0,a]]){
  f.writeUInt16LE(side,offset);f.writeBigInt64LE(4n,offset+2);f.writeBigInt64LE(BigInt(p),offset+10);
 }
 return f;
};
const nap=(ms)=>new Promise(r=>setTimeout(r,ms));
const service={status:()=>({connected:true}),streamSelection:async(m,all)=>{
 assert.equal(all,true);
 if(m==='sensex')throw Error('fixture partial index');
 return {expiry:entry.expiry,contracts:[entry,{...entry,token:'101',expiry:'15DEC2026'}],headers:{'x-feed-token':'FIXTURE_ONLY'}};
}};
const main=liveOptionStream(state,Socket,service,{paperAdvance:(ms,markets,live)=>advancePremiumLedger(paper,ms,{nifty:markets.nifty.premium,sensex:markets.sensex.premium},'REPLAY',live)});
try{
 Date.now=()=>clock;
 clock=at-301000;
 main.start('nifty');
 await nap(15);
 let socket=Socket.all[0];
 socket.emit('open');
 assert.equal(JSON.parse(socket.sent).params.mode,3);
 clock=at-300000;socket.emit('message',frame(clock,980,1000,10),true);
 clock=at-60000;socket.emit('message',frame(clock,1080,1100,15),true);
 clock=at;socket.emit('message',frame(clock,1180,1200,20),true);
 await nap(1120);
 assert.equal(get().markets.nifty.premium.leaders.CE.strike,25800);
 assert.equal(get().markets.nifty.premium.coverage[1].fresh,0);
 assert.equal(get().markets.sensex.state,'unavailable');
 assert.ok(!readFileSync(state,'utf8').includes('FIXTURE_ONLY'));
 const missing=frame(0,9900,10000,99);
 const future=frame(at+900,9900,10000,99);
 const stale=frame(at-8000,9900,10000,99);stale.write('101',2);
 socket.emit('message',missing,true);
 socket.emit('message',frame(at,9900,10000,99),true);
 socket.emit('message',frame(at-400,9900,10000,99),true);
 socket.emit('message',stale,true);
 socket.emit('message',future,true);
 clock=at+1000;
 await nap(1120);
 const check=get().markets.nifty.premium;
 assert.equal(check.leaders.CE.ltp,11.8,'future packet must not replace the last valid mover');
 assert.equal(check.leaders.CE.exchange_ms,at);
 assert.equal(check.coverage[1].received,0,'stale packet cannot enter retained rows');
 clock=at+300000;
 socket.emit('message',frame(clock,1300,1320,28),true);
 await nap(1120);
 const won=get().paper.recent.find(x=>x.market==='nifty'&&x.side==='CE'&&x.state==='win');
 assert.equal(won.entry_ask,12);assert.equal(won.exit_bid,13);assert.equal(won.rupees,1);
 socket.emit('close');
 assert.equal(get().markets.nifty.premium.leaders.CE,null);
 clock+=6000;
 await nap(5160);
 assert.equal(Socket.all.length,2);
 socket=Socket.all[1];
 socket.emit('open');
 assert.equal(get().markets.nifty.premium.coverage[0].fresh,0);
 socket.emit('message',frame(clock,1320,1340,30),true);
 await nap(1120);
 assert.equal(get().markets.nifty.premium.leaders.CE,null);
 console.log('REPLAY integrated: 10:00 IST NIFTY 25800 CE ask ₹12; 10:05 bid ₹13 (+₹1, +8.33%); fresh coverage, partial index, reconnect, old history cleared.');
}finally{main.stop(); Date.now=real;rmSync(file,{recursive:true,force:true});}
