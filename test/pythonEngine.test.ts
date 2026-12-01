/// <reference types="node" />
/**
 * The Python core on Pyodide, the runtime the browser uses (CPython compiled to WebAssembly), driven from Node.
 * It runs the Python unit tests unchanged on that runtime, and checks the TypeScript wrapper the app calls
 * (the bridge: context, results, derived values, instances, the clock) against what the Python engine answers.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import sampleXml from '../public/sample/sample.xml?raw';
import { buildModel } from '../src/lib/graph';
import { parseODM } from '../src/lib/parser';
import { createPythonVisibility, loadPythonRuntime } from '../src/lib/pythonEngine';
import type { PythonContext } from '../src/lib/pythonEngine';
import { ANY_EVENT, derivedValue, derivedValues, evaluateVisibility, explainLogic } from '../src/lib/whatIf';
import type { WhatIfContext } from '../src/lib/whatIf';

const TEST_DIRECTORY = join(process.cwd(), 'python', 'tests');
const SLOW = 120_000; // loading the Pyodide runtime takes a few seconds
// Every python/tests/test_*.py runs here, so a new module is picked up without editing this file. The floor guards against the
// directory being read wrongly; an exact count would have to change with every test added.
const TEST_MODULES = readdirSync(TEST_DIRECTORY)
  .filter((name) => /^test_.*\.py$/.test(name))
  .sort()
  .map((name) => 'tests.' + name.slice(0, -'.py'.length));
const MINIMUM_TESTS_RAN = 190;

describe('Python core on Pyodide', () => {
  it('passes every Python test module, with the answers REDCap itself gave, on the Pyodide runtime', async () => {
    const runtime = await loadPythonRuntime();
    runtime.FS.mkdirTree('/redcap_display_package/tests');
    // the test modules read their recorded vector files (redcap_*.json) from their own directory, so every .json is copied too
    readdirSync(TEST_DIRECTORY)
      .filter((name) => /\.(py|json)$/.test(name))
      .forEach((name) => runtime.FS.writeFile('/redcap_display_package/tests/' + name, readFileSync(join(TEST_DIRECTORY, name), 'utf8')));
    const moduleList = TEST_MODULES.map((name) => JSON.stringify(name)).join(', ');
    const report = JSON.parse(String(runtime.runPython([
      'import io, json, unittest',
      'stream = io.StringIO()',
      `result = unittest.TextTestRunner(stream=stream, verbosity=0).run(unittest.defaultTestLoader.loadTestsFromNames([${moduleList}]))`,
      'json.dumps({"ran": result.testsRun, "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped), "output": stream.getvalue()[-3000:]})',
    ].join('\n')))) as { ran: number; failures: number; errors: number; skipped: number; output: string };
    expect(report.failures, report.output).toBe(0);
    expect(report.errors, report.output).toBe(0);
    expect(report.ran).toBeGreaterThanOrEqual(MINIMUM_TESTS_RAN);
  }, SLOW);

  it('sends calculations across the bridge, so derived values work in the browser as in TypeScript', async () => {
    const base = parseODM(sampleXml);
    const text = (variable: string, over: Partial<(typeof base.fields)[number]> = {}) => ({ ...base.fields[0]!, variable, branching: '', calc: '', annotation: '', synthetic: false, form: base.forms[0]!.id, ...over });
    const parsed = { ...base, fields: [text('a'), text('b', { type: 'calc', calc: '[a] * 2' }), text('c', { branching: '[b] = 8' }), text('d', { branching: "[a] = '1e1' and [b] = 20" })] };
    const engine = await createPythonVisibility(parsed);
    const on: PythonContext = { values: { [ANY_EVENT]: { a: '4' } }, mode: 'form', event: null, derive: true };
    expect((await engine.evaluate(on)).get('c')?.state).toBe('shown');
    expect((await engine.evaluate({ ...on, values: { [ANY_EVENT]: { a: '5' } } })).get('c')?.state).toBe('hidden');
    expect((await engine.evaluate({ ...on, derive: false })).get('c')?.state).toBe('unknown');
    expect((await engine.evaluate({ ...on, values: {} })).get('c')?.missing).toEqual([{ variable: 'a', event: null }]);
    // the intermediate values come back with the results, and agree with the TypeScript engine
    expect(derivedValue(await engine.evaluate(on), 'b')).toBe('8');
    expect(derivedValue(await engine.evaluate({ ...on, derive: false }), 'b')).toBeUndefined();
    const typescript = evaluateVisibility(buildModel(parsed), on);
    expect(Object.fromEntries(derivedValues(await engine.evaluate(on)))).toEqual(Object.fromEntries(derivedValues(typescript)));
    // and so do the operands of each condition, judged by Python (they arrive with the results)
    const ten: PythonContext = { ...on, values: { [ANY_EVENT]: { a: '10' } } };
    const condition = "[a] = '1e1' and [b] = 20";
    expect(explainLogic(buildModel(parsed), ten, await engine.evaluate(ten), condition).map((part) => part.result)).toEqual([true, true]);
    engine.destroy();
  }, SLOW);

  it('evaluates instances of a repeating instrument across the bridge, with JSON keys for the instance numbers', async () => {
    const parsed = parseODM(sampleXml);
    const engine = await createPythonVisibility(parsed);
    // in the sample, the Baseline Visit form repeats in the baseline event
    const repeating = parsed.repeatingInstruments[0]!;
    const inForm = parsed.fields.filter((item) => item.form === repeating.form && !item.synthetic);
    expect(inForm.length).toBeGreaterThan(2);
    const instances = { [repeating.event]: { [repeating.form]: { 1: {}, 2: {} } } };
    const results = await engine.evaluate({ values: { [ANY_EVENT]: {} }, mode: 'form', event: repeating.event, instances });
    inForm.forEach((item) => {
      expect(results.has(item.variable), item.variable).toBe(false);
      expect(results.has(item.variable + '#1'), item.variable).toBe(true);
      expect(results.has(item.variable + '#2'), item.variable).toBe(true);
    });
    const withoutInstances = await engine.evaluate({ values: { [ANY_EVENT]: {} }, mode: 'form', event: repeating.event });
    expect(withoutInstances.has(inForm[0]!.variable)).toBe(true);
    engine.destroy();
  }, SLOW);

  it('gives Python the JavaScript clock\'s local date, whatever time zone Pyodide assumes', async () => {
    const parsed = { ...parseODM(sampleXml) };
    parsed.fields = [
      ...parsed.fields,
      { ...parsed.fields[0]!, variable: 'adult_by_dob', branching: 'datediff([dob_for_clock_test], "today", "y") >= 18' },
    ];
    const engine = await createPythonVisibility(parsed);
    const context: WhatIfContext = { values: { [ANY_EVENT]: { dob_for_clock_test: '2005-06-15' } }, mode: 'form', event: null };
    vi.useFakeTimers({ toFake: ['Date'] }); // after the load, which needs real timers
    try {
      vi.setSystemTime(new Date(2023, 5, 14, 23, 59));
      expect((await engine.evaluate(context)).get('adult_by_dob')?.state).toBe('hidden');
      vi.setSystemTime(new Date(2023, 5, 17, 0, 1));
      expect((await engine.evaluate(context)).get('adult_by_dob')?.state).toBe('shown');
      expect((await engine.evaluate({ ...context, today: '2023-06-14' })).get('adult_by_dob')?.state).toBe('hidden'); // an injected date wins
    } finally {
      vi.useRealTimers();
    }
    engine.destroy();
  }, SLOW);

  it('agrees with the TypeScript engine on the sample project, through the wrapper the app uses', async () => {
    const parsed = parseODM(sampleXml);
    const model = buildModel(parsed);
    const engine = await createPythonVisibility(parsed);
    expect(engine.pythonVersion).toMatch(/^3\.\d+\.\d+$/);
    const contexts: WhatIfContext[] = [
      { values: { [ANY_EVENT]: {} }, mode: 'form', event: null },
      { values: { [ANY_EVENT]: { age: '17', sex: '2' } }, mode: 'form', event: null },
      { values: { [ANY_EVENT]: { age: '30', sex: '2', smoker: '1', consent: '1', symptoms: ['99'] } }, mode: 'survey', event: null },
      { values: { [ANY_EVENT]: { age: '70' } }, mode: 'survey', event: parsed.events[0]?.id ?? null },
    ];
    for (const context of contexts) {
      const expected = evaluateVisibility(model, context);
      const actual = await engine.evaluate(context);
      expect([...actual.keys()]).toEqual([...expected.keys()]);
      expect(Object.fromEntries(actual)).toEqual(Object.fromEntries(expected));
    }
    engine.destroy();
  }, SLOW);

  it('explains each part of a field\'s logic the same under both engines, including reads of hidden fields as blank', async () => {
    const parsed = parseODM(sampleXml);
    const model = buildModel(parsed);
    const engine = await createPythonVisibility(parsed);
    // consent is hidden at age 17, so it reads blank in pack_years' logic ([smoker] = '1' and [consent] = '1')
    const context: WhatIfContext = { values: { [ANY_EVENT]: { age: '17', smoker: '1', consent: '1' } }, mode: 'form', event: null };
    const expected = evaluateVisibility(model, context);
    const actual = await engine.evaluate(context);
    let compared = 0;
    model.byVar.forEach((field) => {
      if (!field.branching) return;
      expect(explainLogic(model, context, actual, field.branching), field.variable).toEqual(explainLogic(model, context, expected, field.branching));
      compared++;
    });
    expect(compared).toBeGreaterThan(5);
    const packYears = explainLogic(model, context, actual, "[smoker] = '1' and [consent] = '1'");
    expect(packYears.map((part) => part.result)).toEqual([true, false]);
    engine.destroy();
  }, SLOW);
});
