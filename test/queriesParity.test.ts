/// <reference types="node" />
/**
 * The Python queries (python/redcap_display/queries.py) against the TypeScript ones: `buildView` over a matrix of filters, `neighbors`,
 * the detail panel's lookups (`node`, `link`), the dependencies table (`edges`), `toCsv`, and the what-if structure (`dependentsOf`,
 * `controllersOf`, `calculationChainOf`, `eventsToEvaluate`). Run over the sample project and a synthetic one with several arms, a form in
 * three events, repeating instruments, display logic per event, calculation chains and undefined references.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { beforeAll, describe, expect, it } from 'vitest';
import sampleXml from '../public/sample/sample.xml?raw';
import { toCsv } from '../src/lib/exporters';
import { buildModel, buildView, neighbors } from '../src/lib/graph';
import { parseODM } from '../src/lib/parser';
import { crossFormEdges, eventEdges, formLink, linkedFieldsOf } from '../src/lib/detail';
import { filterEdges } from '../src/lib/tableFilters';
import { calculationChainOf, controllersOf, dependentsOf, eventsForField, eventsToEvaluate } from '../src/lib/whatIf';
import type { Edge, NeighborDir, ParsedODM } from '../src/lib/types';
import { ALL_TYPES, baseFilter, filterMatrix, optionsOf, plain, pools, syntheticProject } from './parityFixtures';
import type { FilterJson } from './parityFixtures';

interface Runtime {
  FS: { mkdirTree(path: string): void; writeFile(path: string, data: string): void };
  runPython(code: string): unknown;
  globals: { set(name: string, value: unknown): void };
}

const SOURCE_DIRECTORY = join(process.cwd(), 'python', 'redcap_display');
const SLOW = 240_000;
let runtime: Runtime;

beforeAll(async () => {
  const { loadPyodide } = await import('pyodide');
  runtime = (await loadPyodide()) as unknown as Runtime;
  runtime.FS.mkdirTree('/queries_parity/redcap_display');
  readdirSync(SOURCE_DIRECTORY).filter((name) => name.endsWith('.py')).forEach((name) => {
    runtime.FS.writeFile('/queries_parity/redcap_display/' + name, readFileSync(join(SOURCE_DIRECTORY, name), 'utf8'));
  });
  runtime.runPython('import sys\nsys.path.insert(0, "/queries_parity")');
}, SLOW);

/** Python's answers to a list of requests about the project, in order (`Project.handle`). */
function ask(parsed: ParsedODM, requests: object[]): unknown[] {
  runtime.globals.set('parsed_json', JSON.stringify(parsed));
  runtime.globals.set('requests_json', JSON.stringify(requests));
  return JSON.parse(String(runtime.runPython([
    'import json',
    'from redcap_display.queries import Project',
    'project = Project(json.loads(parsed_json))',
    'json.dumps([project.handle(request) for request in json.loads(requests_json)])',
  ].join('\n')))) as unknown[];
}


const subjects: [string, () => ParsedODM][] = [['the sample project', () => parseODM(sampleXml)], ['a synthetic project', syntheticProject]];

describe.each(subjects)('the Python queries match the TypeScript ones on %s', (_name, load) => {
  const parsed = load();
  const model = buildModel(parsed);
  const pool = pools(model);

  it('builds the same view for a matrix of filters', () => {
    const filters = filterMatrix(model, 20260501, 420);
    const answers = ask(parsed, filters.map((filter) => ({ kind: 'view', filter })));
    let nonEmpty = 0;
    let instanceViews = 0;
    const seen = { mixed: 0, focusHidden: 0, expandedNodes: 0, groups: 0, eventEdges: 0, fieldLevelEdges: 0 };
    filters.forEach((filter, index) => {
      const expected = plain(buildView(model, optionsOf(filter)));
      expect(answers[index], JSON.stringify(filter)).toEqual(expected);
      if ((expected as { nodes: unknown[] }).nodes.length) nonEmpty++;
      if ((expected as { instances?: boolean }).instances) instanceViews++;
      const view = expected as { level: string; mixed?: boolean; focusHidden?: number; expandedNodes?: unknown[]; groups: unknown[]; edges: { fieldLevel?: boolean }[] };
      if (view.mixed) seen.mixed++;
      if (view.focusHidden) seen.focusHidden++;
      if (view.expandedNodes) seen.expandedNodes++;
      if (view.groups.length) seen.groups++;
      if (view.level === 'event' && view.edges.length) seen.eventEdges++;
      if (view.edges.some((edge) => edge.fieldLevel)) seen.fieldLevelEdges++;
    });
    // the matrix reaches the interesting branches, so the comparison is not vacuous
    Object.entries(seen).forEach(([feature, times]) => expect(times, feature).toBeGreaterThan(2));
    expect(nonEmpty).toBeGreaterThan(filters.length / 2); // not a matrix of empty views
    if (parsed.events.length) expect(instanceViews).toBeGreaterThan(5);
  }, SLOW);

  it('gives the same neighbours in all four directions, for ids the catalogue holds and for instance ids', () => {
    const filters = [
      baseFilter(), baseFilter({ level: 'form' }), baseFilter({ showMissing: true, types: ['branching', 'calc', 'logicsrc'] }),
      baseFilter({ level: 'form', instances: true }), baseFilter({ level: 'form', instances: true, eventSet: pool.events.slice(0, 2) }),
      baseFilter({ level: 'field', crossOnly: true }), baseFilter({ level: 'form', instOnly: true, instances: true }),
    ];
    const requests: { kind: string; id: string; direction: NeighborDir; filter: FilterJson }[] = [];
    const nodes = [...pool.fields.slice(0, 60), ...pool.forms, ...pool.instances, '@form:' + pool.forms[0], 'form:' + pool.forms[0], 'nothing_here'];
    filters.forEach((filter) => nodes.forEach((id) => (['up', 'down', 'fup', 'fdown'] as const).forEach((direction) => requests.push({ kind: 'neighbors', id, direction, filter }))));
    const answers = ask(parsed, requests);
    let compared = 0;
    requests.forEach((request, index) => {
      let expected: string[];
      try {
        expected = neighbors(model, optionsOf(request.filter), request.id, request.direction);
      } catch {
        // TypeScript throws for an id that is not in the catalogue in the whole-form directions (instance ids, form box ids, forms); Python answers
        expect(Array.isArray(answers[index])).toBe(true);
        return;
      }
      compared++;
      expect(answers[index], JSON.stringify(request)).toEqual(expected);
    });
    expect(compared).toBeGreaterThan(requests.length / 2);
  }, SLOW);

  it('reads the form of an instance id (form@event) and a form box id for the whole-form directions', () => {
    const [form, event] = [pool.forms[0]!, pool.events[0]];
    if (!event) return;
    const filter = baseFilter({ level: 'form' });
    const answers = ask(parsed, [form, form + '@' + event, '@form:' + form].map((id) => ({ kind: 'neighbors', id, direction: 'fup', filter }))) as string[][];
    expect(answers[1]).toEqual(answers[0]);
    expect(answers[2]).toEqual(answers[0]);
  }, SLOW);

  it('gives the same detail for every node: unfiltered edges with their text, linked fields, cross-form and event edges', () => {
    const position = new Map(model.edges.map((edge, index) => [edge, index] as const));
    const row = (edge: Edge): unknown => plain({ id: position.get(edge), ...edge });
    const filters = [baseFilter(), baseFilter({ types: ['branching', 'logicsrc'], showMissing: true }), baseFilter({ types: ['calc'] })];
    const ids = [...pool.fields.slice(0, 80), ...pool.forms, ...pool.events, ...[...model.ghosts.keys()], ...[...model.formNodes.keys()], ...[...model.logicNodes.keys()]];
    const requests = filters.flatMap((filter) => ids.map((id) => ({ kind: 'node', id, filter })));
    const answers = ask(parsed, requests) as Record<string, unknown>[];
    requests.forEach((request, index) => {
      const answer = answers[index]!;
      const options = optionsOf(request.filter);
      const label = JSON.stringify(request);
      expect(answer.incoming, label).toEqual(model.edges.filter((edge) => edge.to === request.id).map(row));
      expect(answer.outgoing, label).toEqual(model.edges.filter((edge) => edge.from === request.id).map(row));
      expect(answer.neighbors, label).toEqual(Object.fromEntries((['up', 'down', 'fup', 'fdown'] as const).map((direction) => {
        let result: string[] = [];
        try { result = neighbors(model, options, request.id, direction); } catch { result = (answer.neighbors as Record<string, string[]>)[direction]!; }
        return [direction, result];
      })));
      if (model.formsById.has(request.id)) {
        expect(answer.linkedFields, label).toEqual(linkedFieldsOf(model, options, request.id));
        expect(answer.crossFormEdges, label).toEqual(crossFormEdges(model, request.id).map(row));
      }
      if ((model.parsed.events || []).some((event) => event.id === request.id)) {
        const expected = eventEdges(model, request.id);
        expect(answer.eventEdges, label).toEqual({ readFromEvent: expected.readFromEvent.map(row), readsOtherEvents: expected.readsOtherEvents.map(row) });
      }
    });
  }, SLOW);

  it('gives the same form-to-form link for every pair of forms', () => {
    const position = new Map(model.edges.map((edge, index) => [edge, index] as const));
    const filters = [baseFilter(), baseFilter({ types: ['branching'], showMissing: true })];
    const pairs = [...pool.forms, '(unknown)'].flatMap((from) => [...pool.forms, '(unknown)'].map((to) => ({ from, to })));
    const requests = filters.flatMap((filter) => pairs.map((pair) => ({ kind: 'link', ...pair, filter })));
    const answers = ask(parsed, requests);
    let nonEmpty = 0;
    requests.forEach((request, index) => {
      const link = formLink(model, optionsOf(request.filter), request.from, request.to);
      const expected = plain({
        ...link,
        dependents: link.dependents.map((group) => ({ dependent: group.dependent, edges: group.edges.map((edge) => ({ id: position.get(edge), ...edge })) })),
      });
      expect(answers[index], JSON.stringify(request)).toEqual(expected);
      if (link.dependencyCount) nonEmpty++;
    });
    expect(nonEmpty).toBeGreaterThan(2);
  }, SLOW);

  it('gives the same table rows, totals and stable edge ids for a search', () => {
    const position = new Map(model.edges.map((edge, index) => [edge, index] as const));
    const queries = ['', '  ', 'branching', 'BRANCH', ' [a] ', pool.forms[0]!, pool.forms[0]!.toUpperCase(), 'xyzzy', '(unknown)', 'calc ', pool.fields[0]!, '= 1'];
    const filters = [baseFilter(), baseFilter({ types: ['branching', 'calc'], showMissing: true }), baseFilter({ types: ['piping'] })];
    const requests = filters.flatMap((filter) => queries.flatMap((query) => [3, 1000].map((limit) => ({ kind: 'edges', query, filter, limit }))));
    const answers = ask(parsed, requests) as { rows: Record<string, unknown>[]; total: number }[];
    let withRows = 0;
    requests.forEach((request, index) => {
      const matching = filterEdges(model, optionsOf(request.filter), request.query);
      const expected = matching.slice(0, request.limit).map((edge) => plain({
        id: position.get(edge), from: edge.from, to: edge.to, type: edge.type, expr: edge.expr, cross: edge.cross, missing: !!edge.missing,
        fromForm: model.byVar.get(edge.from)?.form ?? model.ghosts.get(edge.from)?.form ?? model.formNodes.get(edge.from)?.form ?? model.logicNodes.get(edge.from)?.form,
        toForm: model.byVar.get(edge.to)?.form ?? model.ghosts.get(edge.to)?.form ?? model.formNodes.get(edge.to)?.form ?? model.logicNodes.get(edge.to)?.form,
      }));
      expect(answers[index]!.total, JSON.stringify(request)).toBe(matching.length);
      expect(answers[index]!.rows, JSON.stringify(request)).toEqual(expected);
      if (matching.length) withRows++;
    });
    expect(withRows).toBeGreaterThan(requests.length / 3);
  }, SLOW);

  it('writes the same CSV', () => {
    const [all, branching] = ask(parsed, [{ kind: 'csv' }, { kind: 'csv', types: ['branching', 'logicsrc'] }]) as string[];
    expect(all).toBe(toCsv(model, model.edges));
    expect(branching).toBe(toCsv(model, model.edges.filter((edge) => edge.type === 'branching' || edge.type === 'logicsrc')));
  }, SLOW);

  it('gives the same what-if structure for every node', () => {
    const ids = [...pool.fields, ...model.formNodes.keys(), ...model.ghosts.keys()];
    const events = [null, ...pool.events];
    const requests = [false, true].flatMap((derive) => ids.map((id) => ({ kind: 'fieldStructure', id, derive, event: null as string | null })));
    const answers = ask(parsed, requests) as Record<string, unknown>[];
    let chains = 0;
    let affecting = 0;
    requests.forEach((request, index) => {
      const answer = answers[index]!;
      const label = JSON.stringify(request);
      expect(answer.affects, label).toEqual(dependentsOf(model, request.id, request.derive));
      expect(answer.controllers, label).toEqual(controllersOf(model, request.id));
      expect(answer.calculationControllers, label).toEqual(controllersOf(model, request.id, true));
      expect(answer.chain, label).toEqual(calculationChainOf(model, request.id));
      expect(answer.events, label).toEqual(eventsForField(model, request.id));
      if ((answer.chain as string[]).length) chains++;
      if ((answer.affects as string[]).length) affecting++;
    });
    expect(affecting).toBeGreaterThan(3);
    if (parsed.fields.some((item) => item.calc)) expect(chains).toBeGreaterThan(0);
    // which events to judge each connected node in, for every selected event
    const eventRequests = events.flatMap((event) => ids.slice(0, 80).map((id) => ({ kind: 'fieldStructure', id, derive: true, event })));
    const eventAnswers = ask(parsed, eventRequests) as { eventsToEvaluate: Record<string, (string | null)[]> }[];
    eventRequests.forEach((request, index) => {
      Object.entries(eventAnswers[index]!.eventsToEvaluate).forEach(([node, found]) => {
        expect(found, JSON.stringify({ ...request, node })).toEqual(eventsToEvaluate(model, node, request.event));
      });
    });
  }, SLOW);
});

describe('the synthetic matrix really covers the Instances view', () => {
  it('has a form in several events, repeating instruments and both arms', () => {
    const parsed = syntheticProject();
    const model = buildModel(parsed);
    const view = buildView(model, optionsOf(baseFilter({ level: 'form', instances: true, groupBy: 'arm' })));
    expect(view.instances).toBe(true);
    expect(view.nodes.some((node) => node.id === 'f1@baseline_arm_1')).toBe(true);
    expect((view.instEdges ?? []).some((edge) => edge.crossArm)).toBe(true);
    expect(view.edges.some((edge) => edge.mismatch)).toBe(true);
  });
});
