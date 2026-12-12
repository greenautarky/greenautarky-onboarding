// Guard cases on a device WITH the guard (2.17.2 / 2.18.2): resume after a reload,
// the replace offer for the same address, no lock-out of the run's own account,
// a dead websocket (spinner -> message + retry). Usage: node c8.mjs resume|wsdead
import * as L from './lib.mjs';
const { chromium, devices } = L.PW;
const V = process.argv[2] || 'resume';
const b = await chromium.launch();
const c = await b.newContext({ ...devices['Pixel 7'], locale: 'de-DE' });
if (V === 'wsdead') await c.routeWebSocket(/api\/websocket/, () => { /* never answers */ });
const p = await c.newPage(); L.logNet(p, V);
const body = () => p.evaluate(() => document.body.innerText).catch(() => '');
const ok = (name, cond, extra = '') => console.log(`${cond ? 'PASS' : 'FAIL'} ${name} ${extra}`);
try {
  await L.toPin(p); await L.doPin(p); await p.locator('ga-setup-gdpr').waitFor(); await L.doGdpr(p);
  await p.locator('ga-setup-create-user').waitFor(); await L.fillUser(p, L.pw1);
  await L.click(p, /konto erstellen/i);
  if (V === 'wsdead') {
    await p.waitForTimeout(12000); ok('no message before 30 s', !(await p.locator('#ga-guard-slow').count()));
    await p.waitForTimeout(26000); await L.shot(p, 'wsdead-message');
    ok('message with retry after 30 s', (await p.locator('#ga-guard-slow').count()) === 1 && /Erneut versuchen/.test(await body()));
    await p.locator('#ga-guard-slow button').click(); await p.waitForTimeout(4000);
    const s = await L.shot(p, 'wsdead-after-retry');
    ok('retry resumes at the account step with the hint', /ga-setup-create-user/.test(s.step) && /bereits angelegt/.test(s.txt));
  } else {
    await p.waitForTimeout(6000); let s = await L.shot(p, 'telemetry'); ok('telemetry page has text', /analytics/.test(s.step) && s.txt.length > 1500);
    await p.reload({ waitUntil: 'networkidle' }); await p.waitForTimeout(2500); s = await L.shot(p, 'after-reload');
    ok('reload resumes at the account step, not at welcome', /ga-setup-create-user/.test(s.step), s.step);
    ok('German hint that the account exists', /bereits angelegt/.test(s.txt));
    for (let i = 1; i <= 7; i++) {
      await L.fillUser(p, L.pw2); await L.click(p, /konto erstellen/i); await p.waitForTimeout(1500);
      const t = await body();
      if (i === 1) await L.shot(p, 'wrong-password-offer');
      ok(`try ${i} with another password: German answer, no lock-out`, !/Too many|Zu viele Versuche/.test(t) && /Konto|Passwort/.test(t));
    }
    const rep = p.locator('.replace-account, ha-button.replace-account').first();
    ok('replace button offered', (await rep.count()) > 0);
    if (await rep.count()) { await rep.click(); await p.waitForTimeout(6000); s = await L.shot(p, 'after-replace'); ok('replace leads to the telemetry page', /analytics/.test(s.step), s.step); }
  }
} catch (e) { console.log('ERROR', String(e).split('\n')[0]); await L.shot(p, 'error'); }
await b.close();
