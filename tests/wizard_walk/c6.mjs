import * as L from './lib.mjs';
const { chromium, webkit, devices } = L.PW;
const V = process.argv[2];
const b = await L.launch();
const c = await b.newContext({ ...devices['Pixel 7'], locale: 'de-DE' });
const p = await c.newPage(); L.logNet(p, V);
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
if (V === 'slowtoken') await c.route('**/auth/token', async r => { await sleep(20000); await r.continue(); });
if (V === 'wsdead') await c.routeWebSocket(/api\/websocket/, ws => { /* never connect, never answer */ });
if (V === 'wsclose') await c.routeWebSocket(/api\/websocket/, ws => { ws.close(); });
if (V === 'lostresp') await c.route('**/api/greenautarky_site/create_user', async r => { await r.fetch(); await r.abort('connectionreset'); });
if (V === 'slowtrans') await c.route('**/static/translations/**', async r => { await sleep(25000); await r.continue(); });
if (V === 'trans200') await c.route('**/static/translations/**', async r => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
if (V === 'slowtele') await c.route('**/api/greenautarky_site/telemetry', async r => { await sleep(30000); await r.continue(); });
try {
  console.log('== VARIANT', V);
  await p.goto(L.URL + '/greenautarky-setup.html', { waitUntil: 'networkidle' });
  await L.click(p, /einrichten/i); await p.waitForTimeout(1500); let s = await L.shot(p, V + '-welcome');
  if (/ga-setup-pin/.test(s.step)) { await L.doPin(p); await p.waitForTimeout(2000); }
  await L.doGdpr(p); await p.locator('ga-setup-create-user').waitFor(); await L.fillUser(p, L.pw1);
  await L.click(p, /konto erstellen/i);
  for (const t of [3000, 12000, 25000]) { await p.waitForTimeout(t === 3000 ? 3000 : t - (t===12000?3000:12000)); s = await L.shot(p, `${V}-t${t/1000}s`); }
  if (/analytics/.test(s.step) && V === 'slowtele') { await L.click(p, /weiter|fertig|abschlie/i); for (const t of [3, 15, 35]) { await p.waitForTimeout(t===3?3000:t===15?12000:20000); await L.shot(p, `${V}-tele-t${t}s`); } }
} catch (e) { console.log('ERROR', String(e).split('\n')[0]); await L.shot(p, V + '-error'); }
await b.close();
