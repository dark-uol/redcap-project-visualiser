/// <reference types="node" />
/**
 * The Python dependency model (python/redcap_display/graph.py) against the TypeScript one (buildModel / analyse in src/lib/graph.ts):
 * edges, ghosts, form and logic nodes, self references, smart dependencies and the analysis, for the sample project and for a
 * synthetic project that exercises each extractor branch and TS quirk (event-prefix skipping, cross flagging, ghosts by check side).
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { beforeAll, describe, expect, it } from 'vitest';
import sampleXml from '../public/sample/sample.xml?raw';
import { buildModel } from '../src/lib/graph';
import { parseODM } from '../src/lib/parser';
import type { AnalysedModel, Field, ParsedODM } from '../src/lib/types';

interface Runtime {
  FS: { mkdirTree(path: string): void; writeFile(path: string, data: string): void };
  runPython(code: string): unknown;
  globals: { set(name: string, value: unknown): void };
}

const SOURCE_DIRECTORY = join(process.cwd(), 'python', 'redcap_display');
const SLOW = 120_000;
let runtime: Runtime;

beforeAll(async () => {
  const { loadPyodide } = await import('pyodide');
  runtime = (await loadPyodide()) as unknown as Runtime;
  runtime.FS.mkdirTree('/graph_parity/redcap_display');
  readdirSync(SOURCE_DIRECTORY).filter((name) => name.endsWith('.py')).forEach((name) => {
    runtime.FS.writeFile('/graph_parity/redcap_display/' + name, readFileSync(join(SOURCE_DIRECTORY, name), 'utf8'));
  });
  runtime.runPython('import sys\nsys.path.insert(0, "/graph_parity")');
}, SLOW);

/** What Python builds from the parsed project, as JSON. */
function modelWithPython(parsed: ParsedODM): Record<string, unknown> {
  runtime.globals.set('parsed_json', JSON.stringify(parsed));
  return JSON.parse(String(runtime.runPython([
    'import json',
    'from redcap_display.graph import build_model, model_to_dict',
    'json.dumps(model_to_dict(build_model(json.loads(parsed_json))))',
  ].join('\n')))) as Record<string, unknown>;
}

/** The TypeScript model in the shape `model_to_dict` writes: maps as objects (insertion order kept), edge lists as indexes into `edges`. */
function modelWithTypeScript(model: AnalysedModel): Record<string, unknown> {
  const position = new Map(model.edges.map((edge, index) => [edge, index] as const));
  const indexes = (edges: ReturnType<typeof Array.of<AnalysedModel['edges'][number]>>): number[] => edges.map((edge) => position.get(edge) as number);
  const mapped = <T>(map: Map<string, T>, convert: (value: T) => unknown): Record<string, unknown> => Object.fromEntries([...map].map(([key, value]) => [key, convert(value)]));
  const analysis = model.analysis;
  return JSON.parse(JSON.stringify({
    edges: model.edges,
    ghosts: [...model.ghosts.values()],
    formNodes: [...model.formNodes.values()],
    logicNodes: [...model.logicNodes.values()],
    selfRefs: model.selfRefs,
    smartDeps: Object.fromEntries(model.smartDeps),
    variables: [...model.byVar.keys()],
    analysis: {
      degree: mapped(analysis.degree, (value) => value),
      isolated: analysis.isolated,
      hubs: analysis.hubs,
      heavy: analysis.heavy,
      cycles: analysis.cycles,
      maxChain: analysis.maxChain,
      longestChain: analysis.longestChain,
      chainLength: mapped(analysis.chainLength, (value) => value),
      missing: indexes(analysis.missing),
      crossForm: indexes(analysis.crossForm),
      forward: indexes(analysis.forward),
      out: mapped(analysis.out, indexes),
      inn: mapped(analysis.inn, indexes),
    },
  }));
}

function expectParity(parsed: ParsedODM): Record<string, unknown> {
  const typescript = modelWithTypeScript(buildModel(parsed));
  const python = modelWithPython(parsed);
  // compare part by part so a failure names the part
  Object.keys(typescript).forEach((key) => {
    if (key === 'analysis') return;
    expect(python[key], key).toEqual(typescript[key]);
  });
  const expected = typescript.analysis as Record<string, unknown>;
  const actual = python.analysis as Record<string, unknown>;
  Object.keys(expected).forEach((key) => expect(actual[key], 'analysis.' + key).toEqual(expected[key]));
  // object key order is part of the TS result for the maps the app iterates
  expect(Object.keys(actual.chainLength as object)).toEqual(Object.keys(expected.chainLength as object));
  expect(Object.keys(actual.degree as object)).toEqual(Object.keys(expected.degree as object));
  return typescript;
}

const field = (variable: string, form: string, over: Partial<Field> = {}): Field => ({
  variable, oid: variable, type: 'text', label: '', section: '', note: '', branching: '', calc: '', annotation: '',
  required: false, choices: [], form, ...over,
});

const eventNamed = (id: string, forms: string[]): ParsedODM['events'][number] => ({ id, label: id, arm: '1', armName: 'Arm 1', repeating: false, forms });

/** Each branch of the extractors and of buildModel, in a project small enough to read. */
function syntheticProject(): ParsedODM {
  return {
    projectName: 'synthetic', redcapVersion: '',
    forms: [
      { id: 'f1', label: 'Form one', repeating: false, fields: [] },
      { id: 'f2', label: 'Form two', repeating: false, fields: [] },
      { id: 'f3', label: '', repeating: false, fields: [] },
    ],
    fields: [
      field('a', 'f1', { label: 'Piped [b] and {c}', note: 'Note [event-name]', section: 'Section {d:value}' }),
      field('b', 'f1', { branching: '[a] = 1 and [ghost_one] = 2' }),
      field('c', 'f1', { calc: '[b] + [d] + [c]' }),
      field('d', 'f1', { branching: '[c] = 1', type: 'radio', choices: [{ code: '1', label: 'Other {e}' }, { code: '2', label: 'Missing {nowhere}' }] }),
      field('e', 'f2', { branching: '[visit_arm_1][a] = 1 and [b] = 2 and [other_arm_9][c]', annotation: "@DEFAULT='[a]' @HIDDEN" }),
      field('g', 'f2', { branching: '[12_months_arm_1][a][2] = 1 and [d(1)] = 1 and [c:value] = 3 and [ b ] = 1' }),
      field('h', 'f2', { branching: '[h] = 1', label: '[h]' }),
      field('i', 'f2', { branching: "[current-instance] = 1 and [event-name] = 'x' and [a]", calc: '[previous-event-name]' }),
      field('j', 'f1', { branching: '[a][current-instance] = 1', annotation: 'no tag [a]' }),
      field('k', 'f3', { label: '[visit_arm_1] [a]', branching: '[a] \n[b]' }),
      field('l', 'f3', { annotation: '@IF([f1_complete]=2, @HIDDEN, @READONLY)', branching: '[f2_complete] = 2' }),
      field('lonely', 'f3'),
      field('feeds_alert', 'f3'),
      field('m', 'f1', { branching: '[a] = 1' }),
      field('m', 'f1', { branching: '[b] = 1' }), // a repeated variable: the later definition wins in byVar, both are scanned
    ],
    formLogic: [
      { logic: '[a] = 1', forms: ['f2'], formEvents: [{ event: 'visit_arm_1', form: 'f2' }] },
      { logic: '[a] = 1', forms: ['f2'], formEvents: [{ event: 'baseline_arm_1', form: 'f2' }] },
      { logic: '[b] = 1', forms: ['f1', 'unknown_form'], formEvents: [] },
      { logic: '[b] = 1', forms: ['f1'], formEvents: [{ event: 'baseline_arm_1', form: 'f1' }] },
      { logic: '[x_arm_1][a] = 1 and [ghost_two] = 3 and [event-label] = 1', forms: ['f3'] },
    ],
    logicSources: [
      { id: '1', kind: 'alert', label: 'Alert 1', logic: '[feeds_alert] = 1 and [ghost_three] = 2 and [visit_arm_1][a] = 1', refs: [] },
      { id: '2', kind: 'queue', label: 'Queue', logic: '[ghost_three] = 1', refs: [] },
    ],
    events: [eventNamed('baseline_arm_1', ['f1', 'f2', 'f3']), eventNamed('visit_arm_1', ['f1', 'f2'])],
    arms: [{ num: '1', name: 'Arm 1' }],
    repeatingInstruments: [],
  };
}

describe('the Python dependency model matches the TypeScript one', () => {
  it('on the sample project', () => {
    const typescript = expectParity(parseODM(sampleXml));
    expect((typescript.edges as unknown[]).length).toBeGreaterThan(10);
  }, SLOW);

  it('on a synthetic project covering every extractor branch and the TS quirks', () => {
    const typescript = expectParity(syntheticProject());
    const edges = typescript.edges as { from: string; to: string; type: string; cross: boolean; events?: string[] }[];
    // the quirks really occur in it, so the comparison is not vacuous
    expect(edges.find((edge) => edge.from === 'a' && edge.to === 'e' && edge.type === 'branching')).toMatchObject({ cross: true, events: ['visit_arm_1'] });
    expect(edges.find((edge) => edge.from === 'b' && edge.to === 'e' && edge.type === 'branching')?.cross).toBe(true);
    expect((typescript.ghosts as { variable: string }[]).map((ghost) => ghost.variable)).toEqual(expect.arrayContaining(['ghost_one', 'nowhere', 'ghost_two']));
    expect((typescript.selfRefs as unknown[]).length).toBeGreaterThan(2);
    expect((typescript.analysis as { cycles: unknown[] }).cycles.length).toBeGreaterThan(0);
  }, SLOW);

  it('on a project of the sample with a field and form added to each side of every quirk', () => {
    const parsed = parseODM(sampleXml);
    const first = parsed.fields[0]!;
    const extra: ParsedODM = {
      ...parsed,
      fields: [...parsed.fields, { ...first, variable: 'zz_cross', synthetic: false, branching: `[${parsed.events[0]?.id ?? 'e'}][${first.variable}] = 1 and [${first.variable}] = 2` }],
    };
    expectParity(extra);
  }, SLOW);
});
