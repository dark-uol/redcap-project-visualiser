"""Records for a real project (random values, nothing copied) so jsprobe.php can build its pages. Reads out/project.json, writes out/real_spec.json.
Output stays in out/ (gitignored): with a real project it holds the project's variable names."""
import json, random, re, sys
project = json.load(open('out/project.json'))
random.seed(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
fields = project['fields']
events = project['events']
repeating_events = {item['event'] for item in project['repeatingInstruments'] if not item['form']}
repeating_forms = {(item['event'], item['form']) for item in project['repeatingInstruments'] if item['form']}
primary = fields[0]['variable']

def value_for(field):
    kind, validation = field['type'], field.get('validation') or ''
    choices = [c['code'] if isinstance(c, dict) else c for c in field.get('choices') or []]
    if kind in ('calc', 'descriptive', 'file', 'sql') or field['variable'].endswith('_complete'): return None
    if random.random() < 0.35: return [] if kind == 'checkbox' else None
    if kind == 'checkbox': return [c for c in choices if random.random() < 0.4]
    if choices: return random.choice(choices)
    if kind in ('yesno', 'truefalse'): return random.choice(['0', '1'])
    year = random.randint(1990, 2030); date = '%d-%02d-%02d' % (year, random.randint(1, 12), random.randint(1, 28))
    if re.match(r'^(int|integer)$', validation): return str(random.randint(-5, 150))
    if re.match(r'^(number|float)', validation) or kind == 'slider': return '%.*f' % (random.randint(0, 2), random.random() * 100)
    if validation.startswith('date_'): return date
    if validation.startswith('datetime_seconds'): return date + ' 10:30:15'
    if validation.startswith('datetime'): return date + ' 10:30'
    if validation.startswith('time'): return '%02d:30' % random.randint(8, 20)
    if validation == 'email': return 'p%d@example.com' % random.randint(1, 99)
    return random.choice(['yes', 'no', 'a', 'Other', '12', '0', '3.5', 'text value'])

form_fields = {}
for f in fields:
    if not f.get('synthetic'): form_fields.setdefault(f['form'], []).append(f)
records = []
for number in range(1, int(sys.argv[2]) + 1 if len(sys.argv) > 2 else 4):
    record = {'name': 'z%d' % number, 'events': {}, 'repeat': {}}
    for event in events:
        values = {}
        if random.random() < 0.8:
            for form in event['forms']:
                if random.random() < 0.6:
                    for f in form_fields.get(form, []):
                        if f['variable'] == primary: continue
                        if event['id'] in repeating_events or (event['id'], form) in repeating_forms: continue
                        v = value_for(f)
                        if v not in (None, []): values[f['variable']] = v
        if values or number == 1: record['events'][event['id']] = values
    for event in events:
        if event['id'] in repeating_events:
            instances = {}
            for n in range(1, random.randint(1, 3) + 1):
                data = {}
                for form in event['forms']:
                    for f in form_fields.get(form, []):
                        v = value_for(f)
                        if v not in (None, []) and f['variable'] != primary: data[f['variable']] = v
                instances[str(n)] = data
            record['repeat'].setdefault(event['id'], {})[''] = instances
        for form in event['forms']:
            if (event['id'], form) in repeating_forms:
                instances = {}
                for n in range(1, random.randint(1, 3) + 1):
                    data = {}
                    for f in form_fields.get(form, []):
                        v = value_for(f)
                        if v not in (None, []) and f['variable'] != primary: data[f['variable']] = v
                    instances[str(n)] = data
                record['repeat'].setdefault(event['id'], {})[form] = instances
    first = events[0]['id']
    record['events'].setdefault(first, {})
    records.append(record)
probes = [{'id': 'p%d' % i, 'field': f['variable'], 'kind': 'branching', 'form': f['form'], 'logic': ' '.join(x for x in (f['branching'], f['calc'], f['annotation']) if x), 'events': []} for i, f in enumerate(fields) if f['branching'] or f['calc'] or f['annotation']]
json.dump({'today': '2024-02-29', 'records': records, 'probes': probes, 'fdl': []}, open('out/real_spec.json', 'w'))
print(len(records), 'records;', len(probes), 'probes')
