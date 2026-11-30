"""Real project, @DEFAULT/@SETVALUE: the value REDCap's drawn form puts in a field vs the engine (complete + derive). Counts only."""
import collections
from real_common import load_out, load_real_project, normalized as norm
from redcap_display import Engine
from redcap_display.visibility import clock_fill
generated = load_out('real_js.json'); spec = load_out('real_spec.json')
project = load_real_project()
engine = Engine(project)
form_of = {f['variable']: f['form'] for f in project['fields']}
events = {e['id']: e for e in project['events']}
import re
unk = collections.Counter()
ROLE = next((pg['smart']['user-role-label'].strip("'") for pg in generated['pages'] if 'user-role-label' in pg.get('smart', {})), '')
annotation_of = {f['variable']: f['annotation'] for f in project['fields']}
tally = collections.Counter(); ctx = {}
for r in generated['stored']:
    values = {e: v for e, v in norm(r['events']).items() if v}
    values[''] = {'[project-id]': '1', '[user-name]': 'unit-test-user', '[redcap-version]': '16.0.56', '[record-dag-name]': '', '[is-form]': '0', '[is-survey]': '0', '[user-fullname]': 'John Doe'}
    for n, e in enumerate(project['events'], 1): values.setdefault(e['id'], {})['[event-id]'] = str(n)
    instances = {}
    for e, forms in norm(r['repeat']).items():
        for form, numbered in forms.items():
            for target in (events[e]['forms'] if form == '' else [form]):
                instances.setdefault(e, {})[target] = {n: {k: v for k, v in d.items() if form_of.get(k) == target} for n, d in numbered.items()}
    ctx[r['name']] = (values, instances)
for pg in generated['pages']:
    if not pg.get('tags'): continue
    values, instances = ctx[pg['record']]
    if pg['instance'] not in (None, 1) and str(pg['instance']) not in {str(n) for forms in instances.get(pg['event'], {}).values() for n in forms}:
        # REDCap can draw an instance the data does not hold; the caller names it by passing the instance empty
        instances = {e: {f: dict(n) for f, n in forms.items()} for e, forms in instances.items()}
        for target in {x['form'] for x in project['fields']} & set(next(ev['forms'] for ev in project['events'] if ev['id'] == pg['event'])):
            instances.setdefault(pg['event'], {}).setdefault(target, {})[pg['instance']] = {}
        tally['page of an unsaved instance (passed in empty)'] += 1
    out = engine.evaluate_full({'event': pg['event'], 'values': values, 'instances': instances, 'today': spec['today'], 'now': spec['today'] + ' 12:00:00', 'derive': True, 'complete': True, 'record': pg['record']})
    for field, tag in pg['tags'].items():
        inst = pg['instance']
        source = (values.get(pg['event']) or {}) if inst is None else (instances.get(pg['event'], {}).get(pg['form'], {}).get(str(inst), instances.get(pg['event'], {}).get(pg['form'], {}).get(inst, {})))
        stored = source.get(field)
        if tag['kind'] == 'default':
            want = tag['piped'] if (tag['piped'] != '' and not tag['hasData'] and not stored) else None
        else:
            want = tag['piped']
        if want is None and stored: tally['stored value kept'] += 1; continue
        if want in (None, '') and not stored:   # the page then fills a blank @NOW/@TODAY field from its clock (verified separately, redcap_clock_vectors.json)
            fv = next((f.get('validation') or '' for f in project['fields'] if f['variable'] == field), '')
            filled = clock_fill(annotation_of[field], fv, spec['today'], spec['today'] + ' 12:00:00')
            if filled is not None: want = filled
        got = out['derived'].get(field if inst is None else '%s#%d' % (field, inst))
        if tag['kind'] == 'default' and want is None:
            tally['default: nothing to fill, engine fills nothing' if got in (None, '') else 'MISMATCH default filled'] += 1
        elif got is None:
            tally['unknown (' + tag['kind'] + ')'] += 1; unk[(tag['kind'], re.sub(r'[a-z_0-9]{3,}', 'x', repr(tag['piped'])[:18]))] += 1
        else: tally['match ' + tag['kind'] if got == want else 'MISMATCH ' + tag['kind']] += 1
print(dict(tally)); print(dict(unk))
