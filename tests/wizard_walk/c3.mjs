import * as L from './lib.mjs';
const { chromium, webkit, devices } = L.PW;
const fresh = process.argv[2] === 'fresh';
const b = await L.launch();
const c = await b.newContext({ ...devices['Pixel 7'], locale: 'de-DE', ...(fresh ? {} : { storageState: L.OUT + '/ctx1.json' }) });
const p = await c.newPage(); L.logNet(p, fresh ? 'c4' : 'c3');
try {
  console.log('== CASE ' + (fresh ? 'new browser context (tab closed, session cookie gone), same address RIGHT password' : 'same address RIGHT password, cookies kept'));
  await p.goto(L.URL + '/greenautarky-setup.html', { waitUntil: 'networkidle' });
  await L.click(p, /einrichten/i); await p.waitForTimeout(1500); let s = await L.shot(p, 'welcome-done');
  if (/ga-setup-pin/.test(s.step)) { await L.doPin(p); await p.waitForTimeout(2000); s = await L.shot(p, 'after-pin'); }
  await L.doGdpr(p); await p.locator('ga-setup-create-user').waitFor(); await L.fillUser(p, L.pw1);
  await L.click(p, /konto erstellen/i); await p.waitForTimeout(7000); s = await L.shot(p, 'right-pw-result');
  console.log('STATUS', JSON.stringify(await L.status()));
  if (/analytics/.test(s.step)) {
    console.log('== reload on telemetry page'); await p.reload({ waitUntil: 'networkidle' }); await L.shot(p, 'reload-on-telemetry');
  }
} catch (e) { console.log('ERROR', String(e).split('\n')[0]); await L.shot(p, 'error'); }
await b.close();
