// Phone-sized walk of the setup wizard against a LIVE device (not run by CI).
// Reproduces the resident dead ends of Odoo #2287: reload after the account step,
// same address with a wrong / right password, browser back, a new browser context
// (tab closed), slow or lost responses, Safari engine. Cases: c1 (create the
// account, stop on the telemetry page), c2 (reload / wrong password / back),
// c3 [fresh] (right password, reload), c5 dark|light, c6 <variant>, c7 <variant>
// (ios, locale-fr, ls-fr, ls-deAT, quota, quota-late, nostore, wsslow, wsdead), c8 resume|wsdead
// (the guard cases: resume, replace offer, no lock-out, dead websocket).
// Run c1 first on a device whose wizard is reset; c2/c3 reuse c1's saved state.
//   WALK_URL      base URL of the device (reachable from this machine)
//   WALK_PIN_FILE file holding the 6-digit PIN (mode 600; never printed)
//   WALK_PW1/PW2  files holding two different throw-away passwords (mode 600)
//   WALK_OUT      output directory for screenshots   WALK_PLAYWRIGHT  path to playwright's index.mjs
// Note: the account step throttles adoption (5 per 10 min) - a device restart clears it.
const PW = await import(process.env.WALK_PLAYWRIGHT);
const { chromium, devices } = PW;
export { PW };
import fs from 'fs';
export const URL = process.env.WALK_URL;
export const pin = fs.readFileSync(process.env.WALK_PIN_FILE, 'utf8').trim();
export const pw1 = fs.readFileSync(process.env.WALK_PW1, 'utf8').trim();
export const pw2 = fs.readFileSync(process.env.WALK_PW2, 'utf8').trim();
export const EMAIL = 'walk@example.invalid';
export const OUT = process.env.WALK_OUT || './wizard-walk-shots'; fs.mkdirSync(OUT, { recursive: true });
let n = 0;
export async function launch() {
  const b = await chromium.launch();
  return b;
}
export async function ctx(b) {
  const c = await b.newContext({ ...devices['Pixel 7'], locale: 'de-DE' });
  return c;
}
// visible text across shadow roots
const TXT = () => { const out = []; const walk = (r) => { for (const e of r.querySelectorAll('*')) { if (e.shadowRoot) walk(e.shadowRoot); } const t = r.innerText ?? r.textContent; }; 
  const collect = (root) => { let s = ''; const w = (n) => { if (n.nodeType === 3) { s += n.textContent + ' '; } else if (n.nodeType === 1) { if (['STYLE','SCRIPT'].includes(n.tagName)) return; if (n.shadowRoot) w(n.shadowRoot); for (const c of n.childNodes) w(c); } else if (n.nodeType === 11) { for (const c of n.childNodes) w(c); } }; w(root); return s.replace(/\s+/g, ' ').trim(); };
  return collect(document.body); };
export async function shot(p, tag) {
  await p.waitForTimeout(1200);
  await p.screenshot({ path: `${OUT}/${String(++n).padStart(2, '0')}-${tag}.png` });
  const txt = await p.evaluate(TXT).catch(() => '?');
  const step = await p.evaluate(() => { const r = document.querySelector('ha-panel-greenautarky-setup'); const s = r?.shadowRoot; return s ? [...s.querySelectorAll('ga-setup-welcome,ga-setup-pin,ga-setup-gdpr,ga-setup-create-user,ga-setup-analytics,ga-setup-ethernet,.loading')].map(e => e.tagName.toLowerCase() + (e.className === 'loading' ? '.loading' : '')).join(',') : 'none'; }).catch(() => '?');
  console.log(`[${n}] ${tag} url=${p.url().replace(URL, '')} step=${step} textlen=${txt.length} text="${txt.slice(0, 160)}"`);
  return { txt, step };
}
export async function status() { const r = await fetch(URL + '/api/greenautarky_site/status'); return r.json(); }
export async function click(p, re) { const l = p.locator('ha-button, button, mwc-button').filter({ hasText: re }).first(); await l.waitFor({ timeout: 15000 }); await l.click(); }
export async function toPin(p) { await p.goto(URL + '/greenautarky-setup.html', { waitUntil: 'networkidle' }); await shot(p, 'start'); await click(p, /einrichten/i); await p.locator('input').first().waitFor({ timeout: 15000 }); }
export async function doPin(p) { await p.locator('ga-setup-pin input').first().focus(); await p.keyboard.type(pin, { delay: 100 }); }
export async function doGdpr(p) { await p.locator('ga-setup-gdpr input[type="checkbox"]').first().check(); await click(p, /weiter/i); }
export async function fillUser(p, pw, email = EMAIL) {
  const cu = p.locator('ga-setup-create-user');
  await cu.locator('input:not([type="password"]):not([type="checkbox"])').first().fill(email);
  for (const i of await cu.locator('input[type="password"]').all()) await i.fill(pw);
}
export function logNet(p, tag) { p.on('response', (r) => { const u = r.url(); if (/greenautarky_site|auth\/token|websocket/.test(u)) console.log(`   net ${tag} ${r.request().method()} ${u.replace(URL,'')} ${r.status()}`); }); p.on('requestfailed', (r) => console.log(`   netfail ${tag} ${r.url().replace(URL,'')} ${r.failure()?.errorText}`)); p.on('console', (m) => { if (m.type() === 'error') console.log(`   console.error ${m.text().slice(0,140)}`); }); p.on('dialog', async (d) => { console.log(`   DIALOG ${d.message().slice(0,100)}`); await d.dismiss(); }); }
