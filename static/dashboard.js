'use strict';
const token=document.querySelector('meta[name="jarvis-token"]').content;
const main=document.querySelector('#main');
const navGroups=[
 ['Workspace',[['home','Home','⌂'],['chat','AI Chat','▤'],['missions','Mission Control','◎'],['workforce','Agent Workforce','◉'],['btc','BTC Research','₿'],['development','Development Studio','⌘']]],
 ['Intelligence',[['brain','Personal Brain','◈'],['projects','Projects','▱'],['research','Research Center','⌕'],['models','AI Models','✦']]],
 ['Operations',[['resources','Connected Resources','⌗'],['automations','Automations','◷'],['approvals','Approvals','◇'],['analytics','Analytics & Usage','▥'],['admin','Administration','⚙'],['settings','Settings','☷']]]
];
const pages=Object.fromEntries(navGroups.flatMap(group=>group[1]).map(item=>[item[0],item]));
const app={data:null,page:'home',signature:'',busy:false,stale:false,formBusy:false,history:[],cursor:null,historyLoaded:false,transient:[],brain:null,market:null};
const money=(value,places=2)=>Number.isFinite(value)?new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',minimumFractionDigits:places,maximumFractionDigits:places}).format(value):'Unavailable';
const number=value=>Number.isFinite(value)?value.toLocaleString():'—';
const when=value=>{
 if(!value)return '—';
 const date=new Date(typeof value==='number'?value*1000:value);
 return Number.isNaN(+date)?String(value):date.toLocaleString();
};
const nodes=(...items)=>items.flat(Infinity).filter(x=>x!==null&&x!==undefined&&x!==false);
function el(tag,attrs={},...children){
 const element=document.createElement(tag);
 for(const [key,value] of Object.entries(attrs)){
  if(key==='class')element.className=value;
  else if(key.startsWith('on'))element.addEventListener(key.slice(2),value);
  else if(key==='open')element.open=value;
  else element.setAttribute(key,String(value));
 }
 for(const child of nodes(children))element.append(child instanceof Node?child:document.createTextNode(String(child)));
 return element;
}
const p=(text,cls='muted')=>el('p',{class:cls},text);
const link=(text,page)=>el('a',{class:'button',href:'#'+page},text);
function sourceLink(text,url){
 try{const parsed=new URL(url);if(parsed.protocol==='https:')return el('a',{href:parsed.href,target:'_blank',rel:'noopener noreferrer'},text);}
 catch{}
 return text;
}
const button=(text,fn,primary=false)=>el('button',{type:'button',class:'button'+(primary?' primary':''),onclick:fn},text);
const actions=(...children)=>el('div',{class:'actions'},children);
const panel=(title,...children)=>el('section',{class:'panel'},el('div',{class:'panel-head'},el('h2',{},title)),children);
const grid=(...children)=>el('div',{class:'grid'},children);
const note=(text,error=false)=>el('div',{class:'banner'+(error?' error':'')},text);
const statusChip=value=>{
 const label=String(value||'unknown').replaceAll('_',' ');
 const style=/failed|error|unreachable|interrupted|stale|blocked/i.test(label)?'bad':
 /pending|queued|awaiting|partial|untested|unverified|paused|off/i.test(label)?'warn':
 /verified|healthy|completed|approved|reachable|idle|available/i.test(label)?'good':
 /running|connected|configuring|enabled/i.test(label)?'info':'';
 return el('span',{class:'chip '+style},label);
};
const metric=(label,value,detail)=>el('div',{class:'panel'},el('div',{class:'metric-label'},label),el('div',{class:'metric-value'},value),p(detail,'metric-detail'));
const metrics=(...children)=>el('div',{class:'grid metrics'},children);
const head=(title,description,...controls)=>el('div',{class:'page-head'},el('div',{},el('h1',{},title),p(description)),actions(controls));
function table(columns,rows,empty='No records have been reported.'){
 if(!rows.length)return p(empty);
 return el('div',{class:'table-wrap'},el('table',{},el('thead',{},el('tr',{},columns.map(c=>el('th',{scope:'col'},c)))),
 el('tbody',{},rows.map(row=>el('tr',{},row.map(value=>el('td',{},value)))))));
}
const detail=(title,content)=>el('details',{},el('summary',{},title),content);
function list(rows,empty='No activity has been reported.'){
 if(!rows.length)return p(empty);
 return el('ul',{class:'list'},rows.map(([title,subtitle,right])=>el('li',{},el('div',{},el('strong',{},title),p(subtitle,'small')),right)));
}
function registry(...types){return (app.data?.registry||[]).filter(row=>types.includes(row[0]));}
function json(value){try{return JSON.parse(value);}catch{return null;}}
function toast(text,error=false){
 const holder=document.querySelector('#toast');
 holder.replaceChildren(el('div',{class:error?'banner error':''},text));
 clearTimeout(toast.timer);toast.timer=setTimeout(()=>holder.replaceChildren(),5500);
}
async function request(path,payload){
 const response=await fetch(path,{method:payload===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',
  headers:{'X-Jarvis-Token':token,...(payload===undefined?{}:{'Content-Type':'application/json'})},
  body:payload===undefined?undefined:JSON.stringify(payload)});
 const value=await response.json();
 if(response.status===403&&path==='/status'){location.reload();throw Error('Dashboard session changed');}
 if(!response.ok&&!value.approval)throw Error(value.error||'Request failed');
 return value;
}
async function post(path,payload){
 if(app.formBusy)return null;
 app.formBusy=true;
 const previous=document.activeElement;
 if(previous instanceof HTMLButtonElement)previous.disabled=true;
 try{
  const result=await request(path,payload);
  if(result.approval){app.data.pending=result;location.hash='approvals';}
  else if(result.text)toast(result.text);
  if(path==='/approve')app.brain=null;
  await refresh(true);
  return result;
 }catch(error){toast(error.message,true);return null;}
 finally{app.formBusy=false;if(previous instanceof HTMLButtonElement)previous.disabled=false;}
}
function route(){
 const requested=location.hash.slice(1);
 const hash=requested==='chat/btc'?'chat':requested;
 if(hash==='chat'){app.btcChat=requested==='chat/btc';app.transient=[];}
 app.page=pages[hash]?hash:'home';
 document.querySelector('#section-name').textContent=pages[app.page][1];
 for(const a of document.querySelectorAll('.nav-link')){
  if(a.hash==='#'+app.page)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');
 }
 document.querySelector('#sidebar').classList.remove('open');
 document.querySelector('#menu').setAttribute('aria-expanded','false');
 render(true);
 if(app.page==='chat'&&!app.historyLoaded)loadHistory();
 if(app.page==='brain')loadSupplement('brain','/dashboard/brain');
 if(app.page==='admin'){app.quality=null;loadSupplement('quality','/dashboard/quality');}
 if(app.page==='btc'){loadSupplement('market','/dashboard/btc-history');loadSupplement('btcStrategy','/static/btc-strategy-summary.json');loadSupplement('btcQuant','/static/btc-quant-summary.json');loadSupplement('btcMinute','/static/btc-minute-summary.json');loadSupplement('btcAi','/static/btc-ai-summary.json');loadSupplement('btcLearning','/static/btc-learning-summary.json');loadSupplement('btcPaperLedger','/static/btc-paper-ledger.json');loadSupplement('btcCostReview','/static/btc-cost-review.json');loadSupplement('btcBalanced','/static/btc-balanced-review.json');loadSupplement('btcRecentTraining','/static/btc-recent-training.json');loadSupplement('btcDesk','/static/btc-desk-summary.json');loadSupplement('btcLogic','/static/btc-logic-review.json');}
 if(['workforce','resources'].includes(app.page))loadSupplement('angel','/dashboard/angel-one');
}
async function loadSupplement(key,path){
 if(app[key]||app[key+'Loading'])return;
 app[key+'Loading']=true;
 try{app[key]=await request(path);}
 catch(error){app[key]={error:error.message};}
 finally{app[key+'Loading']=false;render(true);}
}
function marketHealth(btc, at=Date.now()){
 if(!btc)return {state:'unknown',label:'BTC specialist has not been hired',detail:'Hire the specialist to start public market checks.'};
 if(btc.error)return {state:'failed',label:'BTC market check failed',detail:btc.error};
 if(!btc.monitoring)return {state:'paused',label:'BTC monitoring is off',detail:'Automatic checks are paused. A manual check is available in Agent Workforce.'};
 const seconds=at/1000;
 if((btc.due&&seconds-btc.due>45)||(btc.state==='running'&&seconds-btc.updated>90)){
  return {state:'overdue',label:'BTC monitoring is overdue',detail:'The next check did not finish on schedule. Review the specialist log.'};
 }
 const next=btc.due?'Next check: '+when(btc.due):'Check in progress.';
 const quoteAt=Date.parse(btc.evidence?.spot?.trade_at||'');
 if(!Number.isFinite(quoteAt))return {state:'waiting',label:'Waiting for the first verified BTC quote',detail:next};
 if(at-quoteAt>=180000)return {state:'aging',label:'BTC quote is aging between checks',detail:next+' The last saved quote is historical until refreshed.'};
 return {state:'current',label:'BTC monitoring on schedule',detail:next};
}
function announceMarket(health){
 const enabled=localStorage.getItem('jarvis-market-notifications')==='on';
 const critical=['failed','overdue'].includes(health.state);
 if(critical&&app.marketAlert!==health.state){
  toast(health.label+'. '+health.detail,true);
  if(enabled&&'Notification' in window&&Notification.permission==='granted'){
   try{
    const alert=new Notification(health.label,{body:health.detail,tag:'jarvis-btc-health'});
    alert.onclick=()=>{window.focus();location.hash='btc';alert.close();};
   }catch{}
  }
 }
 app.marketAlert=critical?health.state:null;
}
async function toggleMarketNotifications(){
 if(localStorage.getItem('jarvis-market-notifications')==='on'){
  localStorage.removeItem('jarvis-market-notifications');toast('Browser BTC notifications are off.');render(true);return;
 }
 if(!('Notification' in window)){toast('This browser does not support desktop notifications.',true);return;}
 try{
  if(await Notification.requestPermission()!=='granted'){toast('Browser permission was not granted.',true);return;}
  localStorage.setItem('jarvis-market-notifications','on');
  app.marketAlert=null;
  toast('Browser BTC notifications are enabled while Jarvis is open.');
  if(app.data)announceMarket(marketHealth(app.data.btc));
  render(true);
 }catch(error){toast(error.message,true);}
}
async function refresh(force=false){
 if(app.busy){if(force)app.refreshAgain=true;return;}
 app.busy=true;
 const connection=document.querySelector('#connection');
 try{
  const firstLoad=!app.data;
  const previousImport=app.data?.workers.find(w=>w[1]==='ChatGPT archive import');
  const data=await request('/status');
  const nextImport=data.workers.find(w=>w[1]==='ChatGPT archive import');
  if(nextImport?.[2]==='completed'&&(previousImport?.[0]!==nextImport[0]||previousImport?.[2]!==nextImport[2])){
   app.brain=null;
   if(app.page==='brain')loadSupplement('brain','/dashboard/brain');
  }
  const health=marketHealth(data.btc);
  const signature=JSON.stringify(data)+health.state;
  const changed=app.signature!==signature;
  if(app.page==='btc'&&app.data?.btc?.evidence?.spot?.trade_at!==data.btc?.evidence?.spot?.trade_at){
   app.btcQuant=null;setTimeout(()=>loadSupplement('btcQuant','/static/btc-quant-summary.json'),1200);
  }
  app.signature=signature;app.data=data;
  announceMarket(health);
  connection.textContent='● Dashboard connected';connection.removeAttribute('data-state');
  document.querySelector('#approval-link').dataset.pending=Boolean(data.pending.approval);
  if(firstLoad||app.stale||force||(changed&&app.page!=='chat'))render(firstLoad||force||app.stale);
  if(app.page==='development'){
   for(const details of main.querySelectorAll('details[data-mission][open]')){
    if(data.codex.some(m=>m.id===details.dataset.mission&&['queued','running','cancelling'].includes(m.status))){
     missionLog(details.dataset.mission,details.querySelector('div'));
    }
   }
  }
  app.stale=false;
 }catch(error){
  connection.textContent='Connection interrupted';connection.dataset.state='error';
  if(!app.stale)toast(error.message,true);
  app.stale=true;
  if(!app.data)main.replaceChildren(note('Jarvis is unavailable. The dashboard will retry automatically.',true));
 }finally{app.busy=false;if(app.refreshAgain){app.refreshAgain=false;refresh(true);}}
}
const workforceCount=()=>app.data.workers.filter(row=>['queued','running'].includes(row[2])).length+
 app.data.codex.filter(row=>['queued','running','cancelling'].includes(row.status)).length+
 (app.data.btc?.state==='running'?1:0);
function activity(limit=8){return list(app.data.events.slice(0,limit).map(([at,text])=>[text,when(at)]));}
function usageBars(rows,position){
 if(!rows.length)return p('No usage has been recorded.');
 if(rows.length===1)return el('div',{class:'single-usage'},el('div',{class:'metric-value'},number(rows[0][position])),p('Input tokens recorded on '+rows[0][0]+' UTC','small'));
 const max=Math.max(1,...rows.map(row=>row[position]||0));
 return el('div',{class:'bar-grid','aria-label':'Daily usage chart'},rows.slice(-10).map(row=>{
  const value=row[position]||0;
  const bar=el('div',{class:'bar',title:row[0]+': '+number(value)+' tokens'});
  bar.style.height=Math.max(2,Math.round(value/max*112))+'px';
  return el('div',{class:'bar-slot'},bar,el('span',{},row[0].slice(5)));
 }));
}
function lineChart(points,label='Historical BTC candle closing prices',timed=false){
 if(points.length<2)return p('Awaiting two completed closes for the chart.');
 const canvas=el('canvas',{class:'chart',role:'img','aria-label':label});
 requestAnimationFrame(()=>{
  if(!canvas.isConnected)return;
  const width=canvas.clientWidth||450,height=canvas.clientHeight||158,dpr=window.devicePixelRatio||1;
  canvas.width=width*dpr;canvas.height=height*dpr;
  const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);
  const style=getComputedStyle(canvas),color=style.getPropertyValue('--accent').trim(),line=style.getPropertyValue('--line').trim();
  const values=points.map(x=>x.close),min=Math.min(...values),max=Math.max(...values);
  const x=i=>8+(timed?(points[i].at-points[0].at)/(points.at(-1).at-points[0].at):i/(values.length-1))*(width-16);
  const y=value=>height-12-(value-min)/(max-min||1)*(height-24);
  ctx.strokeStyle=line;ctx.lineWidth=1;
  for(let i=1;i<=4;i++){ctx.beginPath();ctx.moveTo(0,i*height/5);ctx.lineTo(width,i*height/5);ctx.stroke();}
  ctx.beginPath();values.forEach((value,i)=>i?ctx.lineTo(x(i),y(value)):ctx.moveTo(x(i),y(value)));
  ctx.lineTo(width-8,height);ctx.lineTo(8,height);ctx.closePath();
  const fill=ctx.createLinearGradient(0,0,0,height);fill.addColorStop(0,color+'44');fill.addColorStop(1,color+'04');ctx.fillStyle=fill;ctx.fill();
  ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();
  values.forEach((value,i)=>i?ctx.lineTo(x(i),y(value)):ctx.moveTo(x(i),y(value)));
  ctx.stroke();
  if(timed){ctx.fillStyle=color;values.forEach((value,i)=>{ctx.beginPath();ctx.arc(x(i),y(value),2.5,0,Math.PI*2);ctx.fill();});}
 });
 return canvas;
}
const pagesView={};
function openCommand(text='',execute=false){
 location.hash='chat';
 setTimeout(()=>{
  const input=document.querySelector('#msg');
  if(execute&&text)sendChat(text);
  else if(input){input.value=text;input.focus();}
 },50);
}
function activeOperations(){
 const active=['queued','running','cancelling','configuring'];
 return [
  ...app.data.codex.filter(item=>active.includes(item.status)).map(item=>[item.prompt,'Codex · '+item.id.slice(0,10),link(item.status,'development')]),
  ...app.data.workers.filter(item=>active.includes(item[2])).map(([id,role,state])=>[role,'Worker · '+id.slice(0,10),link(state,'missions')]),
  ...(active.includes(app.data.btc?.state)?[['BTC research','Read-only specialist',link(app.data.btc.state,'btc')]]:[])
 ];
}
pagesView.home=()=>{
 const d=app.data,spot=d.btc?.evidence?.spot,latestImport=d.workers.find(row=>row[1]==='ChatGPT archive import');
 const attention=d.pending.approval?[
  ['Owner approval required',approvalNames[d.pending.tool]||d.pending.tool,link('Review','approvals')]
 ]:[];
 const market=marketHealth(d.btc);
 if(['failed','overdue','paused','aging'].includes(market.state))
  attention.push([market.label,market.detail,link('Inspect BTC','btc')]);
 const recent=d.events.filter(([,text])=>!text.startsWith('Archive import: verified')).slice(0,5);
 return [
  head('Jarvis Command Center','',link('System administration','admin')),
  el('section',{class:'hero command-hero'},el('div',{},el('h2',{},'Talk to Jarvis'),el('div',{class:'space'},button('Open AI Chat',()=>openCommand(),true)),
   actions(button('Check BTC',()=>openCommand('Show my BTC agent',true)),
    button('Inspect Docker',()=>openCommand('Check Docker',true)),link('NIFTY and SENSEX','workforce'),button('Search my history',()=>openCommand('Recall archive: ')),button('Suggest an improvement',()=>openCommand('Feedback for Jarvis: '))))),
  metrics(metric('Active work',number(workforceCount()),'Queued or running'),
   metric('Model',d.model,'OpenAI Responses'),
   metric('API estimate today',money(d.cost[0],4),'UTC day'),
   metric('Owner decisions',d.pending.approval?'1':'0','Pending approval')),
  grid(panel('Needs your attention',list(attention,'No owner decisions or specialist errors reported.'),link('Approvals','approvals')),
       panel('Active work',list(activeOperations(),'No missions are queued or running.'),link('Mission Control','missions'))),
  el('div',{class:'space'},grid(
   panel('Market and memory',list([
    ['BTC / USD',spot?money(spot.price_usd)+' · '+when(spot.trade_at)+' · '+market.detail:market.detail,link('Market desk','btc')],
    ['ChatGPT archive',latestImport?.[3]||'See archive administration',link('Personal Brain','brain')]
   ])),panel('Recent execution',list(recent.map(([at,text])=>[text,when(at)])),link('Activity and alerts','admin'))))
 ];
};
function messageNode(role,text){return el('article',{class:'message '+role},el('h3',{},role==='user'?'You':app.btcChat?'BTC Research Lead':'Jarvis'),el('div',{},text));}
function repaintChat(){
 const box=document.querySelector('#transcript');
 if(!box)return;
 const atBottom=box.scrollHeight-box.scrollTop-box.clientHeight<70;
 const children=(app.btcChat?(app.btcTranscript||[]):app.history).map(item=>messageNode(item.role,item.text));
 box.replaceChildren(...children,...app.transient.map(item=>messageNode(item.role,item.text)));
 if(!children.length&&!app.transient.length)box.append(p(app.historyLoaded?'Start a conversation.':'Loading conversation history…'));
 if(atBottom)box.scrollTop=box.scrollHeight;
 const older=document.querySelector('#older');
 if(older)older.hidden=app.btcChat||!app.cursor;
}
async function loadHistory(older=false){
 try{
  const result=await request('/dashboard/history'+(older?'?before='+app.cursor:''));
  app.history=older?[...result.messages,...app.history]:result.messages;
  app.cursor=result.before;app.historyLoaded=true;repaintChat();
 }catch(error){toast(error.message,true);}
}
async function askBtc(message){
 const desk=await request('/static/btc-desk-summary.json');
 const topics=[
  [/trend|direction|move|price/,0],[/volatil|risk/,1],[/support|resist|range/,2],
  [/break|revers/,3],[/volume/,4],[/liquid|funding|spread|interest|bid|ask/,5],
  [/histor|past|analog/,6],[/ac[c]?ur|forecast|predict|model|correct|uncertain|sure|confidence/,7],
  [/cost|profit|trade|entry|stop|target/,8],[/feed|fresh|stale|connect/,9]
 ];
 const selected=topics.filter(([pattern])=>pattern.test(message.toLowerCase())).map(([,index])=>index);
 const indices=selected.length?selected:desk.analysts.map((_,index)=>index);
 const researchQuestion=/experiment|hypothes|correction|trial|learning/.test(message.toLowerCase());
 const learning=indices.includes(7)||researchQuestion?
  await request('/static/btc-learning-summary.json').catch(()=>null):null;
 if(indices.includes(7)){
  const pct=value=>(100*value).toFixed(1)+'%';
  const evidence=Object.fromEntries((learning?.forward_audit||[]).map(row=>[
   row.horizon+' min',row.scored+' non-overlapping outcomes, '+pct(row.model.accuracy)+
   ' correct vs '+pct(row.baseline.accuracy)+' baseline'+
   (row.accuracy_interval?' (approx. 95% accuracy interval '+row.accuracy_interval.map(pct).join('–')+')':'')
  ]));
  const past=learning?.horizons?.['1'];
  const best=past?.models?.[past.candidate];
  if(best)evidence['Historical 1-min comparison']=pct(best.accuracy)+' correct over '+past.n_test+
   ' labels; exploratory, with overlapping labels and model selection on the comparison block.';
  evidence['Current direction confidence']='Unqualified. These intervals describe past accuracy and do not estimate the chance of the next move.';
  desk.analysts[7]={name:'Forecast auditor',evidence};
 }
 const stale=!app.data.btc?.monitoring||Date.now()/1000-desk.at>180||desk.state!=='running';
 const rows=indices.map(index=>desk.analysts[index]).map(a=>a.name+' — '+
  (Object.entries(a.evidence).map(([k,v])=>k+' '+String(v)).join(', ')||'Waiting for evidence'));
 return (stale?'Saved desk snapshot (live evidence unavailable)':'Latest verified desk snapshot')+
  ' · '+when(desk.at)+'\n\n'+rows.join('\n')+
  (researchQuestion&&learning?.autonomous_research?.length?'\n\nAutonomous research\n'+
   learning.autonomous_research.map(trial=>trial.name+' · '+trial.available+'/'+trial.required+
    ' fresh outcomes · '+(trial.decision||trial.state)).join('\n'):'')+
  '\n\nNO TRADE. Forecast results are paper research and can include several horizons for the same candle.';
}
async function sendChat(message){
 if(app.formBusy)return;
 app.formBusy=true;
 const input=document.querySelector('#msg'),send=document.querySelector('#send');
 if(send)send.disabled=true;
 app.transient=[{role:'user',text:message},{role:'assistant',text:'Working…'}];repaintChat();
 try{
  if(app.btcChat){
   let text;
   if(app.btcReasoning&&app.data.btc_contextual_chat){
    try{
     const response=await request('/chat',{message,scope:'btc_research'});
     if(response.scope!=='btc_research')throw new Error('BTC reasoning route unavailable');
     text=response.text;
    }catch(error){text='AI reasoning unavailable. Local evidence follows.\n\n'+await askBtc(message);}
   }else text=await askBtc(message);
   app.btcTranscript=[...(app.btcTranscript||[]),{role:'user',text:message},{role:'assistant',text}].slice(-80);
   app.transient=[];
   return;
  }
  const response=await request('/chat',{message});
  await loadHistory();
  if(response.approval){
   app.transient=[{role:'assistant',text:'This action needs your approval. Review it in Approvals.'}];
   toast('An owner decision is required. Open Approvals to review it.');
  }else if(response.text&&app.history.at(-1)?.text!==response.text){
   app.transient=[{role:'assistant',text:response.text}];
  }else app.transient=[];
 }catch(error){app.transient=[{role:'assistant',text:error.message}];if(input&&!input.value)input.value=message;}
 finally{app.formBusy=false;if(send)send.disabled=false;repaintChat();refresh();}
}
pagesView.chat=()=>{
 const transcript=el('div',{class:'chat panel',id:'transcript','aria-label':'Conversation history',role:'log'});
 const input=el('textarea',{id:'msg',rows:3,placeholder:'Ask a question or assign a mission'});
 const send=el('button',{type:'submit',class:'button primary',id:'send'},'Send');
 const form=el('form',{class:'composer',onsubmit:event=>{event.preventDefault();const text=input.value.trim();if(text&&!app.formBusy){input.value='';sendChat(text);}}},
  el('div',{class:'field',style:'flex:1'},el('label',{for:'msg'},'Message Jarvis'),input),send);
 requestAnimationFrame(()=>{repaintChat();transcript.scrollTop=transcript.scrollHeight;});
 const mode=el('nav',{'aria-label':'Chat agent',class:'actions'},
  el('a',{href:'#chat',class:'button'+(!app.btcChat?' primary':''),'aria-current':!app.btcChat?'true':null},'Jarvis'),
  el('a',{href:'#chat/btc',class:'button'+(app.btcChat?' primary':''),'aria-current':app.btcChat?'true':null},'BTC Research Lead'),
  app.btcChat&&app.data.btc_contextual_chat?el('label',{},el('input',{type:'checkbox',
   ...(app.btcReasoning?{checked:''}:{}),onchange:event=>{app.btcReasoning=event.target.checked;}}),' Use OpenAI reasoning'):null);

 return [head('AI Chat','Ask questions, retrieve context, or assign work.',el('button',{type:'button',class:'button',id:'older',onclick:()=>loadHistory(true)},'Load older messages')),el('div',{class:'field'},p('Chat agent','small'),mode),transcript,form];
};
function projectRows(){
 const discovered=registry('project').map(([,name,value,status,updated])=>[name,value,statusChip(status),when(updated)]);
 const btc=(app.data.btc?.projects||[]).map(item=>[item.name,item.location,statusChip('discovered'),item.permission]);
 return [...discovered,...btc];
}
function researchRows(){return registry('research source').map(([,url,title,status,updated])=>[sourceLink(title||url,url),status,when(updated)]);}
function workerTable(rows=app.data.workers){
 return table(['Worker','Status','Result','Action'],rows.map(([id,role,status,result])=>[
  el('div',{},el('strong',{},role),p(id.slice(0,10),'small')),statusChip(status),
  result?detail('View result',workerResult(result)):p('No result yet','small'),
  app.data.retryable_workers?.includes(id)?button('Retry once',()=>post('/dashboard/workers/'+encodeURIComponent(id)+'/retry',{})):'—'
 ]),'No worker jobs have been queued.');
}
function workerResult(result){
 const value=json(result);
 if(!value||typeof value!=='object')return el('pre',{},result);
 const sources=Array.isArray(value.sources)?value.sources:[];
 return el('div',{},value.analysis?p(value.analysis,'text-block'):null,
  value.audit?detail('Independent audit',p(value.audit,'text-block')):null,
  sources.length?list(sources.map(s=>[sourceLink(s.title||s.url||s,s.url||s),s.collected_at?when(s.collected_at):''])):null);
}
const indexExpiries={};
function quoteReview(data){
 if(!data)return note('No broker chain is available for analysis.');
 const exchangeAt=Date.parse(data.exchange_time||'');
 const fresh=data.data_state==='LIVE'&&Number.isFinite(exchangeAt)&&Date.now()-exchangeAt<=120000;
 const closest=[...data.strikes].sort((a,b)=>Math.abs(a.strike-data.spot)-Math.abs(b.strike-data.spot))[0];
 const spread=(ask,bid)=>Number.isFinite(ask)&&Number.isFinite(bid)&&ask>=bid?ask-bid:null;
 return el('div',{class:'space'},note(fresh?'Verified quote window. Compare both sides and spreads before using this snapshot.':
  'Review only: the broker chain is closed, stale, incomplete, or missing an exchange timestamp.'),
  closest?table(['Near-the-money strike','Call ask / spread','Put ask / spread'],[[
   number(closest.strike),number(closest.call_ask)+' / '+number(spread(closest.call_ask,closest.call_bid)),
   number(closest.put_ask)+' / '+number(spread(closest.put_ask,closest.put_bid))
  ]]):null,
  p('Ask prices are per unit. The displayed charges exclude fees; they are not a broker balance or an execution quote.','small'));
}
const btcDetail=(title,...children)=>detail(title,el('div',{},children));
function btcStrategyPanel(review){
 if(!review)return null;
 const pct=value=>Number.isFinite(value)?value.toFixed(2)+'%':'—';
 return panel('BTC strategy evaluation',
  note(review.qualified_on_historical_tests?'Passed historical filters; live validation still pending.':'No strategy qualified. Strategy signals are disabled.'),
  p(number(review.candles)+' five-minute BTCUSD candles · '+when(review.first_at)+' to '+when(review.last_at),'small'),
  table(['Rule','Calibration net','Held-out net','Held-out trades','Stress net'],review.results.map(item=>[
   item.strategy,pct(item.calibration.net_pct),pct(item.holdout.net_pct),number(item.holdout.trades),pct(item.stress.net_pct)
  ])),
  btcDetail('Method and cost assumptions',p('Held-out period starts '+when(review.holdout_from)+'. Assumed cost: '+
   review.fees_assumed_bps_per_side+' bps per side; stress: '+review.stress_bps_per_side+' bps per side. '+review.limitations,'small')));
}
function btcAiFreshness(data,latest,now=Date.now()/1000){
 const assessmentAge=latest?now-latest.candle:Infinity;
 const monitorAge=Number.isFinite(data?.checked_at)?now-data.checked_at:Infinity;
 const monitorHeartbeatFresh=monitorAge>=0&&monitorAge<=120;
 const monitorFresh=data?.state==='verified'&&monitorHeartbeatFresh;
 const monitorStatus=!data?'OpenAI monitor unavailable':data.state!=='verified'?
  (String(data.state).startsWith('degraded')?'OpenAI monitor degraded':'OpenAI monitor '+data.state):
  monitorAge<0?'OpenAI clock mismatch':monitorHeartbeatFresh?'OpenAI monitor fresh':'OpenAI monitor snapshot stale';
 const assessmentCurrent=!!latest&&monitorFresh&&assessmentAge>=0&&assessmentAge<=180;
 const assessmentStatus=!latest?'Awaiting assessment':latest.review_findings?.length?
  'Held for evidence review':assessmentCurrent?'Recent assessment':'Historical assessment';
 const monitorWarning=!data?'No OpenAI monitor heartbeat is recorded.':!monitorHeartbeatFresh?
  'No recent OpenAI monitor heartbeat.':data.state!=='verified'?
  'OpenAI monitor is '+(String(data.state).startsWith('degraded')?'degraded':'paused')+'.':
  latest&&!assessmentCurrent?'The saved OpenAI assessment is historical, not a current market read.':null;
 return {monitorHeartbeatFresh,monitorFresh,monitorStatus,assessmentCurrent,assessmentStatus,
  assessmentHistorical:!!latest&&(assessmentAge>180||assessmentAge<0),monitorWarning};
}
function btcAiPanel(data){
 const assessments=data?.assessments||[];
 const latest=assessments.find(row=>row.analysis);
 const freshness=btcAiFreshness(data,latest);
 const analogues=data?.historical;
 const lifecycle=data?.paper_lifecycle;
 const open=lifecycle?.open;
 const closed=lifecycle?.recent_closed||[];
 return panel('AI market assessment',
  actions(statusChip(freshness.monitorStatus),statusChip(freshness.assessmentStatus),
   latest&&latest.review_findings?.length&&freshness.assessmentHistorical?statusChip('Historical snapshot'):null),
  freshness.monitorWarning?note(freshness.monitorWarning+' BTC market-data freshness is reported separately.',true):null,
  latest?el('div',{},
   p(when(latest.candle)+' · '+latest.trigger,'small'),
   latest.review_findings?.length?
    note('Assessment held for evidence review. '+latest.review_findings.join(' '),true):
    el('div',{},freshness.assessmentCurrent?null:note('Historical assessment. Its saved interpretation is not current market guidance.',true),
     p(latest.analysis.interpretation)),
   btcDetail(latest.review_findings?.length?'Unverified model scenarios and follow-up':'Scenarios, counterevidence and research follow-up',list([
    ['Bull case',latest.analysis.bull_case],['Bear case',latest.analysis.bear_case],
    ['Counterevidence',latest.analysis.counter_evidence],['Research follow-up',latest.analysis.research_followup]
   ])),
   btcDetail('Market evidence used',table(['Measure','Value'],[
    ['Completed candle close',money(latest.evidence.close)],
    ...Object.entries(latest.evidence.return_pct_by_minute).map(([minutes,change])=>[minutes+'-minute return',change.toFixed(3)+'%']),
    ...latest.evidence.prior_strategy_holdouts.map(row=>[row.rule+' held-out net',row.net_pct.toFixed(2)+'%']),
    ['Model',latest.receipt?.model||'—'],['OpenAI requests',number(latest.receipt?.requests)],
    ['Tokens',number(latest.receipt?.input)+' in / '+number(latest.receipt?.output)+' out'],
    ['Recorded assessment spend',money(latest.receipt?.usd,6)]
   ]))):p('Waiting for an assessment from the existing OpenAI integration.'),
  analogues?btcDetail('Comparable historical conditions',p(number(analogues.matches)+' non-overlapping matches · '+when(analogues.as_of)+'. '+analogues.limitation,'small'),
    table(['Horizon','Median historical return'],Object.entries(analogues.median_return_pct).map(([m,value])=>[m+' minutes',value.toFixed(3)+'%']))):null,
  assessments.length?btcDetail('Assessment history and observed outcomes',table(['Snapshot','Status','Trigger','Observed 15-minute return'],assessments.map(row=>[
   when(row.candle),row.error?row.state+' · '+row.error:row.state,row.trigger,
   row.outcome==null?'—':row.outcome.toFixed(3)+'%'
  ]))):null,
  btcDetail('OpenAI evidence calls · read-only',table(['Tool','Saved at','Result','Evidence references'],
   (data?.tool_calls||[]).map(row=>[
    row.tool,when(row.created_at_utc),row.result?.error||
     (row.result?.freshness|| (row.result?.available===false?'Unavailable':row.result?.timeframe||'Recorded result')),
    number(row.evidence_refs?.length||0)
   ]),'No BTC tool calls have been recorded yet.')),
  btcDetail('Paper position lifecycle',p((lifecycle?.limitation||'No lifecycle journal summary is available.')+
   ' Journal monitor: '+(lifecycle?.health?.state||'unknown')+
   (lifecycle?.health?.last_success_utc?' · last successful check '+when(lifecycle.health.last_success_utc):''),'small'),
   p('Market stream: '+(lifecycle?.monitoring?.stream?.freshness||'unknown')+
    (Number.isFinite(lifecycle?.monitoring?.stream?.age_seconds)?' · last event '+number(lifecycle.monitoring.stream.age_seconds)+'s ago':'')+
    (lifecycle?.monitoring?.latest_trade?' · latest persisted BTC trade '+money(lifecycle.monitoring.latest_trade.price)+
     ' ('+lifecycle.monitoring.latest_trade.freshness+')':''),'small'),
   open?table(['State','Side','Entry','Last observed','Modeled mark','Stop','Target'],[[
    open.state,open.side,money(open.entry_price||open.planned_entry),
    money(open.last_observed_price),
    lifecycle?.monitoring?.mark_to_market?
     lifecycle.monitoring.mark_to_market.net_bps.toFixed(2)+' bps net · '+lifecycle.monitoring.mark_to_market.freshness:'unavailable',
    money(open.stop_loss),money(open.take_profit)
   ]]):p('No open paper position.'),
   open?p('Mark-to-market is modeled, unrealized, cost-adjusted paper P&L, not realized profit. Position observation: '+
    (lifecycle?.monitoring?.position_freshness||'unknown')+
    (Number.isFinite(lifecycle?.monitoring?.position_observation_age_seconds)?' · '+
     number(lifecycle.monitoring.position_observation_age_seconds)+'s since observation':'')+
    ' · data gaps since entry: '+number(lifecycle?.monitoring?.market_gaps_since_entry),'small'):null,
   table(['Closed at','Side','Entry','Exit','Reason','Net modeled bps'],closed.map(row=>[
    when(row.exit_at_utc||row.updated_at_utc),row.side,money(row.entry_price),money(row.exit_price),
    row.exit_reason||row.state,Number.isFinite(row.net_return_bps)?row.net_return_bps.toFixed(2):'—'
   ]),'No closed lifecycle trades recorded yet.')));
}
function btcLogicReview(data){
 if(!data)return null;
 const rows=Object.entries(data.replay).flatMap(([h,rules])=>Object.entries(rules).map(([rule,folds])=>[
  h+' min',rule,...folds.map(f=>f.mean_net_bps==null?'—':f.mean_net_bps.toFixed(2))
 ]));
 return btcDetail('Paper logic review',p(number(data.bars)+' candles · '+data.assumed_cost_bps+
  ' bps assumed round trip. '+data.limitation,'small'),
  table(['Horizon','Rule','Block 1 net bps/trade','Block 2 net bps/trade','Block 3 net bps/trade'],rows));
}
function btcDeskPanel(data){
 if(!data)return null;
 return panel(data.lead,
  p(number(data.observations)+' analysts reported evidence · '+when(data.at),'small'),
  table(['Analyst','Assignment','Status','Evidence'],data.analysts.map(a=>[
    a.name,a.task,statusChip(a.state),Object.entries(a.evidence).map(([k,v])=>k+' '+String(v)).join(' · ')||'—'
  ])));
}
function btcDelegationPanel(){
 const jobs=(app.data.workers||[]).filter(([,role])=>role==='BTC Forecast Auditor');
 if(!jobs.length)return null;
 return panel('BTC delegated experiments',table(['Job','Status','Experiment evidence'],jobs.map(([id,role,state,result])=>{
  const evidence=json(result);
  return [id.slice(0,10),statusChip(state),evidence?.statistics?
   el('div',{},p(evidence.hypothesis),p(evidence.verification),
    p(number(evidence.verified_facts.non_overlapping_outcomes)+' outcomes · Brier '+evidence.statistics.candidate_brier.toFixed(5)+
    ' candidate / '+evidence.statistics.incumbent_brier.toFixed(5)+' incumbent'),p(evidence.uncertainty,'small')):
   p(result||'Waiting for the worker.','small')];
 })));
}
function btcLearningPanel(data){
 if(!data)return panel('BTC model learning',p('Waiting for local training evidence.'));
 const fmt=value=>Number.isFinite(value)?value.toFixed(4):'—';
 const pct=value=>Number.isFinite(value)?(100*value).toFixed(2)+'%':'—';
 const horizons=Object.entries(data.horizons||{});
 const coverage=data.data_coverage;
 return panel('BTC model learning',
  p((data.run||'')+' · '+number(data.bars)+' verified BTCUSD bars'+(coverage?
   ' · '+pct(coverage.completeness_fraction)+' minute-grid coverage · '+
   number(coverage.missing_grid_minutes)+' missing grid minutes · '+
   number(coverage.contiguous_segments)+' contiguous segments':''),'small'),
  data.decision_journal?note('Append-only journal · '+number(data.decision_journal.issued)+' predictions · '+
   number(data.decision_journal.outcome_events)+' verified outcomes · '+
   number(data.decision_journal.legacy_outcomes_without_original_decision)+
   ' legacy outcomes lack original decision evidence'):null,
  data.error?note(data.error,true):null,
  data.direction_review?btcDetail('Three-state probabilities · shadow only',
   p('Cost-aware DOWN / SIDEWAYS / UP classification. Probabilities are research output, not trade signals or a qualified edge. Review as of '+
    when(data.direction_review.as_of_utc)+' · '+data.direction_review.limitation,'small'),
   table(['Frame','State','DOWN','SIDEWAYS','UP','Holdout n','Balanced accuracy','Candidate / baseline Brier'],
    Object.entries(data.direction_review.frames||{}).map(([frame,result])=>{
     const probs=result.current_forecast?.probabilities||{};
     const metrics=result.holdout_metrics;
     return [frame,result.state,
      result.state==='shadow evaluation only'?pct(probs.DOWN):'—',
      result.state==='shadow evaluation only'?pct(probs.SIDEWAYS):'—',
      result.state==='shadow evaluation only'?pct(probs.UP):'—',
      number(metrics?.samples),pct(metrics?.balanced_accuracy),
      metrics?fmt(metrics.multiclass_brier)+' / '+fmt(metrics.baseline_brier):'—'];
    }),'Waiting for the first daily direction review.')):null,
  btcDetail('Historical model comparisons',
   p('Candidates are selected across three expanding walk-forward folds with boundary-crossing labels purged and non-overlapping scores. Final holdout remains separate; this is not model promotion.','small'),
   el('div',{},p('Historical brackets assume '+number(data.assumed_round_trip_bps)+
    ' bps round trip. Funding and fills are unverified.','small'),
     table(['Horizon','Model','WF labels','Walk-forward Brier','Holdout labels','Holdout accuracy','Holdout Brier','Baseline Brier','Bracket net (bps)'],
      horizons.flatMap(([h,result])=>result.error?[[h+' min',result.error,'—','—','—','—','—','—','—']]:
      Object.entries(result.models).map(([name,m])=>[h+' min',name+(result.candidate===name?' · WF selected':''),
       number(result.n_validation),fmt(result.validation_brier?.[name]),number(result.n_test),pct(m.accuracy),
       fmt(m.brier),fmt(result.baseline.brier),number(m.bracket_net_bps)]))))),
  btcDetail('Selected candidate paper replay by direction',
   table(['Horizon','Model','LONG W/L · net bps','SHORT W/L · net bps','Gross bps','Net / 24-bps stress','Profit factor','Max drawdown'],
    horizons.flatMap(([h,result])=>{
     const performance=result.models?.[result.candidate]?.paper_performance;
     if(!performance)return [];
     const side=value=>number(value.wins)+' / '+number(value.losses)+' · '+number(value.net_bps);
     return [[h+' min',result.candidate,side(performance.LONG),side(performance.SHORT),
      number(performance.overall.gross_bps),number(performance.overall.net_bps)+' / '+
       number(performance.overall.stress_24bps_net_bps),
      Number.isFinite(performance.overall.profit_factor)?fmt(performance.overall.profit_factor):'—',
      number(performance.overall.max_drawdown_bps)]];
    }),'Waiting for selected candidate paper replays.')),
  btcDetail('All scored forecasts · may include overlapping windows',
   table(['Live horizon','Scored','Accuracy','Brier ↓','Baseline Brier','Simulated net (bps)'],
    (data.live||[]).map(row=>[row.horizon+' min',number(row.scored),pct(row.accuracy),fmt(row.brier),
     fmt(row.baseline_brier),number(row.hypothetical_net_bps)]))),
  data.forward_audit?.length?el('section',{},el('h3',{},'Non-overlapping forecast audit'),
   p('Same outcomes for the candidate and frozen baseline. Sample sizes and directional bias matter.','small'),
   table(['Horizon','Scored','Actual up','Model accuracy','Approx. 95% interval','Baseline accuracy','Model Brier','Baseline Brier'],
    data.forward_audit.map(row=>[row.horizon+' min',number(row.scored),number(row.up),pct(row.model.accuracy),
     row.accuracy_interval?.map(pct).join('–')||'—',pct(row.baseline.accuracy),fmt(row.model.brier),fmt(row.baseline.brier)]))):null,
  data.feedback?btcDetail('Prediction correction experiment',p(data.feedback.hypothesis),
   p('Incumbent Brier '+fmt(data.feedback.statistics.incumbent_brier)+' · Candidate Brier '+
     fmt(data.feedback.statistics.candidate_brier)+' · Baseline Brier '+fmt(data.feedback.statistics.baseline_brier)),
   p(data.feedback.uncertainty+' Decision: '+data.feedback.decision+'.','small')):null,
  data.verified_feedback?btcDetail('Verified follow-up experiment',
   p(data.verified_feedback.verification),
   p(number(data.verified_feedback.verified_facts.non_overlapping_outcomes)+' outcomes · Candidate Brier '+
     fmt(data.verified_feedback.statistics.candidate_brier)+' · Incumbent Brier '+
     fmt(data.verified_feedback.statistics.incumbent_brier)),p(data.verified_feedback.uncertainty,'small')):null,
  el('section',{},el('h3',{},'Autonomous research'),p('Local trials · No paid API calls · No automatic promotion','small'),
   table(['Trial','State','Fresh outcomes','Candidate / incumbent / baseline Brier','Decision'],
    (data.autonomous_research||[]).map(row=>[
     el('div',{},el('strong',{},row.name),p(row.hypothesis,'small'),
      p(number(row.discovery.misses)+' recorded misses · '+when(row.registered_at),'small')),
     statusChip(row.state),
     btcProgress(row.available,row.required,"calibration-"+row.registered_at),
     [row.candidate_brier,row.incumbent_brier,row.baseline_brier].map(fmt).join(' / '),
     row.decision||'Waiting for post-registration outcomes']),
    'Waiting for enough recorded misses to register the first trial.')),
  el('section',{},el('h3',{},'Prospective strategy experiments'),
   p('Paper fills only · 16 and 24 bps round trip · Pending fills are never counted as wins','small'),
   table(['Trial','State','Reserved windows','Fills','Net bps per fill','Decision'],
    (data.strategy_trials||[]).map(row=>[row.name,statusChip(row.state),
     btcProgress(row.windows.length,row.required,"strategy-"+row.registered_at),number(row.fills),(row.mean_net_bps||[]).map(fmt).join(' / ')||'—',
     row.decision||'Waiting for fresh outcomes']),'Waiting to register a trial.')),
  data.abstention?el('section',{},el('h3',{},'Forecast abstention test'),
   actions(statusChip(data.abstention.state),p('Registered '+when(data.abstention.registered_at),'small')),
   btcProgress(data.abstention.scored,data.abstention.required,'abstention-'+data.run),
   p(number(data.abstention.retained)+' forecasts retained · '+
     (data.abstention.scored?pct(data.abstention.retained/data.abstention.scored)+' coverage':'Awaiting outcomes')+
     ' · Neutral probability used when the candidate abstains.','small'),
   data.abstention.decision?p(data.abstention.decision+' · Retained accuracy '+pct(data.abstention.selected_accuracy)+
     ' · All-outcome Brier '+fmt(data.abstention.candidate_brier)+' candidate / '+
      fmt(data.abstention.incumbent_brier)+' current / '+fmt(data.abstention.baseline_brier)+' frozen baseline'):null):null,
  app.btcBalanced?btcDetail('Up and down model comparison',
   p(app.btcBalanced.state+' · '+number(app.btcBalanced.scored)+' scored outcomes','small'),
   table(['Model','Up recall','Flat/down recall','Balanced accuracy','Brier'],Object.entries(app.btcBalanced.results)
    .map(([name,row])=>[name,pct(row.up),pct(row.flat_or_down),pct(row.balanced),fmt(row.brier)])),
   p(app.btcBalanced.limitation,'small')):null,
  app.btcRecentTraining?btcDetail('Recent-data training comparison',
   p(number(app.btcRecentTraining.training)+' training examples · '+number(app.btcRecentTraining.scored)+
      ' non-overlapping five-minute outcomes','small'),
   table(['Model','Up recall','Flat/down recall','Balanced accuracy','Brier'],
    Object.entries(app.btcRecentTraining.results).map(([name,row])=>
     [name,pct(row.up),pct(row.flat_or_down),pct(row.balanced),fmt(row.brier)])),
   p(app.btcRecentTraining.limitation,'small')):null,
  btcLogicReview(app.btcLogic),
  (data.outcomes||[]).length?btcDetail('Recent model predictions versus actual outcomes',
   table(['Issued candle','Horizon','Decision','Up probability','Actual direction','Hypothetical net (bps)'],
    data.outcomes.map(row=>[when(row.candle+60),row.horizon+' min',row.action||'Legacy forecast',pct(row.probability),row.actual?'Up':'Flat or down',
     number(row.hypothetical_net_bps)]))):null);
}
function btcMinutePanel(data){
 if(!data||data.error&&!data.decision)return data?.state==='degraded'?
  panel('BTC one-minute intelligence',note('Minute feed is degraded. Signals remain disabled.',true)):null;
 const percent=value=>Number.isFinite(value)?(100*value).toFixed(2)+'%':'Awaiting outcome';
 const model=data.historical||{};
 const stream=data.data_quality?.market_stream||{};
 const storage=stream.storage||{};
 const eventAt=Date.parse(data.data_quality?.last_received_at_utc||'');
 const stale=data.state!=='fresh'||!Number.isFinite(eventAt)||Date.now()-eventAt>120000;
 const freshness=data.state==='conflicted'?'CONFLICTED':stale?'STALE':'Fresh';
 const streamAt=Number.isFinite(stream.last_event_received_utc)?stream.last_event_received_utc*1000:NaN;
 const streamState=!Number.isFinite(streamAt)||Date.now()-streamAt>15000?'STALE':stream.state;
 const books=(stream.orderbooks||[]).map(book=>book.instrument+': '+(book.valid?'verified':'invalid'));
 return panel('BTC one-minute intelligence',
  p(data.source+' · Completed '+when(data.last_at)+' · '+freshness, 'small'),
  table(['Measure','Value'],[
   ['Last completed close',money(data.close)],['Last hour observed range',money(data.hour_low)+'–'+money(data.hour_high)],
   ['Persisted Delta candle records (24h)',number(data.data_quality?.persisted_candle_events)],
   ['Unresolved missing candle minutes',number(data.data_quality?.unresolved_missing_minutes)],
   ['Conflicting recent candle minutes',number(data.data_quality?.conflicting_recent_minutes)],
   ['Last local market-data receipt',when(data.data_quality?.last_received_at_utc)],
   ['Delta WebSocket event stream',streamState+' · '+number(stream.persisted_events)+' stored · '+number(stream.gaps)+' disconnects; raw tick history is not backfillable'],
   ['BTC worker supervisor',stream.supervisor?stream.supervisor.state+' · '+
    Object.entries(stream.supervisor.children||{}).map(([name,state])=>name+': '+state).join(' · '):'Not installed'],
   ['Order-book validation',books.join(' · ')||'Awaiting BTCUSD snapshot'],
   ['Event persistence p95',Number.isFinite(stream.latency_ms?.p95)?number(stream.latency_ms.p95.toFixed(1))+' ms':'Awaiting samples'],
   ['Market database + WAL',Number.isFinite(storage.database_bytes)?((storage.database_bytes+storage.wal_bytes)/1048576).toFixed(1)+' MB':'—'],
   ['Free disk',Number.isFinite(storage.free_disk_bytes)?(storage.free_disk_bytes/1073741824).toFixed(1)+' GB':'—'],
   ['Raw market payload (24h)',Number.isFinite(storage.raw_payload_bytes_24h)?(storage.raw_payload_bytes_24h/1048576).toFixed(2)+' MB · '+number(storage.events_24h)+' events':'—'],
   ['Model version',data.model],['Historical held-out accuracy',percent(model.holdout_accuracy)+' · '+number(model.holdout)+' labels'],
   ['Historical baseline',percent(model.baseline_accuracy)],['Live paper accuracy',percent(data.paper_accuracy)+' · '+number(data.paper_scored)+' scored'],
   ['Live Brier score',number(data.paper_brier)],['Paid model calls in minute loop',number(data.model_api_calls)]
  ]),
  btcDetail('Recent paper outcomes',table(['Issued','Target close','Actual close','State'],data.forecasts.map(row=>[
   when(row.issued),when(row.target),money(row.observed),statusChip(row.state)]))),
  p('Direction classification is research-only. It does not measure profitability, signal execution, or independent trade qualification.','small'));
}
function btcQuantPanel(result){
 if(!result||result.error)return null;
 const pct=value=>Number.isFinite(value)?value.toFixed(2)+'%':'—';
 const score=result.paper_baseline;
 return panel('BTC quantitative research',
  note('Strategy signals disabled. Paper baseline is scored separately from trade rules.'),
  p(number(result.holdout.candles)+' candles in the independent Delta holdout · '+when(result.holdout.start)+' to '+when(result.holdout.end),'small'),
  table(['Regime-filtered rule','Holdout net','Drawdown','Trades','Win rate','Profit factor','Stress net'],
    result.candidates.map(c=>[c.strategy,pct(c.holdout.net_pct),pct(c.holdout.drawdown_pct),
     number(c.holdout.trades),pct(c.holdout.win_rate),number(c.holdout.profit_factor),pct(c.stress.net_pct)])),
  btcDetail('Why the original rules failed',table(['Rule','Before costs','After costs','Trades'],
   result.diagnosis.map(row=>[row.rule,pct(row.without_cost_pct),pct(row.with_cost_pct),number(row.trades)]))),
  btcDetail('Data coverage and provenance',table(['Dataset','Instrument','Rows','Missing','Duplicates','Timestamp basis'],
   result.audit.series.map(row=>[row.dataset,row.instrument||'—',number(row.rows),number(row.missing),
    number(row.duplicates),row.timestamp_basis||row.note||row.error||'—']))),
  p(score?.scored?'15-minute paper baseline: '+number(score.scored)+' scored · mean absolute error '+number(score.mae_bps)+' bps.':
     'Waiting for the first scoreable 15-minute paper outcome.','small'),
  score?.latest?.length?btcDetail('Paper forecast journal',table(['Issued','Target time','Baseline price','Observed price','State'],
   score.latest.map(r=>[when(r.issued),when(r.target),money(r.predicted),money(r.observed),statusChip(r.state)]))):null,
  p(result.limitations,'small'));
}
function indexCards(){
 const delta=value=>Number.isFinite(value)?(value>0?'+':'')+number(value):'—';
 return (app.data.index_options||[]).map(agent=>{
  const data=agent.evidence,expiryId='expiry-'+agent.code;
  const selector=data?.expiries?.length?el('select',{id:expiryId,onchange:event=>{indexExpiries[agent.code]=event.target.value;}},
   data.expiries.map(expiry=>el('option',expiry===(indexExpiries[agent.code]||data.expiry)?{selected:''}:{},expiry))):null;
  const full=el('div',{class:'space'});
  const all=detail('All saved strike prices ('+number(data?.strike_count)+')',full);
  all.addEventListener('toggle',async()=>{
   if(!all.open||full.childElementCount)return;
   try{
    const snapshot=await request('/specialists/options/'+agent.code+'/snapshot');
    full.replaceChildren(p('Expiry '+snapshot.expiry+' · '+snapshot.data_state+' · Exchange '+when(snapshot.exchange_time)),
     table(['Strike','Call LTP','Call bid','Call ask','Call OI','Put LTP','Put bid','Put ask','Put OI'],
      snapshot.strikes.map(row=>[row.strike,row.call_ltp,row.call_bid,row.call_ask,row.call_oi,
       row.put_ltp,row.put_bid,row.put_ask,row.put_oi].map(number))));
   }catch(error){full.replaceChildren(note(error.message,true));}
  });
  return panel(agent.name+' option-chain agent',actions(statusChip(agent.state),statusChip(agent.enabled?'Monitoring enabled':'Monitoring off')),
   agent.error?note(agent.error,agent.state==='failed'):null,
   data?[p('Expiry '+data.expiry+' · '+data.data_state+' · Retrieved '+when(data.retrieved_at)),
    p('Index '+number(data.spot)+' · Change '+delta(data.spot_change)+' points'),
    data.contracts_expected? p(number(data.contracts_received)+' of '+number(data.contracts_expected)+' contracts with price and open interest','small'):null,
    table(['Near spot strike','Call LTP','Put LTP','Call premium Δ','Put premium Δ','Call OI Δ','Put OI Δ'],data.strikes.map(row=>[
     number(row.strike),number(row.call_ltp),number(row.put_ltp),delta(row.call_ltp_change),delta(row.put_ltp_change),
      delta(row.call_oi_change),delta(row.put_oi_change)
     ])),p(data.limitation,'small'),quoteReview(data),all]:quoteReview(null),
   el('div',{class:'space'},actions(selector?el('label',{for:expiryId},'Expiry to load'):null,selector,
    agent.supported?button('Check Angel One chain',()=>post('/specialists/options/'+agent.code+'/check',
      indexExpiries[agent.code]?{expiry:indexExpiries[agent.code]}:{})):null,
    agent.supported&&(agent.enabled||app.angel?.state==='verified')?button(agent.enabled?'Pause monitoring':'Request monitoring',
      ()=>post('/specialists/options/'+agent.code+'/monitoring',{enable:!agent.enabled})):null)));
 });
}
pagesView.workforce=()=>{
 const indexes=indexCards();
 return [
 head('Agent Workforce','Specialists, worker results, health and execution history.',link('Recruit through AI Chat','chat')),
 el('section',{},el('div',{class:'panel-head'},el('h2',{},'Index option-chain agents')),
  indexes.length?grid(indexes):note('No index agents were reported by this Jarvis backend. Refresh the dashboard.')),
 angelOnePanel(),
 panel('Background workers',workerTable())
 ];
};
function btcAge(value){
 const stamp=typeof value==='number'?value*1000:Date.parse(value);
 return Number.isFinite(stamp)?(Date.now()-stamp)/1000:Infinity;
}
const btcProgressValues=new Map();
function btcProgress(done,total,key){
 const previous=btcProgressValues.get(key);
 btcProgressValues.set(key,done);
 return el('div',{class:'btc-progress'+(Number.isFinite(previous)&&done>previous?' btc-progress-update':'')},

  el('progress',{value:done,max:total,'aria-label':done+' of '+total+' outcomes'}),p(done+' / '+total,'small'));
}
function btcDirectionScenarios(desk){
 const evidence=name=>desk?.analysts?.find(analyst=>analyst.name===name)?.evidence||{};
 const range=evidence('Range analyst'),trend=evidence('Trend analyst');
 const position=evidence('Breakout analyst')['20-minute close state'];
 const age=btcAge(desk?.at);
 const fresh=app.data.btc?.monitoring&&desk?.state==='running'&&age>=0&&age<=180;
 if(!fresh||!Number.isFinite(range['Prior high'])||!Number.isFinite(range['Prior low'])){
  return panel('Upside and downside scenarios',p('Waiting for fresh, contiguous candle evidence. Last desk update '+when(desk?.at)+'.'));
 }
 const values=Object.entries(trend).filter(([,value])=>Number.isFinite(value));
 const moves=sign=>values.filter(([,value])=>Math.sign(value)===sign)
   .map(([label,value])=>label.replace(' %','')+' '+(value>0?'+':'')+value.toFixed(3)+'%').join(' · ');
 return panel('Upside and downside scenarios',
  p('Completed-candle snapshot '+when(desk.at)+' · '+(position||'Range comparison unavailable'),'small'),
  grid(
   el('div',{},el('h3',{},'Upside'),p('A completed close above '+money(range['Prior high'])+
    ' would break the preceding 20-minute high. A close back inside the range would weaken that scenario.'),
    p(moves(1)||'No positive return in the measured windows.','small')),
   el('div',{},el('h3',{},'Downside'),p('A completed close below '+money(range['Prior low'])+
    ' would break the preceding 20-minute low. A close back inside the range would weaken that scenario.'),
    p(moves(-1)||'No negative return in the measured windows.','small'))),
  p('Scenario reference levels only. The return windows overlap and do not establish directional probability.','small'));
}
function btcLiveChart(minute){
 const series=new Map(app.btcCloses||[]);
 for(const row of minute?.forecasts||[]){
  const at=Date.parse(row.target);
  if(row.state==='scored'&&Number.isFinite(at)&&Number.isFinite(row.observed))series.set(at,row.observed);
 }
 const last=Date.parse(minute?.last_at);
 if(Number.isFinite(last)&&Number.isFinite(minute.close))series.set(last,minute.close);
 const points=[...series].sort(([a],[b])=>a-b).slice(-60);
 app.btcCloses=points;
 const age=btcAge(minute?.last_at);
 const fresh=minute?.state==='fresh'&&age>=0&&age<=120;
 const updated=fresh&&app.btcLastAnimatedClose&&app.btcLastAnimatedClose!==last;
 if(fresh)app.btcLastAnimatedClose=last;
 return panel('Delta BTCUSD · Completed minute closes',
  el('div',{class:'btc-quote'+(updated?' btc-quote-update':'')},
   el('strong',{},money(minute?.close)),statusChip(fresh?'Fresh candles':minute?'Stale or delayed candles':'Awaiting candles')),
  p('Last completed '+when(minute?.last_at),'small'),
  lineChart(points.map(([at,close])=>({at,close})),'Recent completed BTCUSD perpetual candle closes',true),
  points.length>1?el('div',{class:'chart-caption'},
   p(when(points[0][0]/1000),'small'),p(when(points.at(-1)[0]/1000),'small')):null,
  p('Samples come from completed candles and scored forecast closes. Spacing reflects elapsed time.','small'));
}
function btcOperations(btc){
 const ai=app.btcAi,learning=app.btcLearning,desk=app.btcDesk;
 const ticker=ai?.ticker,learningAge=btcAge(learning?.updated_at);
 const fresh=ai?.state==='verified'&&btcAge(ticker?.timestamp)>=-10&&btcAge(ticker?.timestamp)<=180;
 const workerStatus=!btc.monitoring?'Monitoring paused':!learning?'Awaiting learner':
  learningAge>180||learningAge<0?'Learner snapshot stale':learning.state==='training'?'Training active':
  learning.state==='shadow testing'?'Waiting for outcomes · shadow testing':learning.state;
 const health=marketHealth(btc);
 return panel('Worker health & operations',
  list([
   ['BTC learner',when(learning?.updated_at),statusChip(workerStatus)],
   ['Delta ticker',when(ticker?.timestamp),statusChip(fresh?'Fresh ticker':'Ticker stale or unavailable')],
   ['Research desk',when(desk?.at),statusChip(!btc.monitoring?'Paused':
    btcAge(desk?.at)<=180&&desk?.state==='running'?number(desk.observations)+' roles reported':'Desk snapshot delayed')],
   ['Spot cross-check',health.detail,statusChip(health.label)]
  ]),
  learning?.state==='training'&&workerStatus==='Training active'?el('div',{class:'btc-training'},
   btcProgress(Object.keys(learning.horizons||{}).length,5,"training-"+learning.run),p('Training horizon records published','small')):null,
  actions(button('Run read-only check',()=>post('/chat',{message:'Hire one BTC agent'})),
   btc.market_enabled?button(btc.monitoring?'Pause monitoring':'Request monitoring',
    ()=>post('/specialists/btc/monitoring',{enable:!btc.monitoring})):null),
  detail('Delta ticker details',table(['Measure','Observed value'],ticker?[
   ['Exchange snapshot',when(ticker.timestamp)],['Venue last trade',when(ticker.last_trade)+
    (btcAge(ticker.last_trade)>180?' · stale':'')],['Mark',money(ticker.mark)],
   ['Best bid / ask',money(ticker.bid)+' / '+money(ticker.ask)],['Funding rate',Number.isFinite(ticker.funding)?number(ticker.funding)+'%':'—'],
   ['Open interest',number(ticker.open_interest)],['Source',sourceLink('Delta India ticker',ticker.source)]
  ]:[])));
}
function btcAiResearch(data){
 const runs=data?.lead_research||[];
 return panel('OpenAI research lead',
  runs.length?runs.map(item=>el('article',{class:'btc-report'},
   actions(statusChip(item.state),p(when(item.started),'small')),
   item.plan?p('Model priority · '+item.plan.priority+' · Delegate '+item.plan.task):null,
   item.receipt?p(item.receipt.model+' · '+number(item.receipt.input)+' input / '+number(item.receipt.output)+
    ' output tokens · '+money(item.receipt.usd,6),'small'):null,
   item.error?note(item.error,true):null,
   item.plan?btcDetail('Evidence selected for research #'+item.id,
    p(item.plan.evidence_ids.map(key=>key.replaceAll('_',' ')).join(' · ')),
    table(['Candle timeframe','Completed','Open to close'],Object.entries(item.evidence.market).map(([frame,row])=>[
     frame+' min',when(row.closed_at),row.available?row.open_to_close_percent.toFixed(3)+'%':'Insufficient complete candles'
    ]))):null,
   item.result?el('div',{},p(item.result.task),p(item.result.verification,'small'),
    table(['Regime','Outcomes','Accuracy','Model Brier','Baseline Brier'],Object.entries(item.result.groups).map(([group,row])=>[
     group,number(row.n),(100*row.accuracy).toFixed(1)+'%',row.model_brier.toFixed(4),row.baseline_brier.toFixed(4)
    ])),p(item.result.lesson+' '+item.result.uncertainty,'small'),
    item.result.follow_up?el('section',{class:'btc-report'},el('h3',{},'Forward learning test'),
     statusChip(item.result.follow_up.state),p(item.result.follow_up.hypothesis||item.result.follow_up.decision),
     Number.isFinite(item.result.follow_up.scored)?p(number(item.result.follow_up.scored)+' new outcomes · '+
      number(item.result.follow_up.wide)+' wide-range · Requires at least '+item.result.follow_up.minimum+
      ' total and '+item.result.follow_up.minimum_wide+' wide-range outcomes','small'):null,
     item.result.follow_up.registered_at?p('Registered '+when(item.result.follow_up.registered_at),'small'):null,
     item.result.follow_up.candidate?p('Candidate Brier '+item.result.follow_up.candidate.model_brier.toFixed(4)+
      ' · Incumbent '+item.result.follow_up.incumbent.model_brier.toFixed(4)+' · '+item.result.follow_up.decision):null):null):null
  )):p('The lead evaluates readiness locally and waits for enough scored outcomes before planning.'));
}
function btcUsageReport(){
 const ai=app.btcAi,learning=app.btcLearning;
 const trials=learning?.strategy_trials||[];
 return panel('API spend & morning report',
  el('div',{class:'btc-quote'},el('strong',{},Number.isFinite(ai?.recorded_usd)?money(ai.recorded_usd,6):'—')),
  p('Recorded BTC monitor assessments · excludes other Jarvis activity','small'),
  Number.isFinite(ai?.research_usd)?p('Recorded BTC research planning '+money(ai.research_usd,6),'small'):null,
  ai?.budget?p('Jarvis budget remaining '+money(ai.budget.day_remaining,4)+' today · '+
   money(ai.budget.month_remaining,4)+' this month','small'):null,
  el('div',{class:'btc-report'},el('h3',{},'Morning report'),statusChip('Scheduled · 08:00 IST'),
   p('The learner writes the report on the Mac. This dashboard does not receive file completion status.','small'),
   detail('Current report inputs',list([
    ['Latest completed candle',when(app.btcMinute?.last_at)],
    ['Strategy trials',number(trials.length)+' registered · '+number(trials.filter(row=>row.state==='verified').length)+' verified'],
    ['Live forecast audit',number((learning?.forward_audit||[]).length)+' horizons with outcomes']
   ]))));
}
function btcArchives(spot,delta){
 const market=app.market;
 return panel('Evidence archive',
  detail('Spot and saved hourly evidence',grid(
   table(['Spot venue','Last trade','Price'],spot?[
    [sourceLink('Coinbase',spot.source),when(spot.trade_at),money(spot.price_usd)],
    [sourceLink('Gemini',spot.independent_source),when(spot.independent_trade_at),money(spot.independent_price_usd)]
   ]:[]),
   table(['Saved Delta hourly evidence','Value'],delta?.mark_price?[
    ['Saved response',when(delta.response_at)],['Completed hourly candles',number(delta.completed_hourly_samples)],
    ['Mean close',money(delta.mean_close)],['Source',sourceLink('Candles',delta.candles)]
   ]:[]))),
  detail('Historical candle closes',market?.error?note(market.error,true):market?grid(market.history.map(item=>
   panel(item.location.split('/').slice(-3,-2)[0]||'Local candles',
    item.series?lineChart(item.series):p('No valid samples returned.'),
    p(number(item.sample)+' one-minute candles · '+item.location,'small'),
    item.series?detail('Sample values',table(['Time','Closing price'],item.series.slice(-10).map(point=>[
     /^\d+$/.test(point.at)?when(Number(point.at)):when(point.at),money(point.close)]))):null))):p('Loading historical samples…')),
  detail('Incumbent forecast journal',btcMinutePanel(app.btcMinute)),
  detail('Historical quantitative research',btcQuantPanel(app.btcQuant)),
  detail('Original strategy research',btcStrategyPanel(app.btcStrategy?.error?null:app.btcStrategy)));
}
function btcCostReview(data){
 if(!data)return null;
 const fmt=value=>Number.isFinite(value)?value.toFixed(2):'—';
 return detail('Execution costs and loss review',el('div',{},
  p(number(data.bars)+' verified archived candles · Two taker fees, GST and estimated spread/slippage','small'),
  table(['Paper rule','Filter','Unfiltered fills / net bps','Filtered fills / net bps','Losses skipped','Winners skipped','Decision'],
   data.tests.map(row=>[row.name,row.selected==null?'No validation qualifier':row.selected+'× cost',
    number(row.current.fills)+' / '+fmt(row.current.net_bps),
    row.selected==null?'—':number(row.candidate.fills)+' / '+fmt(row.candidate.net_bps),
    row.selected==null?'—':number(row.prevented_losses),row.selected==null?'—':number(row.missed_winners),row.decision])),
  p(data.limitation,'small'),
  detail('Individual loss evidence',table(['Paper fill','Strategy','Gross bps','Net bps','Evidence'],
   data.legacy_losses.map(row=>[row.id.slice(0,8),row.strategy+' · '+row.side,fmt(row.gross_bps),
    fmt(row.legacy_net_bps),row.verified_evidence||row.other_causes])))));
}
function btcPermanentLedger(data){
 if(!data)return null;
 const rows=data.records;
 const ledgerTable=entries=>table(['Signal time','Strategy / side','Entry','Exit / reason','Net P&L (bps)'],
  entries.map(row=>[when(row.signal),row.strategy+' · '+row.side,money(row.entry),
   money(row.exit)+' · '+({stop:'Stop loss',target:'Take profit',expiry:'Time exit'}[row.reason]||row.reason),
   Number.isFinite(row.net_bps[0])?row.net_bps[0].toFixed(2):'—']));
 return panel('Paper trade ledger',
  p(number(data.count)+' fills across recorded runs · '+number(data.wins)+' profitable · '+number(data.losses)+' losing'),
  ledgerTable(rows.slice(0,5)),
  rows.length>5?detail('Show remaining '+(rows.length-5)+' ledger fills',ledgerTable(rows.slice(5))):null,
  p(number(data.cost_flips)+' fills had nonnegative gross returns and lost after modeled costs. Historical TP, SL and fill times may be unavailable.','small'));
}
function btcTradeHistory(data){
 const trials=data?.strategy_trials||[];
 const windows=trials.reduce((count,trial)=>count+(trial.windows||[]).length,0);
 const rows=trials.flatMap(trial=>(trial.windows||[])
  .filter(row=>row.trade).map(row=>({...row,strategy:trial.name})))
  .sort((a,b)=>b.signal-a.signal);
 const tradeTable=entries=>table(['Signal time','Strategy / side','Entry','Exit / reason','Net P&L (bps)'],
  entries.map(({signal,strategy,trade})=>{
   const net=Number.isFinite(trade.gross_bps)?trade.gross_bps-16:null;
   return [when(signal),strategy+' · '+(trade.side===1?'Long':'Short'),money(trade.entry),
     money(trade.exit)+' · '+({stop:'Stop loss',target:'Take profit',expiry:'Time exit'}[trade.outcome]||trade.outcome),
     net===null?'—':el('strong',{class:net<0?'btc-loss':'btc-gain'},(net>0?'+':'')+net.toFixed(2))];
  }),'No completed paper fills recorded in this research run.');
 const comparisons=Object.values(data?.horizons||{}).flatMap(h=>Object.values(h.models||{}));
 const simulationCount=comparisons.reduce((total,model)=>total+(model.bracket_trades||0),0);
 const wins=rows.filter(row=>Number.isFinite(row.trade.gross_bps)&&row.trade.gross_bps>16).length;
 const losses=rows.filter(row=>Number.isFinite(row.trade.gross_bps)&&row.trade.gross_bps<16).length;
 return panel('Recent paper trades',
  data?el('dl',{class:'btc-setup-values btc-evidence-counts'},
   [['Training candles',number(data.bars)],['Historical simulations',comparisons.length?number(simulationCount):'—'],
    ['Forward windows checked',number(windows)],['Paper fills',number(rows.length)]].map(([label,value])=>
     el('div',{},el('dt',{},label),el('dd',{},value)))):p('Loading research journal…'),
  rows.length?p('Showing '+Math.min(rows.length,5)+' of '+rows.length+' fills in this run · '+wins+
   ' profitable and '+losses+' losing after modeled costs','small'):null,
  tradeTable(rows.slice(0,5)),
  rows.length>5?detail('Show remaining '+(rows.length-5)+' paper trades',tradeTable(rows.slice(5))):null,
  p('Net P&L assumes 16 bps round-trip costs. Historical simulations may reuse market periods. All fills shown here are simulated.','small'));
}
pagesView.btc=()=>{
 const btc=app.data.btc,spot=btc?.evidence?.spot,delta=btc?.evidence?.delta;
 const minuteAudit=app.btcLearning?.forward_audit?.find(row=>row.horizon===1);
 const score=minuteAudit?.model?.accuracy;
 const title=head('BTC Research','Market data, forecast evidence and paper experiments.',
  el('a',{class:'button primary',href:'#chat/btc'},'Chat with BTC Research Lead'));
 if(!btc)return [title,panel('BTC research specialist',p('No specialist has been hired.'),
  button('Hire one BTC agent',()=>post('/chat',{message:'Hire one BTC agent'}),true))];
 const workspace=el('div',{class:'btc-workspace'},
  el('header',{class:'btc-banner'},title),
  grid(panel('Current BTC setup',
    actions(statusChip('NO TRADE'),p('No independently qualified paper setup','small')),
    el('dl',{class:'btc-setup-values'},['Entry','Take profit','Stop loss'].map(label=>
     el('div',{},el('dt',{},label),el('dd',{},'—'))))),
   panel('Who is analyzing BTC',
    el('strong',{},'BTC Research Lead'),
    p('Latest desk check '+when(app.btcDesk?.at),'small'),
    statusChip(!btc.monitoring?'Paused':app.btcDesk?.state==='running'&&btcAge(app.btcDesk.at)>=0&&
     btcAge(app.btcDesk.at)<=180?'Monitoring · '+number(app.btcDesk.observations)+' roles reporting':'Awaiting fresh evidence'),
    p(Number.isFinite(score)?(100*score).toFixed(1)+'% one-minute direction accuracy · '+
      number(minuteAudit.scored)+' scored forecasts':'Awaiting scored forecasts','small'))),
  btcPermanentLedger(app.btcPaperLedger)||btcTradeHistory(app.btcLearning),
  panel('More about this research',
   detail('Market chart and both directions',el('div',{},btcLiveChart(app.btcMinute),btcDirectionScenarios(app.btcDesk))),
   detail('AI assessment and delegated research',el('div',{},btcAiPanel(app.btcAi),btcAiResearch(app.btcAi),btcDelegationPanel())),
   detail('Accuracy and experiment results',el('div',{},btcTradeHistory(app.btcLearning),btcLearningPanel(app.btcLearning))),
   btcCostReview(app.btcCostReview),
   detail('Worker health, spending and report',grid(btcOperations(btc),btcUsageReport())),
   detail('Analysts and execution history',el('div',{},btcDeskPanel(app.btcDesk),
    list(btc.runs.map(run=>[run.detail,when(run.at),statusChip(run.state)])))),
   detail('Historical evidence',btcArchives(spot,delta))));
 const detailNames=new Map();
 for(const item of workspace.querySelectorAll('details')){
  const name=item.querySelector('summary').textContent;
  const occurrence=detailNames.get(name)||0;
  item.dataset.card='btc-'+name+'-'+occurrence;
  detailNames.set(name,occurrence+1);
 }
 return [workspace];
};
const refreshResources=()=>post('/dashboard/inventory',{});
pagesView.projects=()=>[head('Projects','Discover existing repositories and workspace resources.',button('Refresh discovery',refreshResources,true)),
 panel('Project inventory',table(['Project','Location or evidence','Status','Last observation'],projectRows()))];
pagesView.missions=()=>{
 const workers=app.data.workers.map(([id,role,status])=>[role,id.slice(0,10),statusChip(status)]);
 const coding=app.data.codex.map(m=>[m.prompt,m.id.slice(0,10),statusChip(m.status)]);
 const btc=app.data.btc?[['BTC research specialist','Read-only specialist',statusChip(app.data.btc.state)]]:[];
 return [head('Mission Control','Track real job states, subtasks and execution events.',link('Assign a mission','chat')),
  metrics(metric('Active work',number(workforceCount()),'Queued or running'),metric('Worker records',number(workers.length),'Recent background jobs'),
  metric('Development records',number(coding.length),'Recent Codex missions'),metric('Approvals',app.data.pending.approval?'Pending':'Clear','Blocking owner decisions')),
  grid(panel('Mission queue',list([...btc,...workers,...coding])),panel('Execution timeline',activity(20))),
  el('div',{class:'space'},panel('Recent worker results',workerTable()))];
};
async function missionLog(id,target){
 try{
  const value=await request('/codex/'+encodeURIComponent(id)+'/progress');
  target.replaceChildren(list(value.events.map(item=>[item.detail,when(item.at)]),'No execution events yet.'));
 }catch(error){target.replaceChildren(note(error.message,true));}
}
async function reviewPatch(mission,section){
 try{
  const value=await request('/codex/'+encodeURIComponent(mission.id)+'/patch');
  section.replaceChildren(el('pre',{},value.patch),
   button('Approve and apply reviewed patch',async()=>{
    if(window.confirm('Apply this exact reviewed patch to the project?'))await post('/codex/'+encodeURIComponent(mission.id)+'/apply',{digest:value.digest});
   },true));
 }catch(error){section.replaceChildren(note(error.message,true));}
}
pagesView.development=()=>[
 head('Development Studio','Isolated Codex missions, retained session IDs and reviewed changes.',link('Assign development work','chat')),
 panel('Development missions',app.data.codex.length?app.data.codex.map(mission=>{
  const logs=el('div',{class:'space'}),patch=el('div',{class:'space'});
  const logDetail=detail('Execution log',logs);
  logDetail.dataset.mission=mission.id;
  logDetail.addEventListener('toggle',()=>{if(logDetail.open)missionLog(mission.id,logs);});
  const content=el('div',{class:'space'},actions(statusChip(mission.status),el('span',{class:'small'},when(mission.created))),
   p('Mission '+mission.id,'small'),mission.session?p('Codex session '+mission.session,'small'):null,
   mission.result?p(mission.result,'text-block'):null,
   mission.usage?table(['Usage','Tokens'],Object.entries(json(mission.usage)||{}).map(([key,value])=>[key.replaceAll('_',' '),number(value)])):null,
   actions(['queued','running'].includes(mission.status)?button('Cancel mission',()=>post('/codex/'+encodeURIComponent(mission.id)+'/cancel',{})):null,
    mission.status==='completed'?button('Review changes',()=>reviewPatch(mission,patch)):null,
    mission.session?button('Continue in chat',()=>{location.hash='chat';setTimeout(()=>{const input=document.querySelector('#msg');if(input){input.value='Resume Codex mission '+mission.id+'. ';input.focus();}},50);}):null),
   patch,logDetail);
  const card=detail(mission.prompt,content);
  card.dataset.card=mission.id;
  return card;
 }):p('No development missions have been submitted.'))
];
pagesView.brain=()=>{
 const d=app.data,archive=d.workers.find(row=>row[1]==='ChatGPT archive import');
 const metricsBlock=metrics(metric('Historical conversations',number(app.brain?.conversations),'Actual PostgreSQL count'),
  metric('Knowledge records',app.brain?.knowledge?number(app.brain.knowledge.reduce((n,x)=>n+x.count,0)):'—','Across permanent categories'),
  metric('Archive sharing',d.archive_sharing?'Enabled':'Off','Separate owner consent'),
  metric('Latest import',archive?.[2]||'No run',archive?.[3]||'The worker reports progress here'));
 const latest=d.events.find(([,text])=>text.startsWith('Archive import:')||text.startsWith('Local ChatGPT archive'));
 return [head('Personal Brain','Curated knowledge and historical ChatGPT conversations.',
   button('Prepare discovered export for approval',()=>post('/archive/prepare',{}),true)),
  metricsBlock,app.brain?.error?note(app.brain.error,true):null,
  d.pending.tool==='import_discovered_archive'?note('Your reviewed export is waiting in Approvals.'):null,
  grid(panel('Archive administration',p(latest?latest[1]:'Imports are local. Review the exact selection before approving.'),
   el('div',{class:'space'},actions(link('Review approvals','approvals'),
    button(d.archive_sharing?'Disable sharing':'Request sharing approval',()=>post('/chat',{message:d.archive_sharing?'Disable archive sharing':'Enable archive sharing'})),
    button('Refresh counts',()=>{app.brain=null;loadSupplement('brain','/dashboard/brain');})))),
   panel('Knowledge categories',table(['Category','Records'],(app.brain?.knowledge||[]).map(row=>[row.category.replaceAll('_',' '),number(row.count)])))),
  el('div',{class:'space'},panel('Local historical recall',button('Search archive in AI Chat',()=>openCommand('Recall archive: '),true)))];
};
pagesView.research=()=>[
 head('Research Center','Public web and scholarly evidence, independent audits, and source dates.',link('Start research in chat','chat')),
 grid(panel('Research workers',workerTable(app.data.workers.filter(row=>/research|audit/i.test(row[1])))),
      panel('Cited sources',table(['Source','Evidence','Observed at'],researchRows(),'No research citations have been recorded.')))
];
function capabilityTable(rows){
 return table(['Capability','State','Permission and cost','Evidence'],rows.map(([,name,raw,state,updated])=>{
  const data=json(raw);
  return [name,statusChip(state),data?el('div',{},p(data.permissions,'small'),p(data.cost,'small'),p(data.limitations,'small')):raw,
   el('div',{},data?.evidence?sourceLink(data.evidence,data.evidence):null,p(when(updated),'small'))];
 }));
}
pagesView.models=()=>[
 head('AI Models','Account evidence, permissions and measured runtime usage.'),
 metrics(metric('Master model',app.data.model,'OpenAI Responses API'),
  metric('Requests',number(app.data.usage[3]),'Recorded API responses'),
  metric('Cached tokens',number(app.data.usage[2]),'Provider-reported usage'),
  metric('Daily budget',money(app.data.budget[0]),'Enforced local estimate')),
 panel('Model capability registry',capabilityTable(registry('capability').filter(row=>/openai|image|file search|interpreter|computer|realtime|mcp|prompt|background|cloud|native agent/i.test(row[1])))),
 el('div',{class:'space'},note('Model and provider selection use the server configuration. Only tested account capabilities are marked verified.'))
];
function angelOnePanel(){
 const status=app.angel;
 const pin=el('input',{id:'broker-pin',type:'password',inputmode:'numeric',autocomplete:'off',required:'',minlength:4,maxlength:6});
 const otp=el('input',{id:'broker-otp',type:'password',inputmode:'numeric',autocomplete:'off',required:'',minlength:6,maxlength:6});
 const form=el('form',{class:'field',autocomplete:'off',onsubmit:async event=>{
  event.preventDefault();
  const payload={pin:pin.value,totp:otp.value};
  pin.value='';otp.value='';
  await post('/dashboard/angel-one/connect',payload);
  app.angel=null;loadSupplement('angel','/dashboard/angel-one');
 }},el('label',{for:'broker-pin'},'Angel One PIN'),pin,el('label',{for:'broker-otp'},'Current authenticator code'),otp,
 p('Market data only. Login inputs are cleared after submission.','small'),
 el('div',{},el('button',{class:'button primary',type:'submit'},'Connect Angel One here')));
 return panel('Angel One',status?.error?note(status.error,true):
  status?list([['Market-data session',status.detail,statusChip(status.state)]]):p('Checking the broker connector…'),
  status?.direct&&status?.configured&&status.state!=='verified'?form:null,
  actions(button('Check Angel One connection',()=>{app.angel=null;loadSupplement('angel','/dashboard/angel-one');})));
}
pagesView.resources=()=>[
 head('Connected Resources','Databases, services, tools and integrations observed by Jarvis.',
  el('a',{class:'button',href:'http://127.0.0.1:24129/',target:'_blank',rel:'noopener noreferrer'},'Open sandbox workspace'),
  button('Refresh inventory',refreshResources,true)),
 angelOnePanel(),
 panel('Connected services',table(['Service','Evidence','State','Observed'],registry('connection','container').map(([,name,desc,state,time])=>[name,desc,statusChip(state),when(time)]))),
 el('div',{class:'space'},panel('Reusable capabilities',capabilityTable(registry('capability')))),
 el('div',{class:'space'},panel('Tool catalog',table(['Tool','Description','Availability'],registry('tool').map(([,name,description,state])=>[name,description,statusChip(state)]))))
];
pagesView.automations=()=>{
 const btc=app.data.btc;
 const health=marketHealth(btc);
 return [head('Scheduled Automations','View and control configured recurring work.'),
  panel('BTC market monitoring',btc?[note(health.label+'. '+health.detail+' Spot checks run every five minutes. The Delta minute feed is tracked separately.',['failed','overdue'].includes(health.state)),table(['State','Interval','Next scheduled run'],[[
   statusChip(btc.monitoring?'Enabled':'Off'),btc.interval+' seconds',btc.due?when(btc.due):'No run scheduled'
  ]]),actions(btc.market_enabled?button(btc.monitoring?'Pause monitoring':'Request monitoring approval',()=>post('/specialists/btc/monitoring',{enable:!btc.monitoring}),true):null,
   link('Market evidence','btc'))]:p('Hire the BTC specialist before scheduling monitoring.')),
  el('div',{class:'space grid'},indexCards()),
  el('div',{class:'space'},panel('BTC notifications',p('Failed and overdue checks appear in the dashboard. Browser notifications require this dashboard to remain open.'),
   button(localStorage.getItem('jarvis-market-notifications')==='on'?'Disable browser notifications':'Enable browser notifications',toggleMarketNotifications)))];
};
const approvalNames={
 write_file:'Write a project file',run_command:'Run a local command',register_capability:'Register a capability',
 remember_knowledge:'Save permanent knowledge',delegate_codex:'Start an isolated Codex mission',
 enable_btc_monitoring:'Start recurring BTC monitoring',enable_index_monitoring:'Start recurring index option-chain monitoring',import_chatgpt_archive:'Import selected archive files',
 import_discovered_archive:'Import discovered conversations',share_archive_context:'Share archive excerpts with models'
};
function approvalValue(value){
 if(Array.isArray(value))return el('ul',{},value.map(item=>el('li',{},String(item))));
 if(value===null||value===undefined)return '—';
 if(typeof value==='object')return el('pre',{},JSON.stringify(value,null,2));
 return el('span',{class:'text-block'},String(value));
}
pagesView.approvals=()=>{
 const current=app.data.pending;
 return [head('Approvals','Review exact actions and permissions before authorizing sensitive work.'),
  panel('Owner decision',current.approval?[
   el('div',{class:'panel-head'},el('h3',{},approvalNames[current.tool]||current.tool),statusChip('Pending')),
   table(['Review field','Requested value'],Object.entries(current.arguments).map(([key,value])=>[key.replaceAll('_',' '),approvalValue(value)])),
   el('div',{class:'space'},actions(button('Approve',()=>post('/approve',{id:current.approval,allow:true}),true),button('Deny',()=>post('/approve',{id:current.approval,allow:false}))))
  ]:note('No decision is pending.')),
  el('div',{class:'space'},panel('Approval history',table(['Action','Recorded state'],app.data.approvals.map(([name,state])=>[approvalNames[name]||name,statusChip(state)]))))];
};
pagesView.analytics=()=>{
 const d=app.data;
 return [head('Analytics & Usage','Recorded API consumption, estimates and tool charges.'),
  metrics(metric('Input tokens',number(d.usage[0]),'Provider-reported'),metric('Output tokens',number(d.usage[1]),'Provider-reported'),
   metric('API estimate this month',money(d.cost[1],4),'UTC month'),metric('Recorded tool fees',money(d.tracked_tool_fees,4),'Tracked search fees')),
  grid(panel('Daily input tokens',usageBars(d.usage_daily,1)),
       panel('Budget limits',table(['Period','Estimated spend','Limit'],[
        ['Today',money(d.cost[0],4),money(d.budget[0])],['This month',money(d.cost[1],4),money(d.budget[1])]
       ]),p('Codex tokens are shown per mission. Actual Codex subscription billing is unavailable.','small'))),
  el('div',{class:'space'},panel('Daily recorded usage',table(['UTC day','Input','Output','Cached','Estimated cost'],
   d.usage_daily.map(([day,input,output,cached,cost])=>[day,number(input),number(output),number(cached),money(cost,5)]))))];
};
function qualityPanel(){
 const quality=app.quality;
 const latest=quality?.runs?.[0];
 return panel('Intelligence improvement',
  actions(button('Run local evaluation',async()=>{
   if(await post('/dashboard/quality/evaluate',{})){app.quality=null;loadSupplement('quality','/dashboard/quality');}
  },true)),
  quality?.error?note(quality.error,true):null,
  latest?p(latest.trigger+' · '+when(latest.at)+' · no paid model calls','small'):p('No evaluation loaded yet.'),
  latest?table(['Check','Result','Evidence'],latest.checks.map(check=>[check.name,statusChip(check.state),check.evidence])):null,
  quality?.runs?.length>1?detail('Evaluation history',table(['Recorded','Trigger','Passed','Failed'],
    quality.runs.map(run=>[when(run.at),run.trigger,
     run.checks.filter(c=>c.state==='pass').length,run.checks.filter(c=>c.state==='fail').length]))):null,
  el('div',{class:'space'},el('h3',{},'Recorded weaknesses')),
  table(['Finding','Evidence','Occurrences','State','Action'],(quality?.findings||[]).map(item=>[
   item.reason,item.evidence,number(item.count),statusChip(item.state),
   item.state==='open'?button('Propose Codex investigation',()=>post('/dashboard/quality/propose',{code:item.code})):'—'
  ]),'No findings have been recorded.'));
}
pagesView.admin=()=>[
 head('System Administration','',button('Refresh resource checks',refreshResources,true)),
 el('section',{class:'panel admin-actions'},el('h2',{},'Administration controls'),
  actions(link('Review approvals','approvals'),link('Archive administration','brain'),
   link('Manage monitoring','automations'),link('Set spending limits','settings'),link('Inspect model capabilities','models'))),
 qualityPanel(),
 grid(panel('Service status',list(registry('connection','container').map(([,name,evidence,status])=>[name,evidence,statusChip(status)]))),
 panel('Alerts and recoveries',list(app.data.events.filter(([,value])=>/fail|error|recover|interrupt|unavail|retry|block/i.test(value)).map(([time,value])=>[value,when(time)]),'No matching alerts in recent events.'))),
 el('div',{class:'space'},panel('System activity',activity(20)))
];
function theme(themeName){
 document.documentElement.dataset.theme=themeName;
 localStorage.setItem('jarvis-theme',themeName);
 document.querySelector('#theme').setAttribute('aria-label',themeName==='dark'?'Switch to light mode':'Switch to dark mode');
}
function budgetControls(){
 const d=app.data;
 const daily=el('input',{id:'daily-budget',type:'number',min:0,max:d.budget_ceiling[0],step:'any',value:d.budget[0],required:true});
 const monthly=el('input',{id:'monthly-budget',type:'number',min:0,max:d.budget_ceiling[1],step:'any',value:d.budget[1],required:true});
 return el('form',{class:'field',onsubmit:event=>{event.preventDefault();post('/dashboard/budget',{daily:daily.value,monthly:monthly.value});}},
  el('label',{for:'daily-budget'},'Daily limit (USD)'),daily,el('label',{for:'monthly-budget'},'Monthly limit (USD)'),monthly,
  p('Server ceilings: '+money(d.budget_ceiling[0])+' daily and '+money(d.budget_ceiling[1])+' monthly.','small'),
  el('div',{},el('button',{class:'button primary',type:'submit'},'Save spending limits')));
}
pagesView.settings=()=>[
 head('Settings','Manage dashboard preferences and view the effective runtime limits.'),
 grid(panel('Appearance',p('Color mode is saved in this browser.'),el('div',{class:'space'},actions(
  button('Light mode',()=>{theme('light');render(true);},document.documentElement.dataset.theme==='light'),
  button('Dark mode',()=>{theme('dark');render(true);},document.documentElement.dataset.theme==='dark')))),
 panel('Privacy and runtime',table(['Setting','Effective value'],[
  ['Archive excerpts',app.data.archive_sharing?'Sharing enabled':'Sharing off'],
  ['Master model',app.data.model],['Daily API budget',money(app.data.budget[0])],
  ['Monthly API budget',money(app.data.budget[1])],['Service boundary','Local loopback only']
 ]),actions(link('Archive controls','brain'),link('Model capabilities','models')))),
 el('div',{class:'space'},panel('API spending controls',budgetControls()))
];
function render(force){
 if(!app.data){
  if(!main.childElementCount)main.replaceChildren(el('div',{class:'skeleton','aria-label':'Loading dashboard'}));
  return;
 }
 if(!force&&main.contains(document.activeElement)&&document.activeElement.matches('input,textarea,select,button'))return;
 const open=[...main.querySelectorAll('details[open][data-card],details[open][data-mission]')].map(element=>element.dataset.card||element.dataset.mission+'-log');
 main.setAttribute('aria-busy','false');
 main.replaceChildren(...nodes(pagesView[app.page]()));
 for(const detail of main.querySelectorAll('details[data-card],details[data-mission]')){
  detail.open=open.includes(detail.dataset.card||detail.dataset.mission+'-log');
 }
}
for(const [title,items] of navGroups){
 const group=el('div',{class:'nav-group'},el('p',{class:'nav-title'},title),items.map(([key,label,icon])=>
  el('a',{href:'#'+key,class:'nav-link'},el('span',{class:'nav-icon','aria-hidden':'true'},icon),label)));
 document.querySelector('#navigation').append(group);
}
document.querySelector('#menu').addEventListener('click',event=>{
 const open=document.querySelector('#sidebar').classList.toggle('open');
 event.currentTarget.setAttribute('aria-expanded',String(open));
});
document.addEventListener('keydown',event=>{
 if(event.key==='Escape'){document.querySelector('#sidebar').classList.remove('open');document.querySelector('#menu').setAttribute('aria-expanded','false');}
});
document.querySelector('#theme').addEventListener('click',()=>{theme(document.documentElement.dataset.theme==='dark'?'light':'dark');render(true);});
theme(localStorage.getItem('jarvis-theme')==='dark'?'dark':'light');
function refreshMinutePanel(){
 if(app.page!=='btc'||app.btcMinuteLoading)return;
 app.btcMinuteLoading=true;
 Promise.allSettled(Object.entries({btcMinute:'/static/btc-minute-summary.json',btcAi:'/static/btc-ai-summary.json',btcLearning:'/static/btc-learning-summary.json',btcDesk:'/static/btc-desk-summary.json',btcPaperLedger:'/static/btc-paper-ledger.json'}).map(async ([key,url])=>{
  const data=await request(url);
  if(JSON.stringify(data)===JSON.stringify(app[key]))return false;
  app[key]=data;
  return true;
 })).then(results=>{
  if(app.page==='btc')render(false);
 }).finally(()=>{app.btcMinuteLoading=false;});
}
setInterval(refreshMinutePanel,15000);
addEventListener('hashchange',route);
route();refresh();setInterval(refresh,2500);
