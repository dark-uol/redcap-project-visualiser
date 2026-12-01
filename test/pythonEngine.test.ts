/// <reference types="node" />
/**
 * The Python core on Pyodide, the runtime the browser uses (CPython compiled to WebAssembly), driven from Node.
 * It runs the Python unit tests unchanged on that runtime, and checks the request path the app uses (project service, worker protocol,
 * Engine): context, results, derived values, parts, instances and the clock, against what Python answers.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { loadPythonRuntime } from '../src/lib/pythonEngine';
import { createWorkerProjectService } from '../src/lib/workerProjectService';
import type { EvaluateContext } from '../src/lib/projectService';
import { derivedValue, evaluationResults, ANY_EVENT } from '../src/lib/whatIf';
import { eventOf, field, odmFromParsed, project } from './odmFixtures';
import { loadProject, sampleXml } from './sampleProject';

const TEST_DIRECTORY = join(process.cwd(), 'python', 'tests');
const SAMPLE_PATH = join(process.cwd(), 'public', 'sample', 'sample.xml');
const SLOW = 120_000; // loading the Pyodide runtime takes a few seconds
// Every python/tests/test_*.py runs here, so a new module is picked up without editing this file. The floor guards against the
// directory being read wrongly; an exact count would have to change with every test added.
const TEST_MODULES = readdirSync(TEST_DIRECTORY)
  .filter((name) => /^test_.*\.py$/.test(name))
  .sort()
  .map((name) => 'tests.' + name.slice(0, -'.py'.length));
const MINIMUM_TESTS_RAN = 230;

describe('Python core on Pyodide', () => {
  it('passes every Python test module, with the answers REDCap itself gave and the frozen goldens, on the Pyodide runtime', async () => {
    const runtime = await loadPythonRuntime();
    runtime.FS.mkdirTree('/redcap_display_package/tests/golden');
    runtime.FS.mkdirTree('/public/sample');
    // the sample project sits where the test modules look for it (two levels above their directory), so its tests run instead of skipping
    runtime.FS.writeFile('/public/sample/sample.xml', readFileSync(SAMPLE_PATH, 'utf8'));
    // the test modules read their recorded vector files (redcap_*.json) and the goldens (golden/*.json) from their own directory, so every .json is copied too
    readdirSync(TEST_DIRECTORY)
      .filter((name) => /\.(py|json)$/.test(name))
      .forEach((name) => runtime.FS.writeFile('/redcap_display_package/tests/' + name, readFileSync(join(TEST_DIRECTORY, name), 'utf8')));
    readdirSync(join(TEST_DIRECTORY, 'golden'))
      .filter((name) => name.endsWith('.json'))
      .forEach((name) => runtime.FS.writeFile('/redcap_display_package/tests/golden/' + name, readFileSync(join(TEST_DIRECTORY, 'golden', name), 'utf8')));
    const moduleList = TEST_MODULES.map((name) => JSON.stringify(name)).join(', ');
    const report = JSON.parse(String(runtime.runPython([
      'import io, json, unittest',
      'stream = io.StringIO()',
      `result = unittest.TextTestRunner(stream=stream, verbosity=0).run(unittest.defaultTestLoader.loadTestsFromNames([${moduleList}]))`,
      'json.dumps({"ran": result.testsRun, "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped), "output": stream.getvalue()[-3000:]})',
    ].join('\n')))) as { ran: number; failures: number; errors: number; skipped: number; output: string };
    expect(report.failures, report.output).toBe(0);
    expect(report.errors, report.output).toBe(0);
    expect(report.skipped, report.output).toBeLessThanOrEqual(2); // the two tests that need threads or sockets, which WebAssembly has none of
    expect(report.ran).toBeGreaterThanOrEqual(MINIMUM_TESTS_RAN);
  }, SLOW);

  it('sends calculations across the bridge, so derived values and the judged operands come back with the results', async () => {
    const parsed = project({
      projectName: 'calculations', redcapVersion: '', formLogic: [], logicSources: [], events: [], arms: [], repeatingInstruments: [],
      forms: [{ id: 'f1', label: 'Form one', repeating: false }],
      fields: [
        field('a', 'f1'),
        field('b', 'f1', { type: 'calc', calc: '[a] * 2' }),
        field('c', 'f1', { branching: '[b] = 8' }),
        field('d', 'f1', { branching: "[a] = '1e1' and [b] = 20" }),
      ],
    });
    const service = createWorkerProjectService();
    await service.load(odmFromParsed(parsed));
    const on: EvaluateContext = { values: { [ANY_EVENT]: { a: '4' } }, mode: 'form', event: null, derive: true, today: '2026-01-15' };
    const stateOf = async (context: EvaluateContext, variable: string) => (await service.evaluate(context)).results[variable]!;
    expect((await stateOf(on, 'c')).state).toBe('shown');
    expect((await stateOf({ ...on, values: { [ANY_EVENT]: { a: '5' } } }, 'c')).state).toBe('hidden');
    expect((await stateOf({ ...on, derive: false }, 'c')).state).toBe('unknown');
    expect((await stateOf({ ...on, values: {} }, 'c')).missing).toEqual([{ variable: 'a', event: null }]);
    // the intermediate values come back with the results
    expect(derivedValue(evaluationResults(await service.evaluate(on)), 'b')).toBe('8');
    expect(derivedValue(evaluationResults(await service.evaluate({ ...on, derive: false })), 'b')).toBeUndefined();
    // and so do the operands of each condition, judged by Python
    const ten: EvaluateContext = { ...on, values: { [ANY_EVENT]: { a: '10' } } };
    const reply = await service.evaluate(ten);
    expect(reply.parts["[a] = '1e1' and [b] = 20"]!.map((part) => part.result)).toEqual([true, true]);
  }, SLOW);

  it('evaluates instances of a repeating instrument across the bridge, with JSON keys for the instance numbers', async () => {
    const { service, catalogue } = await loadProject();
    const parsed = catalogue.parsed;
    // in the sample, the Baseline Visit form repeats in the baseline event
    const repeating = parsed.repeatingInstruments[0]!;
    const inForm = parsed.fields.filter((item) => item.form === repeating.form && !item.synthetic);
    expect(inForm.length).toBeGreaterThan(2);
    const instances = { [repeating.event]: { [repeating.form]: { 1: {}, 2: {} } } };
    const { results } = await service.evaluate({ values: { [ANY_EVENT]: {} }, mode: 'form', event: repeating.event, instances });
    inForm.forEach((item) => {
      expect(item.variable in results, item.variable).toBe(false);
      expect(item.variable + '#1' in results, item.variable).toBe(true);
      expect(item.variable + '#2' in results, item.variable).toBe(true);
    });
    const without = await service.evaluate({ values: { [ANY_EVENT]: {} }, mode: 'form', event: repeating.event });
    expect(inForm[0]!.variable in without.results).toBe(true);
  }, SLOW);

  it('gives Python the JavaScript clock\'s local date, whatever time zone Pyodide assumes', async () => {
    const parsed = project({
      projectName: 'clock', redcapVersion: '', formLogic: [], logicSources: [], events: [], arms: [], repeatingInstruments: [],
      forms: [{ id: 'f1', label: 'Form one', repeating: false }],
      fields: [field('dob_for_clock_test', 'f1', { validation: 'date_ymd' }), field('adult_by_dob', 'f1', { branching: 'datediff([dob_for_clock_test], "today", "y") >= 18' })],
    });
    const service = createWorkerProjectService();
    await service.load(odmFromParsed(parsed));
    const context: EvaluateContext = { values: { [ANY_EVENT]: { dob_for_clock_test: '2005-06-15' } }, mode: 'form', event: null };
    const stateOf = async (over: Partial<EvaluateContext> = {}): Promise<string | undefined> => (await service.evaluate({ ...context, ...over })).results['adult_by_dob']?.state;
    vi.useFakeTimers({ toFake: ['Date'] }); // after the load, which needs real timers
    try {
      vi.setSystemTime(new Date(2023, 5, 14, 23, 59));
      expect(await stateOf()).toBe('hidden');
      vi.setSystemTime(new Date(2023, 5, 17, 0, 1));
      expect(await stateOf()).toBe('shown');
      expect(await stateOf({ today: '2023-06-14' })).toBe('hidden'); // an injected date wins
    } finally {
      vi.useRealTimers();
    }
  }, SLOW);

  it('answers every field and form node of the sample project, and reports the Python version it runs on', async () => {
    const versions: string[] = [];
    const service = createWorkerProjectService({ onPythonStatus: (status) => { if (status.kind === 'ready') versions.push(status.version); } });
    const catalogue = await service.load(sampleXml);
    expect(versions[0]).toMatch(/^3\.\d+\.\d+$/);
    const { results } = await service.evaluate({ values: { [ANY_EVENT]: { age: '17', sex: '2' } }, mode: 'form', event: null });
    catalogue.byVar.forEach((item, variable) => { if (!item.synthetic) expect(variable in results, variable).toBe(true); });
    catalogue.formNodes.forEach((_node, id) => expect(id in results, id).toBe(true));
  }, SLOW);

  it('explains each part of a field\'s logic, a field hidden by branching reading as blank', async () => {
    const { service } = await loadProject();
    // consent is hidden at age 17, so it reads blank in pack_years' logic ([smoker] = '1' and [consent] = '1')
    const reply = await service.evaluate({ values: { [ANY_EVENT]: { age: '17', smoker: '1', consent: '1' } }, mode: 'form', event: null });
    expect(reply.blank).toContain('consent');
    expect(reply.parts["[smoker] = '1' and [consent] = '1'"]!.map((part) => part.result)).toEqual([true, false]);
    expect(Object.keys(reply.parts).length).toBeGreaterThan(5);
  }, SLOW);
});
