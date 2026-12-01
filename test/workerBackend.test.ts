/// <reference types="node" />
/**
 * The worker backend (Python in the Pyodide worker, `createWorkerProjectService`) against the in-process TypeScript service, method by method,
 * over the sample project and a synthetic one (several arms, a form in three events, repeating instruments, display logic per event,
 * calculation chains, undefined references, alerts). Under Node the worker's protocol runs in-process (`pythonConnection`), the same loopback
 * test/pythonEngine.test.ts uses, so what is compared is the real request path: JSON in, Python, JSON out, the adapters.
 *
 * Differences that are accepted, and normalised below (nothing else is):
 *  - Python's edge rows (`node`, `link`) carry the stable `id` the table uses; TypeScript's `Edge` has none.
 *  - TypeScript leaves its aggregation accumulators (`deps`, `typeDeps`, Sets) on aggregated view edges; they are not part of `ViewEdge`.
 *  - TypeScript throws for the whole-form neighbours of a form id or an instance id (one the catalogue does not hold), which the in-process service
 *    turns into an empty list; Python answers them, as the plan asks of `node`. Only that those lists exist is checked.
 *  - The conditions the What if tab shows that Python's evaluation does not judge itself (a field of a form the event does not use) are judged by
 *    the TypeScript evaluator in the in-process service and by Python in the worker; only that they split into the same parts is compared.
 *  - A project that is not XML at all is refused with each parser's own message; only the refusal is compared.
 */
import { beforeAll, describe, expect, it, vi } from 'vitest';
import sampleRaw from '../public/sample/sample.xml?raw';
import { createInProcessProjectService } from '../src/lib/projectService';
import type { Catalogue, EvaluateContext, ProjectService } from '../src/lib/projectService';
import { createPythonVisibility } from '../src/lib/pythonEngine';
import { createWorkerProjectService } from '../src/lib/workerProjectService';
import { ANY_EVENT } from '../src/lib/whatIf';
import * as parser from '../src/lib/parser';
import * as graph from '../src/lib/graph';
import type { NodeFilter, ParsedODM, ViewRequest } from '../src/lib/types';
import { ALL_TYPES, baseFilter, filterMatrix, odmFromParsed, optionsOf, plain, pools, syntheticProject } from './parityFixtures';
import type { FilterJson } from './parityFixtures';

// What the TypeScript parser and model builder are asked, so a test can say the worker backend asked neither.
vi.mock('../src/lib/parser', async (importOriginal) => {
  const original = await importOriginal<typeof import('../src/lib/parser')>();
  return { ...original, parseODM: vi.fn(original.parseODM) };
});
vi.mock('../src/lib/graph', async (importOriginal) => {
  const original = await importOriginal<typeof import('../src/lib/graph')>();
  return { ...original, buildModelBase: vi.fn(original.buildModelBase), buildView: vi.fn(original.buildView), analyse: vi.fn(original.analyse) };
});

const SLOW = 300_000;
const sampleXml: string = sampleRaw;
const syntheticParsed = syntheticProject();
const syntheticXml = odmFromParsed(syntheticParsed);

/** Both sides as JSON, so an undefined property is absent on either side and Sets (accumulators) are gone. */
const asJson = (value: unknown): unknown => JSON.parse(JSON.stringify(value, (_key, item: unknown) => (item instanceof Set ? undefined : item)));

/** Python's edge rows carry a stable `id`; a TypeScript `Edge` has none (accepted difference). */
function withoutEdgeIds(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(withoutEdgeIds);
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    const isEdge = 'from' in record && 'to' in record && 'type' in record && 'expr' in record;
    return Object.fromEntries(Object.entries(record).filter(([key]) => !(isEdge && key === 'id')).map(([key, item]) => [key, withoutEdgeIds(item)]));
  }
  return value;
}

const catalogueAsJson = (catalogue: Catalogue): unknown => asJson({
  parsed: catalogue.parsed,
  byVar: [...catalogue.byVar.entries()],
  ghosts: [...catalogue.ghosts.entries()],
  formNodes: [...catalogue.formNodes.entries()],
  logicNodes: [...catalogue.logicNodes.entries()],
  formsById: [...catalogue.formsById.entries()],
  counts: catalogue.counts,
  flags: [...catalogue.flags.entries()],
  smartNames: catalogue.smartNames,
});

const subjects: [string, string][] = [['the sample project', sampleXml], ['a synthetic project', syntheticXml]];

describe.each(subjects)('the worker backend answers as the in-process service does on %s', (_name, xml) => {
  const reference = createInProcessProjectService();
  const worker = createWorkerProjectService();
  let referenceCatalogue: Catalogue;
  let workerCatalogue: Catalogue;
  let parsed: ParsedODM;
  let pool: ReturnType<typeof pools>;
  let model: ReturnType<typeof graph.buildModelBase>;

  beforeAll(async () => {
    referenceCatalogue = await reference.load(xml);
    workerCatalogue = await worker.load(xml);
    parsed = referenceCatalogue.parsed;
    model = graph.buildModelBase(parsed);
    pool = pools(model);
  }, SLOW);

  const same = async <Reply,>(ask: (service: ProjectService) => Promise<Reply>, label: string, normalise: (value: unknown) => unknown = asJson): Promise<Reply> => {
    const [expected, actual] = [await ask(reference), await ask(worker)];
    expect(normalise(actual), label).toEqual(normalise(expected));
    return actual;
  };

  it('loads the same catalogue: every node kind, the parsed project, counts, flags and smart names', () => {
    expect(catalogueAsJson(workerCatalogue)).toEqual(catalogueAsJson(referenceCatalogue));
    expect(workerCatalogue.byVar.size).toBeGreaterThan(3);
  });

  it('builds the same view for a matrix of filters, and an empty one for no forms', async () => {
    const filters = filterMatrix(model, 20260601, 60);
    let nonEmpty = 0;
    for (const filter of filters) {
      const request = { ...optionsOf(filter) } as ViewRequest;
      const view = await same((service) => service.view(request), JSON.stringify(filter), plain);
      if (view.nodes.length) nonEmpty++;
    }
    expect(nonEmpty).toBeGreaterThan(filters.length / 3);
    await same((service) => service.view({ ...optionsOf(baseFilter()), formsNone: true }), 'formsNone', plain);
  }, SLOW);

  it('gives the same analysis, once, whole', async () => {
    const summary = await same((service) => service.analysis(), 'analysis', (value) => asJson({
      ...(value as object),
      degree: [...(value as { degree: Map<string, unknown> }).degree.entries()].sort(),
      chainLength: [...(value as { chainLength: Map<string, unknown> }).chainLength.entries()].sort(),
    }));
    expect(summary.pending).toEqual({ degrees: false, structure: false, references: false });
    expect(await worker.analysis()).toBe(summary); // computed once, then kept
  }, SLOW);

  it('gives the same detail for every kind of node, under several filters', async () => {
    const filters: NodeFilter[] = [baseFilter(), baseFilter({ types: ['branching', 'logicsrc'], showMissing: true }), baseFilter({ level: 'form', instances: true })]
      .map((filter) => optionsOf(filter));
    const ids = [...pool.fields.slice(0, 40), ...pool.forms, ...pool.events, ...pool.instances.slice(0, 6), ...model.ghosts.keys(), ...model.formNodes.keys(), ...model.logicNodes.keys(), 'nothing_here'];
    for (const filter of filters) for (const id of ids) {
      const [expected, actual] = [await reference.node(id, filter), await worker.node(id, filter)];
      // TypeScript throws, and the in-process service answers nothing, for the neighbours of an id the catalogue does not hold (a form, an instance)
      // in the whole-form directions; Python answers them (docs/python-first-plan.md: `node` accepts instance ids). Those lists are only checked to exist.
      (['up', 'down', 'fup', 'fdown'] as const).forEach((direction) => {
        try { graph.neighbors(model, filter, id, direction); } catch {
          expect(Array.isArray(actual.neighbors[direction]), id + direction).toBe(true);
          expected.neighbors[direction] = actual.neighbors[direction];
        }
      });
      expect(withoutEdgeIds(asJson(actual)), id + ' ' + [...filter.types].join()).toEqual(withoutEdgeIds(asJson(expected)));
    }
  }, SLOW);

  it('gives the same form-to-form link for every pair of forms', async () => {
    const forms = [...pool.forms, '(unknown)'];
    const filters = [baseFilter(), baseFilter({ types: ['branching'], showMissing: true })].map((filter) => optionsOf(filter));
    let linked = 0;
    for (const filter of filters) for (const from of forms) for (const to of forms) {
      const link = await same((service) => service.link(from, to, filter), from + '>' + to, (value) => withoutEdgeIds(asJson(value)));
      if (link.dependencyCount) linked++;
    }
    expect(linked).toBeGreaterThan(1);
  }, SLOW);

  it('gives the same table rows, totals and stable edge ids for a search', async () => {
    const queries = ['', '  ', 'branching', 'BRANCH', ' [a] ', pool.forms[0]!, 'xyzzy', '(unknown)', pool.fields[0]!, '= 1'];
    const filters = [baseFilter(), baseFilter({ types: ['branching', 'calc'], showMissing: true })].map((filter) => optionsOf(filter));
    let withRows = 0;
    for (const filter of filters) for (const query of queries) for (const limit of [3, 1000]) {
      const page = await same((service) => service.edges(query, filter, limit), query + '|' + limit);
      if (page.rows.length) withRows++;
    }
    expect(withRows).toBeGreaterThan(5);
  }, SLOW);

  it('writes the same CSV, for every edge and for chosen types', async () => {
    await same((service) => service.csv(), 'all', (value) => value);
    await same((service) => service.csv(['branching', 'logicsrc']), 'some', (value) => value);
    await same((service) => service.csv([]), 'none', (value) => value);
  });

  it('gives the same what-if structure for every node and every event', async () => {
    const ids = [...pool.fields, ...model.formNodes.keys(), ...model.ghosts.keys()];
    let chains = 0;
    for (const derive of [false, true]) for (const id of ids) {
      const structure = await same((service) => service.fieldStructure(id, derive, null), id + derive);
      if (structure.chain.length) chains++;
    }
    for (const event of pool.events) for (const id of ids.slice(0, 30)) await same((service) => service.fieldStructure(id, true, event), id + event);
    if (parsed.fields.some((item) => item.calc)) expect(chains).toBeGreaterThan(0);
  }, SLOW);

  it('evaluates the same: results, blank fields, derived values and the judged parts of every condition', async () => {
    const edges = model.edges.filter((edge) => !edge.missing);
    const inputs = [...new Set(edges.filter((edge) => edge.type === 'branching' || edge.type === 'calc' || edge.type === 'formlogic').map((edge) => edge.from))].slice(0, 12);
    const valuesOf = (digit: string): Record<string, string> => Object.fromEntries(inputs.map((variable, index) => [variable, index % 3 === 0 ? digit : String(index)]));
    const events = [null, ...pool.events.slice(0, 3)];
    const contexts: EvaluateContext[] = [];
    for (const event of events) {
      contexts.push(
        { values: {}, mode: 'form', event, derive: false, today: '2026-01-15', engine: 'python' },
        { values: { [ANY_EVENT]: valuesOf('1') }, mode: 'form', event, derive: true, today: '2026-01-15', engine: 'python' },
        { values: { [ANY_EVENT]: valuesOf('2') }, mode: 'survey', event, derive: false, today: '2026-01-15', engine: 'python' },
      );
    }
    const python = await createPythonVisibility(parsed);
    let decided = 0;
    for (const context of contexts) {
      // The conditions Python's evaluation judged itself must come out identical. The in-process service judges the others (a field of a form the
      // event does not use, ...) with the TypeScript evaluator, where the worker has Python judge them: only their split is compared.
      const own = new Set(Object.keys((await python.evaluateFull(context)).parts));
      const comparable = (value: unknown): unknown => {
        const reply = asJson(value) as { parts: Record<string, { result: boolean | null }[]> };
        Object.entries(reply.parts).forEach(([text, parts]) => { if (!own.has(text)) { parts.forEach((part) => { part.result = null; }); } });
        return reply;
      };
      const reply = await same((service) => service.evaluate(context), JSON.stringify(context), comparable);
      decided += Object.values(reply.results).filter((info) => info.state !== 'unknown').length;
      expect(Object.keys(reply.parts).length).toBeGreaterThan(0);
    }
    expect(decided).toBeGreaterThan(5);
  }, SLOW);

  it('judges the TypeScript engine of the What if tab in process, only when asked', async () => {
    vi.mocked(parser.parseODM).mockClear();
    const context: EvaluateContext = { values: { [ANY_EVENT]: {} }, mode: 'form', event: null, today: '2026-01-15', engine: 'typescript' };
    const reply = await worker.evaluate(context);
    expect(vi.mocked(parser.parseODM)).toHaveBeenCalledTimes(1);
    expect(asJson(reply)).toEqual(asJson(await reference.evaluate(context)));
    await worker.evaluate(context);
    expect(vi.mocked(parser.parseODM)).toHaveBeenCalledTimes(1); // built once for the loaded project, then kept
  }, SLOW);
});

describe('the worker backend on its own', () => {
  it('runs no TypeScript parser, model builder, view builder or analysis on the main thread', async () => {
    const service = createWorkerProjectService();
    const calls = [vi.mocked(parser.parseODM), vi.mocked(graph.buildModelBase), vi.mocked(graph.buildView), vi.mocked(graph.analyse)];
    calls.forEach((spy) => spy.mockClear());
    const catalogue = await service.load(sampleXml);
    const filter = { ...baseFilter(), types: ALL_TYPES } as FilterJson;
    await service.view({ ...optionsOf(filter) } as ViewRequest);
    await service.analysis();
    await service.node([...catalogue.byVar.keys()][0]!, optionsOf(filter));
    await service.edges('', optionsOf(filter), 10);
    await service.fieldStructure([...catalogue.byVar.keys()][0]!, true);
    await service.evaluate({ values: {}, mode: 'form', event: null, today: '2026-01-15', engine: 'python' });
    await service.csv();
    calls.forEach((spy) => expect(spy).not.toHaveBeenCalled());
  }, SLOW);

  it('reports the load as it goes, and the runtime status once', async () => {
    const statuses: string[] = [];
    const stages: string[] = [];
    const service = createWorkerProjectService({ onPythonStatus: (status) => statuses.push(status.kind) });
    await service.load(sampleXml, { onProgress: (stage) => stages.push(stage) });
    await service.load(sampleXml);
    expect(stages[0]).toBe('Starting Python…');
    expect(stages).toContain('Reading the project…');
    expect(stages).toContain('Building the dependency model…');
    expect(statuses[statuses.length - 1]).toBe('ready');
    expect(statuses.filter((kind) => kind === 'ready')).toHaveLength(1);
  }, SLOW);

  it('needs a loaded project, refuses what is not a project, and keeps the previous project when a load fails or is cancelled', async () => {
    const service = createWorkerProjectService();
    await expect(service.view({ ...optionsOf(baseFilter()) } as ViewRequest)).rejects.toThrow('No project loaded');
    const first = await service.load(sampleXml);
    await expect(service.load('not xml at all')).rejects.toThrow();
    const controller = new AbortController();
    controller.abort();
    await expect(service.load(sampleXml, { signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' });
    const midway = new AbortController();
    const cancelled = service.load(syntheticXml, { signal: midway.signal });
    midway.abort();
    await expect(cancelled).rejects.toMatchObject({ name: 'AbortError' });
    const view = await service.view({ ...optionsOf(baseFilter()) } as ViewRequest);
    expect(view.nodes.length).toBeGreaterThan(0);
    const second = await service.load(syntheticXml);
    expect(second.parsed.projectName).not.toBe(first.parsed.projectName);
    expect((await service.analysis()).pending.degrees).toBe(false);
  }, SLOW);

  it('answers an evaluation about the project it was asked of even while another loads', async () => {
    const service = createWorkerProjectService();
    await service.load(sampleXml);
    const evaluation = service.evaluate({ values: {}, mode: 'form', event: null, today: '2026-01-15', engine: 'python' });
    const reload = service.load(syntheticXml);
    const reply = await evaluation;
    await reload;
    expect(Object.keys(reply.results)).toContain('record_id');
  }, SLOW);
});
