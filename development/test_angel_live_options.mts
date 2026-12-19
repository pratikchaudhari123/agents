import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import {addObservation,allocateContracts,decodeAngelLtp,liveOptionStream,marketOpen,scoreMoves} from '../angel_one_options_stream.mts';
const now=Date.parse('2026-12-07T04:00:00Z');
assert.equal(marketOpen(now),true);
assert.equal(marketOpen(Date.parse('2026-12-06T04:00:00Z')),false);
const ce={token:'123456',strike:26000,side:'CE'}, pe={token:'123457',strike:26000,side:'PE'};
const known=new Map([[ce.token,ce],[pe.token,pe]]);
const frame=(token,type=2,at=now-200,price=4275)=>{
 const b=Buffer.alloc(51); b[0]=1;b[1]=type;b.write(token,2,'ascii');
 b.writeBigInt64LE(BigInt(at),35); b.writeBigInt64LE(BigInt(price),43);return b;
};
assert.deepEqual(decodeAngelLtp(frame(ce.token),2,known,now),{...ce,ltp:42.75,exchange_ms:now-200,received_ms:now});
assert.equal(decodeAngelLtp(frame(pe.token,4),4,known,now).side,'PE');
assert.equal(decodeAngelLtp(frame(ce.token,4),2,known,now),null);
assert.equal(decodeAngelLtp(frame('987650'),2,known,now),null);
assert.equal(decodeAngelLtp(frame(ce.token,2,now+2000),2,known,now),null);
assert.equal(decodeAngelLtp(frame(ce.token).subarray(0,50),2,known,now),null);
const contracts=Array.from({length:620},(_,i)=>({token:String(i+1),strike:25000+i,side:'CE'}));
assert.deepEqual(Object.values(allocateContracts({nifty:contracts,sensex:contracts})).map(a=>a.length),[500,500]);
assert.deepEqual(Object.values(allocateContracts({nifty:contracts,sensex:contracts.slice(0,20)})).map(a=>a.length),[620,20]);
const peers=new Map(), histories=new Map();
for(let i=0;i<13;i++){
 const token=String(i+1), history=new Map();
 histories.set(token,history);
 addObservation(history,{ltp:100,exchange_ms:now-61000});
 peers.set(token,{token,ltp:100+i,strike:25000+i,side:i%2?'CE':'PE',exchange_ms:now-1000});
}
peers.set('stale',{token:'stale',ltp:1000,exchange_ms:now-5010});
peers.set('ahead',{token:'ahead',ltp:1000,exchange_ms:now+100});
peers.set('unpaired',{token:'unpaired',ltp:1000,exchange_ms:now-800});
const scored=scoreMoves(peers,histories,now);
assert.equal(scored.fresh,14);
assert.equal(scored.comparable,13);
assert.equal(scored.movers.length,10);
assert.equal(scored.movers[0].change,12);
assert.equal(scored.movers[0].percent,12);
assert.equal(scored.movers.at(-1).change,3);
assert.equal(scoreMoves(peers,histories,now+6000).movers.length,0);
class Socket extends EventEmitter{
 static OPEN=1;
 static last;
 readyState=1;
 constructor(url,options){super();this.url=url;this.options=options;Socket.last=this;}
 send(data,cb){this.sent=data;cb?.();}
 terminate(){this.terminated=true;this.emit('close');}
}
const temp=mkdtempSync(join(tmpdir(),'jarvis-option-test-')), file=join(temp,'stream.json');
const original=Date.now;
const stream=liveOptionStream(file,Socket,{status:()=>({connected:true}),streamSelection:async()=>({
 expiry:'08DEC2026',contracts:[ce,pe],headers:{'x-feed-token':'FAKE_TEST_TOKEN'}
})},{mode:1});
try{
 Date.now=()=>now;
 assert.equal(stream.start('nifty').state,'preparing');
 assert.equal(stream.start('sensex').state,'preparing');
 await new Promise(resolve=>setImmediate(resolve));
 const socket=Socket.last;
 socket.emit('open');
 assert.equal(socket.url,'wss://smartapisocket.angelone.in/smart-stream');
 assert.deepEqual(JSON.parse(socket.sent).params.tokenList,[{exchangeType:2,tokens:[ce.token,pe.token]},{exchangeType:4,tokens:[ce.token,pe.token]}]);
 socket.emit('message',frame(ce.token,2,now-60200,4075),true);
 socket.emit('message',frame(pe.token,4,now-60150,8020),true);
 socket.emit('message',frame(ce.token),true);
 socket.emit('message',frame(pe.token,2,now-100,2080),true);
 socket.emit('message',frame(pe.token,4,now-150,7720),true);
 socket.emit('message',frame(ce.token,2,now-1000,500),true);
 await new Promise(resolve=>setTimeout(resolve,620));
 const safe=readFileSync(file,'utf8'), state=JSON.parse(safe);
 assert.equal(state.state,'receiving');assert.equal(state.markets.nifty.requested,2);assert.equal(state.markets.nifty.received,2); assert.equal(state.markets.sensex.requested,2);assert.equal(state.markets.sensex.received,1);
 assert.equal(state.markets.nifty.movers[0].ltp,42.75);
 assert.equal(state.markets.sensex.movers[0].ltp,77.20);
 assert.equal(state.markets.nifty.movers[0].change,2);
 assert.equal(state.markets.sensex.movers[0].change,-3);
 assert.equal(state.markets.nifty.comparable,1);
 assert.equal(statSync(file).mode & 0o777,0o600);assert.ok(!safe.includes('FAKE_TEST_TOKEN'));
 stream.stop();assert.ok(socket.terminated);
 assert.equal(JSON.parse(readFileSync(file)).state,'stopped');
 assert.equal(JSON.parse(readFileSync(file)).markets.nifty.movers.length,0);
 console.log('PASS one socket with both exchanges, same token isolated per exchange, stale-order rejection, no secrets, and shared stop');
}finally{stream.stop();Date.now=original;rmSync(temp,{recursive:true,force:true});}
