const assert=require('node:assert/strict');
const {chromium}=require(process.env.JARVIS_PLAYWRIGHT_MODULE || 'playwright');
(async()=>{
 const browser=await chromium.launch();
 try{
  const base=process.env.JARVIS_TEST_BASE||'http://127.0.0.1:8765';
  const live=process.env.JARVIS_TEST_ALLOW_MUTATIONS!=='yes';
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',err=>errors.push(err.message));
  await page.goto(base);
  await page.getByRole('heading',{name:'Jarvis Command Center'}).waitFor();
  const current=()=>page.evaluate(async()=>{
    const token=document.querySelector('meta[name=jarvis-token]').content;
    return (await fetch('/status',{headers:{'X-Jarvis-Token':token}})).json();
  });
  const initial=await current();
  await page.getByRole('button',{name:'Check BTC',exact:true}).click();
  await page.getByRole('heading',{name:'AI Chat',exact:true}).waitFor();
  await page.getByText(/Last verified BTC\/USD spot/).last().waitFor();
  await page.locator('nav a[href="#home"]').click();
  await page.getByRole('heading',{name:'Jarvis Command Center'}).waitFor();
  if(process.env.JARVIS_TEST_SCREENSHOTS)await page.screenshot({path:'/tmp/jarvis-premium-home.png',fullPage:true});
  const views=[['chat','AI Chat'],['missions','Mission Control'],['workforce','Agent Workforce'],['btc','BTC Research'],['development','Development Studio'],
   ['brain','Personal Brain'],['projects','Projects'],['research','Research Center'],['models','AI Models'],
   ['resources','Connected Resources'],['automations','Scheduled Automations'],['approvals','Approvals'],
   ['analytics','Analytics & Usage'],['admin','System Administration'],['settings','Settings']];
  for(const [route,name] of views){
   await page.locator(`nav a[href="#${route}"]`).click();
   await page.getByRole('heading',{name,exact:true,level:1}).waitFor();
   assert.equal(await page.locator('nav [aria-current=page]').count(),1);
  }
  await page.locator('nav a[href="#workforce"]').click();
  await page.getByRole('heading',{name:'NIFTY 50 option-chain agent'}).waitFor();
  assert.equal(await page.getByRole('heading',{name:'BTC research specialist',exact:true}).count(),0);
  await page.locator('nav a[href="#btc"]').click();
  await page.locator('canvas').first().waitFor({timeout:15000});
  await page.getByText('Delta perpetual mark',{exact:true}).waitFor();
  if(process.env.JARVIS_TEST_SCREENSHOTS)await page.screenshot({path:'/tmp/jarvis-premium-btc.png',fullPage:true});
  await page.locator('nav a[href="#brain"]').click();
  await page.getByText('Historical conversations',{exact:true}).waitFor();
  await page.getByText('Actual PostgreSQL count',{exact:true}).waitFor();
  await page.locator('nav a[href="#chat"]').click();
  await page.getByLabel('Message Jarvis').fill('Show my BTC agent');
  await page.getByRole('button',{name:'Send',exact:true}).click();
  await page.getByText(/Last verified BTC\/USD spot/).last().waitFor();
  await page.locator('nav a[href="#approvals"]').click();
  if(initial.pending.approval){
   await page.getByRole('button',{name:'Approve',exact:true}).waitFor();
   assert.equal(await page.getByRole('button',{name:'Approve',exact:true}).count(),1);
   if(!live){
    await page.getByRole('button',{name:'Deny',exact:true}).click();
    await page.getByText('No decision is pending.').waitFor();
   }
  }
  await page.locator('nav a[href="#settings"]').click();
  if(!live){
   await page.getByLabel('Daily limit (USD)').fill('0.17');
   await page.getByRole('button',{name:'Save spending limits'}).click();
   await page.waitForFunction(()=>document.querySelector('#toast').textContent.includes('saved'));
   assert.equal((await current()).budget[0],.17);
  }
  await page.getByRole('button',{name:'Dark mode',exact:true}).click();
  assert.equal(await page.locator('html').getAttribute('data-theme'),'dark');
  await page.reload();
  assert.equal(await page.locator('html').getAttribute('data-theme'),'dark');
  const mobile=await browser.newPage({viewport:{width:390,height:844},isMobile:true,deviceScaleFactor:1,hasTouch:true});
  await mobile.goto(base);
  await mobile.getByRole('heading',{name:'Jarvis Command Center'}).waitFor();
  assert.ok(await mobile.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  if(process.env.JARVIS_TEST_SCREENSHOTS)await mobile.screenshot({path:'/tmp/jarvis-premium-mobile.png',fullPage:true});
  await mobile.getByRole('button',{name:'Toggle navigation'}).click();
  await mobile.locator('nav a[href="#models"]').click();
  await mobile.getByRole('heading',{name:'AI Models',exact:true}).waitFor();
  assert.deepEqual(errors,[]);
  console.log('All 16 views, historical charts, brain counts, BTC chat, approval handling, theme, and responsive navigation passed.');
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
