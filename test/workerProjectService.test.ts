/// <reference types="node" />
/**
 * The project service (src/lib/workerProjectService.ts) over the real request path: Python in Pyodide, reached through the worker protocol,
 * which runs in-process under Node (`pythonConnection`). What Python answers is pinned by python/tests (goldens frozen from the former
 * TypeScript implementation, REDCap's own vectors); here is the adapter: the catalogue and analysis shapes, the load lifecycle, and that
 * answers belong to the project asked of.
 */
import { beforeAll, describe, expect, it } from 'vitest';
import { createWorkerProjectService } from '../src/lib/workerProjectService';
import type { Catalogue, ProjectService } from '../src/lib/projectService';
import { ANY_EVENT } from '../src/lib/whatIf';
import { odmFromParsed, syntheticProject } from './odmFixtures';
import { sampleXml, viewRequest } from './sampleProject';

const SLOW = 300_000;
const syntheticXml = odmFromParsed(syntheticProject());

describe('the catalogue', () => {
  let service: ProjectService;
  let catalogue: Catalogue;
  beforeAll(async () => {
    service = createWorkerProjectService();
    catalogue = await service.load(sampleXml);
  }, SLOW);

  it('holds the whole parsed project and a lookup for every kind of node', () => {
    expect(catalogue.parsed.fields.length).toBeGreaterThan(5);
    expect(catalogue.parsed.events.length).toBeGreaterThan(1);
    expect(catalogue.byVar.get('record_id')?.form).toBe('demographics');
    expect(catalogue.byVar.has('demographics_complete')).toBe(true); // a form status field the project does not define itself
    expect(catalogue.ghosts.size).toBeGreaterThan(0);
    expect(catalogue.formNodes.size).toBeGreaterThan(0);
    expect(catalogue.formsById.get('demographics')?.fields).toContain('record_id');
    expect([...catalogue.byVar.values()].every((item) => typeof item.variable === 'string')).toBe(true);
  });

  it('counts fields and dependencies, and flags the fields that carry branching or a calculation', () => {
    expect(catalogue.counts.fields).toBe(catalogue.parsed.fields.length);
    expect(catalogue.counts.dependencies).toBeGreaterThan(10);
    const branching = catalogue.parsed.fields.find((item) => item.branching)!;
    const calculated = catalogue.parsed.fields.find((item) => item.calc)!;
    expect(catalogue.flags.get(branching.variable)?.branching).toBe(true);
    expect(catalogue.flags.get(calculated.variable)?.calc).toBe(true);
    expect(catalogue.flags.get('record_id')).toEqual({ branching: false, calc: false });
  });

  it('carries no edges', () => {
    expect(JSON.stringify(Object.keys(catalogue))).not.toMatch(/edges/);
  });

  it('answers the view of no forms with an empty one, and an analysis once, whole, with edge triples and no logic text', async () => {
    const empty = await service.view(viewRequest({ formsNone: true }));
    expect(empty.nodes).toEqual([]);
    const first = await service.analysis();
    expect(await service.analysis()).toBe(first);
    expect(first.pending).toEqual({ degrees: false, structure: false, references: false });
    expect(first.degree.size).toBeGreaterThan(0);
    expect(first.chainLength).toBeInstanceOf(Map);
    first.missing.forEach((triple) => expect(Object.keys(triple).sort()).toEqual(['from', 'to', 'type']));
  }, SLOW);
});

describe('the worker service on its own', () => {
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
    await expect(service.view(viewRequest())).rejects.toThrow('No project loaded');
    const first = await service.load(sampleXml);
    await expect(service.load('not xml at all')).rejects.toThrow();
    const controller = new AbortController();
    controller.abort();
    await expect(service.load(sampleXml, { signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' });
    const midway = new AbortController();
    const cancelled = service.load(syntheticXml, { signal: midway.signal });
    midway.abort();
    await expect(cancelled).rejects.toMatchObject({ name: 'AbortError' });
    const view = await service.view(viewRequest());
    expect(view.nodes.length).toBeGreaterThan(0);
    const second = await service.load(syntheticXml);
    expect(second.parsed.projectName).not.toBe(first.parsed.projectName);
    expect((await service.analysis()).pending.degrees).toBe(false);
  }, SLOW);

  it('recomputes the analysis for a newly loaded project', async () => {
    const service = createWorkerProjectService();
    await service.load(sampleXml);
    const sample = await service.analysis();
    await service.load(syntheticXml);
    const synthetic = await service.analysis();
    expect(synthetic).not.toBe(sample);
    expect(synthetic.degree.has('lonely')).toBe(true);
    expect(sample.degree.has('lonely')).toBe(false);
  }, SLOW);

  it('answers an evaluation about the project it was asked of even while another loads', async () => {
    const service = createWorkerProjectService();
    await service.load(sampleXml);
    const evaluation = service.evaluate({ values: {}, mode: 'form', event: null, today: '2026-01-15' });
    const reload = service.load(syntheticXml);
    const reply = await evaluation;
    await reload;
    expect(Object.keys(reply.results)).toContain('record_id');
  }, SLOW);

  it('judges the display rules of the viewed event, so the table can colour them, and splits each condition into parts', async () => {
    const service = createWorkerProjectService();
    const catalogue = await service.load(sampleXml);
    const reply = await service.evaluate({ values: { [ANY_EVENT]: {} }, mode: 'form', event: null, today: '2026-01-15' });
    const rules = [...catalogue.formNodes.values()].flatMap((node) => node.logic);
    expect(rules.length).toBeGreaterThan(0);
    rules.forEach((rule) => expect(reply.parts[rule], rule).toBeDefined());
  }, SLOW);
});
