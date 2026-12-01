/* The store's requests to the project service (src/store/requests.ts), against a service whose answers the test releases in any order:
   the Dependencies table, What if evaluation and field structure, and the node answers the explore buttons read. Each must keep only the
   answer to the question now in force. */
import sampleRaw from '../public/sample/sample.xml?raw';
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { createRoot, flush } from 'solid-js';
import { createDerived } from '../src/store/derived';
import { createProjectRequests, EDGE_QUERY_DELAY_MS } from '../src/store/requests';
import { createState } from '../src/store/state';
import { createInProcessProjectService } from '../src/lib/projectService';
import type { Catalogue, EdgesPage, FieldStructure, NodeDetail, ProjectService } from '../src/lib/projectService';
import type { EvaluationReply } from '../src/lib/whatIf';

const sampleXml: string = sampleRaw;

/** A request the test answers when it chooses. */
interface Held<Reply> { arguments: unknown[]; resolve(reply: Reply): void; reject(error: Error): void }
const hold = <Reply,>(held: Held<Reply>[]) => (...argumentsOfCall: unknown[]): Promise<Reply> =>
  new Promise<Reply>((resolve, reject) => { held.push({ arguments: argumentsOfCall, resolve, reject }); });

let real: ProjectService;
let catalogue: Catalogue;
let otherCatalogue: Catalogue;
beforeAll(async () => {
  real = createInProcessProjectService();
  catalogue = await real.load(sampleXml);
  otherCatalogue = await real.load(sampleXml);
});

const wait = (milliseconds: number): Promise<void> => new Promise((resolve) => { setTimeout(resolve, milliseconds); });
const settle = async (): Promise<void> => { await wait(0); flush(); await wait(0); flush(); };

let dispose: () => void = () => undefined;
afterEach(() => { dispose(); });

function setup() {
  const edgeCalls: Held<EdgesPage>[] = [], evaluateCalls: Held<EvaluationReply>[] = [], structureCalls: Held<FieldStructure>[] = [], nodeCalls: Held<NodeDetail>[] = [];
  const service: ProjectService = {
    ...real,
    edges: hold(edgeCalls) as ProjectService['edges'],
    evaluate: hold(evaluateCalls) as ProjectService['evaluate'],
    fieldStructure: hold(structureCalls) as ProjectService['fieldStructure'],
    node: hold(nodeCalls) as ProjectService['node'],
  };
  const built = createRoot((disposeRoot) => {
    dispose = disposeRoot;
    const state = createState();
    const derived = createDerived(state);
    const requests = createProjectRequests(state, derived, service);
    return { state, derived, requests, edgeCalls, evaluateCalls, structureCalls, nodeCalls };
  });
  built.state.setCatalogue(catalogue);
  flush();
  return built;
}

const page = (marker: string, total = 1): EdgesPage => ({ total, rows: [{ id: 0, from: marker, to: 'b', type: 'calc', expr: '', cross: false, missing: false, fromForm: 'f', toForm: 'g' }] });
const evaluation = (marker: string): EvaluationReply => ({ results: { age: { state: 'shown', reasons: [marker], missing: [] } }, blank: [], derived: {}, parts: {} });

describe('the Dependencies table', () => {
  it('is asked only while its tab is open, and at once', async () => {
    const { state, edgeCalls } = setup();
    await settle();
    expect(edgeCalls).toHaveLength(0);
    state.selection.setTab('deps');
    await settle();
    expect(edgeCalls).toHaveLength(1);
    expect(edgeCalls[0]!.arguments[0]).toBe('');
    expect(edgeCalls[0]!.arguments[2]).toBe(1000);
  });

  it('waits for typing to pause, then asks once for the last query', async () => {
    const { state, edgeCalls } = setup();
    state.selection.setTab('deps');
    await settle();
    edgeCalls[0]!.resolve(page('first', 9));
    await settle();
    state.setDepQ('a'); flush();
    state.setDepQ('ag'); flush();
    state.setDepQ('age'); flush();
    await wait(30);
    expect(edgeCalls).toHaveLength(1);
    await wait(EDGE_QUERY_DELAY_MS + 50);
    flush();
    expect(edgeCalls).toHaveLength(2);
    expect(edgeCalls[1]!.arguments[0]).toBe('age');
  });

  it('drops a reply to an older query that arrives after the newer one', async () => {
    const { state, requests, edgeCalls } = setup();
    state.selection.setTab('deps');
    await settle();
    state.setDepQ('age'); flush();
    await wait(EDGE_QUERY_DELAY_MS + 50);
    flush();
    expect(edgeCalls).toHaveLength(2);
    edgeCalls[1]!.resolve(page('newer'));
    await settle();
    edgeCalls[0]!.resolve(page('older'));
    await settle();
    expect(requests.edgesReply()!.rows[0]!.from).toBe('newer');
  });

  it('drops a reply for the project that was replaced', async () => {
    const { state, requests, edgeCalls } = setup();
    state.selection.setTab('deps');
    await settle();
    requests.resetAnswers();
    state.setCatalogue(otherCatalogue);
    await settle();
    expect(edgeCalls).toHaveLength(2);
    edgeCalls[0]!.resolve(page('previous project'));
    await settle();
    expect(requests.edgesReply()).toBeNull();
    edgeCalls[1]!.resolve(page('current'));
    await settle();
    expect(requests.edgesReply()!.rows[0]!.from).toBe('current');
  });

  it('asks again at once when the type filter changes', async () => {
    const { state, edgeCalls } = setup();
    state.selection.setTab('deps');
    await settle();
    state.rawFilters.setTypesOn({ ...state.filters.typesOn(), calc: false });
    await settle();
    expect(edgeCalls).toHaveLength(2);
  });
});

describe('What if evaluation', () => {
  it('shows nothing until the service answers, asks once per event and values, and shows the answer', async () => {
    const { state, requests, evaluateCalls } = setup();
    state.whatIf.setValueIn(null, 'age', '30');
    flush();
    expect(requests.visibilityIn(null)).toBeNull();
    expect(requests.visibilityIn(null)).toBeNull();
    await settle();
    expect(evaluateCalls).toHaveLength(1);
    expect(evaluateCalls[0]!.arguments[0]).toMatchObject({ values: { '': { age: '30' } }, event: null, engine: 'typescript', derive: true });
    evaluateCalls[0]!.resolve(evaluation('first'));
    await settle();
    expect(requests.visibilityIn(null)!.get('age')!.reasons).toEqual(['first']);
  });

  it('drops a reply to values that were edited again, even when it arrives last', async () => {
    const { state, requests, evaluateCalls } = setup();
    state.whatIf.setValueIn(null, 'age', '30'); flush();
    requests.visibilityIn(null);
    await settle();
    state.whatIf.setValueIn(null, 'age', '31'); flush();
    requests.visibilityIn(null);
    await settle();
    expect(evaluateCalls).toHaveLength(2);
    evaluateCalls[1]!.resolve(evaluation('values 31'));
    await settle();
    evaluateCalls[0]!.resolve(evaluation('values 30'));
    await settle();
    expect(requests.visibilityIn(null)!.get('age')!.reasons).toEqual(['values 31']);
    expect(evaluateCalls).toHaveLength(2);
  });

  it('keeps the previous answer on screen while the next is on its way, but not one from the other engine', async () => {
    const { state, requests, evaluateCalls } = setup();
    state.whatIf.setValueIn(null, 'age', '30'); flush();
    requests.visibilityIn(null);
    await settle();
    evaluateCalls[0]!.resolve(evaluation('before'));
    await settle();
    state.whatIf.setValueIn(null, 'age', '31'); flush();
    expect(requests.visibilityIn(null)!.get('age')!.reasons).toEqual(['before']);
    state.whatIf.setEngine('python'); flush();
    expect(requests.visibilityIn(null)).toBeNull();
  });

  it('is null when nothing is set, unless asked to evaluate from nothing, and asks the other events separately', async () => {
    const { requests, evaluateCalls } = setup();
    expect(requests.visibilityIn(null)).toBeNull();
    await settle();
    expect(evaluateCalls).toHaveLength(0);
    requests.visibilityIn('baseline_arm_1', true);
    requests.visibilityIn('followup_arm_1', true);
    await settle();
    expect(evaluateCalls.map((call) => (call.arguments[0] as { event: string }).event)).toEqual(['baseline_arm_1', 'followup_arm_1']);
  });
});

describe('field structure', () => {
  it('is asked once per field and derive, and answered from the cache afterwards', async () => {
    const { state, requests, structureCalls } = setup();
    expect(requests.structureOf('age')).toBeUndefined();
    expect(requests.structureOf('age')).toBeUndefined();
    await settle();
    expect(structureCalls).toHaveLength(1);
    const structure: FieldStructure = { affects: ['x'], controllers: [], calculationControllers: [], chain: [], events: [], eventsToEvaluate: {} };
    structureCalls[0]!.resolve(structure);
    await settle();
    expect(requests.structureOf('age')).toEqual(structure);
    state.whatIf.setDerive(!state.whatIf.derive()); flush();
    expect(requests.structureOf('age')).toBeUndefined();
    await settle();
    expect(structureCalls).toHaveLength(2);
  });

  it('drops a reply for a project that was replaced', async () => {
    const { state, requests, structureCalls } = setup();
    requests.structureOf('age');
    await settle();
    requests.resetAnswers();
    state.setCatalogue(otherCatalogue);
    flush();
    structureCalls[0]!.resolve({ affects: ['old'], controllers: [], calculationControllers: [], chain: [], events: [], eventsToEvaluate: {} });
    await settle();
    expect(requests.structureOf('age')).toBeUndefined();
    await settle();
    expect(structureCalls).toHaveLength(2);
  });
});

describe('node answers read by the explore buttons', () => {
  it('are asked for on first read, once, and answered from the cache', async () => {
    const { requests, nodeCalls } = setup();
    flush();
    expect(requests.nodeReply('demographics')).toBeUndefined();
    expect(requests.nodeReply('demographics')).toBeUndefined();
    await settle();
    expect(nodeCalls).toHaveLength(1);
    expect(nodeCalls[0]!.arguments[0]).toBe('demographics');
    const detail = await real.node('demographics', nodeCalls[0]!.arguments[1] as never);
    nodeCalls[0]!.resolve(detail);
    await settle();
    expect(requests.nodeReply('demographics')).toBe(detail);
  });
});
