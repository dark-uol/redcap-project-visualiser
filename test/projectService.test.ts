/* The in-process project service: catalogue, lazy analysis, view, and the detail panel's node and link answers (plain node, no store). */
import sampleRaw from '../public/sample/sample.xml?raw';
import { beforeAll, describe, expect, it } from 'vitest';
import { analyse, buildModelBase, buildView } from '../src/lib/graph';
import { createInProcessProjectService, pendingAnalysis } from '../src/lib/projectService';
import type { Catalogue, InProcessProjectService } from '../src/lib/projectService';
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

let service: InProcessProjectService;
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
    expect(detail.neighbours.up.length).toBeGreaterThan(0);
    expect(detail.neighbours.down.length).toBeGreaterThan(0);
    expect(Object.keys(detail.neighbours).sort()).toEqual(['down', 'fdown', 'fup', 'up']);
    const unknown = await service.node('form@event', nodeFilter());
    expect(unknown.neighbours).toEqual({ up: [], down: [], fup: [], fdown: [] });
    expect(unknown.incoming).toEqual([]);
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
