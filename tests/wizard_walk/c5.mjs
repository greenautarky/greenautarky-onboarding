import * as L from './lib.mjs';
const { chromium, webkit, devices } = L.PW;
const scheme = process.argv[2] || 'dark';
const b = await L.launch();
const c = await b.newContext({ ...devices['Pixel 7'], locale: 'de-DE', colorScheme: scheme });
const p = await c.newPage(); L.logNet(p, 'c5');
try {
  console.log('== scheme', scheme);
  await p.goto(L.URL + '/greenautarky-setup.html', { waitUntil: 'networkidle' });
  await L.click(p, /einrichten/i); await p.waitForTimeout(1500); let s = await L.shot(p, 'welcome-done-' + scheme);
  if (/ga-setup-pin/.test(s.step)) { await L.doPin(p); await p.waitForTimeout(2000); }
  await L.shot(p, 'gdpr-' + scheme);
  await L.doGdpr(p); await p.locator('ga-setup-create-user').waitFor(); await L.shot(p, 'user-' + scheme); await L.fillUser(p, L.pw1);
  await L.click(p, /konto erstellen/i); await p.waitForTimeout(7000); s = await L.shot(p, 'telemetry-' + scheme);
  const col = await p.evaluate(() => { const a = document.querySelector('ha-panel-greenautarky-setup'); const an = a.shadowRoot.querySelector('ga-setup-analytics'); const h = an.shadowRoot.querySelector('h1'); const cs = getComputedStyle(h); const card = getComputedStyle(a.shadowRoot.querySelector('ha-card')); return { h1color: cs.color, cardbg: card.backgroundColor, htmlcls: document.documentElement.className, bodybg: getComputedStyle(document.body).backgroundColor }; });
  console.log('COLORS', JSON.stringify(col));
} catch (e) { console.log('ERROR', String(e).split('\n')[0]); await L.shot(p, 'error'); }
await b.close();
