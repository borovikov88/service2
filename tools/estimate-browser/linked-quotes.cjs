// Synthetic fixture only; run with tools/estimate-browser/server.py, never production.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const pause=ms=>new Promise(r=>setTimeout(r,ms));
async function until(check,label){for(let i=0;i<100;i++){if(await check())return;await pause(100);}throw Error(label);}
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||'/usr/bin/chromium',headless:true});
 const reports=[];
 let currentPage,currentState,currentRow;
 try{
 for(const width of [1366,390]){
  const page=await browser.newPage({viewport:{width,height:900}}),errors=[];
  currentPage=page;
  let latest;
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',async r=>{if(r.url().includes('/estimates/api')&&r.request().method()==='POST')try{const data=await r.json();if(data.snapshot){latest=data.snapshot;currentState=latest;}}catch{}});
  await page.route('https://shop.aqualine22.ru/**',r=>r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80"><rect width="80" height="80" fill="#dceeee"/></svg>'}));
  await page.goto(process.env.ESTIMATE_BROWSER_URL||'http://127.0.0.1:8769/estimates/');
  await page.locator('[data-drag-row=pump]').waitFor();
  for(const id of ['bowl_work','bowl_materials','installation_work'])assert.equal(await page.locator(`[data-table-link=${id}]`).getAttribute('aria-pressed'),'true');
  assert.equal(await page.locator('[data-table-link=equipment]').getAttribute('aria-pressed'),'false');
  const first=page.locator('[data-view-table=bowl_work] [data-order-row]').first();
  const rowId=await first.getAttribute('data-order-row');currentRow=rowId;
  const place=async selector=>page.evaluate(sel=>{const el=document.querySelector(sel);window.scrollBy(0,el.getBoundingClientRect().top-280);},selector);
  await place(`[data-order-row="${rowId}"]`);
  await until(()=>page.locator('#pe-quick-variants').isVisible(),'floating quote tabs visible');
  const bar=await page.locator('#pe-quick-variants').boundingBox();assert(bar.x>=0&&bar.x+bar.width<=width+1&&bar.height<80);
  const row=(snapshot,tier,id)=>snapshot.variants[tier].blocks.flatMap(b=>b.rows).find(r=>r.id===id);
  const editQty=async(id,value)=>{
   const input=page.locator(`[data-row="${id}"][data-field=quantity]`),b=await input.boundingBox();
   await page.mouse.click(b.x+b.width/2,b.y+b.height/2);
   await page.keyboard.press('Control+A');await page.keyboard.type(value);
   await page.locator(`[data-order-row="${id}"] .pe-row-name`).click();
  };
  const beforeY=await page.evaluate(()=>scrollY);
  await editQty(rowId,'12.5');
  await until(()=>latest&&['economy','standard','premium'].every(t=>row(latest,t,rowId).quantity==='12.5'),'linked quantity reaches all quotes');
  const quantityScrollDelta=Math.abs(await page.evaluate(()=>scrollY)-beforeY);
  assert(quantityScrollDelta<=2,'quantity edit must not recenter');
  const beforeTop=(await page.locator(`[data-order-row="${rowId}"]`).boundingBox()).y;
  await page.locator('#pe-quick-variants [data-variant=premium]').click();
  assert(Math.abs((await page.locator(`[data-order-row="${rowId}"]`).boundingBox()).y-beforeTop)<=2,'quote switch preserves visible row offset');
  await page.locator('[data-table-link=bowl_work]').click();
  await until(()=>latest?.table_links?.bowl_work===false,'unlocked state survives server normalization');
  await editQty(rowId,'13.5');
  await until(()=>latest&&row(latest,'premium',rowId).quantity==='13.5','unlocked quantity committed');
  assert.equal(row(latest,'economy',rowId).quantity,'12.5');assert.equal(row(latest,'standard',rowId).quantity,'12.5');
  const originalOrder=await page.locator('[data-view-table=bowl_work] [data-drag-row]').evaluateAll(es=>es.map(e=>e.dataset.dragRow));
  await page.locator(`[data-drag-row="${originalOrder[0]}"]`).evaluate(el=>el.focus({preventScroll:true}));
  await page.keyboard.press('ArrowDown');
  await until(()=>latest&&Object.values(latest.variants).every(v=>v.view_order?.bowl_work?.indexOf(originalOrder[0])>v.view_order?.bowl_work?.indexOf(originalOrder[1])),'shared order reaches every quote independently of lock');
  await page.locator('[data-edit=pump]').click();
  assert(await page.locator('#pe-row-dialog').evaluate(el=>el.open));
  assert.equal(await page.locator('#pe-help-popover:popover-open').count(),0,'dialog autofocus must not open help');
  await page.locator('[data-close=pe-row-dialog]').click();
  await page.locator('[data-table-link=equipment]').click();
  await until(()=>latest?.table_links?.equipment===true,'equipment lock enabled');
  await page.locator('[data-edit=pump]').click();
  await page.locator('#pe-row-form [name=name]').fill('Насос для сравнения '+width);
  await page.locator('#pe-row-form button[type=submit]').click();
  await until(()=>latest&&['economy','standard','premium'].every(t=>row(latest,t,'pump').name==='Насос для сравнения '+width),'locked row form propagates product fields');
  await page.locator('#pe-add-view').selectOption('extra_work');
  await page.locator('[data-add-selected]').click();
  await page.locator('#pe-row-form [name=name]').fill('Связанная дополнительная работа '+width);
  await page.locator('#pe-row-form [name=quantity]').fill('2');
  await page.locator('#pe-row-form [name=price]').fill('100');
  await page.locator('#pe-row-form button[type=submit]').click();
  await until(()=>latest&&['economy','standard','premium'].every(t=>latest.variants[t].blocks.flatMap(b=>b.rows).some(r=>r.name==='Связанная дополнительная работа '+width&&Number(r.quantity)===2&&Number(r.price)===100)),'locked new work added to all quotes');
  assert.equal(await page.locator('#pe-add-row-dialog').evaluate(el=>el.open),false,'locked add skips scope prompt');
  assert.equal(await page.locator('[data-table-link=extra_work]').getAttribute('aria-pressed'),'true');
  await place('[data-view-table=extra_work]');
  if(process.env.ESTIMATE_BROWSER_ARTIFACTS)await page.screenshot({path:path.join(process.env.ESTIMATE_BROWSER_ARTIFACTS,`linked-${width}.png`),fullPage:false});
  assert.deepEqual(errors,[]);
  reports.push({width,passed:true,quantityScrollDelta,jsErrors:errors.length});
  await page.close();
 }
 if(process.env.ESTIMATE_BROWSER_ARTIFACTS)await fs.writeFile(path.join(process.env.ESTIMATE_BROWSER_ARTIFACTS,'results.json'),JSON.stringify(reports,null,2));
 console.log(JSON.stringify(reports));
 }catch(error){console.error(error);console.error(JSON.stringify({page:await currentPage?.evaluate(()=>({status:document.querySelector('#pe-status')?.textContent,error:document.querySelector('#pe-row-error')?.textContent})),rows:Object.fromEntries(Object.entries(currentState?.variants||{}).map(([k,v])=>[k,v.blocks.flatMap(b=>b.rows).filter(r=>r.id===currentRow).map(r=>({id:r.id,quantity:r.quantity,auto:r.auto_quantity}))]))}));throw error;}finally{await browser.close();}
})().catch(()=>process.exit(1));
