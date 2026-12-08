// Actual calculator dialogs, synthetic loopback fixture; never run on production.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const url=process.env.ESTIMATE_BROWSER_URL||'http://127.0.0.1:8878/estimates/';
assert(['127.0.0.1','localhost','[::1]'].includes(new URL(url).hostname),'Use a local synthetic fixture only');
const image='https://shop.aqualine22.ru/image/dialog-selection.svg';
const product={id:'90001',name:'Synthetic dialog-selection image',sku:'DIALOG-01',brand:'Synthetic',
 kind:'pump',available:true,price:'100',power:'unknown',warning:'Synthetic fixture only.',image,
 url:'https://shop.aqualine22.ru/product-90001.html'};
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||'/usr/bin/chromium',headless:true});
 const reports=[];let currentPage;
 try{for(const width of [1366,390]){
  const page=await browser.newPage({viewport:{width,height:900},hasTouch:width===390});currentPage=page;
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.route(image,route=>route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="180"><rect width="300" height="180" fill="#d5eeee"/><text x="20" y="95">Synthetic image</text></svg>'}));
  await page.route(target=>target.pathname.includes('/estimates/api/'),route=>{
   const data=route.request().postDataJSON();
   return data?.action==='catalog_search'?route.fulfill({json:{total:1,status:{count:1,brands:{}},products:[product]}}):route.continue();
  });
  await page.goto(url);await page.locator('[data-shop="pump"]').waitFor();
  const openCatalog=async()=>{
   await page.locator('[data-shop="pump"]').click();
   await page.locator('#pe-catalog-dialog [data-image]').waitFor();
  };
  for(const kind of ['catalog','image']){
   const selector='#pe-'+kind+'-dialog',dialog=page.locator(selector);
   const open=async()=>{
    if(!await page.locator('#pe-catalog-dialog').isVisible())await openCatalog();
    if(kind==='image'){
     await page.locator('#pe-catalog-dialog [data-image]').first().click();
     await page.locator('#pe-image-large').waitFor();
    }
    await dialog.waitFor();
   };
   await open();
   const inside=kind==='catalog'?page.locator('#pe-catalog-query'):page.locator('#pe-image-title');
   const expected=kind==='catalog'?'Выделить этот текст, сохранив значение':await inside.textContent();
   if(kind==='catalog')await inside.fill(expected);
   const unchanged=async()=>assert.equal(kind==='catalog'?await inside.inputValue():await inside.textContent(),expected);
   const points=async()=>{
    const box=await dialog.boundingBox(),field=await inside.boundingBox();
    assert(box.x>=8,'Fixture needs a real backdrop outside the dialog');
    return {outside:{x:Math.max(1,box.x-6),y:Math.max(5,Math.min(895,field.y+field.height/2))},
     inside:{x:field.x+Math.min(80,field.width-10),y:field.y+field.height/2}};
   };
   let p=await points();
   await page.mouse.move(p.inside.x,p.inside.y);await page.mouse.down();
   await page.mouse.move(p.outside.x,p.outside.y,{steps:12});await page.mouse.up();
   assert(await dialog.isVisible(),kind+': inside-to-outside selection closed dialog');await unchanged();
   if(kind==='catalog')assert(await inside.evaluate(el=>el.selectionEnd>el.selectionStart),'Text drag did not select input text');
   p=await points();await page.mouse.move(p.outside.x,p.outside.y);await page.mouse.down();
   await page.mouse.move(p.inside.x,p.inside.y,{steps:12});await page.mouse.up();
   assert(await dialog.isVisible(),kind+': outside-to-inside drag closed dialog');await unchanged();
   await dialog.evaluate(el=>el.addEventListener('pointerdown',event=>{window.dialogTestPointer=event.pointerId;},{once:true}));
   p=await points();await page.mouse.move(p.outside.x,p.outside.y);await page.mouse.down();
   await dialog.dispatchEvent('pointercancel',{pointerId:await page.evaluate(()=>window.dialogTestPointer),pointerType:'mouse',isPrimary:true});
   await page.mouse.up();assert(await dialog.isVisible(),kind+': pointercancel left backdrop armed');
   await page.mouse.click(p.outside.x,p.outside.y);assert(!await dialog.isVisible(),kind+': deliberate outside click did not close');
   await open();await page.keyboard.press('Escape');assert(!await dialog.isVisible(),kind+': Escape did not close');
   await open();await dialog.locator('[data-close="pe-'+kind+'-dialog"]').click();assert(!await dialog.isVisible(),kind+': close button failed');
   if(width===390){await open();p=await points();await page.touchscreen.tap(p.outside.x,p.outside.y);assert(!await dialog.isVisible(),kind+': outside touch tap did not close');}
   if(kind==='image')assert(await page.locator('#pe-catalog-dialog').isVisible(),'Closing image must retain its parent catalog dialog');
   reports.push({width,dialog:kind,selectionPreserved:true,outsideToInside:true,pointercancel:true,outsideClick:true,escape:true,button:true,touch:width===390});
  }
  assert.deepEqual(errors,[],'Browser JavaScript errors');await page.close();currentPage=null;
 }
 if(process.env.ESTIMATE_BROWSER_ARTIFACTS){await fs.mkdir(process.env.ESTIMATE_BROWSER_ARTIFACTS,{recursive:true});await fs.writeFile(path.join(process.env.ESTIMATE_BROWSER_ARTIFACTS,'dialog-selection.json'),JSON.stringify(reports,null,2));}
 console.log(JSON.stringify({reports,jsErrors:0}));
 }catch(error){if(currentPage&&process.env.ESTIMATE_BROWSER_ARTIFACTS)await currentPage.screenshot({path:path.join(process.env.ESTIMATE_BROWSER_ARTIFACTS,'dialog-selection-failure.png')}).catch(()=>{});throw error;
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
