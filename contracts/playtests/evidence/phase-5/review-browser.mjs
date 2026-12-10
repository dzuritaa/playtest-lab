// Synthetic local integration: fixture file has disposable session cookies.
// GTC_PLAYWRIGHT_MODULE may point to an existing @playwright/test installation.
import assert from 'node:assert/strict';
import {readFile,writeFile,mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
const {chromium}=await import(process.env.GTC_PLAYWRIGHT_MODULE || '@playwright/test');
const [fixtureFile,outputDir]=process.argv.slice(2);
const fixture=JSON.parse(await readFile(fixtureFile,'utf8'));
await mkdir(outputDir,{recursive:true});
const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});
const errors=[],external=[];
const contexts=[];
async function contextFor(role,options={}) {
  const context=await browser.newContext({viewport:{width:1440,height:1000},...options});contexts.push(context);
  await context.addCookies([{name:fixture.cookies.name,value:fixture.cookies[role],url:fixture.origin,httpOnly:true,sameSite:'Lax'}]);
  context.on('page',page=>{page.on('pageerror',error=>errors.push(String(error)));page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});page.on('request',request=>{if(!request.url().startsWith(fixture.origin))external.push(new URL(request.url()).origin);});});
  return context;
}
async function filter(page,value) {
  await page.getByLabel('Dificultad',{exact:true}).selectOption(value);
  await Promise.all([page.waitForResponse(response=>response.url().includes(fixture.round_url)&&response.request().headers()['hx-request']==='true'),page.getByRole('button',{name:'Aplicar filtro',exact:true}).click()]);
  await page.waitForFunction(value=>document.querySelector('select[name="difficulty"]').value===value,value);
}
async function capture(page,name) {
  await page.evaluate(async()=>{
    await document.fonts.ready;
    await Promise.all(document.getAnimations().filter(animation=>animation.effect?.getTiming().iterations!==Infinity).map(animation=>animation.finished.catch(()=>{})));
  });
  await page.screenshot({path:resolve(outputDir,name),fullPage:true,animations:'disabled'});
}
async function download(page,label,name) {
  const [file]=await Promise.all([page.waitForEvent('download'),page.getByRole('link',{name:label,exact:true}).click()]);
  const path=resolve(outputDir,name);await file.saveAs(path);return JSON.parse(await readFile(path,'utf8'));
}
try {
  const context=await contextFor('reviewer');
  const page=await context.newPage();await page.goto(fixture.origin+'/playtests/');
  assert.equal(await page.getByRole('link',{name:'Revisar rondas',exact:true}).count(),1);
  await page.getByRole('link',{name:'Revisar rondas',exact:true}).click();
  await page.getByLabel('Build',{exact:true}).selectOption(fixture.build_id);
  await page.getByRole('button',{name:'Aplicar',exact:true}).click();
  assert.equal(await page.getByRole('link',{name:'Revisar esta ronda',exact:true}).count(),1);
  await page.getByRole('link',{name:'Revisar esta ronda',exact:true}).click();
  assert.equal(await page.locator('.lab-stats > div').first().locator('strong').innerText(),'9');
  await capture(page,'round-desktop.png');
  await filter(page,'hard');
  assert(page.url().includes('difficulty=hard'));
  const filtered=await download(page,'Descargar resumen','filtered-summary.json');
  assert(filtered.runs.length>0&&filtered.runs.every(run=>run.difficulty==='hard'));
  await filter(page,'');
  await page.getByRole('link',{name:'Partida #'+fixture.golden_run_id,exact:true}).click();
  await page.getByRole('navigation',{name:'Páginas del recorrido'}).getByRole('link',{name:'Siguiente',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.lab-timeline li .lab-timeline-meta')?.textContent.includes('#51 '));
  await page.reload();assert((await page.locator('.lab-timeline-meta').first().innerText()).startsWith('#51 '));
  const raw=await download(page,'Descargar recorrido','run-export.json');
  assert.equal(raw.events.length,fixture.golden_event_count);
  assert.deepEqual(raw.events.map(entry=>entry.event.sequence),Array.from({length:raw.events.length},(_,index)=>index+1));
  await capture(page,'run-desktop.png');
  await page.goto(fixture.origin+fixture.round_url);
  const existingNotes=await page.getByRole('heading',{name:'¿La expansión se entiende antes del primer sitio?',exact:true}).count();
  await page.locator('.lab-note-form > summary').click();
  await page.getByLabel('Pregunta',{exact:true}).fill('¿La expansión se entiende antes del primer sitio?');
  await page.getByLabel('Evidencia observada',{exact:true}).fill('Recorridos sintéticos con usos de reclutamiento y expansión.');
  await page.getByLabel('Limitaciones',{exact:true}).fill('Datos automáticos; no son conducta de jugadores reales.');
  await page.getByLabel('Decisión de gameplay',{exact:true}).fill('Probar una explicación más clara del costo de expansión.');
  await page.getByLabel('Cómo se comprobará',{exact:true}).fill('Repetir el escenario conocido en la build siguiente.');
  await page.getByLabel('Partida de referencia (opcional)',{exact:true}).selectOption(String(fixture.base_run_id));
  await page.getByLabel('Build de seguimiento (opcional)',{exact:true}).selectOption(fixture.follow_build_id);
  await page.getByLabel('Ronda de seguimiento (opcional)',{exact:true}).selectOption(fixture.follow_round_id);
  await Promise.all([page.waitForURL(url=>url.hash==='#decisiones'),page.getByRole('button',{name:'Guardar decisión',exact:true}).click()]);
  assert.equal(await page.getByRole('heading',{name:'¿La expansión se entiende antes del primer sitio?',exact:true}).count(),existingNotes+1);
  const history=await page.evaluate(()=>localStorage.getItem('htmx-history-cache'));
  assert(!history||!history.includes('/playtests/'),'private review must not enter HTMX persistent history');
  await page.goto(fixture.origin+fixture.empty_url);assert.equal(await page.getByRole('heading',{name:'No hay partidas para esta selección'}).count(),1);
  const mobile=await contextFor('reader',{viewport:{width:390,height:844},isMobile:true,deviceScaleFactor:1});
  const phone=await mobile.newPage();await phone.goto(fixture.origin+fixture.round_url);
  const overflow=await phone.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1);
  assert(!overflow,'mobile document must not overflow horizontally');
  await phone.getByLabel('Dificultad',{exact:true}).focus();
  const ring=await phone.getByLabel('Dificultad',{exact:true}).evaluate(element=>getComputedStyle(element).outlineColor);
  assert.equal(ring,'rgb(68, 70, 155)');
  assert.equal(await phone.getByRole('button',{name:'Guardar decisión',exact:true}).count(),0);
  await capture(phone,'round-mobile.png');
  await phone.goto(fixture.origin+fixture.run_url);assert(!(await phone.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1)));
  await capture(phone,'run-mobile.png');
  const mobileWriter=await contextFor('reviewer',{viewport:{width:390,height:844},isMobile:true,deviceScaleFactor:1});
  const writer=await mobileWriter.newPage();await writer.goto(fixture.origin+fixture.round_url);
  await writer.locator('.lab-note-form > summary').click();
  await writer.getByLabel('Decisión de gameplay',{exact:true}).fill('Prueba de disposición del formulario móvil.');
  assert(!(await writer.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1)),'mobile reviewer form must fit');
  await writer.getByLabel('Decisión de gameplay',{exact:true}).scrollIntoViewIfNeeded();
  await capture(writer,'note-form-mobile.png');
  const withoutJs=await contextFor('reader',{javaScriptEnabled:false});
  const plain=await withoutJs.newPage();await plain.goto(fixture.origin+fixture.round_url);
  await plain.getByLabel('Dificultad',{exact:true}).selectOption('hard');await plain.getByRole('button',{name:'Aplicar filtro',exact:true}).click();
  assert(plain.url().includes('difficulty=hard'));
  await plain.goto(fixture.origin+fixture.run_url+'?page=2');assert((await plain.locator('.lab-timeline-meta').first().innerText()).startsWith('#51 '));
  const forbidden=await context.request.get(fixture.origin+'/playtests/review/projects/'+fixture.foreign_project_id+'/');assert.equal(forbidden.status(),404);
  assert.deepEqual(external,[],'private review must not contact analytics or third parties');assert.deepEqual(errors,[]);
  await writeFile(resolve(outputDir,'browser-results.json'),JSON.stringify({browser:'Chromium',desktop:'1440x1000',mobile_emulation:'390x844',summary_counts:true,build_round_picker:true,htmx_filter:true,filtered_download:true,timeline_page_2:true,full_run_export:true,csrf_note_creation:true,reader_cannot_write:true,foreign_project_404:true,no_javascript_flow:true,no_persistent_htmx_history:true,no_document_overflow:true,mobile_writer_layout:true,focus_ring:true,no_third_party_requests:true,runtime_errors:errors,physical_phone:false},null,2));
  console.log('PASS review UI: desktop/mobile, HTMX + no JS, downloads, CSRF note and privacy');
} finally {await Promise.all(contexts.map(context=>context.close()));await browser.close();}
