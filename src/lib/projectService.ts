/*
 * The project service: everything the UI asks about a loaded project, as async requests. No Solid, no DOM.
 *
 * Today `createInProcessProjectService` answers with the TypeScript model (parseODM / buildModelBase / analyse / buildView) on
 * the main thread. The shapes below are what a worker backend will return (plain, structured-cloneable data), so swapping the
 * backend later (docs/python-first-plan.md, step 4) does not touch the UI. The model itself (edges, logic text, adjacency)
 * stays behind this interface; the UI holds the catalogue and asks explicit questions.
 */
import { analyse, buildModelBase, buildView, findNode, neighbors } from './graph';
import { crossFormEdges, eventEdges, formLink, linkedFieldsOf } from './detail';
import type { FormLink } from './detail';
import { parseODM } from './parser';
import { smartVariableNames } from './whatIfRows';
import type {
  Analysis, DepType, Edge, Field, Form, FormNode, GhostNode, LogicNode, Model, NeighborDir, NodeFilter, ParsedODM, SelfRef, View, ViewRequest,
} from './types';

export type { FormLink } from './detail';

// ---------- the catalogue: what the main thread keeps about a loaded project ----------

/** Which logic a field carries, so a list can show it without reading the field's text. */
export interface FieldFlags {
  branching: boolean;
  calc: boolean;
}

/**
 * Everything about a project except its edges and analysis. Every node (fields, undefined references, form display logic,
 * logic sources) is here with its kind, form, label and type, so id lookups stay synchronous. `parsed` is the whole project
 * (events with their arm, day offset and forms, forms, repeating instruments, missing data codes), minus nothing the UI reads.
 */
export interface Catalogue {
  parsed: ParsedODM;
  byVar: Map<string, Field>;
  ghosts: Map<string, GhostNode>;
  formNodes: Map<string, FormNode>;
  logicNodes: Map<string, LogicNode>;
  formsById: Map<string, Form>;
  /** Cheap counts for the Analysis cards, so the tab can draw its frame before the analysis arrives. */
  counts: { fields: number; dependencies: number };
  flags: Map<string, FieldFlags>;
  /** The event/context smart variable names the project's logic uses (for the What if chooser). */
  smartNames: string[];
}

// ---------- the lazy analysis ----------

/** One dependency, without its logic text. */
export interface EdgeTriple {
  from: string;
  to: string;
  type: DepType;
}

/**
 * The project-wide analysis, in parts. A part that is `pending` holds its empty value; the others are final. The in-process
 * backend computes all parts at once; a backend that finds the whole analysis too slow can deliver counts and degrees first and
 * the cycles, longest chain and hubs later, with no change to this shape.
 */
export interface AnalysisSummary {
  pending: { degrees: boolean; structure: boolean; references: boolean };
  // degrees
  degree: Map<string, { in: number; out: number }>;
  chainLength: Map<string, number>;
  // structure
  isolated: string[];
  hubs: [string, number][];
  heavy: [string, number][];
  cycles: string[][];
  maxChain: number;
  longestChain: string[][];
  // references
  missing: EdgeTriple[];
  forward: EdgeTriple[];
  crossFormCount: number;
  selfRefs: Pick<SelfRef, 'field' | 'type'>[];
}

/** The summary before the analysis has arrived: every part pending and empty. */
export function pendingAnalysis(): AnalysisSummary {
  return {
    pending: { degrees: true, structure: true, references: true },
    degree: new Map(), chainLength: new Map(),
    isolated: [], hubs: [], heavy: [], cycles: [], maxChain: 0, longestChain: [],
    missing: [], forward: [], crossFormCount: 0, selfRefs: [],
  };
}

const triple = ({ from, to, type }: Edge): EdgeTriple => ({ from, to, type });

// ---------- per-node and per-link answers ----------

/**
 * Everything the detail panel lists for one id (a field, undefined reference, logic node, form or event). `incoming` and
 * `outgoing` are the node's edges, all types, missing and logic-source edges included, as the panel reads them unfiltered.
 */
export interface NodeDetail {
  id: string;
  incoming: Edge[];
  outgoing: Edge[];
  /** For a form id: its fields with a dependency the filter shows (the "linked" fields of a form box). */
  linkedFields: string[];
  /** For a form id: edges with exactly one end in the form. */
  crossFormEdges: Edge[];
  /** For an event id: the edges read from the event and the edges into its forms that read other events. */
  eventEdges: { readFromEvent: Edge[]; readsOtherEvents: Edge[] };
  /** One-step neighbour ids in the four directions, for the explore buttons (not used by the panel yet). */
  neighbours: Record<NeighborDir, string[]>;
}

// ---------- the service ----------

export interface LoadOptions {
  /** The file name, for the caller's records only. */
  name?: string;
  /** A second load aborts the first: an aborted load rejects with an `AbortError` and changes nothing. */
  signal?: AbortSignal;
}

export interface ProjectService {
  /** Parse and build a project. Resolves with its catalogue; the previous project stays answerable until then. */
  load(xml: string, options?: LoadOptions): Promise<Catalogue>;
  /** The view for a request. Needs a loaded project. */
  view(request: ViewRequest): Promise<View>;
  /** The project-wide analysis. Computed on first request, then cached for the loaded project. */
  analysis(): Promise<AnalysisSummary>;
  node(id: string, filter: NodeFilter): Promise<NodeDetail>;
  link(from: string, to: string, filter: NodeFilter): Promise<FormLink>;
}

/**
 * The in-process backend only: the TypeScript model itself. Left for what 2b moves behind the service (evaluate, field
 * structure, the Dependencies table, explore, CSV); a worker backend does not implement it.
 */
export interface InProcessProjectService extends ProjectService {
  inProcessModel(): Model;
}

const abortError = (): Error => Object.assign(new Error('Load cancelled'), { name: 'AbortError' });

/** Lets the browser paint (a busy state) before a long synchronous step. */
const yieldToBrowser = (): Promise<void> => new Promise((resolve) => { setTimeout(resolve, 0); });

function catalogueOf(model: Model): Catalogue {
  return {
    parsed: model.parsed,
    byVar: model.byVar,
    ghosts: model.ghosts,
    formNodes: model.formNodes,
    logicNodes: model.logicNodes,
    formsById: model.formsById,
    counts: { fields: model.parsed.fields.length, dependencies: model.edges.length },
    flags: new Map(model.parsed.fields.map((field) => [field.variable, { branching: !!field.branching, calc: !!field.calc }])),
    smartNames: smartVariableNames(model),
  };
}

/** The analysis of a model in the shape the service answers with (edge triples, no logic text). */
export function summariseAnalysis(model: Model, analysis: Analysis): AnalysisSummary {
  return {
    pending: { degrees: false, structure: false, references: false },
    degree: analysis.degree,
    chainLength: analysis.chainLength,
    isolated: analysis.isolated,
    hubs: analysis.hubs,
    heavy: analysis.heavy,
    cycles: analysis.cycles,
    maxChain: analysis.maxChain,
    longestChain: analysis.longestChain,
    missing: analysis.missing.map(triple),
    forward: analysis.forward.map(triple),
    crossFormCount: analysis.crossForm.length,
    selfRefs: model.selfRefs.map(({ field, type }) => ({ field, type })),
  };
}

const NEIGHBOUR_DIRECTIONS: NeighborDir[] = ['up', 'down', 'fup', 'fdown'];

/** Neighbour ids for an id the model may not know (an instance id, say): unknown ids have none. */
function neighbourLists(model: Model, filter: NodeFilter, id: string): Record<NeighborDir, string[]> {
  const lists: Record<NeighborDir, string[]> = { up: [], down: [], fup: [], fdown: [] };
  NEIGHBOUR_DIRECTIONS.forEach((direction) => {
    try { lists[direction] = neighbors(model, filter, id, direction); } catch { /* an id the model does not know has no neighbours */ }
  });
  return lists;
}

export function createInProcessProjectService(): InProcessProjectService {
  let current: Model | null = null;
  let summary: Promise<AnalysisSummary> | null = null;
  const loaded = (): Model => {
    if (!current) throw new Error('No project loaded');
    return current;
  };

  return {
    async load(xml, options = {}) {
      const { signal } = options;
      if (signal?.aborted) throw abortError();
      await yieldToBrowser(); // so the caller's in-flight state can paint before the synchronous parse
      if (signal?.aborted) throw abortError();
      const model = buildModelBase(parseODM(xml));
      if (signal?.aborted) throw abortError();
      current = model;
      summary = null;
      return catalogueOf(model);
    },
    async view(request) {
      const model = loaded();
      if (request.formsNone) return { level: request.level, nodes: [], edges: [], groups: [] };
      // the presentation fields buildView does not read take their defaults; the exporters apply the real ones
      return buildView(model, { ...request, dir: 'LR', labelMode: 'var', edgeLabels: false, lineWidths: false });
    },
    analysis() {
      const model = loaded();
      if (!summary) {
        summary = yieldToBrowser().then(() => summariseAnalysis(model, analyse(model))); // yields so the busy state can paint
      }
      return summary;
    },
    async node(id, filter) {
      const model = loaded();
      const incoming: Edge[] = [], outgoing: Edge[] = [];
      model.edges.forEach((edge) => {
        if (edge.to === id) incoming.push(edge);
        if (edge.from === id) outgoing.push(edge);
      });
      const isForm = model.formsById.has(id);
      const isEvent = (model.parsed.events || []).some((event) => event.id === id);
      return {
        id,
        incoming,
        outgoing,
        linkedFields: isForm ? linkedFieldsOf(model, filter, id) : [],
        crossFormEdges: isForm ? crossFormEdges(model, id) : [],
        eventEdges: isEvent ? eventEdges(model, id) : { readFromEvent: [], readsOtherEvents: [] },
        neighbours: findNode(model, id) || isForm || isEvent ? neighbourLists(model, filter, id) : { up: [], down: [], fup: [], fdown: [] },
      };
    },
    async link(from, to, filter) {
      return formLink(loaded(), filter, from, to);
    },
    inProcessModel: loaded,
  };
}
