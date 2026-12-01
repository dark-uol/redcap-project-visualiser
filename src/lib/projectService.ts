/*
 * The project service: everything the UI asks about a loaded project, as async requests. No Solid, no DOM.
 *
 * Today `createInProcessProjectService` answers with the TypeScript model (parseODM / buildModelBase / analyse / buildView) on
 * the main thread. The shapes below are what a worker backend will return (plain, structured-cloneable data), so swapping the
 * backend later (docs/python-first-plan.md, step 4) does not touch the UI. The model itself (edges, logic text, adjacency)
 * stays behind this interface; the UI holds the catalogue and asks explicit questions.
 */
import { analyse, buildModelBase, buildView, neighbors, nodeInfo } from './graph';
import { crossFormEdges, eventEdges, formLink, linkedFieldsOf } from './detail';
import type { FormLink } from './detail';
import { parseODM } from './parser';
import { toCsv } from './exporters';
import { edgeSearchText } from './tableFilters';
import {
  blankFieldsList, calculationChainOf, controllersOf, dependentsOf, derivedValues, evaluateVisibility, evaluationResults, eventsForField, eventsToEvaluate, explainLogic,
} from './whatIf';
import type { Controller, EvaluationReply, RememberedPart, VisibilityInfo, WhatIfContext } from './whatIf';
import { computeVisibilityLogic, smartVariableNames } from './whatIfRows';
import type { InstanceValues, PythonVisibilityEngine } from './pythonEngine';
import type {
  Analysis, DepType, Edge, Field, Form, FormNode, GhostNode, LogicNode, Model, NeighborDir, NodeFilter, ParsedODM, PythonStatus, SelfRef, View, ViewRequest, WhatIfEngine,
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

/** What an evaluation is asked: the what-if context (its `event` is the one viewed), the instances of repeating forms, and which engine judges. */
export interface EvaluateContext extends WhatIfContext {
  instances?: InstanceValues;
  engine: WhatIfEngine;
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

/** Neighbour ids for any id: an instance or form box id is understood by `neighbors`, one the model does not know has none. */
function neighbourLists(model: Model, filter: NodeFilter, id: string): Record<NeighborDir, string[]> {
  const lists: Record<NeighborDir, string[]> = { up: [], down: [], fup: [], fdown: [] };
  NEIGHBOUR_DIRECTIONS.forEach((direction) => {
    try { lists[direction] = neighbors(model, filter, id, direction); } catch { /* an id the model does not know has no neighbours */ }
  });
  return lists;
}

const unique = <Item,>(items: readonly Item[]): Item[] => [...new Set(items)];

const formOfNode = (model: Model, id: string): string => nodeInfo(model, id).form;

/** Every condition the What if tab can show for the viewed event: each field's branching logic and each display rule that applies. */
function logicTextsOf(model: Model, event: string | null): string[] {
  const texts: string[] = [];
  [...model.byVar.keys(), ...model.formNodes.keys()].forEach((id) => texts.push(...computeVisibilityLogic(model, id, event).main));
  return unique(texts);
}

/**
 * How each condition's operands came out, for the reply. The evaluation's own judgement is used where it has one that matches the
 * way the text splits (Python's), otherwise the TypeScript evaluator judges, with the same values and blank fields.
 */
function judgedParts(model: Model, context: WhatIfContext, results: Map<string, VisibilityInfo>): Record<string, RememberedPart[]> {
  const parts: Record<string, RememberedPart[]> = {};
  logicTextsOf(model, context.event).forEach((text) => {
    parts[text] = explainLogic(model, context, results, text).map((part) => ({ joiner: part.joiner, text: part.text, result: part.result ?? null }));
  });
  return parts;
}

export interface InProcessOptions {
  /** Where Pyodide is served from (the browser's `BASE_URL + 'pyodide/'`); the default suits Node. */
  pythonIndexURL?: string;
  /** Told when the Python engine starts loading, is ready or fails. */
  onPythonStatus?: (status: PythonStatus) => void;
}

export function createInProcessProjectService(options: InProcessOptions = {}): ProjectService {
  let current: Model | null = null;
  let summary: Promise<AnalysisSummary> | null = null;
  let edgeIds: Map<Edge, number> | null = null;
  let edgeTexts: string[] | null = null;
  let python: { parsed: ParsedODM; ready: Promise<PythonVisibilityEngine> } | null = null;
  const loaded = (): Model => {
    if (!current) throw new Error('No project loaded');
    return current;
  };
  const pythonFor = (model: Model): Promise<PythonVisibilityEngine> => {
    if (python?.parsed === model.parsed) return python.ready;
    python?.ready.then((previous) => previous.destroy(), () => undefined);
    options.onPythonStatus?.({ kind: 'loading' });
    const ready = import('./pythonEngine')
      .then((module) => module.createPythonVisibility(model.parsed, options.pythonIndexURL === undefined ? {} : { indexURL: options.pythonIndexURL }))
      .then((engine) => { options.onPythonStatus?.({ kind: 'ready', version: engine.pythonVersion }); return engine; });
    ready.catch((error: unknown) => {
      if (python?.ready === ready) python = null;
      options.onPythonStatus?.({ kind: 'error', message: error instanceof Error ? error.message : String(error) });
    });
    python = { parsed: model.parsed, ready };
    return ready;
  };

  return {
    async load(xml, loadOptions = {}) {
      const { signal } = loadOptions;
      if (signal?.aborted) throw abortError();
      await yieldToBrowser(); // so the caller's in-flight state can paint before the synchronous parse
      if (signal?.aborted) throw abortError();
      const model = buildModelBase(parseODM(xml));
      if (signal?.aborted) throw abortError();
      current = model;
      summary = null;
      edgeIds = null;
      edgeTexts = null;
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
        neighbors: neighbourLists(model, filter, id),
      };
    },
    async link(from, to, filter) {
      return formLink(loaded(), filter, from, to);
    },
    async edges(query, filter, limit) {
      const model = loaded();
      if (!edgeIds || !edgeTexts) {
        edgeIds = new Map(model.edges.map((edge, index) => [edge, index]));
        edgeTexts = model.edges.map((edge) => edgeSearchText(model, edge));
      }
      const ids = edgeIds, texts = edgeTexts;
      const needle = query.toLowerCase().trim();
      const matching = model.edges.filter((edge, index) =>
        filter.types.has(edge.type) && (filter.showMissing || !edge.missing) && (!needle || texts[index]!.includes(needle)));
      const rows = matching.slice(0, Math.max(0, limit)).map((edge): EdgeRow => ({
        id: ids.get(edge)!,
        from: edge.from,
        to: edge.to,
        type: edge.type,
        expr: edge.expr,
        cross: edge.cross,
        missing: !!edge.missing,
        fromForm: formOfNode(model, edge.from),
        toForm: formOfNode(model, edge.to),
      }));
      return { rows, total: matching.length };
    },
    async evaluate(context) {
      const model = loaded();
      const { engine, ...whatIfContext } = context;
      if (engine === 'python') {
        const outcome = await (await pythonFor(model)).evaluateFull(whatIfContext);
        const results = evaluationResults(outcome); // so explainLogic can use Python's parts and blank fields
        return { ...outcome, parts: judgedParts(model, whatIfContext, results) };
      }
      const results = evaluateVisibility(model, whatIfContext);
      return {
        results: Object.fromEntries(results),
        blank: blankFieldsList(results),
        derived: Object.fromEntries(derivedValues(results)),
        parts: judgedParts(model, whatIfContext, results),
      };
    },
    async fieldStructure(id, derive, event = null) {
      const model = loaded();
      const controllers = controllersOf(model, id);
      const affects = dependentsOf(model, id, derive);
      const chain = calculationChainOf(model, id);
      const connected = unique([id, ...affects, ...controllers.map((controller) => controller.variable), ...chain]);
      return {
        affects,
        controllers,
        calculationControllers: controllersOf(model, id, true),
        chain,
        events: eventsForField(model, id),
        eventsToEvaluate: Object.fromEntries(connected.map((node) => [node, eventsToEvaluate(model, node, event)])),
      };
    },
    async csv(types) {
      const model = loaded();
      const chosen = types ? new Set<string>(types) : null;
      return toCsv(model, chosen ? model.edges.filter((edge) => chosen.has(edge.type)) : model.edges);
    },
  };
}
