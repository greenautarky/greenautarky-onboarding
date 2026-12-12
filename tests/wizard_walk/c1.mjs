import * as L from './lib.mjs';
const { chromium, webkit, devices } = L.PW;
const b = await L.launch(); const c = await L.ctx(b); const p = await c.newPage(); L.logNet(p, 'c1');
try {
  await L.toPin(p); await L.doPin(p); await L.shot(p, 'pin-typed');
  await p.locator('ga-setup-gdpr').waitFor({ timeout: 15000 }); await L.shot(p, 'gdpr');
  await L.doGdpr(p); await p.locator('ga-setup-create-user').waitFor(); await L.fillUser(p, L.pw1); await L.shot(p, 'account-filled');
  await L.click(p, /konto erstellen/i);
  await p.waitForTimeout(6000); await L.shot(p, 'after-account');
  console.log('STATUS', JSON.stringify(await L.status()));
  await p.screenshot({ path: L.OUT + '/zz-state.png' });
  await c.storageState({ path: L.OUT + '/ctx1.json' });
} catch (e) { console.log('ERROR', String(e).split('\n')[0]); await L.shot(p, 'error'); }
await b.close();
