"""Browser (REDCap's page JavaScript, via js_oracle.mjs) against the server (REDCap's PHP, python/tests/redcap_vectors.json).
Prints how often they differ, with an abstract sample (--show)."""
import json, sys, collections
from variants import VARIANTS, variant_in
VARIANT = variant_in(sys.argv, '--')   # --classic (no events), --norepeat (longitudinal, nothing repeats), --crossevent (one repeating form in two events); none: the first project
FILES = VARIANTS[VARIANT]
SERVER_FILE = '../python/tests/' + FILES['server']
PREFIX = 'out/' + FILES['stem'] + '_'
# --write goes to out/ only; regenerate.sh copies the result into python/tests/ (a manual --write never touches the committed vectors)
BROWSER_VECTORS = 'out/' + FILES['browser']
server = {(r['probe'], r['record'], r['event'], r['instance']): r for r in json.load(open(SERVER_FILE))['results'] if not r['keep_filled']}
spec = json.load(open(PREFIX + 'spec.json'))
by_field = {}
for p in spec['probes']:
    by_field[(p['field'], 'branching' if p['kind'] == 'branching' else 'calc')] = p   # @CALCTEXT and @CALCDATE fields are calculations on the page
browser = json.load(open(PREFIX + 'js_oracle.json'))['results']
tally = collections.Counter(); samples = collections.defaultdict(list)
for b in browser:
    p = by_field.get((b['field'], b['kind']))
    if p is None or b['event'] not in p['events']: continue
    s = server.get((p['id'], b['record'], b['event'], b['instance']))
    if s is None: tally['no server row'] += 1; continue
    if b['status'] != 'ok': verdict = 'browser ' + b['status']
    elif b['kind'] == 'branching': verdict = 'same' if b['shown'] == s['truth'] else 'DIFFERENT'
    else:
        stored = b['value']; sv = s['value']
        sv = '' if sv is None or sv == '__NAN__' else str(sv)
        try: same = (stored == '' and sv == '') or (stored != '' and sv != '' and abs(float(stored) - float(sv)) <= 1e-9 * max(1, abs(float(sv))))
        except ValueError: same = stored == sv
        verdict = 'same' if same else 'DIFFERENT'
    tally[(b['kind'], verdict)] += 1
    if verdict != 'same': samples[(b['kind'], verdict)].append((p['logic'][:90], b.get('result', b.get('value')), b.get('message'), s['truth'] if b['kind'] == 'branching' else s['value']))
for k, v in sorted(tally.items(), key=str): print(k, v)
if '--show' in sys.argv:
    for k, items in samples.items():
        print('==', k); seen = set()
        for it in items:
            if it[0] in seen: continue
            seen.add(it[0]); print('  ', it)

if '--write' in sys.argv:
    generated = json.load(open(PREFIX + 'js.json'))
    pages = {}
    for b in browser:
        p = by_field.get((b['field'], b['kind']))
        if p is None: continue
        key = (b['record'], b['event'], b['form'], b['instance'])
        pages.setdefault(key, []).append({'probe': p['id'], 'field': b['field'], 'kind': p['kind'], 'logic': p['logic'], 'status': b['status'],
                                          **({'shown': b['shown'], 'result': b.get('result')} if b['kind'] == 'branching' and b['status'] == 'ok' else {}),
                                          **({'value': b['value']} if b['kind'] == 'calc' and b['status'] == 'ok' else {}), **({'message': b['message']} if b.get('message') else {})})
    smart = {(pg['record'], pg['event'], pg['form'], pg['instance']): pg.get('smart', {}) for pg in generated['pages']}
    inputs = {(pg['record'], pg['event'], pg['form'], pg['instance']): pg['inputs'] for pg in generated['pages']}
    out = {'redcap': json.load(open(SERVER_FILE))['redcap'], 'today': spec['today'], 'records': spec['records'], 'missingDataCodes': generated['missingDataCodes'], 'fields': generated['fields'], 'repeatingEvents': generated['repeatingEvents'], 'repeatingForms': generated['repeatingForms'], 'eventsOfForm': generated['eventsOfForm'],
           'pages': [{'record': k[0], 'event': k[1], 'form': k[2], 'instance': k[3], 'inputs': inputs[k], 'smart': smart[k], 'results': v} for k, v in pages.items()]}
    json.dump(out, open(BROWSER_VECTORS, 'w'), separators=(',', ':'))
    print('wrote', sum(len(v) for v in pages.values()), 'results in', len(pages), 'pages')
