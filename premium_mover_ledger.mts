import { readFileSync, writeFileSync, renameSync, unlinkSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
const WINDOW=300000, GRACE=15000, FRESH=5000, CLOSE=15*60+30;
const firstSeen=new Map();
const activeTimeline=new Map();
const deadlines=new Map();
const auditWindow=new Map();

// Raw accepted ticks only. Exchange time must be strictly after the local lock.
export function observePaperQuote(file,market,q,received){
 const pending=activeTimeline.get(file)?.get(candidateKey(market,q));
 if(!pending||!sound({...q,stale:false},received))return;
 for(const t of pending){
  if(q.exchange_ms<=t.lock_ms||received>t.target_ms+GRACE)continue;
  if(!t.first&&!t.missing_before_restore&&received<=t.lock_ms+GRACE)t.first={ask:q.ask,exchange_ms:q.exchange_ms,received_ms:received};
  if(!t.exit&&q.exchange_ms>=t.target_ms)t.exit={bid:q.bid,ask:q.ask,exchange_ms:q.exchange_ms,received_ms:received};
 }
}
function collectTimeline(file,d,at,live){
 const index=new Map();let dirty=false;
 for(const r of d.records){
  const t=r.timeline;if(!t||t.state!=='pending')continue;
  const timelineId=file+":"+r.id;
  const queued=deadlines.get(timelineId);
  if(queued?.first&&!t.first){t.first=queued.first;dirty=true;}
  if(queued?.exit&&t.first){t.exit=queued.exit;t.state='matched';t.adverse_reversal=t.exit.bid<t.first.ask;t.midpoint_reversal=(t.exit.ask+t.exit.bid)/2<t.alert_mid;dirty=true;}
  else if(at>t.target_ms+GRACE){t.state=t.first?'missing_exit':'missing_first_ask';dirty=true;}
  if(t.state!=='pending'){deadlines.delete(timelineId);continue;}
  if(!live)continue;
  const k=candidateKey(r.market,r), bucket=index.get(k)||[];
  // A newly restored process cannot attest to the first unobserved quote.
  const entry=queued??{lock_ms:t.lock_ms,target_ms:t.target_ms,first:t.first??null,exit:null,missing_before_restore:at>t.lock_ms};
  deadlines.set(timelineId,entry);bucket.push(entry);index.set(k,bucket);
 }
 activeTimeline.set(file,index);
 return dirty;
}
function saveMoveWindow(file,d,at,markets,live){
 const interval=Math.floor(at/WINDOW)*WINDOW;
 let state=auditWindow.get(file),dirty=false;
 if(state&&state.interval!==interval){
  d.move_windows??=[];
  if(!d.move_windows.some(x=>x.interval===state.interval)){
   
   d.move_windows.push({interval:state.interval,samples:state.samples,first_sample_ms:state.first,last_sample_ms:state.last,
    markets:Object.fromEntries(['nifty','sensex'].map(m=>{
     const picks=[...state.events.values()].filter(x=>x.market===m),e=picks.filter(x=>x.eligible);
     return [m,{comparable:Object.values(state.comparable[m]).filter(Boolean).length,material:picks.length,eligible:e.length,
       captured:e.filter(x=>x.captured).length,missed:e.filter(x=>!x.captured).length,excluded:picks.length-e.length,
       exclusions:Object.fromEntries(['spread','volume','momentum','other'].map(k=>[k,picks.filter(x=>!x.eligible&&x.reason===k).length]))}];
    }))});
   if(d.move_windows.length>2200)d.move_windows.splice(0,d.move_windows.length-2200);dirty=true;
  }
  state=null;
 }
 if(!live){if(!state)auditWindow.delete(file);return dirty;}
 if(!state){state={interval,events:new Map(),comparable:{nifty:{},sensex:{}},samples:0,first:at,last:at};auditWindow.set(file,state);}
 state.samples++;state.last=at;
 const captures=new Set(d.records.slice(-8).filter(x=>x.timeline?.lock_ms>=interval).map(x=>candidateKey(x.market,x)));
 for(const [m,book] of Object.entries(markets??{})){
  if(!(m in state.comparable))continue;
  for(const r of book?.rows||[]){
   const w=r.windows?.[5];if(!sound(r,at)||!w||!Number.isFinite(w.percent)||!Number.isFinite(w.change))continue;
   const key=candidateKey(m,r);state.comparable[m][key]=true;
   if(w.change<=0||(w.change<1&&w.percent<20))continue;
   const narrow=(r.ask-r.bid)/((r.ask+r.bid)/2)<=.03&&r.ask-r.bid<=w.change;
   const reason=!narrow?'spread':!(w.volume_change>0)?'volume':!(r.one_positive===true&&r.windows?.[3]?.change>0)?'momentum':r.qualified?'eligible':'other';
   const prior=state.events.get(key);
   const eligible=reason==='eligible'||prior?.eligible===true;
   const captured=prior?.captured===true||captures.has(key);
   state.events.set(key,{market:m,eligible,reason,captured});
  }
 }
 return dirty;
}
const candidateKey=(m,r)=>[m,r.expiry,r.side,r.token,r.strike].join(':');
const groups=['nifty','sensex'].flatMap(market=>['CE','PE'].map(side=>[market,side]));
const valid=(x)=>typeof x==='number'&&Number.isFinite(x)&&x>0;
const sound=(r,now)=>r&&r.stale===false&&valid(r.bid)&&valid(r.ask)&&r.ask>=r.bid&&
 typeof r.token==='string'&&/^\d{1,20}$/.test(r.token)&&/^\d{2}[A-Z]{3}\d{4}$/.test(r.expiry)&&valid(r.strike)&&
 Number.isSafeInteger(r.exchange_ms)&&r.exchange_ms<=now&&now-r.exchange_ms<=FRESH;
const inside=(at)=>{
 const d=new Date(at+330*60000),m=d.getUTCHours()*60+d.getUTCMinutes();
 return d.getUTCDay()>=1&&d.getUTCDay()<=5&&m>=555&&m<CLOSE;
};
function load(file,mode){
 try{
  const d=JSON.parse(readFileSync(file,'utf8'));
  if(d.version!==1||d.mode!==mode||!Array.isArray(d.records)||d.records.some(r=>!r||typeof r.id!=='string'||!['pending','win','loss','flat','unscored'].includes(r.state)))
   throw new Error('Invalid or mismatched premium ledger');
  return d;
 }catch(e){if(e.code!=='ENOENT')throw e;return {version:1,mode,lastBucket:null,records:[]};}
}
// Summarize the existing ledger; never infer fills, costs, or forecast accuracy.
function periodBreakdown(records,market){
 const eligible=records.filter(r=>r.market===market&&Number.isSafeInteger(r.recorded_ms)&&r.recorded_ms>0);
 const day=r=>new Date(r.recorded_ms+330*60000).toISOString().slice(0,10);
 const days=[...new Set(eligible.map(day))].sort();
 const calc=n=>{
  const set=new Set(n?days.slice(-n):days),rows=eligible.filter(r=>set.has(day(r)));
  const matched=rows.filter(r=>['win','loss','flat'].includes(r.state)&&
   Number.isFinite(r.rupees)&&Number.isFinite(r.entry_ms)&&Number.isFinite(r.exit_ms)&&r.exit_ms>=r.due_ms);
  return {sessions:set.size,records:rows.length,matched:matched.length,wins:matched.filter(r=>r.state==='win').length,
   missed_exit:rows.filter(r=>r.state==='unscored'&&r.token).length,
   gross_premium_points:matched.length?Math.round(matched.reduce((x,r)=>x+r.rupees,0)*100)/100:null};
 };
 return {five:calc(5),twenty:calc(20),lifetime:calc(null)};
}
// Forward experiment only. The incumbent and paper execution path stay unchanged.
function lockHistoryChallenger(row,at,due,incumbent,baseline){
 const tri=row.windows?.[3]?.change, pct=row.windows?.[5]?.percent;
 if(!Number.isFinite(tri)||!Number.isFinite(pct))return {};
 const veto=pct>=20&&tri<=0;
 return {history_candidate_version:'wait-on-unconfirmed-surge-v1',history_candidate_issued_ms:at,history_candidate_target_ms:due,
  history_candidate_decision:veto?'WAIT':'SAME',history_candidate_mid:veto?baseline:incumbent,
  history_candidate_context:{three_min_change:tri,five_min_pct:pct}};
}
function historyCandidateScore(records,market){
 const issued=records.filter(r=>r.market===market&&r.history_candidate_version==='wait-on-unconfirmed-surge-v1');
 const paired=issued.filter(r=>Number.isFinite(r.history_candidate_error)&&Number.isFinite(r.forecast_error)&&Number.isFinite(r.unchanged_error));
 const sessions=new Set(paired.map(r=>new Date(r.recorded_ms+330*60000).toISOString().slice(0,10))).size;
 const avg=k=>paired.length?paired.reduce((n,r)=>n+r[k],0)/paired.length:null;
 const model=avg('forecast_error'),baseline=avg('unchanged_error'),candidate=avg('history_candidate_error');
 const wait=paired.filter(r=>r.history_candidate_decision==='WAIT');
 const pending=issued.filter(r=>r.state==='pending').length;
 return {paired:paired.length,sessions,pending,unscored:issued.length-paired.length-pending,
  incumbent_mae:model,unchanged_mae:baseline,candidate_mae:candidate,wait_count:wait.length,
  gains_missed:wait.filter(r=>r.rupees>0).length,losses_avoided:wait.filter(r=>r.rupees<0).length,
  evidence_ready:paired.length>=30&&sessions>=10,better_on_both:paired.length>0&&candidate<model&&candidate<baseline,
  promoted:false};
}
function lockedForecast(row,at,due){
 const one=row.windows?.[1]?.change,five=row.windows?.[5]?.change;
 if(!row.qualified||!valid(one)||!valid(five)||at>=due)return {};
 const baseline=(row.bid+row.ask)/2;
 const predicted=Math.round((baseline+Math.min(one,five))*100)/100;
 return {forecast_version:'momentum-shadow-v1',forecast_issued_ms:at,forecast_target_ms:due,forecast_mid:predicted,
   ...lockHistoryChallenger(row,at,due,predicted,baseline)};
}
function forecastScore(records,market){
 const issued=records.filter(r=>r.market===market&&r.forecast_version==='momentum-shadow-v1'&&valid(r.forecast_mid));
 const pairs=issued.filter(r=>Number.isFinite(r.forecast_error)&&Number.isFinite(r.unchanged_error));
 const avg=k=>pairs.length?Math.round(100*pairs.reduce((n,r)=>n+r[k],0)/pairs.length)/100:null;
 return {paired:pairs.length,pending:issued.filter(r=>r.state==='pending').length,unscored:issued.length-pairs.length-issued.filter(r=>r.state==='pending').length,
  model_mae:avg('forecast_error'),baseline_mae:avg('unchanged_error'),
  wins:pairs.filter(r=>r.forecast_error<r.unchanged_error).length,
  ties:pairs.filter(r=>r.forecast_error===r.unchanged_error).length,
  losses:pairs.filter(r=>r.forecast_error>r.unchanged_error).length};
}
function summarize(d){
 const counts={win:0,loss:0,flat:0,unscored:0,pending:0};
 for(const r of d.records)counts[r.state]++;
 const by_market=Object.fromEntries(['nifty','sensex'].map(market=>[market,
  {win:0,loss:0,flat:0,pending:0,no_entry:0,missed_exit:0}]));
 for(const r of d.records){
  const tally=by_market[r.market];if(!tally)continue;
  if(r.state==='unscored')tally[r.token?'missed_exit':'no_entry']++;
  else if(Object.hasOwn(tally,r.state))tally[r.state]++;
 }
 return {mode:d.mode,counts,by_market,history_challenger:Object.fromEntries(['nifty','sensex'].map(m=>[m,historyCandidateScore(d.records,m)])),forecast_scores:Object.fromEntries(['nifty','sensex'].map(m=>[m,forecastScore(d.records,m)])),periods:Object.fromEntries(['nifty','sensex'].map(m=>[m,periodBreakdown(d.records,m)])),recent:d.records.slice(-40).reverse()};
}
export function readPremiumLedger(file,mode='LIVE'){return summarize(load(file,mode));}
function save(file,d){
 const tmp=file+'.'+randomUUID()+'.tmp';
 try{writeFileSync(tmp,JSON.stringify(d),{mode:0o600,flag:'wx',flush:true});renameSync(tmp,file);}
 catch(e){try{unlinkSync(tmp);}catch{}throw e;}
}
export function advancePremiumLedger(file,at,markets,mode='LIVE',capture=true){
 if(!['LIVE','REPLAY'].includes(mode)||!Number.isSafeInteger(at))throw new Error('Invalid premium ledger clock');
 const d=load(file,mode),bucket=Math.floor(at/WINDOW)*WINDOW;
 let dirty=false;
 for(const [key,seen] of firstSeen)if(at-seen.last>60000)firstSeen.delete(key);
 if(capture)for(const market of ['nifty','sensex'])for(const current of markets?.[market]?.rows??[]){
  if(!sound(current,at)||!current.qualified||!current.one_positive||!(current.windows?.[3]?.change>0)||
    !(current.windows?.[5]?.change>=1||current.windows?.[5]?.percent>=20))continue;
  const key=file+':'+candidateKey(market,current),prior=firstSeen.get(key);
  firstSeen.set(key,{at:prior?.at??at,exchange_ms:prior?.exchange_ms??current.exchange_ms,last:at});
 }
 for(const r of d.records){
  if(r.state!=='pending'||at<r.due_ms)continue;
  const quote=markets?.[r.market]?.rows?.find(q=>q.token===r.token&&q.expiry===r.expiry&&q.strike===r.strike&&q.side===r.side);
  if(at<=r.due_ms+GRACE&&sound(quote,at)&&quote.exchange_ms>=r.due_ms&&inside(quote.exchange_ms)){
   const rupees=Math.round((quote.bid-r.entry_ask)*100)/100;
   r.state=rupees>0?'win':rupees<0?'loss':'flat';
   Object.assign(r,{exit_bid:quote.bid,exit_ms:quote.exchange_ms,rupees,percent:Math.round(rupees/r.entry_ask*10000)/100});
   if(valid(r.entry_bid)&&r.entry_bid<=r.entry_ask){
    const unchanged=(r.entry_bid+r.entry_ask)/2, actual=(quote.bid+quote.ask)/2;
    Object.assign(r,{exit_ask:quote.ask,unchanged_mid:unchanged,actual_mid:actual,
     unchanged_error:Math.round(Math.abs(actual-unchanged)*100)/100});
    if(r.forecast_version==='momentum-shadow-v1'&&valid(r.forecast_mid)&&Number.isSafeInteger(r.forecast_issued_ms)&&r.forecast_issued_ms<r.due_ms&&r.forecast_target_ms===r.due_ms)
     r.forecast_error=Math.round(Math.abs(actual-r.forecast_mid)*100)/100;
    if(Number.isFinite(r.forecast_error)&&r.history_candidate_version==='wait-on-unconfirmed-surge-v1'&&
       valid(r.history_candidate_mid)&&r.history_candidate_issued_ms===r.forecast_issued_ms&&r.history_candidate_target_ms===r.due_ms)
     r.history_candidate_error=Math.round(Math.abs(actual-r.history_candidate_mid)*100)/100;
   }
   dirty=true;
  }else if(at>r.due_ms+GRACE){r.state='unscored';r.reason='No fresh matched exit bid';dirty=true;}
 }
 if(capture&&(d.lastBucket===null||bucket>d.lastBucket)&&at-bucket<=GRACE&&inside(at)&&inside(at+WINDOW+GRACE)){
  d.lastBucket=bucket;dirty=true;
  for(const [market,side] of groups){
   const id=[bucket,market,side].join(':'), row=markets?.[market]?.leaders?.[side];
   const given=markets?.[market]?.rankings?.[side];
   const ranking=(Array.isArray(given)?given:[row]).slice(0,5)
    .filter(q=>sound(q,at)&&q.side===side)
    .map((q,i)=>({rank:i+1,expiry:q.expiry,strike:q.strike,quote_ms:q.exchange_ms,bid:q.bid,ask:q.ask,
     five_min_pct:Number.isFinite(q.windows?.['5']?.percent)?q.windows['5'].percent:null}));
   const base={id,market,side,recorded_ms:at,due_ms:at+WINDOW,ranking};
   if(!sound(row,at)||row.side!==side){
    d.records.push({...base,state:'unscored',reason:'No qualified leader with fresh entry ask'});continue;
   }
   d.records.push({...base,state:'pending',rank:1,token:row.token,expiry:row.expiry,strike:row.strike,
    detected_ms:firstSeen.get(file+':'+candidateKey(market,row))?.at??at,detected_exchange_ms:firstSeen.get(file+':'+candidateKey(market,row))?.exchange_ms??row.exchange_ms,
    alert_ms:null,alert_status:'No verified notification receipt',
    entry_ask:row.ask,entry_ms:row.exchange_ms,entry_bid:row.bid,due_ms:row.exchange_ms+WINDOW,...lockedForecast(row,at,row.exchange_ms+WINDOW),
    ...(row.qualified&&row.one_positive&&row.windows?.[1]?.change>0&&row.windows?.[3]?.change>0&&
      (row.windows[5].change>=1||row.windows[5].percent>=20)?{timeline:{lock_ms:at,alert_created_ms:at,delivery:null,
       alert_mid:(row.bid+row.ask)/2,target_ms:row.exchange_ms+WINDOW,state:'pending'}}:{}),
    rank_five_min_pct:Number.isFinite(row.windows?.['5']?.percent)?row.windows['5'].percent:null});
  }
 }
 dirty=collectTimeline(file,d,at,capture)||dirty;
 dirty=saveMoveWindow(file,d,at,markets,capture)||dirty;
 if(dirty)save(file,d);
 return summarize(d);
}
