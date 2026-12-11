import * as L from './lib.mjs';
const { chromium, webkit, devices } = L.PW;
const V = process.argv[2];
const eng = V.startsWith('ios') ? webkit : chromium;
const dev = V.startsWith('ios') ? devices['iPhone 14'] : devices['Pixel 7'];
const b = await eng.launch();
const opts = { ...dev, locale: V === 'locale-fr' ? 'fr-FR' : V === 'locale-deAT' ? 'de-AT' : 'de-DE' };
const c = await b.newContext(opts);
if (V === 'ls-fr') await c.addInitScript(() => localStorage.setItem('selectedLanguage', JSON.stringify('fr')));
if (V === 'ls-deAT') await c.addInitScript(() => localStorage.setItem('selectedLanguage', JSON.stringify('de-AT')));
if (V === 'quota') await c.addInitScript(() => { Storage.prototype.setItem = function () { throw new DOMException('quota', 'QuotaExceededError'); }; });
if (V === 'quota-late') await c.addInitScript(() => {
  const real = window.localStorage;
  try { real.setItem('selectedLanguage', JSON.stringify('de')); } catch (e) { /* ignore */ }
  const boom = () => { throw new DOMException('quota', 'QuotaExceededError'); };
  const proxy = new Proxy(real, { get: (t, k) => (k === 'setItem' ? boom : k === 'getItem' ? (x) => real.getItem(x) : k === 'removeItem' ? (x) => real.removeItem(x) : typeof t[k] === 'function' ? t[k].bind(t) : t[k]), set: boom });
  Object.defineProperty(window, 'localStorage', { get: () => proxy });
});
if (V === 'nostore') await c.addInitScript(() => { for (const k of ['localStorage', 'sessionStorage']) Object.defineProperty(window, k, { get() { throw new DOMException('denied', 'SecurityError'); } }); });
if (V === 'wsslow') await c.routeWebSocket(/api\/websocket/, (ws) => { const s = ws.connectToServer(); ws.onMessage((m) => setTimeout(() => s.send(m), 8000)); s.onMessage((m) => setTimeout(() => ws.send(m), 8000)); });
if (V === 'wsdead') await c.routeWebSocket(/api\/websocket/, () => { /* never connect */ });
const p = await c.newPage(); L.logNet(p, V);
try {
  console.log('== VARIANT', V);
  await p.goto(L.URL + '/greenautarky-setup.html', { waitUntil: 'networkidle' });
  await L.click(p, /einrichten|setup|configur/i); await p.waitForTimeout(1500); let s = await L.shot(p, V + '-welcome');
  if (/ga-setup-pin/.test(s.step)) { await L.doPin(p); await p.waitForTimeout(2000); }
  await L.shot(p, V + '-gdpr'); await L.doGdpr(p); await p.locator('ga-setup-create-user').waitFor(); await L.fillUser(p, L.pw1);
  await L.click(p, /konto erstellen|create/i); await p.waitForTimeout(8000); s = await L.shot(p, V + '-telemetry');
} catch (e) { console.log('ERROR', String(e).split('\n')[0]); await L.shot(p, V + '-error'); }
await b.close();
