/*
 * The project service answered by Python (python/redcap_display) running in the Pyodide worker: the single implementation of parsing, the
 * dependency model, queries and evaluation. This module only turns the worker's plain JSON into the shapes `ProjectService` promises
 * (Maps for the catalogue's lookups and the analysis's per-field numbers, Sets of the filter into arrays on the way out) and carries the
 * requests across the worker protocol (pythonProtocol.ts). No Solid, no DOM; nothing here parses XML or builds a graph.
 *
 * The What if tab's Engine selector still offers the TypeScript evaluator. That one needs the TypeScript model, so choosing it builds one in
 * process, once per loaded project and only when asked (`typescript` below). It goes with the selector in step 5 of docs/python-first-plan.md.
 */
import type { FormLink } from './detail';
import type { WorkerClient } from './pythonProtocol';
import type { Catalogue, AnalysisSummary, EdgesPage, EvaluateContext, FieldFlags, FieldStructure, LoadOptions, NodeDetail, ProjectService } from './projectService';
import { createInProcessProjectService } from './projectService';
import type { EvaluationReply } from './whatIf';
import type { DepType, Field, Form, FormNode, GhostNode, LogicNode, NodeFilter, ParsedODM, PythonStatus, View, ViewRequest } from './types';

/** What Python's `catalogue` request answers (`Project.catalogue`): the whole project, the nodes that are not fields, and the cheap facts. */
interface CatalogueJson {
  parsed: ParsedODM;
  /** The `<form>_complete` status fields the project does not define itself (the model adds them to its lookup). */
  syntheticFields: Field[];
  ghosts: GhostNode[];
  formNodes: FormNode[];
  logicNodes: LogicNode[];
  counts: { fields: number; dependencies: number };
  flags: Record<string, FieldFlags>;
  smartNames: string[];
}

/** What Python's `analysis` request answers: the `AnalysisSummary` with objects where it has Maps. */
type AnalysisJson = Omit<AnalysisSummary, 'degree' | 'chainLength'> & {
  degree: Record<string, { in: number; out: number }>;
  chainLength: Record<string, number>;
};

/** The words the load shows for each stage the worker reports. */
const STAGE_TEXT: Record<string, string> = {
  parsing: 'Reading the project…',
  building: 'Building the dependency model…',
  preparing: 'Preparing the evaluation…',
};

export interface WorkerServiceOptions {
  /** Where Pyodide is served from (the browser's `BASE_URL + 'pyodide/'`); the default suits Node. */
  pythonIndexURL?: string;
  /** Told when the Python runtime starts loading, is ready or fails. */
  onPythonStatus?: (status: PythonStatus) => void;
  /** The connection to the worker; the shared one (`pythonConnection`) unless a test supplies its own. */
  client?: WorkerClient;
  /** The in-process service the TypeScript engine of the What if tab is answered by; one is made when it is first needed. */
  typescript?: () => ProjectService;
}

const abortError = (): Error => Object.assign(new Error('Load cancelled'), { name: 'AbortError' });

/** Sets become arrays on the way to Python, which reads the filter as plain JSON. */
const asJson = (value: unknown): string => JSON.stringify(value, (_key, item: unknown) => (item instanceof Set ? [...item] : item));

export function createWorkerProjectService(options: WorkerServiceOptions = {}): ProjectService {
  const engineModule = (): Promise<typeof import('./pythonEngine')> => import('./pythonEngine');
  const clientFor = async (): Promise<WorkerClient> => options.client ?? (await engineModule()).pythonConnection();
  let engineId: number | null = null;
  let analysisPromise: Promise<AnalysisSummary> | null = null;
  let loadedXml: string | null = null;
  let typescript: { xml: string; ready: Promise<ProjectService> } | null = null;
  let runtimeStarted = false;

  const loaded = (): number => {
    if (engineId === null) throw new Error('No project loaded');
    return engineId;
  };
  /** One request about the loaded project, answered as parsed JSON. The id is taken now, so an answer is always about the project asked of. */
  const ask = async <Reply,>(request: Record<string, unknown>): Promise<Reply> => {
    const target = loaded();
    const client = await clientFor();
    return JSON.parse(String(await client.request({ kind: 'ask', engineId: target, request: asJson(request) }))) as Reply;
  };
  const typescriptService = (): Promise<ProjectService> => {
    const xml = loadedXml;
    if (xml === null) throw new Error('No project loaded');
    if (typescript?.xml !== xml) {
      const service = (options.typescript ?? createInProcessProjectService)();
      typescript = { xml, ready: service.load(xml).then(() => service) };
    }
    return typescript.ready;
  };

  return {
    async load(xml, loadOptions: LoadOptions = {}) {
      const { signal, onProgress } = loadOptions;
      if (signal?.aborted) throw abortError();
      const [client, engines] = await Promise.all([clientFor(), engineModule()]);
      if (!runtimeStarted) options.onPythonStatus?.({ kind: 'loading' });
      onProgress?.('Starting Python…');
      let version: string;
      try {
        version = String(await client.request({ kind: 'init', indexURL: options.pythonIndexURL }));
      } catch (error) {
        options.onPythonStatus?.({ kind: 'error', message: error instanceof Error ? error.message : String(error) });
        throw error;
      }
      if (!runtimeStarted) { runtimeStarted = true; options.onPythonStatus?.({ kind: 'ready', version }); }
      if (signal?.aborted) throw abortError();
      const next = engines.allocateEngineId();
      const forget = (): void => { void client.request({ kind: 'destroy', engineId: next }).catch(() => undefined); };
      let catalogueJson: CatalogueJson;
      try {
        await client.request({ kind: 'loadXml', engineId: next, xml }, { onProgress: (stage) => onProgress?.(STAGE_TEXT[stage] ?? stage) });
        onProgress?.('Collecting the project…');
        catalogueJson = JSON.parse(String(await client.request({ kind: 'ask', engineId: next, request: asJson({ kind: 'catalogue' }) }))) as CatalogueJson;
      } catch (error) {
        forget();
        throw error;
      }
      if (signal?.aborted) { forget(); throw abortError(); }
      const previous = engineId;
      engineId = next;
      loadedXml = xml;
      analysisPromise = null;
      typescript = null;
      if (previous !== null) void client.request({ kind: 'destroy', engineId: previous }).catch(() => undefined);
      return catalogueOf(catalogueJson);
    },
    view(request: ViewRequest): Promise<View> { return ask({ kind: 'view', filter: request }); },
    analysis() {
      loaded();
      if (!analysisPromise) {
        const pending = ask<AnalysisJson>({ kind: 'analysis' }).then(summaryOf);
        analysisPromise = pending;
        pending.catch(() => { if (analysisPromise === pending) analysisPromise = null; }); // asked again next time
      }
      return analysisPromise;
    },
    node(id: string, filter: NodeFilter): Promise<NodeDetail> { return ask({ kind: 'node', id, filter }); },
    link(from: string, to: string, filter: NodeFilter): Promise<FormLink> { return ask({ kind: 'link', from, to, filter }); },
    edges(query: string, filter: NodeFilter, limit: number): Promise<EdgesPage> { return ask({ kind: 'edges', query, filter, limit }); },
    async evaluate(context: EvaluateContext): Promise<EvaluationReply> {
      const { engine, ...whatIfContext } = context;
      if (engine !== 'python') return (await typescriptService()).evaluate(context);
      const { localIsoDate } = await engineModule();
      return ask<EvaluationReply>({ kind: 'evaluate', context: { ...whatIfContext, today: whatIfContext.today ?? localIsoDate() } });
    },
    fieldStructure(id: string, derive: boolean, event: string | null = null): Promise<FieldStructure> { return ask({ kind: 'fieldStructure', id, derive, event }); },
    csv(types?: readonly DepType[]): Promise<string> { return ask<string>({ kind: 'csv', ...(types ? { types } : {}) }); },
  };
}

function catalogueOf(json: CatalogueJson): Catalogue {
  const { parsed } = json;
  return {
    parsed,
    byVar: new Map<string, Field>([...parsed.fields, ...json.syntheticFields].map((field) => [field.variable, field])),
    ghosts: new Map(json.ghosts.map((node) => [node.variable, node])),
    formNodes: new Map(json.formNodes.map((node) => [node.variable, node])),
    logicNodes: new Map(json.logicNodes.map((node) => [node.variable, node])),
    formsById: new Map<string, Form>(parsed.forms.map((form) => [form.id, form])),
    counts: json.counts,
    flags: new Map(Object.entries(json.flags)),
    smartNames: json.smartNames,
  };
}

function summaryOf(json: AnalysisJson): AnalysisSummary {
  return { ...json, degree: new Map(Object.entries(json.degree)), chainLength: new Map(Object.entries(json.chainLength)) };
}
