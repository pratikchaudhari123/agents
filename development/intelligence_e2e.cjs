const assert=require('node:assert/strict');
const {chromium}=require(process.env.JARVIS_PLAYWRIGHT_MODULE||'playwright');

(async()=>{
 const browser=await chromium.launch();
 try{
  const page=await browser.newPage();
  const base=process.env.JARVIS_TEST_BASE||'http://127.0.0.1:8765';
  await page.goto(base+'/#chat');
  async function api(path){
   return page.evaluate(async path=>{
    const token=document.querySelector('meta[name=jarvis-token]').content;
    const result=await fetch(path,{headers:{'X-Jarvis-Token':token}});
    return result.json();
   },path);
  }
  const before=await api('/status');
  async function chat(message){
   const response=page.waitForResponse(r=>r.url().endsWith('/chat')&&r.request().method()==='POST');
   await page.getByLabel('Message Jarvis').fill(message);
   await page.getByRole('button',{name:'Send',exact:true}).click();
   const result=await(await response).json();
   await page.waitForFunction(()=>!document.querySelector('#send').disabled);
   return result.text;
  }
  const first=await chat(process.env.JARVIS_TEST_ARCHIVE_TOPIC||'daksha');
  assert.match(first,/local ChatGPT history/);
  await page.reload();
  const more=await chat('Tell me more');
  assert.match(more,/More matches/);
  assert.notEqual(more,first);
  await page.locator('nav a[href="#admin"]').click();
  await page.getByRole('heading',{name:'Intelligence improvement'}).waitFor();
  const counted=(await api('/dashboard/quality')).runs[0]?.id||0;
  const receipt=page.waitForResponse(r=>r.url().endsWith('/dashboard/quality/evaluate'));
  await page.getByRole('button',{name:'Run local evaluation'}).click();
  assert.ok((await receipt).ok());
  const current=(await api('/dashboard/quality')).runs[0];
  assert.ok(current.id>counted);
  assert.equal(current.checks.find(c=>c.name==='Personal memory availability').state,'pass');
  assert.equal(current.checks.find(c=>c.name==='Historical answer synthesis').state,'unmeasured');
  assert.equal((await api('/status')).usage[3],before.usage[3]);
  console.log('Archive follow-up survived reload, evaluation recorded, zero new model calls.');
  console.log(current.checks.map(c=>c.name+' = '+c.state).join('\n'));
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
