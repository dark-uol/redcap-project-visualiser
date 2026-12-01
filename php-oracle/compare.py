#!/usr/bin/env python3
"""Compare the Python engine with REDCap on out/cases.json + out/oracle.json (a real project's own logic). Writes out/report.json (gitignored).
Each case is a record with random values; the engine evaluates the project for it (``complete`` mode, as REDCap's server reads it) and
the state of the case's field (branching) or its derived value (calculation) is compared. ORACLE_LIMIT (default 200) caps the cases,
because every case evaluates the whole project.

REDCap is the reference. Cases REDCap could not take (data refused on save, logic rejected, errors logged) are reported
separately and never counted as a match."""
import json, math, os, re, sys, collections
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, '..', 'python'))
from redcap_display import Engine  # noqa: E402
from redcap_display.visibility import build_model  # noqa: E402

out = os.path.join(here, 'out')
cases = {c['id']: c for c in json.load(open(os.path.join(out, 'cases.json')))['cases']}
today = json.load(open(os.path.join(out, 'cases.json')))['today']
oracle = {r['id']: r for r in json.load(open(os.path.join(out, 'oracle.json')))['results']}


def same_value(python_value, redcap_value):
    if python_value is None:
        return False
    if redcap_value is None or redcap_value is False:
        return python_value == ''
    text = ('1' if redcap_value is True else str(redcap_value))
    if python_value == text:
        return True
    try:
        a, b = float(python_value), float(text)
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    except ValueError:
        return False


project = json.load(open(os.path.join(out, 'project.json')))
# only the field's own branching logic and calculation are compared: form display logic and action tags are other layers
project['formLogic'] = []
for item in project['fields']:
    item['annotation'] = ''
engine = Engine(project)
model = build_model(project)
limit = int(os.environ.get('ORACLE_LIMIT', 200))


def context_of(case):
    values, instances = {}, {}
    for event, fields in case['values'].items():
        for variable, value in fields.items():
            field = model.fields.get(variable)
            if field is None or value in ('', []):
                continue
            if model.repeats(field.form, event):
                instances.setdefault(event, {}).setdefault(field.form, {}).setdefault(1, {})[variable] = value
            else:
                values.setdefault(event, {})[variable] = value
    return {'event': case['event'], 'values': values, 'instances': instances, 'today': today, 'derive': True, 'complete': True, 'record': 'c%d' % case['id']}


summary = collections.Counter()
rows = []
for cid, case in cases.items():
    ref = oracle[cid]
    if ref['saveErrors']:
        summary['redcap refused the data'] += 1; continue
    if ref.get('notStored'):
        summary['redcap did not store a value as sent'] += 1; continue
    if ref['threw'] or ref['errors'] > 0:
        summary['redcap error'] += 1; rows.append({**case, 'category': 'redcap error', 'redcap': ref}); continue
    if ref['result'] is None and ref['type'] == 'null':
        summary['redcap rejected the logic (null)'] += 1; rows.append({**case, 'category': 'redcap rejected logic', 'redcap': ref}); continue
    if sum(summary[key] for key in summary if key.startswith(('branching', 'calc'))) >= limit:
        summary['not compared (ORACLE_LIMIT)'] += 1; continue
    variable = model.fields[case['field']]
    outcome = engine.evaluate_full(context_of(case))
    key = case['field'] + '#1' if (case['field'] + '#1') in outcome['results'] else case['field']
    if case['kind'] == 'calc' and key != case['field']:
        summary['skipped: a calculation in a repeating form'] += 1; continue
    if case['kind'] == 'branching':
        state = outcome['results'][key]['state']
        python_result = {'shown': True, 'hidden': False}.get(state)
        verdict = 'match' if python_result is not None and python_result == bool(ref['truth']) else ('python unknown' if python_result is None else 'MISMATCH')
    else:
        redcap_result = ref['calcValue']
        if redcap_result is None:
            summary['skipped: redcap computed no value (no stored inputs)'] += 1; continue
        python_result = outcome['derived'].get(case['field'])
        verdict = 'match' if same_value(python_result, redcap_result) else ('python unknown' if python_result is None else 'MISMATCH')
    summary[case['kind'] + ': ' + verdict] += 1
    if verdict != 'match':
        rows.append({**case, 'category': verdict, 'python': python_result, 'redcap': ref})

json.dump({'summary': summary, 'rows': rows}, open(os.path.join(out, 'report.json'), 'w'), indent=1)
for key, count in sorted(summary.items()):
    print(f'{count:6d}  {key}')
