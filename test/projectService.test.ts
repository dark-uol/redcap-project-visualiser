/* The in-process project service: catalogue, lazy analysis, view, and the detail panel's node and link answers (plain node, no store). */
import sampleRaw from '../public/sample/sample.xml?raw';
import { beforeAll, describe, expect, it } from 'vitest';
import { analyse, buildModelBase, buildView, neighbors } from '../src/lib/graph';
import { toCsv } from '../src/lib/exporters';
import { groupIdFor } from '../src/lib/selection';
import { filterEdges } from '../src/lib/tableFilters';
import { evaluationResults, explainedParts, derivedValue, calculationChainOf, controllersOf, dependentsOf, evaluateVisibility, eventsForField, eventsToEvaluate } from '../src/lib/whatIf';
import { createInProcessProjectService, pendingAnalysis } from '../src/lib/projectService';
import type { Catalogue, ProjectService } from '../src/lib/projectService';
import { parseODM } from '../src/lib/parser';
import { TYPE_KEYS } from '../src/store/common';
import type { NodeFilter, ViewRequest } from '../src/lib/types';

const sampleXml: string = sampleRaw;
const allTypes = new Set(TYPE_KEYS);

const nodeFilter = (overrides: Partial<NodeFilter> = {}): NodeFilter => ({
  level: 'field', instances: false, eventSet: null, types: allTypes, showMissing: true, crossOnly: false, instOnly: false, ...overrides,
});

const viewRequest = (overrides: Partial<ViewRequest> = {}): ViewRequest => ({
  ...nodeFilter(), forms: null, formsNone: false, expanded: null, expandedEvents: null, explore: null, pair: null,
  focus: '', focusDir: 'both', focusDepth: 3, hideIsolated: true, hideIsolatedNodes: true, group: true, groupBy: 'form', ...overrides,
});

let service: ProjectService;
let catalogue: Catalogue;
const reference = buildModelBase(parseODM(sampleXml));

beforeAll(async () => {
  service = createInProcessProjectService();
  catalogue = await service.load(sampleXml, { name: 'sample' });
});

describe('load', () => {
  it('answers with the catalogue: every node kind, forms, events, parsed project and counts', () => {
    expect(catalogue.parsed.fields.length).toBe(reference.parsed.fields.length);
    expect([...catalogue.byVar.keys()]).toEqual([...reference.byVar.keys()]);
    expect([...catalogue.ghosts.keys()]).toEqual([...reference.ghosts.keys()]);
    expect([...catalogue.formNodes.keys()]).toEqual([...reference.formNodes.keys()]);
    expect([...catalogue.logicNodes.keys()]).toEqual([...reference.logicNodes.keys()]);
    expect(catalogue.formsById.size).toBe(reference.parsed.forms.length);
    expect(catalogue.parsed.events).toEqual(reference.parsed.events);
    expect(catalogue.counts).toEqual({ fields: reference.parsed.fields.length, dependencies: reference.edges.length });
  });

  it('flags the fields that carry branching or a calculation', () => {
    const calculated = catalogue.parsed.fields.find((field) => field.calc);
    const branched = catalogue.parsed.fields.find((field) => field.branching);
    expect(calculated && catalogue.flags.get(calculated.variable)?.calc).toBe(true);
    expect(branched && catalogue.flags.get(branched.variable)?.branching).toBe(true);
    expect(catalogue.flags.size).toBe(catalogue.parsed.fields.length);
  });

  it('carries no edges', () => {
    expect(Object.keys(catalogue)).not.toContain('edges');
    expect(Object.keys(catalogue)).not.toContain('smartDeps');
  });

  it('rejects invalid XML and an aborted load, and leaves the loaded project answerable', async () => {
    const other = createInProcessProjectService();
    await other.load(sampleXml);
    await expect(other.load('<not xml')).rejects.toThrow();
    const controller = new AbortController();
    const aborted = other.load(sampleXml, { signal: controller.signal });
    controller.abort();
    await expect(aborted).rejects.toMatchObject({ name: 'AbortError' });
    expect((await other.analysis()).pending.degrees).toBe(false); // still the first project
  });

  it('refuses requests before anything is loaded', async () => {
    await expect(createInProcessProjectService().view(viewRequest())).rejects.toThrow('No project loaded');
  });
});

describe('view', () => {
  it('equals buildView of the same options', async () => {
    const request = viewRequest();
    const view = await service.view(request);
    expect(view).toEqual(buildView(reference, { ...request, dir: 'LR', labelMode: 'var', edgeLabels: false, lineWidths: false }));
  });

  it('is empty when no form is shown', async () => {
    expect(await service.view(viewRequest({ level: 'form', formsNone: true }))).toEqual({ level: 'form', nodes: [], edges: [], groups: [] });
  });

  it('groups differently for a different groupBy', async () => {
    const byForm = await service.view(viewRequest({ groupBy: 'form' }));
    const none = await service.view(viewRequest({ group: false, groupBy: 'none' }));
    expect(byForm.groups.length).toBeGreaterThan(0);
    expect(none.groups).toEqual([]);
  });
});

describe('analysis', () => {
  it('is computed once, matches analyse(), and carries edge triples without logic text', async () => {
    const summary = await service.analysis();
    expect(await service.analysis()).toBe(summary);
    const expected = analyse(reference);
    expect(summary.pending).toEqual({ degrees: false, structure: false, references: false });
    expect(summary.cycles).toEqual(expected.cycles);
    expect(summary.maxChain).toBe(expected.maxChain);
    expect(summary.longestChain).toEqual(expected.longestChain);
    expect(summary.hubs).toEqual(expected.hubs);
    expect(summary.isolated).toEqual(expected.isolated);
    expect(summary.degree).toEqual(expected.degree);
    expect(summary.chainLength).toEqual(expected.chainLength);
    expect(summary.crossFormCount).toBe(expected.crossForm.length);
    expect(summary.missing).toEqual(expected.missing.map(({ from, to, type }) => ({ from, to, type })));
    summary.missing.concat(summary.forward).forEach((edge) => expect(Object.keys(edge).sort()).toEqual(['from', 'to', 'type']));
    expect(summary.selfRefs).toEqual(reference.selfRefs.map(({ field, type }) => ({ field, type })));
  });

  it('starts every part pending', () => {
    expect(pendingAnalysis().pending).toEqual({ degrees: true, structure: true, references: true });
  });

  it('is recomputed for a newly loaded project', async () => {
    const other = createInProcessProjectService();
    await other.load(sampleXml);
    const first = await other.analysis();
    await other.load(sampleXml);
    expect(await other.analysis()).not.toBe(first);
  });
});

describe('node', () => {
  const fieldWithBoth = (): string => {
    const found = reference.parsed.fields.find((field) => reference.edges.some((edge) => edge.to === field.variable) && reference.edges.some((edge) => edge.from === field.variable));
    if (!found) throw new Error('the sample has no field with edges both ways');
    return found.variable;
  };

  it('lists a node\'s unfiltered edges with their logic text', async () => {
    const id = fieldWithBoth();
    const detail = await service.node(id, nodeFilter({ types: new Set(['calc']), showMissing: false }));
    expect(detail.incoming).toEqual(reference.edges.filter((edge) => edge.to === id));
    expect(detail.outgoing).toEqual(reference.edges.filter((edge) => edge.from === id));
    expect(detail.incoming.every((edge) => typeof edge.expr === 'string')).toBe(true);
  });

  it('does not depend on the analysis having been computed', async () => {
    const fresh = createInProcessProjectService();
    await fresh.load(sampleXml);
    const detail = await fresh.node(fieldWithBoth(), nodeFilter());
    expect(detail.incoming.length + detail.outgoing.length).toBeGreaterThan(0);
  });

  it('gives a form its linked fields (filtered) and its cross-form edges (unfiltered)', async () => {
    const form = reference.parsed.forms.find((candidate) => reference.edges.some((edge) => reference.byVar.get(edge.to)?.form === candidate.id));
    expect(form).toBeDefined();
    const all = await service.node(form!.id, nodeFilter());
    const none = await service.node(form!.id, nodeFilter({ types: new Set() }));
    expect(all.linkedFields.length).toBeGreaterThan(0);
    expect(none.linkedFields).toEqual([]);
    expect(none.crossFormEdges).toEqual(all.crossFormEdges);
  });

  it('gives an event the edges read from it', async () => {
    const event = reference.parsed.events[0]!;
    const detail = await service.node(event.id, nodeFilter({ level: 'event' }));
    expect(detail.eventEdges.readFromEvent).toEqual(reference.edges.filter((edge) => (edge.events || []).includes(event.id)));
  });

  it('gives neighbour ids in the four directions, and none for an id it does not know', async () => {
    const id = fieldWithBoth();
    const detail = await service.node(id, nodeFilter());
    expect(detail.neighbors.up.length).toBeGreaterThan(0);
    expect(detail.neighbors.down.length).toBeGreaterThan(0);
    expect(Object.keys(detail.neighbors).sort()).toEqual(['down', 'fdown', 'fup', 'up']);
    const unknown = await service.node('nothing-here', nodeFilter());
    expect(unknown.neighbors).toEqual({ up: [], down: [], fup: [], fdown: [] });
    expect(unknown.incoming).toEqual([]);
  });

  /** `neighbors()`, with [] for a direction that does not apply to the id (it throws on an instance id for the whole-form directions). */
  const neighboursOrNone = (filter: NodeFilter, id: string, direction: 'up' | 'down' | 'fup' | 'fdown'): string[] => {
    try { return neighbors(reference, filter, id, direction); } catch { return []; }
  };

  it('gives the neighbours of an instance id and of a form box id, as neighbors() does', async () => {
    const instances = nodeFilter({ level: 'form', instances: true });
    const instanceView = buildView(reference, { ...viewRequest({ level: 'form', instances: true, group: false }), dir: 'LR', labelMode: 'var', edgeLabels: false, lineWidths: false });
    const instanceIds = instanceView.nodes.map((node) => node.id).filter((id) => id.includes('@'));
    expect(instanceIds.length).toBeGreaterThan(0);
    const withNeighbours = instanceIds.filter((id) => neighbors(reference, instances, id, 'up').length + neighbors(reference, instances, id, 'down').length > 0);
    expect(withNeighbours.length).toBeGreaterThan(0);
    for (const id of instanceIds) {
      const detail = await service.node(id, instances);
      (['up', 'down', 'fup', 'fdown'] as const).forEach((direction) => expect(detail.neighbors[direction]).toEqual(neighboursOrNone(instances, id, direction)));
    }
    const field = nodeFilter();
    const formWithLinks = reference.parsed.forms.find((form) => neighbors(reference, field, groupIdFor(form.id), 'fup').length + neighbors(reference, field, groupIdFor(form.id), 'fdown').length > 0);
    expect(formWithLinks).toBeDefined();
    const group = groupIdFor(formWithLinks!.id);
    const detail = await service.node(group, field);
    expect(detail.neighbors.fup.length + detail.neighbors.fdown.length).toBeGreaterThan(0);
    expect(detail.neighbors.fup).toEqual(neighbors(reference, field, group, 'fup'));
    expect(detail.neighbors.fdown).toEqual(neighbors(reference, field, group, 'fdown'));
  });
});

describe('link', () => {
  it('answers formLink for a pair of forms', async () => {
    const edge = reference.edges.find((candidate) => reference.byVar.get(candidate.from)?.form !== reference.byVar.get(candidate.to)?.form && reference.byVar.has(candidate.from) && reference.byVar.has(candidate.to));
    expect(edge).toBeDefined();
    const from = reference.byVar.get(edge!.from)!.form, to = reference.byVar.get(edge!.to)!.form;
    const link = await service.link(from, to, nodeFilter());
    expect(link.dependencyCount).toBeGreaterThan(0);
    expect(link.dependents.length).toBeGreaterThan(0);
    expect((await service.link(from, to, nodeFilter({ types: new Set() }))).dependencyCount).toBe(0);
  });
});

describe('edges', () => {
  it('answers the first rows and the total, with stable numeric ids and the forms of both ends', async () => {
    const page = await service.edges('', nodeFilter(), 5);
    expect(page.total).toBe(filterEdges(reference, nodeFilter(), '').length);
    expect(page.rows).toHaveLength(Math.min(5, page.total));
    page.rows.forEach((row) => {
      const edge = reference.edges[row.id]!;
      expect([row.from, row.to, row.type, row.expr]).toEqual([edge.from, edge.to, edge.type, edge.expr]);
    });
    expect(page.rows.map((row) => row.id)).toEqual(filterEdges(reference, nodeFilter(), '').slice(0, 5).map((edge) => reference.edges.indexOf(edge)));
    const again = await service.edges('', nodeFilter(), 5);
    expect(again.rows.map((row) => row.id)).toEqual(page.rows.map((row) => row.id));
  });

  it('matches the query over both ends, their forms, the type and the expression, and honours the filter', async () => {
    for (const query of ['age', '  CALC ', 'demographics', 'zzzz-no-such-text']) {
      const expected = filterEdges(reference, nodeFilter(), query);
      const page = await service.edges(query, nodeFilter(), 1000);
      expect(page.total).toBe(expected.length);
      expect(page.rows.map((row) => row.id)).toEqual(expected.map((edge) => reference.edges.indexOf(edge)));
    }
    const calcOnly = await service.edges('', nodeFilter({ types: new Set(['calc']) }), 1000);
    expect(calcOnly.rows.every((row) => row.type === 'calc')).toBe(true);
    expect((await service.edges('', nodeFilter({ showMissing: false }), 1000)).rows.some((row) => row.missing)).toBe(false);
  });
});

describe('csv', () => {
  it('is toCsv of every edge, or of the edges of the given types', async () => {
    expect(await service.csv()).toBe(toCsv(reference, reference.edges));
    expect(await service.csv(['calc'])).toBe(toCsv(reference, reference.edges.filter((edge) => edge.type === 'calc')));
  });
});

describe('fieldStructure', () => {
  it('answers what the What if tab reads, as the pure functions do', async () => {
    for (const field of reference.parsed.fields.slice(0, 40)) {
      for (const derive of [false, true]) {
        const structure = await service.fieldStructure(field.variable, derive);
        expect(structure.affects).toEqual(dependentsOf(reference, field.variable, derive));
        expect(structure.controllers).toEqual(controllersOf(reference, field.variable));
        expect(structure.calculationControllers).toEqual(controllersOf(reference, field.variable, true));
        expect(structure.chain).toEqual(calculationChainOf(reference, field.variable));
        expect(structure.events).toEqual(eventsForField(reference, field.variable));
        const event = reference.parsed.events[1]?.id ?? null;
        const viewed = await service.fieldStructure(field.variable, derive, event);
        Object.entries(viewed.eventsToEvaluate).forEach(([node, events]) => expect(events).toEqual(eventsToEvaluate(reference, node, event)));
      }
    }
  });
});

describe('evaluate', () => {
  const values = { '': { age: '30', sex: '2' } };
  const context = (over: object = {}) => ({ values, mode: 'form' as const, event: null, derive: true, engine: 'typescript' as const, ...over });

  it('answers results, blank fields, derived values and the judged parts of every condition, as plain data', async () => {
    const reply = await service.evaluate(context());
    const expected = evaluateVisibility(reference, { values, mode: 'form', event: null, derive: true });
    expect(reply.results).toEqual(Object.fromEntries(expected));
    expect(JSON.parse(JSON.stringify(reply))).toEqual(reply);
    const branching = reference.parsed.fields.find((field) => field.branching.trim())!.branching.trim();
    expect(reply.parts[branching]!.map((part) => part.text).join(' ')).toContain(branching.split(' ')[0]);
    reply.parts[branching]!.forEach((part) => expect([true, false, null]).toContain(part.result));
  });

  it('judges the display rules of the viewed event, so the table can colour them', async () => {
    const event = reference.parsed.events[0]!.id;
    const reply = await service.evaluate(context({ event }));
    const rules = [...reference.formNodes.values()].flatMap((node) => node.logic.filter((_rule, index) => (node.logicEvents[index] ?? []).length === 0 || node.logicEvents[index]!.includes(event)));
    expect(rules.length).toBeGreaterThan(0);
    rules.forEach((rule) => expect(reply.parts[rule]).toBeDefined());
  });
});

describe('evaluate with the Python engine', () => {
  it('answers the same shape, with the status reported, and parts for the texts Python judged or the TypeScript evaluator fills in', async () => {
    const statuses: string[] = [];
    const python = createInProcessProjectService({ onPythonStatus: (status) => statuses.push(status.kind) });
    await python.load(sampleXml);
    const context = { values: { '': { age: '30', sex: '2' } }, mode: 'form' as const, event: null, derive: true };
    const reply = await python.evaluate({ ...context, engine: 'python' });
    expect(statuses).toEqual(['loading', 'ready']);
    const typescript = await service.evaluate({ ...context, engine: 'typescript' });
    expect(Object.fromEntries(Object.entries(reply.results).map(([key, info]) => [key, info.state]))).toEqual(
      Object.fromEntries(Object.entries(typescript.results).map(([key, info]) => [key, info.state])));
    expect(Object.keys(reply.parts).sort()).toEqual(Object.keys(typescript.parts).sort());
    const results = evaluationResults(reply);
    Object.keys(reply.parts).forEach((text) => expect(explainedParts(results, text).map((part) => part.text)).toEqual(reply.parts[text]!.map((part) => part.text)));
    expect(derivedValue(results, 'bmi')).toBe(derivedValue(evaluationResults(typescript), 'bmi'));
  }, 120_000);
});
