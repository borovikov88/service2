const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {chromium} = require('playwright');
(async () => {
  let input=''; for await (const chunk of process.stdin) input+=chunk;
  const f=JSON.parse(input); assert.match(f.base,/^http:\/\/(localhost|127\.0\.0\.1):[0-9]+$/);
  const browser=await chromium.launch({headless:true});
  try {
    const context=await browser.newContext({viewport:{width:1440,height:1000},serviceWorkers:'block'});
    await context.addCookies([{name:f.sessionCookieName,value:f.sessionCookie,url:f.base}]);
    const bundle=readFileSync(require.resolve('bootstrap/dist/js/bootstrap.bundle.min.js'),'utf8');
    await context.route('**/*', route=>{
      const url=route.request().url();
      if(url==='https://cdn.jsdelivr.net/npm/bootstrap@5.2.3/dist/js/bootstrap.bundle.min.js') return route.fulfill({status:200,contentType:'application/javascript',body:bundle});
      return new URL(url).origin===f.base ? route.continue() : route.abort();
    });
    const page=await context.newPage(),errors=[],requests=[];
    page.on('pageerror',e=>errors.push(e.message)); page.on('request',r=>requests.push({path:new URL(r.url()).pathname,method:r.method()}));
    console.log('PHASE navigation'); await page.goto(f.base+f.workspace); console.log('PHASE loaded');
    const card=page.locator(`[data-lead-id="${f.leadId}"]`); await card.waitFor();
    const messageCard=page.locator(`[data-lead-id="${f.messageLeadId}"]`);
    assert.match(await messageCard.innerText(), /Сообщение Авито/);
    assert.match(await messageCard.innerText(), /Synthetic message contact/);
    assert.match(await messageCard.innerText(), /время события неизвестно/);
    assert.match(await card.innerText(), /Входящий звонок/);
    assert.match(await card.innerText(), /Synthetic known caller/);
    assert.equal((await card.innerText()).split('Synthetic known caller').length-1,1);
    assert.equal(await card.getByText('Переместить',{exact:true}).count(),0);
    await card.locator('button').first().click();
    await page.getByRole('button',{name:'Редактировать: Название',exact:true}).click();
    const titleForm=page.getByRole('button',{name:'Сохранить: Название',exact:true}).locator('xpath=ancestor::form');
    assert.match(await titleForm.getByLabel('Название',{exact:true}).inputValue(),/Synthetic known caller/);
    await titleForm.getByRole('button',{name:'Сохранить: Название',exact:true}).click();
    assert.equal(await titleForm.isHidden(),true,'An unchanged generated title closes without freezing it');
    assert.equal(requests.filter(r=>r.method==='POST').length,0);
    assert.equal(await page.locator('#lead-dialog a.lead-contact').getAttribute('href'),f.contactUrl);
    assert.match(await page.locator('.crm-activity-event.is-call .crm-activity-changes').first().textContent(),/Synthetic known caller.*→.*Synthetic source employee/);
    await page.getByText('Резюме и расшифровка',{exact:true}).click();
    assert.ok((await page.locator('.crm-activity-transcript').first().textContent()).includes('<script>neverExecute()</script>'));
    assert.equal(await page.locator('#lead-dialog script').count(),0);
    assert.ok(await page.locator('#lead-dialog').evaluate(n=>n.scrollWidth<=n.clientWidth+1),'Desktop dialog must not overflow horizontally');
    const layout=await page.locator('.lead-detail-grid').boundingBox();assert.ok(layout.width>900,'Desktop two-column card must use expanded width');
    if(process.env.CRM_SYNTHETIC_SCREENSHOTS)await page.screenshot({path:process.env.CRM_SYNTHETIC_SCREENSHOTS+'/lead-desktop.png'});
    assert.equal(await page.locator('audio').getAttribute('preload'),'none');
    assert.equal(requests.filter(r=>r.path===f.recording).length,0);
    console.log('PHASE audio'); const audioResponse=page.waitForResponse(r=>new URL(r.url()).pathname===f.recording);
    await page.locator('audio').evaluate(audio=>audio.play());
    assert.ok([200,206].includes((await audioResponse).status()));
    console.log('PHASE suggestions');
    const use=page.getByRole('button',{name:'Предложить текст потребности',exact:true});
    await use.click();
    const need=page.locator('[data-inline-lead-need="true"]'); assert.equal(await need.inputValue(),'Synthetic suggested requirement');
    assert.equal(requests.filter(r=>r.method==='POST').length,0);
    await need.fill('Manual pending text'); await use.click(); assert.equal(await need.inputValue(),'Manual pending text');
    await need.fill(''); await use.click();
    const form=need.locator('xpath=ancestor::form');
    console.log('PHASE save'); const refreshed=page.waitForResponse(r=>new URL(r.url()).pathname===f.data && r.request().method()==='GET');
    const saved=page.waitForResponse(r=>new URL(r.url()).pathname===f.command && r.request().method()==='POST');
    await form.getByRole('button',{name:'Сохранить: Потребность',exact:true}).click(); assert.equal((await saved).status(),200);
    assert.equal((await refreshed).status(),200,'Post-save list refresh must succeed');
    await page.waitForFunction(()=>document.querySelector('#lead-operations')?.textContent.trim()===''
      && document.querySelector('#lead-list')?.getAttribute('aria-busy')==='false'
      && document.querySelector('[data-inline-lead-need="true"]')?.value==='Synthetic suggested requirement');
    console.log('PHASE saved and refreshed');
    console.log('PHASE mobile'); await page.setViewportSize({width:390,height:844}); await page.emulateMedia({colorScheme:'dark'});
    await page.reload(); await page.getByRole('button',{name:'Редактировать: Потребность',exact:true}).click(); await page.locator('[data-inline-lead-need="true"]').waitFor();
    assert.equal(await page.locator('[data-inline-lead-need="true"]').inputValue(),'Synthetic suggested requirement');
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    if(process.env.CRM_SYNTHETIC_SCREENSHOTS)await page.screenshot({path:process.env.CRM_SYNTHETIC_SCREENSHOTS+'/lead-mobile.png'});
    await page.getByRole('button',{name:'Редактировать: Название',exact:true}).click();
    const manualTitleForm=page.getByRole('button',{name:'Сохранить: Название',exact:true}).locator('xpath=ancestor::form');
    await manualTitleForm.getByLabel('Название',{exact:true}).fill('Synthetic manually titled inquiry');
    const titleSaved=page.waitForResponse(r=>new URL(r.url()).pathname===f.command && r.request().method()==='POST');
    const titleRefreshed=page.waitForResponse(r=>new URL(r.url()).pathname===f.data && r.request().method()==='GET');
    const titleActivity=page.waitForResponse(r=>new URL(r.url()).pathname===f.activity && r.request().method()==='GET');
    await manualTitleForm.getByRole('button',{name:'Сохранить: Название',exact:true}).click();
    const titleResponse=await titleSaved; assert.equal(titleResponse.status(),200);
    assert.deepEqual(titleResponse.request().postDataJSON().changes,{title:'Synthetic manually titled inquiry'});
    const titleRefreshResponse=await titleRefreshed;
    assert.equal(titleRefreshResponse.status(),200,'Title-save list refresh must succeed before fixture writes resume');
    await titleRefreshResponse.finished();
    const titleActivityResponse=await titleActivity;
    assert.equal(titleActivityResponse.status(),200,'Title-save history refresh must finish before fixture writes resume');
    await titleActivityResponse.finished();
    await page.waitForFunction(()=>document.querySelector('#lead-dialog-title')?.textContent==='Synthetic manually titled inquiry'
      && document.querySelector('#lead-operations')?.textContent.trim()===''
      && document.querySelector('#lead-list')?.getAttribute('aria-busy')==='false'
      && document.querySelector('#lead-dialog .crm-activity-refresh')?.disabled===false);
    assert.equal(requests.filter(r=>r.path.includes('/analysis/')).length,0,'Card GET and save must not start/poll analysis');
    assert.deepEqual(errors,[]); console.log('Source metadata, generated/manual titles, protected saved content, audio, explicit suggestion/save, reload and mobile PASS');
  } finally {console.log('PHASE close'); await browser.close(); console.log('PHASE closed');}
})().catch(e=>{console.error(e);process.exitCode=1;});
