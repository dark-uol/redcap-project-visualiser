/* The Python evaluation core (python/redcap_display) as the app sees it: Pyodide runs in a Web Worker (pythonWorker.ts) and this is its connector. Pure: no Solid, no DOM. */
import type { ParsedODM } from './types';
import { evaluationResults } from './whatIf';
import type { EvaluationReply, VisibilityInfo, WhatIfContext, WhatIfValue } from './whatIf';
import { createWorkerClient, createWorkerHandler } from './pythonProtocol';
import type { WorkerClient, WorkerReply } from './pythonProtocol';
import { createPythonBackend } from './pythonRuntime';
import type { PythonRuntimeOptions } from './pythonRuntime';

export { loadPythonRuntime } from './pythonRuntime';
export type { PythonRuntimeOptions } from './pythonRuntime';

/** The part of a parsed project the Python engine reads: the TypeScript parser stays the only XML parser. */
export function pythonMetadata(parsed: ParsedODM): unknown {
  return {
    forms: parsed.forms.map((form) => ({ id: form.id, label: form.label, repeating: form.repeating })),
    fields: parsed.fields.map((item) => ({
      variable: item.variable, type: item.type, form: item.form, branching: item.branching, annotation: item.annotation, calc: item.calc,
      validation: item.validation ?? '', choices: item.choices.map((choice) => ({ code: choice.code, label: choice.label })),
      ...(item.synthetic ? { synthetic: true } : {}),
    })),
    formLogic: parsed.formLogic,
    events: parsed.events.map((event) => ({ id: event.id, label: event.label, arm: event.arm, armName: event.armName, forms: event.forms, repeating: event.repeating })),
    repeatingInstruments: parsed.repeatingInstruments,
    missingDataCodes: parsed.missingDataCodes ?? [],
    missingDataLabels: parsed.missingDataLabels ?? {},
  };
}

/**
 * Values of repeating forms, which only the Python engine understands: event id ('' for no events) -> form id -> instance number -> variable -> value.
 * A field of a repeating form listed here gets one result per instance, keyed `variable#instance`.
 */
export type InstanceValues = Readonly<Record<string, Readonly<Record<string, Readonly<Record<number, Readonly<Record<string, WhatIfValue>>>>>>>>;

/** What the Python engine evaluates: the what-if context, plus the instances of repeating forms. */
export interface PythonContext extends WhatIfContext {
  instances?: InstanceValues;
}

export interface PythonVisibilityEngine {
  /** One request to the worker per evaluation; the result has the shape `evaluateVisibility` returns. */
  evaluate(context: PythonContext): Promise<Map<string, VisibilityInfo>>;
  /** The same request, answered as the plain record the worker sends: results, blank fields, derived values and judged parts. */
  evaluateFull(context: PythonContext): Promise<EvaluationReply>;
  /** The Python version the core runs on, e.g. "3.14.2". */
  readonly pythonVersion: string;
  destroy(): void;
}

/** The local date as `YYYY-MM-DD`, from the JavaScript clock, so "today" matches the TypeScript engine whatever time zone Pyodide assumes. */
export function localIsoDate(): string {
  const now = new Date();
  return String(now.getFullYear()).padStart(4, '0') + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
}

let client: WorkerClient | null = null;

/** The one connection to the Python runtime: a Web Worker in the browser, the same protocol in-process where there is none (Node). */
export function pythonConnection(): WorkerClient {
  if (client) return client;
  if (typeof Worker === 'undefined') {
    const handle = createWorkerHandler(createPythonBackend());
    const inProcess: WorkerClient = createWorkerClient(function send(request) {
      const deliver = (answer: WorkerReply): void => { queueMicrotask(function receiveAnswer() { inProcess.receive(answer); }); };
      void handle(request, deliver).then(deliver);
    });
    client = inProcess;
  } else {
    const worker = new Worker(new URL('./pythonWorker.ts', import.meta.url), { type: 'module' });
    const remote: WorkerClient = createWorkerClient(function send(request) { worker.postMessage(request); });
    worker.onmessage = function receive(event: MessageEvent<WorkerReply>): void { remote.receive(event.data); };
    client = remote;
  }
  return client;
}

/** Start the worker and load Pyodide now (page load), so the first evaluation does not wait for it. Never rejects. */
export function preloadPythonRuntime(options: PythonRuntimeOptions = {}): Promise<void> {
  return pythonConnection().request({ kind: 'init', indexURL: options.indexURL }).then(() => undefined, () => undefined);
}

let nextEngineId = 1;

/** An id for a new engine in the worker; every user of the connection takes theirs here, so they never collide. */
export function allocateEngineId(): number { return nextEngineId++; }

/** Build an engine for one project. The runtime loads (or is already loading) in the worker; evaluation is a request to it. */
export async function createPythonVisibility(parsed: ParsedODM, options: PythonRuntimeOptions = {}): Promise<PythonVisibilityEngine> {
  const connected = pythonConnection();
  const pythonVersion = String(await connected.request({ kind: 'init', indexURL: options.indexURL }));
  const engineId = allocateEngineId();
  await connected.request({ kind: 'load', engineId, metadata: JSON.stringify(pythonMetadata(parsed)) });
  async function evaluateFull(context: PythonContext): Promise<EvaluationReply> {
    const text = String(await connected.request({ kind: 'evaluate', engineId, context: JSON.stringify({ ...context, today: context.today ?? localIsoDate() }) }));
    return JSON.parse(text) as EvaluationReply;
  }
  return {
    pythonVersion,
    evaluateFull,
    evaluate: async function evaluate(context: PythonContext): Promise<Map<string, VisibilityInfo>> {
      return evaluationResults(await evaluateFull(context));
    },
    destroy: function destroy(): void { void connected.request({ kind: 'destroy', engineId }).catch(() => undefined); },
  };
}
