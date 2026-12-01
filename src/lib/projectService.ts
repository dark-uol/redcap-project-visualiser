/*
 * The project service: everything the UI asks about a loaded project, as async requests. No Solid, no DOM.
 *
 * Python (python/redcap_display, run in a Web Worker by Pyodide) is the single implementation: it parses the XML, builds the dependency
 * model, answers the queries and evaluates logic. `createWorkerProjectService` (workerProjectService.ts) is the backend; the shapes below
 * are what it returns (plain, structured-cloneable data). The model itself (edges, logic text, adjacency) stays in the worker; the UI
 * holds the catalogue and asks explicit questions.
 */
import type { FormLink } from './detail';
import type { Controller, EvaluationReply, WhatIfContext } from './whatIf';
import type { InstanceValues } from './pythonEngine';
import type {
  DepType, Edge, Field, Form, FormNode, GhostNode, LogicNode, NeighborDir, NodeFilter, ParsedODM, SelfRef, View, ViewRequest,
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
 * The project-wide analysis, in parts. A part that is `pending` holds its empty value; the others are final. Python computes all parts
 * at once; a backend that finds the whole analysis too slow can deliver counts and degrees first and the cycles, longest chain and
 * hubs later, with no change to this shape.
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
  /** One-step neighbour ids in the four directions, for the explore buttons. Any id works, an instance id (`form@event`) or a form box id included; one the project does not know has none. */
  neighbors: Record<NeighborDir, string[]>;
}

/** A row of the Dependencies table: an edge with its stable id (its position in the project's edge list) and the forms of its two ends. */
export interface EdgeRow {
  id: number;
  from: string;
  to: string;
  type: DepType;
  expr: string;
  cross: boolean;
  missing: boolean;
  fromForm: string;
  toForm: string;
}

/** The first rows of the Dependencies table that match, and how many match in all. */
export interface EdgesPage {
  rows: EdgeRow[];
  total: number;
}

/** What the What if tab reads about one field's place in the logic (`derive`: calculations followed). */
export interface FieldStructure {
  /** The fields and form nodes whose visibility depends on the field. */
  affects: string[];
  /** The variables that can decide whether the field is shown, nearest first. */
  controllers: Controller[];
  /** The same with calculations followed. */
  calculationControllers: Controller[];
  /** The calculations and defaults connected to the field, inputs first. */
  chain: string[];
  /** The events whose forms include the field's form. */
  events: string[];
  /** The events to judge each connected node in, for the selected event (`null`: no event). */
  eventsToEvaluate: Record<string, (string | null)[]>;
}

/** What an evaluation is asked: the what-if context (its `event` is the one viewed) and the instances of repeating forms. */
export interface EvaluateContext extends WhatIfContext {
  instances?: InstanceValues;
}

// ---------- the service ----------

export interface LoadOptions {
  /** The file name, for the caller's records only. */
  name?: string;
  /** A second load aborts the first: an aborted load rejects with an `AbortError` and changes nothing. */
  signal?: AbortSignal;
  /** Told what the load is doing as it goes (`"Reading the project…"`), for a loading note. */
  onProgress?: (stage: string) => void;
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
  /** The Dependencies table: the first `limit` edges the filter lets through whose text contains `query`, and how many match. */
  edges(query: string, filter: NodeFilter, limit: number): Promise<EdgesPage>;
  /** Whole-project visibility in the context's event, with the fields treated as blank, the values worked out and the judged parts of every condition the What if tab shows. */
  evaluate(context: EvaluateContext): Promise<EvaluationReply>;
  /** The structure around one field for the What if tab. The reply does not depend on the values, so a caller may keep it for the project. */
  fieldStructure(id: string, derive: boolean, event?: string | null): Promise<FieldStructure>;
  /** The dependency list as CSV text: every edge, or only those of the given types. */
  csv(types?: readonly DepType[]): Promise<string>;
}
