import * as L from './lib.mjs';
const { chromium, webkit, devices } = L.PW;
const b = await L.launch();
const c = await b.newContext({ ...devices['Pixel 7'], locale: 'de-DE', storageState: L.OUT + '/ctx1.json' });
const p = await c.newPage(); L.logNet(p, 'c2');
try {
  console.log('== CASE reload after account step (cookies kept)');
  await p.goto(L.URL + '/greenautarky-setup.html', { waitUntil: 'networkidle' }); await L.shot(p, 'reload-start');
  await L.click(p, /einrichten/i); await p.waitForTimeout(1500); let s = await L.shot(p, 'reload-after-welcome');
  console.log('pin_verified via browser:', JSON.stringify(await p.evaluate(async () => (await (await fetch('/api/greenautarky_site/status')).json()))));
  if (/ga-setup-pin/.test(s.step)) { await L.doPin(p); await p.waitForTimeout(2000); s = await L.shot(p, 'reload-after-pin'); }
  if (/gdpr/.test(s.step)) { await L.doGdpr(p); await p.waitForTimeout(1500); s = await L.shot(p, 'reload-after-gdpr'); }
  console.log('== CASE same address WRONG password');
  await L.fillUser(p, L.pw2); await L.shot(p, 'sameaddr-wrong-filled');
  await L.click(p, /konto erstellen/i); await p.waitForTimeout(3000); await L.shot(p, 'sameaddr-wrong-result');
  console.log('== CASE browser back from user step'); await p.goBack(); await p.waitForTimeout(1200); await L.shot(p, 'back-1');
  await p.goForward().catch(()=>{}); await p.waitForTimeout(1200); await L.shot(p, 'forward-1');
  console.log('== CASE same address RIGHT password');
  const cu = p.locator('ga-setup-create-user'); 
  if (await cu.count()) { await L.fillUser(p, L.pw1); await L.click(p, /konto erstellen/i); await p.waitForTimeout(6000); await L.shot(p, 'sameaddr-right-result'); }
  console.log('STATUS', JSON.stringify(await L.status()));
} catch (e) { console.log('ERROR', String(e).split('\n')[0]); await L.shot(p, 'error'); }
await b.close();
