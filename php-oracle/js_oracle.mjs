// Runs what a REDCap data entry page runs in the browser: its calculations (REDCap's setupCalculations/calculate, in page order, each result
// written back into its field), then its branching (a result `== false` hides the field), over the page inputs jsprobe.php took from REDCap.
// REDCap's own base.js supplies chkNull, datediff, round, ... Writes out/synth_js_oracle.json.   usage: TZ=UTC node js_oracle.mjs [js.json] [spec.json] [out.json]
import { readFileSync, writeFileSync } from 'node:fs';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const [jsPath = join(here, 'out/synth_js.json'), specPath = join(here, 'out/synth_spec.json'), outPath = join(here, 'out/synth_js_oracle.json')] = process.argv.slice(2);
const generated = JSON.parse(readFileSync(jsPath, 'utf8'));
const spec = JSON.parse(readFileSync(specPath, 'utf8'));
const baseJs = readFileSync(join(here, '../redcap16.0.56_upgrade/redcap/redcap_v16.0.56/Resources/js/base.js'), 'utf8');
const TODAY = spec.today;
const dmy = (text) => text.slice(8) + '-' + text.slice(5, 7) + '-' + text.slice(0, 4);
const mdy = (text) => text.slice(5) + '-' + text.slice(0, 4);

// jQuery and the DOM only have to survive base.js loading; afterwards any use of them is a bug of this harness and throws
let loaded = false;
const loading = new Proxy(function () {}, { get: (_t, key) => { if (loaded) throw new Error('harness: DOM/jQuery use after load: ' + String(key)); return key === Symbol.toPrimitive ? () => '' : loading; }, apply: () => { if (loaded) throw new Error('harness: jQuery call after load'); return loading; }, construct: () => loading });
const FixedDate = class extends Date {
  constructor(...args) { if (args.length === 0) super(TODAY + 'T12:00:00Z'); else super(...args); }
  static now() { return new Date(TODAY + 'T12:00:00Z').getTime(); }
};
const sandbox = { console, Math, JSON, Date: FixedDate, parseFloat, parseInt, isNaN, isFinite, String, Number, Array, Object, RegExp, Error, Infinity, NaN,
  $: loading, jQuery: loading, window: loading, navigator: loading, location: loading, lang: loading, REDCap: loading,
  today: TODAY, today_mdy: mdy(TODAY), today_dmy: dmy(TODAY), now: TODAY + ' 12:00:00', now_mdy: mdy(TODAY) + ' 12:00:00', now_dmy: dmy(TODAY) + ' 12:00:00',
  alert: () => {}, bypassBranchingErrors: false, document: loading,
  missing_data_codes_check: Object.keys(generated.missingDataCodes).length > 0, missing_data_codes: Object.keys(generated.missingDataCodes) };
vm.createContext(sandbox);
try { vm.runInContext(baseJs, sandbox, { filename: 'base.js' }); } catch (error) { console.error('base.js stopped loading at:', error.message); process.exit(1); }
loaded = true;
// base.js resets `missing_data_codes` itself (line 5579); the page's own inline script sets the project's codes afterwards
sandbox.ALLOWED_TAGS = generated.allowedTags; // the page's inline script defines it from REDCap's constant
sandbox.missing_data_codes = Object.keys(generated.missingDataCodes);
sandbox.missing_data_codes_check = Object.keys(generated.missingDataCodes).length > 0;
for (const name of ['chkNull', 'datediff', 'round', 'contains', 'isNumeric']) if (typeof sandbox[name] !== 'function') { console.error('missing', name); process.exit(1); }

const fieldInfo = generated.fields;

/** A page's DOM: `document.form` and `document.form__<event>` hold the inputs REDCap rendered; anything else is absent. */
function pageDocument(inputs) {
  const elementCache = new Map();
  const element = (formName, name) => {
    const values = inputs[formName];
    if (!values || !(name in values)) return undefined;
    const key = formName + '\0' + name;
    if (!elementCache.has(key)) {
      const variable = name.replace(/____I\d+$/, '');
      elementCache.set(key, {
        get value() { return values[name]; }, set value(text) { values[name] = String(text); },
        getAttribute: (attribute) => (attribute === 'fv' ? (fieldInfo[variable]?.validation || null) : attribute === 'realvalue' ? values[name] : null),
      });
    }
    return elementCache.get(key);
  };
  const formObject = (formName) => new Proxy({}, { get: (_t, key) => (typeof key === 'string' ? element(formName, key) : undefined), has: (_t, key) => typeof key === 'string' && key in (inputs[formName] ?? {}) });
  const elementsOf = (formName) => new Proxy({}, { get: (_t, key) => (typeof key === 'string' ? element(formName, key) : undefined) });
  return new Proxy({}, {
    get(_t, key) {
      if (key === 'querySelector') return (selector) => { const match = /^input\[name="([^"]+)"\]$/.exec(selector); return match ? element('form', match[1]) ?? null : null; };
      if (key === 'forms') return new Proxy({}, { get: (_f, name) => ({ elements: elementsOf(String(name)) }) });
      if (typeof key === 'string' && /^form(__.+)?$/.test(key)) return formObject(key);
      return undefined;
    },
  });
}

/** REDCap's setupCalculations: the expression form first, the statement form when that throws (or the test call does). */
function compileCalculation(body) {
  try { const func = vm.runInContext(`(function () { "use strict"; return(${body}); })`, sandbox); func(); return func; }
  catch (innerErrorIgnored) { const func = vm.runInContext(`(function () { ${body} })`, sandbox); func(); return func; }
}

const results = [];
for (const page of generated.pages) {
  if (page.error) { results.push({ record: page.record, event: page.event, form: page.form, instance: page.instance, field: null, kind: 'page', status: 'page error', message: page.error }); continue; }
  const document = pageDocument(page.inputs);
  sandbox.document = document;
  const base = { record: page.record, event: page.event, form: page.form, instance: page.instance };
  // calculations, in the page's order, each written into its field
  const compiled = {};
  for (const [field, body] of Object.entries(page.calculations)) {
    try { compiled[field] = compileCalculation(body); } catch (error) { results.push({ ...base, field, kind: 'calc', status: 'syntax', message: String(error.message).slice(0, 100) }); }
  }
  for (const [field, func] of Object.entries(compiled)) {
    try {
      const result = func();
      const stored = page.resultChecks[field] ? (sandbox.isNumeric(result) ? result : '') : (String(result) !== '' && result != 'NaN' ? result : '');
      const input = document.form[field];
      if (input) input.value = stored; // `document.form[field].value = ...`
      results.push({ ...base, field, kind: 'calc', status: 'ok', value: input ? input.value : String(stored) });
    } catch (error) { results.push({ ...base, field, kind: 'calc', status: 'error', message: String(error.message).slice(0, 100) }); }
  }
  // branching: the result of `return (…)` is applied as `blResult == false`
  for (const [field, body] of Object.entries(page.branching)) {
    let func;
    try { func = vm.runInContext(`(function () { ${body} })`, sandbox); } catch (error) { results.push({ ...base, field, kind: 'branching', status: 'syntax', message: String(error.message).slice(0, 100) }); continue; }
    try {
      const result = func();
      const hidden = vm.runInContext('(function (blResult) { return blResult == false; })', sandbox)(result);
      results.push({ ...base, field, kind: 'branching', status: 'ok', shown: !hidden, result: typeof result === 'number' && !Number.isFinite(result) ? String(result) : result === undefined ? null : result });
    } catch (error) { results.push({ ...base, field, kind: 'branching', status: 'error', message: String(error.message).slice(0, 100) }); }
  }
}
writeFileSync(outPath, JSON.stringify({ results }));
const counts = {};
for (const result of results) { const key = result.kind + ' ' + result.status; counts[key] = (counts[key] ?? 0) + 1; }
console.log(results.length, 'evaluated', counts);
