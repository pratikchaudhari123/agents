import { decodePremium, freshTick, retainPremium, summarizePremium } from './premium_mover_math.mts';
import { writeFileSync, renameSync, readFileSync } from 'node:fs';
import { basename, dirname, join } from 'node:path';
import { randomUUID } from 'node:crypto';

export const marketOpen = (at = Date.now()) => {
 const local = new Date(at + 330 * 60000);
 const m = local.getUTCHours() * 60 + local.getUTCMinutes();
 return local.getUTCDay() >= 1 && local.getUTCDay() <= 5 && m >= 555 && m < 930;
};
export function streamTimeoutReason(at, lastBeat, subscribedAt, seenValidTick, timeout=35000) {
 if(at-lastBeat>timeout)return 'Angel One stream stopped responding.';
 if(subscribedAt!==null&&!seenValidTick&&at-subscribedAt>timeout)
  return 'Angel One heartbeat received, but no usable exchange book ticks arrived.';
 return null;
}
export function streamPacketResult(data,code,side,now,mode){
 if(!Buffer.isBuffer(data)||data.length!==(mode===3?379:51)||data[0]!==mode||data[1]!==code)return {reason:'unexpected_format'};
 if(!side.contracts.has(data.subarray(2,27).toString('ascii').split('\0')[0]))return {reason:'unknown_contract'};
 const tick=(mode===3?decodePremium:decodeAngelLtp)(data,code,side.contracts,now);
 if(!tick)return {reason:'invalid_quote'};
 if(!freshTick(tick,now)||!marketOpen(tick.exchange_ms))return {reason:'outside_fresh_window'};
 if((side.rows.get(tick.token)?.exchange_ms??0)>=tick.exchange_ms)return {reason:'duplicate_or_out_of_order'};
 if(mode===3&&(!(tick.bid>0)||!(tick.ask>=tick.bid)||!Number.isSafeInteger(tick.volume)))return {reason:'missing_two_sided_book_or_volume'};
 return {reason:'accepted',tick};
}
export function decodeAngelLtp(frame, exchangeType, known, received) {
 if (!Buffer.isBuffer(frame) || frame.length !== 51 || frame[0] !== 1 || frame[1] !== exchangeType) return null;
 const token = frame.subarray(2, 27).toString('ascii').split('\0')[0];
 const contract = known.get(token);
 if (!contract) return null;
 const exchange = Number(frame.readBigInt64LE(35));
 const ltp = Number(frame.readBigInt64LE(43))/100;
 if (!Number.isSafeInteger(exchange) || exchange < received - 86400000 || exchange > received + 1000 || ltp <= 0 || ltp > 1000000) return null;
 return {...contract, ltp, exchange_ms:exchange, received_ms:received};
}

// SmartAPI counts token+mode subscriptions. This connector uses one LTP mode/socket.
export const ANGEL_LTP_LIMIT=1000;
export function allocateContracts(selections, limit=ANGEL_LTP_LIMIT) {
 const keys=Object.keys(selections), kept=Object.fromEntries(keys.map(k=>[k,[]]));
 let remaining=Math.min(ANGEL_LTP_LIMIT, Math.max(0,limit));
 for(let i=0;remaining>0&&keys.some(k=>i<selections[k].length);i++)
  for(const k of keys)
   if(remaining>0&&i<selections[k].length){kept[k].push(selections[k][i]);remaining--;}
 return kept;
}
export function addObservation(history, tick) {
 const slot=Math.floor(tick.exchange_ms/5000);
 history.set(slot,{ltp:tick.ltp,exchange_ms:tick.exchange_ms});
 for(const key of history.keys())if(key<slot-15)history.delete(key);
}
export function scoreMoves(rows, histories, at) {
 let fresh=0, comparable=0, newest=null;
 const movers=[], direction={CE:{up:0,down:0,flat:0},PE:{up:0,down:0,flat:0}};
 for(const tick of rows.values()){
  const age=at-tick.exchange_ms;
  if(age<0||age>5000||!(tick.ltp>0))continue;
  fresh++;
  newest=Math.max(newest??0,tick.exchange_ms);
  let ref=null, error=5001;
  for(const saved of histories.get(tick.token)?.values()||[]){
   const distance=Math.abs(tick.exchange_ms-saved.exchange_ms-60000);
   if(distance<error){ref=saved;error=distance;}
  }
  if(!ref)continue;
  comparable++;
  const change=Math.round((tick.ltp-ref.ltp)*100)/100;
  if(Object.hasOwn(direction,tick.side))direction[tick.side][change>0?'up':change<0?'down':'flat']++;
  if(change===0)continue;
  movers.push({strike:tick.strike,side:tick.side,ltp:tick.ltp,exchange_ms:tick.exchange_ms,
   prior_ms:ref.exchange_ms,prior_ltp:ref.ltp,change, percent:100*change/ref.ltp});
 }
 movers.sort((a,b)=>Math.abs(b.percent)-Math.abs(a.percent)||Math.abs(b.change)-Math.abs(a.change)||a.strike-b.strike||a.side.localeCompare(b.side));
 return {fresh,comparable,newest_ms:newest,direction,movers:movers.slice(0,10)};
}

const CASH_INDEX={nifty:{type:1,token:'99926000'},sensex:{type:3,token:'99919000'}};
const istDay=ms=>new Date(ms+330*60000).toISOString().slice(0,10);
const istMinute=ms=>{const d=new Date(ms+330*60000);return d.getUTCHours()*60+d.getUTCMinutes();};
export function retainIndexSpot(series, tick, at){
 if(!freshTick(tick,at)||!marketOpen(tick.exchange_ms)||!Number.isFinite(tick.ltp)||tick.ltp<=0)return false;
 const end=series.at(-1);
 if(end&&istDay(end.exchange_ms)!==istDay(at))series.splice(0);
 if(series.at(-1)?.exchange_ms>=tick.exchange_ms)return false;
 const slot=Math.floor(tick.exchange_ms/30000);
 if(series.length&&Math.floor(series.at(-1).exchange_ms/30000)===slot)return false;
 series.push({exchange_ms:tick.exchange_ms,spot:tick.ltp});
 while(series.length>36)series.splice(series.findIndex(x=>istMinute(x.exchange_ms)>=570),1);
 return true;
}
// Require fresh, temporally comparable samples from after the reported gap.
export function recoverGapHorizons(gap,markets,at){
 if(!gap)return;
 for(const [m,leg] of Object.entries(markets)){
  if(!gap.recovered[m]||leg.state!=='receiving')continue;
  for(const h of [1,3,5])if(!gap.recovered[m][h]&&(leg.premium?.rows??[]).some(r=>
   r.stale===false&&at-r.exchange_ms>=0&&at-r.exchange_ms<=5000&&r.exchange_ms>=gap.noticed_ms&&
   r.windows?.[h]?.reference_exchange_ms>=gap.noticed_ms))
   gap.recovered[m][h]=at;
 }
}
export function liveOptionStream(output, WebSocket, service, {mode=3, paperAdvance, paperQuote, captureSpot=false}={}) {
 let ctx = null, lastStart = 0;
 const codes={nifty:2,sensex:4};
 const spotSamples={nifty:[],sensex:[]};let spotError=null;
 if(captureSpot)try{
  const data=JSON.parse(readFileSync(output,'utf8')),now=Date.now();
  for(const key of Object.keys(spotSamples)){
   const stored=data.spot_samples?.[key];
   if(!Array.isArray(stored)||stored.length>36)continue;
   const seen=new Set();
   spotSamples[key]=stored.filter(q=>q&&Number.isSafeInteger(q.exchange_ms)&&q.exchange_ms>0&&q.exchange_ms<=now&&
    istDay(q.exchange_ms)===istDay(now)&&marketOpen(q.exchange_ms)&&Number.isFinite(q.spot)&&q.spot>0&&
    !seen.has(Math.floor(q.exchange_ms/30000))&&seen.add(Math.floor(q.exchange_ms/30000))).sort((a,b)=>a.exchange_ms-b.exchange_ms);
  }
 }catch{}
 let failures=0,retry,lastReconnect=null;
 let feedGaps=[];
 try{const previous=JSON.parse(readFileSync(output,'utf8'));feedGaps=(previous.transport?.feed_gaps??[]).filter(x=>istDay(x.started_ms)===istDay(Date.now())).slice(-24);}catch{}
 let lastFlush=null;
 function gap(at,reason){
  if(!marketOpen(at))return;
  const prior=feedGaps.at(-1);
  if(prior&&Math.abs(prior.started_ms-at)<1000)return;
  if(prior&&['nifty','sensex'].some(m=>!prior.recovered[m][5]))prior.interrupted_again_ms??=at;
  feedGaps.push({started_ms:at,noticed_ms:Date.now(),reason,recovered:{nifty:{},sensex:{}}});
  if(feedGaps.length>24)feedGaps.shift();
 }
 const persist = job => {
  const target=join(dirname(output),'.'+basename(output)+'.tmp');
  const at=Date.now();
  const markets=Object.fromEntries(Object.entries(job.markets).map(([market,s])=>[market,{
   state:s.state,reason:s.reason,expiry:s.expiry,expected:s.expected||0,selected:s.contracts.size,requested:s.requested||0,received:s.rows.size,packet_checks:{...s.packetChecks},
   ...(job.state==='receiving'?scoreMoves(s.rows,s.histories,at):{fresh:0,comparable:0,newest_ms:null,movers:[]}),
   ...(mode===3?{premium:summarizePremium(s.instruments||[],s.contracts,s.rows,s.premiumHistory,
     s.requested>0,at,job.state==='receiving'&&marketOpen(at))}:{})
  }]));
  if(job.state==='receiving')recoverGapHorizons(feedGaps.at(-1),markets,at);
  let paper=null;
  if(paperAdvance&&mode===3){
   try{paper=paperAdvance(at,markets,job.state==='receiving'&&marketOpen(at));}
   catch{paper={state:'Paper ledger unavailable; local ranking continues.'};}
  }
  try {
   writeFileSync(target,JSON.stringify({state:job.state, reason:job.reason, updated_ms:at,summary_version:1,transport:{binary:job.binary||0,unknown_exchange:job.unknownExchange||0,heartbeat:job.heartbeat||0,history_started_ms:job.historyStartedMs,first_option_exchange_ms:job.firstOptionMs??null,last_reconnect:lastReconnect,feed_gaps:feedGaps},...(captureSpot?{spot_samples:Object.fromEntries(Object.entries(spotSamples).map(([m,q])=>[m,q.filter(v=>istDay(v.exchange_ms)===istDay(at))])),spot_status:spotError}:{}),markets,paper}),{mode:0o600});
   renameSync(target,output);
  } catch {
   if(ctx===job)stop('Local live quote display is unavailable.');
  }
 };
 function stop(reason='Both index streams stopped.') {
  clearTimeout(retry);retry=null;
  if(!ctx)return;
  const job=ctx;ctx=null;
  clearInterval(job.flush);clearInterval(job.ping);clearTimeout(job.end);
  job.state='stopped';job.reason=reason;
  for(const side of Object.values(job.markets)){
   if(side.state!=='unavailable'){side.state='stopped';side.reason=reason;}
  }
  job.socket?.terminate();
  persist(job);
 }
 function reconnect(job,reason) {
  if(ctx!==job)return;
  lastReconnect={at:Date.now(),reason};gap(lastReconnect.at,reason);
  stop(reason);
  if(mode!==3||!marketOpen()||!service.status().connected||failures>=2)return;
  failures++;
  retry=setTimeout(()=>{retry=null;if(!ctx)start('nifty',true);},5000*failures);
  retry.unref?.();
 }
 function start(market,automatic=false) {
  if(retry)return {state:'unavailable',reason:'Waiting for a bounded reconnect.'};
  if (!Object.hasOwn(codes,market)) return {state:'unavailable',reason:'Unsupported index.'};
  if (!service.status().connected) return {state:'unavailable',reason:'Reconnect Angel One in Jarvis first.'};
  if (!marketOpen()) return {state:'unavailable',reason:'Live watch runs during 09:15–15:30 IST trading hours.'};
  if(ctx)return {state:ctx.state};
  if(Date.now()-lastStart<5000)return {state:'unavailable',reason:'Wait five seconds before starting again.'};
  if(!automatic)failures=0;
  lastStart=Date.now();
  const job={historyStartedMs:lastStart,state:'preparing',reason:'Selecting current NIFTY and SENSEX CE/PE pairs.',markets:Object.fromEntries(
   Object.keys(codes).map(k=>[k,{state:'preparing',reason:'Loading the nearest current expiry.',contracts:new Map(),rows:new Map(),histories:new Map(),premiumHistory:new Map(),packetChecks:{}}]))};
  ctx=job;persist(job);
  if(ctx!==job)return {state:'unavailable',reason:'Local live quote display is unavailable.'};
  job.end=setTimeout(()=>{if(ctx===job)stop('Market watch reached its session limit.');},375*60000);
  void (async()=>{
   try{
    const names=Object.keys(codes);
    const selected=await Promise.allSettled(names.map(k=>service.streamSelection(k,mode===3)));
    if(ctx!==job)return;
    if(!marketOpen())return stop('Market window ended.');
    let headers;
    const selections={};
    names.forEach((k,i)=>{
     const side=job.markets[k], result=selected[i];
     if(result.status!=='fulfilled'){
      side.state='unavailable';
      side.reason=result.reason?.status===401?'Reconnect Angel One in Jarvis first.':
       result.reason?.status===409?'Reconnect to obtain an Angel One streaming token.':
       'Angel One did not supply current strikes for this index.';
      return;
     }
     const value=result.value;
     if(headers&&(value.headers.authorization!==headers.authorization||value.headers['x-feed-token']!==headers['x-feed-token']))
      throw new Error('Session changed between index selections.');
     headers=value.headers;
     side.expiry=value.expiry;
     side.instruments=value.contracts.map(row=>({...row,expiry:row.expiry||value.expiry}));
     selections[k]=side.instruments;
     side.expected=side.instruments.length;
     side.state='connecting';side.reason='Connecting to Angel One ticks.';

    });
    const front=Object.fromEntries(Object.entries(selections).map(([k,rows])=>[k,rows.filter(r=>r.expiry===job.markets[k].expiry)]));
    const capacity=ANGEL_LTP_LIMIT-(captureSpot&&mode===3?2:0);
    const kept=mode===3?allocateContracts(front,capacity):allocateContracts(selections);
    if(mode===3){
     const room=capacity-Object.values(kept).reduce((n,rows)=>n+rows.length,0);
     const later=allocateContracts(Object.fromEntries(Object.entries(selections).map(([k,rows])=>[k,rows.filter(r=>r.expiry!==job.markets[k].expiry)])),room);
     for(const k of Object.keys(kept))kept[k].push(...later[k]);
    }
    const tokenList=Object.entries(kept).filter(([,rows])=>rows.length).map(([k,rows])=>{
     job.markets[k].contracts=new Map(rows.map(row=>[row.token,row]));
     return {exchangeType:codes[k],tokens:[...job.markets[k].contracts.keys()]};
    });
    if(!tokenList.length)return stop('Neither index could be started. Check the messages below.');
    job.state='connecting';job.reason='Opening one Angel One connection.';persist(job);
    if(ctx!==job)return;
    const socket=new WebSocket('wss://smartapisocket.angelone.in/smart-stream',{
     headers,handshakeTimeout:12000,maxPayload:8192,followRedirects:false,perMessageDeflate:false
    });
    job.socket=socket;job.lastBeat=Date.now();job.subscribedAt=null;job.seenValidTick=false;
    socket.on('open',()=>{
     if(ctx!==job)return;
     job.state='waiting';job.reason='Connected. Waiting for exchange ticks.';
     for(const side of Object.values(job.markets))if(side.state==='connecting'){
      side.state='waiting';side.reason='Waiting for the first exchange tick.';
     }
     persist(job);
     if(ctx!==job)return;
     socket.send(JSON.stringify({correlationID:randomUUID().replaceAll('-','').slice(0,10),action:1,params:{mode,tokenList}}), error=>{
      if(ctx!==job)return;
      if(error)return stop('Angel One subscription request could not be sent.');
      job.subscribedAt=Date.now();
      for(const side of Object.values(job.markets))side.requested=side.contracts.size;
      if(captureSpot&&mode===3){
       job.cashCid=randomUUID().replaceAll('-','').slice(0,10);spotError=null;
       const tokenList=Object.values(CASH_INDEX).map(x=>({exchangeType:x.type,tokens:[x.token]}));
       socket.send(JSON.stringify({correlationID:job.cashCid,action:1,params:{mode:1,tokenList}}),err=>{
        if(ctx===job&&err){spotError='Spot subscription could not be sent';job.diagnosticDirty=true;}
       });
      }
      persist(job);
     });
    });
    socket.on('message',(data,binary)=>{
     if(ctx!==job)return;
     const now=Date.now();
     if(!binary){
      const message=data.toString().trim();
      if(message==='pong'){job.lastBeat=now;job.heartbeat=(job.heartbeat||0)+1;job.diagnosticDirty=true;return;}
      try{const val=JSON.parse(message);if(val.errorCode||val.errorcode||val.errorMessage){if(job.cashCid&&val.correlationID===job.cashCid){spotError='Spot subscription rejected';job.diagnosticDirty=true;}else stop('Angel One rejected the subscription.');}}catch{}
      return;
     }
     job.binary=(job.binary||0)+1;job.diagnosticDirty=true;
     const cash=captureSpot&&mode===3?(data[1]===1?'nifty':data[1]===3?'sensex':null):null;
     if(cash){
      const x=CASH_INDEX[cash];
      const tick=decodeAngelLtp(data,x.type,new Map([[x.token,{token:x.token}]]),now);
      if(tick&&retainIndexSpot(spotSamples[cash],tick,now))job.diagnosticDirty=true;
      return;
     }
     const market=data[1]===2?'nifty':data[1]===4?'sensex':null;
     if(!market){job.unknownExchange=(job.unknownExchange||0)+1;return;}
     const side=job.markets[market];
     const {reason,tick}=streamPacketResult(data,codes[market],side,now,mode);
     side.packetChecks[reason]=(side.packetChecks[reason]||0)+1;
     // Rejected frames must never change the last valid quote or its history.
     if(!tick)return;
     if(mode===3&&paperQuote)paperQuote(market,tick,now);
     if(!side.histories.has(tick.token))side.histories.set(tick.token,new Map());
     if(tick.ltp>0)addObservation(side.histories.get(tick.token),tick);
     if(mode===3){
      if(!side.premiumHistory.has(tick.token))side.premiumHistory.set(tick.token,new Map());
      retainPremium(side.premiumHistory.get(tick.token),tick);
     }
     job.lastBeat=now;job.firstOptionMs??=tick.exchange_ms;job.seenValidTick=true;job.dirty=true;side.rows.set(tick.token,tick);
     if(mode===1||freshTick(tick,now)){side.state='receiving';side.reason='Receiving exchange ticks.';}
    });
    socket.on('error',()=>{if(ctx===job)reconnect(job,'Angel One connection failed.');});
    socket.on('close',()=>{if(ctx===job)reconnect(job,'Angel One closed the connection.');});
    job.flush=setInterval(()=>{
     if(ctx!==job)return;
     const now=Date.now();
     if(!marketOpen(now))return stop('Market window ended.');
     if(lastFlush&&now-lastFlush>10000&&ctx===job)gap(lastFlush+500,'Collector timer gap; sleep or stall not independently attributed.');
     lastFlush=now;
     if(job.dirty&&(mode===1||Object.values(job.markets).some(s=>s.state==='receiving'))){job.state='receiving';job.reason='Connected to Angel One. Check each index for its own tick status.';job.dirty=false;}
     if(job.state==='receiving'||job.diagnosticDirty){job.diagnosticDirty=false;persist(job);}
    },500);
    job.ping=setInterval(()=>{
     if(ctx!==job)return;
     const timedOut=streamTimeoutReason(Date.now(),job.lastBeat,job.subscribedAt,job.seenValidTick);
     if(timedOut)return reconnect(job,timedOut);
     if(socket.readyState===WebSocket.OPEN)socket.send('ping');
    },10000);
   }catch{
    if(ctx===job)stop('Could not prepare both index subscriptions. Check the Angel One session.');
   }
  })();
  return {state:'preparing'};
 }
 return {start,stop};
}
