// Paper-only SNAP_QUOTE decoding and timestamped premium comparison.
const windows=[1,3,5];
export const priced=(n)=>Number.isFinite(n)&&n>0&&n<=1000000;
const safeVol=(n)=>Number.isSafeInteger(n)&&n>=0;
export const freshTick=(tick,at)=>!!tick&&Number.isSafeInteger(tick.exchange_ms)&&at>=tick.exchange_ms&&at-tick.exchange_ms<=5000;
export function decodePremium(frame, exchangeType, known, now) {
 if(!Buffer.isBuffer(frame)||frame.length!==379||frame[0]!==3||frame[1]!==exchangeType)return null;
 const token=frame.subarray(2,27).toString('ascii').split('\0')[0], contract=known.get(token);
 if(!contract)return null;
 const n=(offset)=>Number(frame.readBigInt64LE(offset));
 const exchange_ms=n(35), raw=n(43)/100, volume=n(67);
 if(!Number.isSafeInteger(exchange_ms)||exchange_ms<now-86400000||exchange_ms>now+1000)return null;
 // SmartAPI SNAP_QUOTE order-book flag: 1 buy (bid), 0 sell (ask).
 const bids=[],asks=[];
 for(let at=147;at<347;at+=20){
  const side=frame.readUInt16LE(at), quantity=n(at+2), price=n(at+10)/100;
  if((side===0||side===1)&&safeVol(quantity)&&quantity>0&&priced(price))(side===1?bids:asks).push(price);
 }
 let bid=bids.length?Math.max(...bids):null,ask=asks.length?Math.min(...asks):null;
 if(bid!==null&&ask!==null&&bid>ask){bid=null;ask=null;}
 if(!priced(raw)&&!priced(bid)&&!priced(ask))return null;
 return {...contract,ltp:priced(raw)?raw:null,bid,ask,volume:safeVol(volume)?volume:null,exchange_ms,received_ms:now};
}
const mid=t=>priced(t?.bid)&&priced(t?.ask)&&t.bid<=t.ask?(t.bid+t.ask)/2:null;
export function retainPremium(history,tick) {
 const slot=Math.floor(tick.exchange_ms/5000);
 if(!history.has(slot)||history.get(slot).exchange_ms<tick.exchange_ms)history.set(slot,tick);
 for(const key of history.keys())if(key<slot-63)history.delete(key);
}
export function summarizePremium(instruments,selected,quotes,histories,requested,at,live){
 const coverage={},rows=[],leaders={CE:null,PE:null},rankings={CE:[],PE:[]};
 for(const contract of instruments){
  const {expiry,token}=contract;
  const day=coverage[expiry]??={expiry,total:0,requested:0,received:0,fresh:0};
  day.total++;
  if(!selected.has(token))continue;
  if(requested)day.requested++;
  const tick=quotes.get(token);
  if(tick)day.received++;
  const fresh=live&&freshTick(tick,at);
  if(fresh)day.fresh++;
  const nowMid=mid(tick), spread=nowMid===null?null:tick.ask-tick.bid;
  const w={};
  for(const min of windows){
   w[min]=null;
   if(!fresh||nowMid===null)continue;
   const boundary=tick.exchange_ms-min*60000, step=Math.floor(boundary/5000);
   let prior=null;
   for(let s=step-2;s<=step+2;s++){
    const candidate=histories.get(token)?.get(s);
    if(candidate&&mid(candidate)!==null&&Math.abs(candidate.exchange_ms-boundary)<=10000&&
        (!prior||Math.abs(candidate.exchange_ms-boundary)<Math.abs(prior.exchange_ms-boundary)))prior=candidate;
   }
   if(!prior)continue;
   const ref=mid(prior), change=nowMid-ref;
   w[min]={change,percent:100*change/ref,reference_ask:prior.ask,reference_exchange_ms:prior.exchange_ms,volume_change:safeVol(tick.volume)&&safeVol(prior.volume)&&tick.volume>=prior.volume?tick.volume-prior.volume:null};
  }
  const wide=spread!==null&&w[5]!==null&&spread>Math.abs(w[5].change);
  const qualifies=Boolean(fresh&&w[5]?.percent>0&&w[5]?.volume_change>0&&spread!==null&&100*spread/nowMid<=3&&!wide);
  let peak=null,low=null;
  if(fresh&&nowMid!==null&&w[5]!==null&&spread/nowMid<=.03){
   peak={mid:nowMid,ms:tick.exchange_ms};low={...peak};
   for(const prior of histories.get(token)?.values()??[]){
    const p=mid(prior);
    if(prior.exchange_ms<tick.exchange_ms-300000||prior.exchange_ms>=tick.exchange_ms||
       p===null||(prior.ask-prior.bid)/p>.03)continue;
    if(p>peak.mid||(p===peak.mid&&prior.exchange_ms<peak.ms))peak={mid:p,ms:prior.exchange_ms};
    if(p<low.mid||(p===low.mid&&prior.exchange_ms<low.ms))low={mid:p,ms:prior.exchange_ms};
   }
  }
  const drop=peak&&peak.mid>nowMid?100*(peak.mid-nowMid)/peak.mid:null;
  const hero=Boolean(peak&&peak.mid>=20&&drop>=50&&w[1]?.change<0&&w[5]?.volume_change>0);
  const continuation=qualifies&&w[1]?.change>0?nowMid+Math.min(w[1].change,w[5].change):null;
  const movement=peak?{peak_mid:peak.mid,peak_ms:peak.ms,low_mid:low.mid,low_ms:low.ms,drop_pct:drop,hero,
   ...(continuation===null?{}:{scenario_mid:continuation})}:null;
  rows.push({...contract,...(movement?{movement}:{}),ltp:tick?.ltp??null,bid:tick?.bid??null,ask:tick?.ask??null,
    spread,volume:tick?.volume??null,exchange_ms:tick?.exchange_ms??null,stale:!fresh,windows:w,
    qualified:qualifies,one_positive:w[1]===null?null:w[1].change>0,wide});
 }
 for(const side of ['CE','PE']){
  rankings[side]=rows.filter(r=>r.qualified&&r.side===side)
   .sort((a,b)=>b.windows[5].percent-a.windows[5].percent||b.windows[5].change-a.windows[5].change||a.token.localeCompare(b.token)).slice(0,5);
  leaders[side]=rankings[side][0]||null;
 }
 return {coverage:Object.values(coverage),rows,leaders,rankings};
}
