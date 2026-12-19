// Print a previously verified Docker receipt; this module performs no requests or storage writes.
const stamp=new Intl.DateTimeFormat('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const fallback='Not recorded';
const display=x=>x===null||x===undefined||String(x).trim()===''?fallback:String(x);
function node(doc,tag,attributes={},text){
 const n=doc.createElement(tag);
 for(const [key,value] of Object.entries(attributes))n.setAttribute(key,value);
 if(text!==undefined)n.textContent=String(text);
 return n;
}
const sheetCss='@page{size:A4;margin:15mm} *{box-sizing:border-box} body{margin:0;background:white;color:#152035;font:12pt/1.45 system-ui,-apple-system,sans-serif;overflow-wrap:anywhere} @media screen{main{max-width:900px;margin:auto;padding:25px}} h1{font-size:26pt;line-height:1.05;margin:.2em 0 .45em} h2{font-size:15pt;border-bottom:1px solid #c8d1dd;margin:1.4em 0 .45em;padding-bottom:3pt;break-after:avoid} h3{font-size:12pt;margin:.45em 0 .2em;break-after:avoid} .brand,.caption{font-size:10pt;color:#3f5168;font-weight:700} .meta{margin:0;display:grid;grid-template-columns:9em 1fr;gap:4pt 8pt} dt{font-weight:700} dd{margin:0} dd,p,td{white-space:pre-wrap} .item{border-bottom:1px solid #e6ebf2;padding:4pt 0} .item p{margin:2pt 0} table{border-collapse:collapse;width:100%;font-size:11pt} th,td{text-align:left;vertical-align:top;border-bottom:1px solid #d4dce6;padding:5pt} tr{break-inside:avoid} .states{font-size:10pt;color:#3f5168}';
const toolbarCss='width:min(97vw,1080px);height:min(96vh,950px);padding:0;border:1px solid #aebcce;border-radius:12px;background:#f5f7fb;color:#152035;box-shadow:0 10px 50px #10213a55;overflow:hidden';
function verifyReceipt(receipt,sections,workbook){
 const d=receipt?.worksheet;
 const time=new Date(receipt?.updated_at??'');
 if(!d||typeof d!=='object'||typeof d.id!=='string'||!d.id.trim()||
    !Number.isInteger(receipt.revision)||receipt.revision<1||!Number.isFinite(time.getTime())||
    !Array.isArray(sections)||!workbook)throw new TypeError('A verified Docker worksheet, revision and save time are required.');
 return {d,time};
}
export function writeIntakePrintDocument(doc,receipt,sections,workbook){
 const {d,time}=verifyReceipt(receipt,sections,workbook);
 const n=(tag,attrs,text)=>node(doc,tag,attrs,text);
 doc.documentElement.lang='en';
 doc.head.replaceChildren(n('meta',{charset:'utf-8'}),n('title',{},'Divyantrathis · '+d.id),n('style',{},sheetCss));
 const selected=(workbook.industries??[]).filter(x=>(d.industry??[]).includes(x.n)).map(x=>x.title);
 const main=n('main',{}), meta=n('dl',{class:'meta'});
 main.append(n('p',{class:'brand'},'DIVYANTRATHIS TECHNOLOGY · PRIVATE CUSTOMER RECORD'),
  n('h1',{},'Customer website requirements'),n('p',{class:'caption'},'Saved worksheet · revision '+receipt.revision+' · '+stamp.format(time)+' IST'));
 for(const [k,v] of [['Business name',d.business],['Project reference',d.project],['Worksheet ID',d.id],['Meeting date',d.meeting],
  ['Next follow-up',d.next],['Workbook version',d.version??workbook.version],['Selected industries',selected.join('; ')]])
  meta.append(n('dt',{},k),n('dd',{},display(v)));
 main.append(meta,n('h2',{},'Website page planner'));
 if(d.pages?.length){
  const table=n('table',{}), thead=n('thead',{}), heading=n('tr',{}), tbody=n('tbody',{});
  for(const label of ['Page','Type','Quantity','Customer confirmation'])heading.append(n('th',{scope:'col'},label));
  thead.append(heading);
  for(const p of d.pages){
   const row=n('tr',{});
   for(const v of [display(p.name),display(p.kind),display(p.qty),p.approved?'Agreed by client':'Not confirmed'])row.append(n('td',{},v));
   tbody.append(row);
  }
  table.append(thead,tbody);main.append(table);
 }else main.append(n('p',{},'No pages recorded.'));
 for(const group of sections){
  const sec=n('section',{});
  const ind=(workbook.industries??[]).some(x=>x.n===group.page);
  const suffix=ind&&!((d.industry??[]).includes(group.page))?' · previously answered':'';
  sec.append(n('h2',{},group.title+' (workbook p. '+group.page+')'+suffix));
  for(const [i,q] of group.items.entries()){
   const a=d.answers?.[group.page+':'+i]??{}, item=n('div',{class:'item'});
   item.append(n('h3',{},q),n('p',{class:'states'},'Status: '+(a.state||'Not requested')+' · Owner: '+display(a.owner)+' · Due: '+display(a.due)));
   if(String(a.note??'').trim())item.append(n('p',{},'Notes: '+a.note));
   sec.append(item);
  }
  main.append(sec);
 }
 doc.body.replaceChildren(main);
}
export function showIntakePdf(receipt,sections,workbook){
 verifyReceipt(receipt,sections,workbook);
 const d=document, previous=d.activeElement;
 d.getElementById('divyantrathis-intake-pdf')?.close();
 const n=(tag,attrs,text)=>node(d,tag,attrs,text);
 const popup=n('dialog',{id:'divyantrathis-intake-pdf','aria-labelledby':'divyantrathis-intake-pdf-title',style:toolbarCss});
 const header=n('div',{style:'display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:12px 16px'});
 const buttons=n('div',{style:'display:flex;gap:8px'});
 const print=n('button',{type:'button',class:'button primary'},'Print / Save as PDF'), close=n('button',{type:'button',class:'button'},'Close');
 const help=n('p',{style:'margin:0;padding:0 16px 8px','aria-live':'polite'},'In the print window, choose Save as PDF to download this private worksheet.');
 const frame=n('iframe',{title:'Printable customer worksheet',sandbox:'allow-same-origin allow-modals',style:'display:block;width:100%;height:calc(100% - 95px);border:0;background:white'});
 const title=n('h2',{id:'divyantrathis-intake-pdf-title',style:'font-size:1.17em;margin:0'},'Customer worksheet · PDF preview');
 close.addEventListener('click',()=>popup.close());
 print.addEventListener('click',()=>{try{frame.contentWindow.focus();frame.contentWindow.print();}catch{help.textContent='This browser could not open the print window. Try using Chrome or Safari.';}});
 popup.addEventListener('close',()=>{popup.remove();if(previous?.isConnected)previous.focus();},{once:true});
 buttons.append(print,close);header.append(title,buttons);popup.append(header,help,frame);d.body.append(popup);
 try{
  if(!frame.contentDocument?.body)throw new Error('Could not initialize the printable page.');
  writeIntakePrintDocument(frame.contentDocument,receipt,sections,workbook);
  popup.showModal();
  print.focus();
 }catch(error){popup.remove();throw error;}
 return popup;
}
