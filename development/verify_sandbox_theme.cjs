
const assert=require('node:assert/strict'), fs=require('node:fs'), path=require('node:path'), {pathToFileURL}=require('node:url');
const root=path.join(process.env.HOME,'krishna-jarvis-sandbox');
const es=require(path.join(root,'node_modules/esbuild'));
const puppeteer=require(path.join(root,'node_modules/puppeteer'));
const tmp=process.argv[2];
async function bundle(file,name){
 const dir=path.join(tmp,name);
 fs.mkdirSync(dir,{recursive:true});
 await es.build({stdin:{contents:`import React from 'react';import {createRoot} from 'react-dom/client';import ThemeToggle from ${JSON.stringify(file)};createRoot(document.querySelector('#root')).render(React.createElement(ThemeToggle));`,resolveDir:root,loader:'jsx'},nodePaths:[path.join(root,'node_modules')],bundle:true,outfile:path.join(dir,'bundle.js'),logLevel:'silent',define:{'process.env.NODE_ENV':'"production"'}});
 return dir;
}
async function test(browser,dir,name,saved,dark,denied=false){
 const html=path.join(dir,name+'.html');
 fs.writeFileSync(html,`<!doctype html><div id="root"></div><script>if(!${denied}){localStorage.removeItem('krishna_theme');if(${JSON.stringify(saved)}!==null)localStorage.setItem('krishna_theme',${JSON.stringify(saved)});}</script><script src="bundle.js"></script>`);
 const page=await browser.newPage();
 const errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 try{
  if(denied)await page.evaluateOnNewDocument(()=>{
   Object.defineProperty(window,'localStorage',{get(){throw new DOMException('Storage disabled for offline test','SecurityError');}});
  });
  await page.setRequestInterception(true);
  page.on('request',r=>r.url().startsWith('file:')||r.url().startsWith('data:')?r.continue():r.abort());
  await page.emulateMediaFeatures([{name:'prefers-color-scheme',value:dark?'dark':'light'}]);
  await page.goto(pathToFileURL(html).href);
  if(denied){
   try{await page.waitForFunction(()=>Boolean(document.querySelector('button')),{timeout:1200});}catch(e){if(!errors.length)throw e;}
   await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
   return {errors,theme:await page.evaluate(()=>document.documentElement.dataset.theme||null)};
  }
  await page.waitForFunction(()=>document.querySelector('button') && document.documentElement.getAttribute('data-theme'),{timeout:5000});
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  return await page.evaluate(()=>[document.documentElement.dataset.theme,localStorage.getItem('krishna_theme')]);
 }finally{await page.close();}
}
(async()=>{
 const rel='src/components/ThemeToggle.tsx';
 const mode=process.argv[3]||'prior';
 const before=mode!=='candidate-storage'?await bundle(path.join(root,rel),'baseline'):null;
 const after=mode!=='probe-storage'?await bundle(path.join(tmp,rel),'candidate'):null;
 const browser=await puppeteer.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,timeout:12000});
 try {
  if(mode==='probe-storage'){
   const outcome=await test(browser,before,'storage-probe',null,false,true);
   if(outcome.errors.some(e=>e.includes('Storage disabled for offline test'))){
    console.log('STORAGE_DEFECT_REPRODUCED');return;
   }
   assert.deepEqual(outcome,{errors:[],theme:'light'});console.log('STORAGE_HEALTHY');return;
  }
  if(mode==='candidate-storage'){
   for(const dark of [false,true]){
    const outcome=await test(browser,after,'storage-denied-'+dark,null,dark,true);
    assert.deepEqual(outcome,{errors:[],theme:dark?'dark':'light'});
   }
   for(const [saved,dark,want] of [['sepia',false,'light'],['light',true,'light'],['dark',false,'dark']]){
    assert.deepEqual(await test(browser,after,'storage-normal-'+saved,saved,dark),[want,want]);
   }
   console.log('STORAGE_CANDIDATE_PASSED=5 NETWORK=off');return;
  }
  assert.equal(mode,'prior');
  const baseline=await test(browser,before,'legacy','sepia',false);
  assert.deepEqual(baseline,['sepia','sepia']);
  const cases=[['invalid-light','sepia',false,'light'],['invalid-dark','sepia',true,'dark'],['missing-light',null,false,'light'],['missing-dark',null,true,'dark'],['saved-light','light',true,'light'],['saved-dark','dark',false,'dark']];
  for (const [name,saved,dark,want] of cases) assert.deepEqual(await test(browser,after,name,saved,dark),[want,want],name);
  console.log('BASELINE_REPRODUCED=1 CANDIDATE_PASSED=6 NETWORK=off');
 }finally{await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
