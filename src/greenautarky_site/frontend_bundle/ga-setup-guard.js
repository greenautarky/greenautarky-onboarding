/**
 * greenautarky setup page - guard (Odoo #2287).
 *
 * A small plain script, loaded by greenautarky-setup.html BEFORE the compiled
 * wizard. It does not change the compiled bytes; it works from outside, through
 * what the page already exposes (the panel element's reactive properties and
 * methods, and window.fetch). Four jobs, all for a resident on a flaky phone:
 *
 *  1. RESUME. A reload used to restart the wizard at "welcome" and ignore what the
 *     server already knows. From the status view: PIN proved -> skip to the first
 *     step still to do (privacy, or the account step when the privacy step is done).
 *  2. TIMEOUT. A spinner for more than 30 s turns into a message in the resident's
 *     language and a retry button (a reload, which resumes at the right step).
 *  3. NO TEXT, NO CONSENT. A consent page that rendered no text is made inert and
 *     explains itself - this is the protection for BOTH consent pages (the
 *     telemetry decision is stored over the websocket, which cannot be checked on
 *     the server). The privacy POST also carries X-GA-Text-Shown (characters on the
 *     page): a claim of the page, protection against a blank page in a normal
 *     browser, not proof of consent.
 *  4. STORAGE THAT REFUSES. Private mode or a full / blocked storage makes
 *     localStorage throw; the compiled wizard writes its language there in its
 *     first lifecycle step, so one exception left the whole page without text and
 *     without buttons (reproduced). Writes that throw are swallowed; a storage that
 *     cannot even be read is replaced by an in-memory one for this page.
 *  5. PIN SESSION GONE. A refused step (403 pin_verification_required) sends the
 *     resident back to the PIN step instead of leaving a dead form.
 *
 * Fail loud: if the page is not shaped the way this script expects it, it says
 * so on the console and does nothing else (tests/test_setup_guard_contract.py
 * pins the names it relies on against the committed bundle).
 */
(() => {
  "use strict";
  const API = "/api/greenautarky_site/";
  const TAG = "ha-panel-greenautarky-setup";
  const WAIT_MS = 30000;
  const MIN_TEXT = 200; // same figure as the server (MIN_CONSENT_TEXT_CHARS)
  const CONSENT_STEPS = { "ga-setup-gdpr": 1, "ga-setup-analytics": 1 };
  const STEP_SEL = "ga-setup-welcome,ga-setup-pin,ga-setup-gdpr,ga-setup-create-user,ga-setup-analytics,ga-setup-ethernet";

  const TXT = {
    de: {
      slow: "Das dauert ungewöhnlich lange. Bitte prüfen Sie Ihre Verbindung und versuchen Sie es erneut.",
      retry: "Erneut versuchen",
      notext: "Der Text zu dieser Einwilligung konnte nicht angezeigt werden. Zustimmen ist erst möglich, wenn er sichtbar ist.",
      reload: "Seite neu laden",
      resumed: "Ihr Konto wurde bereits angelegt. Geben Sie dieselbe E-Mail-Adresse und Ihr Passwort ein, um fortzufahren. Haben Sie das Passwort vergessen, können Sie das Konto ersetzen.",
      pin: "Ihre PIN-Bestätigung ist abgelaufen. Bitte geben Sie die PIN von Ihrem Geräteaufkleber erneut ein.",
    },
    en: {
      slow: "This is taking unusually long. Please check your connection and try again.",
      retry: "Try again",
      notext: "The text for this consent could not be shown. You can only agree once it is visible.",
      reload: "Reload page",
      resumed: "Your account was already created. Enter the same e-mail address and your password to continue. If you forgot the password you can replace the account.",
      pin: "Your PIN confirmation has expired. Please enter the PIN from your device label again.",
    },
  };

  const warn = (m) => { try { console.warn("ga-setup-guard: " + m); } catch (e) { /* nothing */ } };
  const panel = () => document.querySelector(TAG);
  const lang = () => {
    try {
      const p = panel();
      const l = (p && p.language) || JSON.parse(window.localStorage.getItem("selectedLanguage") || '"de"');
      return String(l).toLowerCase().startsWith("en") ? "en" : "de";
    } catch (e) { return "de"; }
  };
  const t = (k) => TXT[lang()][k];
  const stepEl = () => { const p = panel(); return p && p.shadowRoot ? p.shadowRoot.querySelector(STEP_SEL) : null; };

  // Visible text of an element, across shadow roots.
  const deepText = (root) => {
    let s = "";
    const walk = (n) => {
      if (n.nodeType === 3) { s += n.textContent + " "; return; }
      if (n.nodeType !== 1 && n.nodeType !== 11) return;
      if (n.nodeType === 1 && (n.tagName === "STYLE" || n.tagName === "SCRIPT")) return;
      if (n.shadowRoot) walk(n.shadowRoot);
      for (const c of n.childNodes) walk(c);
    };
    walk(root);
    return s.replace(/\s+/g, " ").trim();
  };
  const textLen = (el) => (el ? deepText(el).length : 0);

  // ---- banner / overlay (document.body: Lit re-renders never touch it) ----
  const box = (id, text, button, onClick) => {
    let el = document.getElementById(id);
    if (!el) {
      el = document.createElement("div");
      el.id = id;
      el.setAttribute("role", id === "ga-guard-slow" ? "alert" : "status");
      el.style.cssText = "position:fixed;left:12px;right:12px;top:12px;z-index:100000;padding:14px 16px;border-radius:8px;" +
        "background:#fff;color:#212121;border:2px solid #2b5a2a;box-shadow:0 2px 12px rgba(0,0,0,.3);font:15px/1.4 Roboto,Noto,sans-serif";
      document.body.appendChild(el);
    }
    el.textContent = "";
    const p = document.createElement("div");
    p.textContent = text;
    el.appendChild(p);
    if (button) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = button;
      b.style.cssText = "margin-top:10px;padding:10px 16px;border:0;border-radius:6px;background:#2b5a2a;color:#fff;font-size:15px";
      b.addEventListener("click", onClick);
      el.appendChild(b);
    }
    return el;
  };
  const drop = (id) => { const el = document.getElementById(id); if (el) el.remove(); };

  // ---- storage that refuses ---------------------------------------------------
  const memoryStorage = () => {
    const m = new Map();
    return {
      getItem: (k) => (m.has(String(k)) ? m.get(String(k)) : null),
      setItem: (k, v) => { m.set(String(k), String(v)); },
      removeItem: (k) => { m.delete(String(k)); },
      clear: () => m.clear(),
      key: (i) => Array.from(m.keys())[i] ?? null,
      get length() { return m.size; },
    };
  };
  for (const name of ["localStorage", "sessionStorage"]) {
    try {
      const st = window[name];
      st.getItem("ga-guard-probe");
      try {
        st.setItem("ga-guard-probe", "1");
        st.removeItem("ga-guard-probe");
      } catch (e) {
        warn(name + " refuses writes: writes are ignored on this page");
        const orig = Storage.prototype.setItem;
        Storage.prototype.setItem = function (k, v) {
          try { return orig.call(this, k, v); } catch (err) { /* ignored on purpose */ return undefined; }
        };
      }
    } catch (e) {
      warn(name + " is not readable: using memory for this page");
      try { Object.defineProperty(window, name, { configurable: true, value: memoryStorage() }); } catch (err) { warn("cannot replace " + name); }
    }
  }

  // ---- 3 + 5: fetch wrapper -------------------------------------------------
  const realFetch = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    let url = "";
    let method = "GET";
    try {
      url = typeof input === "string" ? input : (input && input.url) || String(input);
      method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
    } catch (e) { /* leave as is */ }
    const path = url.indexOf(API) >= 0 ? url.slice(url.indexOf(API) + API.length).split("?")[0] : null;
    let args = [input, init];
    if (path !== null) {
      try {
        const h = new Headers((init && init.headers) || (input instanceof Request ? input.headers : undefined));
        h.set("X-GA-Lang", lang()); // the page language, for the server's messages
        if (method === "POST" && (path === "gdpr" || path === "telemetry")) h.set("X-GA-Text-Shown", String(textLen(stepEl())));
        args = input instanceof Request && !init ? [new Request(input, { headers: h })] : [input, { ...(init || {}), headers: h }];
      } catch (e) { warn("could not add the X-GA headers: " + e); }
    }
    const resp = await realFetch(...args);
    if (path !== null && method === "POST" && resp.status === 403) {
      resp.clone().json().then((j) => {
        if (j && j.code === "pin_verification_required") pinGone();
      }).catch(() => { /* not JSON */ });
    }
    return resp;
  };

  const pinGone = () => {
    try {
      const p = panel();
      if (!p || typeof p._goForward !== "function") { warn("no _goForward: cannot return to the PIN step"); return; }
      box("ga-guard-pin", t("pin"));
      p._loading = false;
      p._goForward("pin");
      setTimeout(() => drop("ga-guard-pin"), 15000);
    } catch (e) { warn("pinGone: " + e); }
  };

  // ---- 1: resume ------------------------------------------------------------
  let resumed = false;
  const tryResume = async () => {
    const p = panel();
    const el = stepEl();
    if (resumed || !p || !el) return;
    if (el.tagName.toLowerCase() !== "ga-setup-welcome") { resumed = true; return; } // the page moved on by itself
    if (typeof p._goForward !== "function" || !("_currentStep" in p)) { warn("page shape unexpected: no resume"); resumed = true; return; }
    resumed = true;
    if (p._joinMode) return;
    try {
      const r = await realFetch(API + "status", { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (!r.ok) return;
      const s = await r.json();
      if (s.completed) return;
      const done = Array.isArray(s.steps_done) ? s.steps_done : [];
      if (!s.pin_verified) return; // the PIN step comes first anyway
      if (!stepEl() || stepEl().tagName.toLowerCase() !== "ga-setup-welcome") return; // resident was faster
      if (done.indexOf("gdpr") >= 0 || done.indexOf("account") >= 0) {
        p._goForward("user");
        if (done.indexOf("account") >= 0) {
          box("ga-guard-resumed", t("resumed"));
          setTimeout(() => drop("ga-guard-resumed"), 20000);
        }
      } else {
        p._goForward("gdpr");
      }
    } catch (e) { warn("resume: " + e); }
  };

  // ---- 2 + 3: watchdog ---------------------------------------------------------
  let loadingSince = 0;
  let blankSince = 0;
  let repairs = 0;
  let lastRepair = 0;
  const tick = () => {
    try {
      const p = panel();
      if (!p) return;
      tryResume();
      const el = stepEl();
      const busy = !!p._loading || !!(el && el._loading);
      if (busy) {
        loadingSince = loadingSince || Date.now();
        if (Date.now() - loadingSince > WAIT_MS) box("ga-guard-slow", t("slow"), t("retry"), () => window.location.reload());
      } else {
        loadingSince = 0;
        drop("ga-guard-slow");
      }
      // no text = no consent
      const name = el ? el.tagName.toLowerCase() : "";
      if (CONSENT_STEPS[name] && !p._loading) {
        if (textLen(el) < MIN_TEXT) {
          blankSince = blankSince || Date.now();
          if (Date.now() - blankSince > 1000) {
            el.inert = true;
            box("ga-guard-notext", t("notext"), t("reload"), () => window.location.reload());
            if (repairs < 5 && Date.now() - lastRepair > 2000 && typeof p._rebuildLocalize === "function") {
              repairs += 1;
              lastRepair = Date.now();
              p._rebuildLocalize();
            }
          }
        } else {
          blankSince = 0;
          if (el.inert) el.inert = false;
          drop("ga-guard-notext");
        }
      } else {
        blankSince = 0;
        drop("ga-guard-notext");
      }
    } catch (e) { warn("tick: " + e); }
  };
  window.setInterval(tick, 500);
})();
