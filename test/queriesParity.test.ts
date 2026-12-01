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
import type { Edge, Field, Model, NeighborDir, ParsedODM, ViewOptions } from '../src/lib/types';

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

// ---------- filters ----------

const ALL_TYPES = ['branching', 'calc', 'piping', 'embedding', 'actiontag', 'formlogic', 'logicsrc'];

interface FilterJson {
  level: string; eventSet: string[] | null; types: string[]; forms: string[] | null; crossOnly: boolean; instOnly: boolean;
  instances: boolean; expanded: string[] | null; expandedEvents: string[] | null; explore: { level: string; inst: boolean; set: string[] } | null;
  pair: { from: string; to: string } | null; focus: string; focusDir: string; focusDepth: number; showMissing: boolean;
  hideIsolated: boolean; hideIsolatedNodes: boolean; group: boolean; groupBy: string;
}

const baseFilter = (over: Partial<FilterJson> = {}): FilterJson => ({
  level: 'field', eventSet: null, types: ALL_TYPES, forms: null, crossOnly: false, instOnly: false, instances: false, expanded: null,
  expandedEvents: null, explore: null, pair: null, focus: '', focusDir: 'both', focusDepth: 50, showMissing: false, hideIsolated: false,
  hideIsolatedNodes: false, group: false, groupBy: 'none', ...over,
});

const optionsOf = (filter: FilterJson): ViewOptions => ({
  level: filter.level as ViewOptions['level'],
  eventSet: filter.eventSet ? new Set(filter.eventSet) : null,
  types: new Set(filter.types) as ViewOptions['types'],
  forms: filter.forms ? new Set(filter.forms) : null,
  formsNone: false,
  crossOnly: filter.crossOnly,
  instOnly: filter.instOnly,
  instances: filter.instances,
  expanded: filter.expanded ? new Set(filter.expanded) : null,
  expandedEvents: filter.expandedEvents ? new Set(filter.expandedEvents) : null,
  explore: filter.explore ? { level: filter.explore.level as ViewOptions['level'], inst: filter.explore.inst, set: new Set(filter.explore.set) } : null,
  pair: filter.pair,
  focus: filter.focus,
  focusDir: filter.focusDir as ViewOptions['focusDir'],
  focusDepth: filter.focusDepth,
  showMissing: filter.showMissing,
  hideIsolated: filter.hideIsolated,
  hideIsolatedNodes: filter.hideIsolatedNodes,
  dir: 'LR',
  labelMode: 'var',
  group: filter.group,
  groupBy: filter.groupBy as ViewOptions['groupBy'],
  edgeLabels: false,
  lineWidths: false,
});

/** A view as JSON, minus the accumulators TypeScript leaves on aggregated edges (`deps`, `typeDeps`: Sets, which are not part of `ViewEdge`). */
function plain(value: unknown): unknown {
  return JSON.parse(JSON.stringify(value, (key, item) => (key === 'deps' || key === 'typeDeps' ? undefined : item)));
}

/** A small seeded generator, so the matrix is the same on every run. */
function random(seed: number): () => number {
  let state = seed;
  return function next(): number {
    state = (state * 1664525 + 1013904223) % 4294967296;
    return state / 4294967296;
  };
}

/** Ids a filter may name: fields (with and without edges), forms, events, instance nodes and one that is not in the project. */
function pools(model: Model): { fields: string[]; forms: string[]; events: string[]; instances: string[]; nodes: string[] } {
  const parsed = model.parsed;
  const linked = [...new Set(model.edges.flatMap((edge) => [edge.from, edge.to]))];
  const fields = [...new Set([...linked, ...parsed.fields.map((field) => field.variable)])];
  const forms = parsed.forms.map((form) => form.id);
  const events = (parsed.events || []).map((event) => event.id);
  const instances = (parsed.events || []).flatMap((event) => event.forms.map((form) => form + '@' + event.id));
  return { fields, forms, events, instances, nodes: [...fields, ...forms, ...events, ...instances, 'form:' + forms[0]] };
}

function filterMatrix(model: Model, seed: number, count: number): FilterJson[] {
  const next = random(seed);
  const pick = <T>(items: T[]): T => items[Math.floor(next() * items.length)]!;
  const subset = <T>(items: T[], most: number): T[] => {
    const size = 1 + Math.floor(next() * Math.min(most, items.length));
    return [...items].sort(() => next() - 0.5).slice(0, size);
  };
  const flip = (odds = 0.5): boolean => next() < odds;
  const pool = pools(model);
  const typeSets = [ALL_TYPES, ['branching'], ['branching', 'calc', 'actiontag'], ['formlogic', 'logicsrc', 'piping'], ['embedding', 'piping', 'branching'], []];
  const filters: FilterJson[] = [];
  for (const level of ['field', 'form', 'event']) filters.push(baseFilter({ level }), baseFilter({ level, showMissing: true, hideIsolated: true, hideIsolatedNodes: true }));
  for (let index = 0; index < count; index++) {
    const level = pick(['field', 'form', 'event']);
    const filter = baseFilter({
      level,
      types: pick(typeSets),
      showMissing: flip(0.4),
      crossOnly: flip(0.15),
      instOnly: flip(0.1),
      hideIsolated: flip(),
      hideIsolatedNodes: flip(),
      group: flip(),
      groupBy: pick(['none', 'form', 'event', 'arm']),
      instances: level === 'form' && flip(0.6),
      eventSet: flip(0.25) ? subset(pool.events, 3) : null,
      forms: flip(0.3) ? subset(pool.forms, 3) : null,
    });
    if (flip(0.35)) {
      filter.focus = pick([...pool.fields, ...pool.forms, ...pool.events, 'nothing_here']);
      filter.focusDir = pick(['both', 'up', 'down']);
      filter.focusDepth = pick([1, 2, 3, 50]);
    }
    if (flip(0.3)) {
      const candidates = level === 'event' ? pool.events : filter.instances ? pool.instances : pool.forms;
      filter.expanded = subset([...candidates, ...pool.forms], 3);
    }
    if (level === 'event' && flip(0.5)) filter.expandedEvents = subset(pool.events, 3);
    if (flip(0.25)) {
      const inst = filter.instances && flip(0.8);
      const members = inst ? pool.instances : level === 'form' ? pool.forms : level === 'field' ? pool.fields : pool.events;
      filter.explore = { level: flip(0.85) ? level : pick(['field', 'form']), inst, set: flip(0.1) ? [] : subset(members, 6) };
    }
    if (level === 'field' && flip(0.2) && pool.forms.length > 1) filter.pair = { from: pick(pool.forms), to: pick(pool.forms) };
    filters.push(filter);
  }
  return filters;
}

// ---------- projects ----------

const field = (variable: string, form: string, over: Partial<Field> = {}): Field => ({
  variable, oid: variable, type: 'text', label: '', section: '', note: '', branching: '', calc: '', annotation: '',
  required: false, choices: [], form, ...over,
});

function project(parsed: Omit<ParsedODM, 'forms'> & { forms: { id: string; label: string; repeating: boolean }[] }): ParsedODM {
  return { ...parsed, forms: parsed.forms.map((form) => ({ ...form, fields: parsed.fields.filter((item) => item.form === form.id).map((item) => item.variable) })) };
}

const eventOf = (id: string, arm: string, forms: string[], repeating = false): ParsedODM['events'][number] =>
  ({ id, label: id.replace(/_/g, ' '), arm, armName: arm === '1' ? 'Arm 1' : '', repeating, forms });

/** Three arms of events, a form in three of them, repeating instruments, per-event display logic, calculation chains and undefined references. */
function syntheticProject(): ParsedODM {
  return project({
    projectName: 'synthetic', redcapVersion: '',
    forms: [
      { id: 'f1', label: 'Form one', repeating: false },
      { id: 'f2', label: 'Form two', repeating: true },
      { id: 'f3', label: 'Form three', repeating: false },
      { id: 'f4', label: 'Form four', repeating: false },
    ],
    fields: [
      field('a', 'f1', { label: 'Piped [b] and {c}', note: 'Note [event-name]' }),
      field('b', 'f1', { branching: '[a] = 1 and [ghost_one] = 2' }),
      field('c', 'f1', { calc: '[b] + [d] + [c]' }),
      field('d', 'f1', { branching: '[c] = 1', type: 'radio', choices: [{ code: '1', label: 'Other {e}' }, { code: '2', label: 'Missing {nowhere}' }] }),
      field('e', 'f2', { branching: '[visit_arm_1][a] = 1 and [b] = 2 and [visit_arm_2][c]', annotation: "@DEFAULT='[a]' @HIDDEN" }),
      field('g', 'f2', { branching: '[baseline_arm_1][a][2] = 1 and [d(1)] = 1 and [previous-instance] = 3' }),
      field('h', 'f2', { branching: '[h] = 1', label: '[h]' }),
      field('i', 'f3', { branching: "[current-instance] = 1 and [event-name] = 'x' and [a]", calc: '[previous-event-name] + [next-instance]' }),
      field('j', 'f1', { branching: '[a][current-instance] = 1' }),
      field('k', 'f3', { branching: '[a] \n[b] and [visit_arm_2][e] = 4 and [next-instance]' }),
      field('l', 'f3', { annotation: '@IF([f1_complete]=2, @HIDDEN, @READONLY)', branching: '[f2_complete] = 2' }),
      field('lonely', 'f3'),
      field('feeds_alert', 'f3'),
      field('p', 'f4', { calc: '[a] * 2' }),
      field('q', 'f4', { calc: '[p] + [a]' }),
      field('r', 'f4', { branching: '[q] > 3' }),
      field('s', 'f4', { annotation: "@DEFAULT='[r]'", branching: '[a] = 1' }),
      field('t', 'f4', { branching: '[s] = 1 and [p] = 1' }),
      field('u', 'f4', { calc: '[u2] + 1' }),
      field('u2', 'f4', { calc: '[u] + 1', branching: '[a] = 2' }),
      field('w', 'f4', { branching: '[u] = 1 and [c] = 2' }),
      field('x', 'f2', { branching: '[b] = 1' }),
      field('x', 'f2', { branching: '[a] = 1' }), // a repeated variable: the later definition wins in byVar, both are scanned
    ],
    formLogic: [
      { logic: '[a] = 1', forms: ['f2'], formEvents: [{ event: 'visit_arm_1', form: 'f2' }] },
      { logic: '[a] = 1', forms: ['f2'], formEvents: [{ event: 'baseline_arm_1', form: 'f2' }] },
      { logic: '[b] = 1', forms: ['f1', 'unknown_form'], formEvents: [] },
      { logic: '[b] = 1', forms: ['f1'], formEvents: [{ event: 'baseline_arm_1', form: 'f1' }] },
      { logic: '[visit_arm_2][a] = 1 and [ghost_two] = 3 and [event-label] = 1', forms: ['f3'] },
      { logic: '[p] = 1', forms: ['f4'], formEvents: [{ event: 'visit_arm_2', form: 'f4' }] },
    ],
    logicSources: [
      { id: '1', kind: 'alert', label: 'Alert 1', logic: '[feeds_alert] = 1 and [ghost_three] = 2 and [visit_arm_1][a] = 1', refs: [] },
      { id: '2', kind: 'queue', label: 'Queue', logic: '[ghost_three] = 1', refs: [] },
      { id: '3', kind: 'alert', label: '', logic: '[a] = 1 and [d] = 2', refs: [] },
    ],
    events: [
      eventOf('baseline_arm_1', '1', ['f1', 'f2', 'f3']),
      eventOf('visit_arm_1', '1', ['f1', 'f2', 'f3', 'f4'], true),
      eventOf('followup_arm_1', '1', ['f1', 'f3']),
      eventOf('baseline_arm_2', '2', ['f1', 'f4']),
      eventOf('visit_arm_2', '2', ['f1', 'f2', 'f4']),
      eventOf('empty_arm_2', '2', []),
    ],
    arms: [{ num: '1', name: 'Arm 1' }, { num: '2', name: '' }],
    repeatingInstruments: [{ form: 'f2', event: 'visit_arm_1', label: '' }, { form: 'f4', event: 'visit_arm_2', label: '' }],
  });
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
        id: position.get(edge), ...edge,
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
