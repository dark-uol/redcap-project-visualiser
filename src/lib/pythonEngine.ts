/* The Python core (python/redcap_display) as the app sees it: Pyodide runs in a Web Worker (pythonWorker.ts) and this is its connector. Pure: no Solid, no DOM. */
import type { WhatIfValue } from './whatIf';
import { createWorkerClient, createWorkerHandler } from './pythonProtocol';
import type { WorkerClient, WorkerReply } from './pythonProtocol';
import { createPythonBackend } from './pythonRuntime';
import type { PythonRuntimeOptions } from './pythonRuntime';

export { loadPythonRuntime } from './pythonRuntime';
export type { PythonRuntimeOptions } from './pythonRuntime';

/**
 * Values of repeating forms, which only the Python engine understands: event id ('' for no events) -> form id -> instance number -> variable -> value.
 * A field of a repeating form listed here gets one result per instance, keyed `variable#instance`.
 */
export type InstanceValues = Readonly<Record<string, Readonly<Record<string, Readonly<Record<number, Readonly<Record<string, WhatIfValue>>>>>>>>;

/** The local date as `YYYY-MM-DD`, from the JavaScript clock, so "today" is the user's whatever time zone Pyodide assumes. */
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
    worker.onerror = function failed(event: ErrorEvent): void { remote.failAll('The Python worker failed: ' + (event.message || 'it could not be started')); };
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
