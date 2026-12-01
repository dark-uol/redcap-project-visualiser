// What REDCap's page puts into a blank field tagged @NOW / @TODAY (and -SERVER / -UTC), with REDCap's own base.js helpers and the branch logic of
// DataEntrySurveyCommon.js (lines 1516-1580) copied as it is; the clock is fixed. Writes python/tests/redcap_clock_vectors.json.   usage: TZ=UTC node clock_oracle.mjs
import { readFileSync, writeFileSync } from 'node:fs';
import vm from 'node:vm';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
const here = dirname(fileURLToPath(import.meta.url));
const baseJs = readFileSync(join(here, '../redcap16.0.56_upgrade/redcap/redcap_v16.0.56/Resources/js/base.js'), 'utf8');
const TODAY = '2024-02-29', NOW = TODAY + ' 13:45:09';
const dmy = (t) => t.slice(8, 10) + '-' + t.slice(5, 7) + '-' + t.slice(0, 4) + t.slice(10);
const mdy = (t) => t.slice(5, 10) + '-' + t.slice(0, 4) + t.slice(10);
let loaded = false;
const loading = new Proxy(function () {}, { get: (_t, k) => (loaded ? undefined : k === Symbol.toPrimitive ? () => '' : loading), apply: () => loading, construct: () => loading });
const FixedDate = class extends Date { constructor(...a) { if (a.length === 0) super(NOW.replace(' ', 'T') + 'Z'); else super(...a); } static now() { return new Date(NOW.replace(' ', 'T') + 'Z').getTime(); } };
const sandbox = { console, Math, JSON, Date: FixedDate, parseFloat, parseInt, isNaN, isFinite, String, Number, Array, Object, RegExp, Error, Infinity, NaN,
  $: loading, jQuery: loading, window: loading, navigator: loading, location: loading, lang: loading, REDCap: loading, document: loading, alert: () => {},
  today: TODAY, today_mdy: mdy(TODAY), today_dmy: dmy(TODAY), now: NOW, now_mdy: mdy(NOW), now_dmy: dmy(NOW), bypassBranchingErrors: false };
vm.createContext(sandbox);
vm.runInContext(baseJs, sandbox, { filename: 'base.js' });
loaded = true;
Object.assign(sandbox, { today: TODAY, today_mdy: mdy(TODAY), today_dmy: dmy(TODAY), now: NOW, now_mdy: mdy(NOW), now_dmy: dmy(NOW) });
// the branch logic of the page's auto-fill, written as one function of (tag, fv)
const run = vm.runInContext(`(function (tag, fv) {
  var dateFVs = new Array('date_mdy', 'date_dmy', 'date_ymd');
  var has = function (t) { return tag === t; };
  var result;
  if (fv == 'time') {
    result = has('@NOW-SERVER') ? mid(now,12,5) : currentTime('both', false, has('@NOW-UTC'));
  } else if (fv == 'time_hh_mm_ss') {
    result = has('@NOW-SERVER') ? right(now,8) : currentTime('both', true, has('@NOW-UTC'));
  } else if (fv == 'time_mm_ss') {
    result = has('@NOW-SERVER') ? right(now,5) : right(currentTime('both', true, has('@NOW-UTC')), 5);
  } else if (has('@NOW-SERVER')) {
    var showSeconds = (fv == '' || fv.indexOf('datetime_seconds') === 0);
    var thisNow = fv.indexOf('_dmy') > -1 ? now_dmy : fv.indexOf('_mdy') > -1 ? now_mdy : now;
    if (in_array(fv, dateFVs)) thisNow = thisNow.substring(0,10);
    if (!showSeconds) thisNow = thisNow.substring(0,16);
    result = thisNow;
  } else if (has('@NOW-UTC')) {
    var thisNow = getCurrentDate(fv, true)+' '+currentTime('both',(fv == '' || fv.indexOf('datetime_seconds') === 0), true);
    if (in_array(fv, dateFVs)) thisNow = thisNow.substring(0,10);
    result = thisNow;
  } else if (has('@NOW')) {
    var thisNow = getCurrentDate(fv)+' '+currentTime('both',(fv == '' || fv.indexOf('datetime_seconds') === 0));
    if (in_array(fv, dateFVs)) thisNow = thisNow.substring(0,10);
    result = thisNow;
  } else if (has('@TODAY-SERVER')) {
    result = fv.indexOf('_dmy') > -1 ? today_dmy : fv.indexOf('_mdy') > -1 ? today_mdy : today;
  } else if (has('@TODAY-UTC')) {
    result = getCurrentDate(fv, true);
  } else if (has('@TODAY')) {
    result = getCurrentDate(fv);
  }
  return result;
})`, sandbox);
const tags = ['@NOW', '@TODAY', '@NOW-SERVER', '@TODAY-SERVER', '@NOW-UTC', '@TODAY-UTC'];
const formats = ['', 'date_ymd', 'date_mdy', 'date_dmy', 'datetime_ymd', 'datetime_mdy', 'datetime_dmy', 'datetime_seconds_ymd', 'datetime_seconds_mdy', 'datetime_seconds_dmy', 'time', 'time_hh_mm_ss', 'time_mm_ss'];
const cases = [];
for (const tag of tags) for (const fv of formats) cases.push({ tag, fv, value: run(tag, fv) });
writeFileSync(join(here, '../python/tests/redcap_clock_vectors.json'), JSON.stringify({ today: TODAY, now: NOW, cases }, null, 1));
console.log(cases.length, 'cases', JSON.stringify(cases.filter((c) => c.fv === 'datetime_mdy').map((c) => [c.tag, c.value])));
