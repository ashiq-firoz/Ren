/// JavaScript run inside connected apps' pages (via callAsyncJavaScript, so values arrive as arguments and are never
/// spliced into source). Password, OTP, PIN and card inputs are only *counted* — the agent never gets their ids,
/// labels or values, so it cannot read or type into them.
library;

const _helpers = r'''
const SENS = new RegExp(sens.join('|'), 'i');
function visible(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return false;
  const s = getComputedStyle(el);
  return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.05;
}
function hayOf(el) {
  return [el.name, el.id, el.getAttribute('autocomplete'), el.placeholder, el.getAttribute('aria-label'),
          el.getAttribute('data-testid')].filter(Boolean).join(' ');
}
function sensitiveKind(el) {
  const tag = el.tagName;
  if (tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'SELECT' && !el.isContentEditable) return null;
  const type = (el.type || '').toLowerCase();
  const hay = hayOf(el);
  if (type === 'password') return 'password';
  if (/one-time-code|\botp\b|verification.?code|\bpin\b|mpin|upi.?pin/i.test(hay)) return 'otp';
  if (/cc-|card.?num|cardno|card_no|cvv|cvc|security.?code|expir|cardholder|name.?on.?card/i.test(hay)) return 'card';
  if (SENS.test(hay)) return 'other';
  return null;
}
function labelOf(el) {
  const aria = el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('alt');
  if (aria) return aria;
  if (el.id) {
    try { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) return l.innerText; } catch (e) {}
  }
  if (el.placeholder) return el.placeholder;
  const t = (el.innerText || (el.type === 'submit' || el.type === 'button' ? el.value : '') || '').trim();
  if (t) return t;
  const img = el.querySelector && el.querySelector('img[alt]');
  if (img) return img.alt;
  return el.name || '';
}
''';

/// Arguments: sens (string[]), focus (string|null), max (int). Returns the page read.
const String snapshotScript = '''
$_helpers
document.querySelectorAll('[data-pa-id]').forEach(e => e.removeAttribute('data-pa-id'));
const sig = {password: 0, otp: 0, card: 0, loginForm: false, humanCheck: false};
const out = [];
let n = 0;
function add(el) {
  const s = sensitiveKind(el);
  if (s) { if (s === 'password') sig.password++; else if (s === 'otp') sig.otp++; else if (s === 'card') sig.card++; return; }
  if (out.length >= 160) return;
  const id = 'e' + (++n);
  el.setAttribute('data-pa-id', id);
  const tag = el.tagName.toLowerCase();
  const item = {id: id, tag: tag, label: labelOf(el).replace(/\\s+/g, ' ').trim().slice(0, 90)};
  const role = el.getAttribute('role'); if (role) item.role = role;
  if (tag === 'input') {
    item.type = (el.type || 'text').toLowerCase();
    if (item.type === 'checkbox' || item.type === 'radio') item.checked = el.checked;
    else if (el.value) item.value = String(el.value).slice(0, 80);
  }
  if (tag === 'textarea' && el.value) item.value = el.value.slice(0, 80);
  if (tag === 'select') {
    item.value = el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : '';
    item.options = Array.from(el.options).slice(0, 15).map(o => o.text.trim().slice(0, 40));
  }
  if (tag === 'a' && el.href) {
    try { const u = new URL(el.href, location.href); item.href = u.host === location.host ? u.pathname + u.search : u.host + u.pathname; } catch (e) {}
  }
  if (el.disabled || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
  if (el.name) item.name = el.name;
  if (el.getAttribute('autocomplete')) item.autocomplete = el.getAttribute('autocomplete');
  if (el.placeholder) item.placeholder = el.placeholder;
  out.push(item);
}
const sel = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],' +
  '[role=checkbox],[role=radio],[role=option],[role=switch],[role=combobox],[role=searchbox],[contenteditable=true],[onclick]';
for (const el of document.querySelectorAll(sel)) { if (visible(el)) add(el); }
// React-style apps attach clicks to plain elements: take the outermost element with a pointer cursor.
let checked = 0;
for (const el of document.querySelectorAll('div,span,li,img,label,p,h2,h3,h4,article,section')) {
  if (++checked > 4000 || out.length >= 160) break;
  if (el.closest('[data-pa-id]') || el.querySelector('[data-pa-id]')) continue;
  if (getComputedStyle(el).cursor !== 'pointer' || !visible(el)) continue;
  const parent = el.parentElement;
  if (parent && getComputedStyle(parent).cursor === 'pointer') continue;
  if ((el.innerText || el.getAttribute('aria-label') || el.getAttribute('alt') || '').trim()) add(el);
}
const loginWords = /\\b(log ?in|sign ?in|sign ?up|verify|otp|one[- ]time|continue with (google|apple|facebook)|enter (your )?(mobile|phone) number)\\b/i;
for (const box of document.querySelectorAll('form,[role=dialog],[aria-modal=true]')) {
  if (!visible(box)) continue;
  if (loginWords.test((box.innerText || '').slice(0, 1500)) && box.querySelector(
      'input[type=tel],input[type=email],input[autocomplete=username],input[autocomplete=tel],input[name*=phone i],' +
      'input[name*=mobile i],input[name*=email i]')) { sig.loginForm = true; break; }
}
const bodyText = document.body ? document.body.innerText : '';
if (document.querySelector('iframe[src*="recaptcha"],iframe[src*="hcaptcha"],iframe[src*="challenges.cloudflare.com"],#challenge-form,.cf-turnstile') ||
    /verify you are (a )?human|are you a robot|press (&|and) hold/i.test(bodyText.slice(0, 3000))) sig.humanCheck = true;
let text = bodyText.replace(/[ \\t]+/g, ' ').replace(/\\n{3,}/g, '\\n\\n').trim();
if (focus) { const i = text.toLowerCase().indexOf(String(focus).toLowerCase()); if (i > 0) text = text.slice(Math.max(0, i - 400)); }
return {url: location.href, title: document.title, text: text.slice(0, max), textLength: text.length, elements: out,
        signals: sig, scrollY: Math.round(scrollY),
        scrollMax: Math.max(0, Math.round(document.documentElement.scrollHeight - innerHeight))};
''';

/// Arguments: id. Clicks the element with pointer/mouse events first (some apps listen for those).
const String clickScript = r'''
const el = document.querySelector('[data-pa-id="' + id + '"]');
if (!el) return {error: 'stale'};
el.scrollIntoView({block: 'center', inline: 'center'});
const r = el.getBoundingClientRect();
const o = {bubbles: true, cancelable: true, view: window, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2};
try { el.dispatchEvent(new PointerEvent('pointerdown', o)); } catch (e) {}
el.dispatchEvent(new MouseEvent('mousedown', o));
try { el.dispatchEvent(new PointerEvent('pointerup', o)); } catch (e) {}
el.dispatchEvent(new MouseEvent('mouseup', o));
el.click();
return {ok: true};
''';

/// Arguments: sens, id, text, submit. Uses the native value setter so React/Vue state sees the change.
const String typeScript = '''
$_helpers
const el = document.querySelector('[data-pa-id="' + id + '"]');
if (!el) return {error: 'stale'};
if (sensitiveKind(el)) return {error: 'refused'};
el.scrollIntoView({block: 'center'});
el.focus();
if (el.tagName === 'SELECT') {
  const want = String(text).toLowerCase();
  const opt = Array.from(el.options).find(o => o.text.trim().toLowerCase() === want) ||
              Array.from(el.options).find(o => o.text.toLowerCase().includes(want));
  if (!opt) return {error: 'no option matching "' + text + '"'};
  el.value = opt.value;
} else if (el.isContentEditable) {
  el.textContent = text;
} else {
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, text);
}
el.dispatchEvent(new Event('input', {bubbles: true}));
el.dispatchEvent(new Event('change', {bubbles: true}));
if (submit) {
  const k = {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true};
  el.dispatchEvent(new KeyboardEvent('keydown', k));
  el.dispatchEvent(new KeyboardEvent('keypress', k));
  el.dispatchEvent(new KeyboardEvent('keyup', k));
  if (el.form) { try { el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit(); } catch (e) {} }
}
return {ok: true};
''';

/// Arguments: dy (pixels; negative = up).
const String scrollScript = r'''
window.scrollBy({top: dy, behavior: 'instant'});
return {scrollY: Math.round(scrollY)};
''';

const String readyScript = r'''
return {ready: document.readyState, url: location.href};
''';

/// Arguments: number, expiry (MM/YY), cvv, name. Fills card inputs in the page's main frame — the values come from
/// the native secure sheet and go nowhere else. Returns whether a card number field was found.
const String fillCardScript = r'''
function visible(el) { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; }
function hay(i) { return [i.name, i.id, i.getAttribute('autocomplete'), i.placeholder, i.getAttribute('aria-label')].join(' '); }
const inputs = Array.from(document.querySelectorAll('input')).filter(visible);
const find = re => inputs.find(i => re.test(hay(i)));
function set(el, v) {
  if (!el || v == null || v === '') return;
  el.focus();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, v);
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  el.blur();
}
const num = find(/cc-number|card.?num|cardno|card_no/i);
if (!num) return {filled: false, reason: 'no_card_fields'};
const parts = String(expiry || '').split('/');
const exp = find(/cc-exp(?![-_]?(month|year))|expir(y|ation)(?!.*(month|year))|mm.?\/?.?yy/i);
const mm = find(/cc-exp-month|exp.?month/i), yy = find(/cc-exp-year|exp.?year/i);
set(num, number);
if (exp) set(exp, expiry); else { set(mm, parts[0]); set(yy, parts[1]); }
set(find(/cc-csc|cvv|cvc|security.?code/i), cvv);
set(find(/cc-name|card.?holder|name.?on.?card/i), name);
return {filled: true};
''';

const _loginHelpers = r'''
function vis(el) {
  if (!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.top > innerHeight * 3) return false;
  const s = getComputedStyle(el);
  return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.05;
}
const LOGIN_LABEL = /^(log ?in|sign ?in|login\s*(\/|or|&)\s*sign ?up|sign ?in\s*(\/|or|&)\s*sign ?up|log ?in or create account|login or create account|login\/signup)$/i;
function textOf(el) {
  return ((el.innerText || el.value || '') + '').replace(/\s+/g, ' ').trim() || (el.getAttribute('aria-label') || '').trim();
}
function loginButtons(labels) {
  const wanted = (labels || []).map(l => l.toLowerCase());
  const hits = [];
  for (const el of document.querySelectorAll('a,button,[role=button],[role=link],div,span,li')) {
    if (hits.length > 20) break;
    const t = textOf(el);
    if (!t || t.length > 40) continue;
    const lt = t.toLowerCase();
    const rank = wanted.indexOf(lt);
    if (rank < 0 && !LOGIN_LABEL.test(t)) continue;
    if (!vis(el)) continue;
    // the innermost clickable match
    if ([...el.children].some(c => textOf(c).toLowerCase() === lt)) continue;
    hits.push({el: el, rank: rank < 0 ? 99 : rank});
  }
  hits.sort((a, b) => a.rank - b.rank);
  return hits.map(h => h.el);
}
function loginFormVisible() {
  const sel = 'input[type=tel],input[type=email],input[type=password],input[autocomplete=username],' +
    'input[autocomplete=tel],input[autocomplete=one-time-code],input[name*=phone i],input[name*=mobile i],' +
    'input[name*=email i],input[id*=mobile i],input[id*=phone i],input[placeholder*=mobile i],input[placeholder*=phone i]';
  for (const el of document.querySelectorAll(sel)) { if (vis(el)) return true; }
  return false;
}
''';

/// Arguments: labels (string[]). Whether a login form or a Login button is showing — structure only, never values.
const String signInProbeScript = '''
$_loginHelpers
return {url: location.href, loginForm: loginFormVisible(), loginButton: loginButtons(labels).length > 0};
''';

/// Arguments: labels (string[]). Taps the site's Login button (for sites whose sign-in is a pop-up, not a page).
const String openLoginScript = '''
$_loginHelpers
if (loginFormVisible()) return {clicked: null, form: true};
const el = loginButtons(labels)[0];
if (!el) return {clicked: null, form: false};
el.scrollIntoView({block: 'center'});
const r = el.getBoundingClientRect();
const o = {bubbles: true, cancelable: true, view: window, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2};
try { el.dispatchEvent(new PointerEvent('pointerdown', o)); el.dispatchEvent(new PointerEvent('pointerup', o)); } catch (e) {}
el.dispatchEvent(new MouseEvent('mousedown', o));
el.dispatchEvent(new MouseEvent('mouseup', o));
el.click();
return {clicked: textOf(el), form: false};
''';
