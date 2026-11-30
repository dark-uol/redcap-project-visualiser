"""Real project, browser layer: pages built from the records vs the pages REDCap rendered, and the page evaluated by redcap_display.browser vs REDCap's JavaScript.
Prints counts only (output with a real project must not be copied elsewhere)."""
import collections
from real_common import load_out, load_real_project, normalized as norm
from redcap_display.visibility import build_model
from redcap_display.browser_page import BrowserProject, build_page, evaluate_page, piped_smart
generated = load_out('real_js.json'); spec = load_out('real_spec.json')
oracle = load_out('real_js_oracle.json')['results']
project_json = load_real_project()
project = BrowserProject(build_model(project_json))
records = {r['name']: {'values': norm(r['events']), 'instances': norm(r['repeat'])} for r in generated['stored']}   # as REDCap kept them
expected = {(r['record'], r['event'], r['form'], r['instance'], r['field'], r['kind']): r for r in oracle if r['kind'] != 'page'}
tally = collections.Counter(); kinds = collections.Counter()
env = {'user-name': "'unit-test-user'", 'project-id': '1', 'redcap-version': "'16.0.56'", 'is-form': '0', 'is-survey': '0', 'record-dag-name': "''"}
for page_data in generated['pages']:
    key = (page_data['record'], page_data['event'], page_data['form'], page_data['instance'])
    record = records[page_data['record']]
    saved = {(e, f): sorted(int(k) for k in ins) for e, fs in record['instances'].items() for f, ins in fs.items()}
    events = [e['id'] for e in project_json['events']]
    environment = dict(env); environment['event-id'] = str(events.index(page_data['event']) + 1)
    for name in ('user-fullname',):   # the role, DAG and survey ones are the engine's own defaults now   # session-dependent: what the caller supplies, as REDCap piped it
        if name in page_data.get('smart', {}): environment[name] = page_data['smart'][name]
    smart = piped_smart(project, page_data['record'], page_data['event'], page_data['form'], page_data['instance'], saved, environment)
    page = build_page(project, record, page_data['event'], page_data['form'], page_data['instance'], today=spec['today'], now=spec['today'] + ' 12:00:00', smart=smart)
    for hf in set(page_data['inputs']) | set(page.inputs):
        a, b = page_data['inputs'].get(hf, {}), page.inputs.get(hf, {})
        for name in set(a) | set(b):
            tally['inputs match' if a.get(name) == b.get(name) else 'inputs DIFFER'] += 1
    for result in evaluate_page(project, page):
        want = expected.get(key + (result['field'], 'branching' if result['kind'] == 'branching' else 'calc'))
        if want is None: tally['not run by REDCap'] += 1; continue
        kind = result['kind']
        if result['status'] == 'unknown': tally['unknown'] += 1; kinds['unknown:' + result['reason'][:40] + ':' + kind] += 1; continue
        if want['status'] != 'ok': tally['error match' if result['status'] == 'error' else 'MISMATCH (REDCap threw)'] += 1; continue
        if result['status'] == 'error': tally['MISMATCH (module threw)'] += 1; continue
        same = (result['shown'] == want['shown']) if kind == 'branching' else (result.get('value') == want.get('value'))
        tally['match' if same else 'MISMATCH'] += 1
        if not same: kinds['MISMATCH:' + kind] += 1
print(dict(tally)); print(dict(kinds.most_common(12)))
