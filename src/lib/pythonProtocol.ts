/**
 * The message protocol between the main thread and the Python worker. Pure (no Worker, no Pyodide, no DOM), so it can be
 * tested without either: the connector side is a client that numbers requests and matches replies, the worker side a
 * handler that runs one request at a time. Each is given its transport as a function.
 */

/** What the worker's Python backend does. All arguments and results are JSON text or plain values. */
export interface PythonBackend {
  /** Load the runtime (once); answers the Python version, e.g. "3.14.2". `indexURL` is where Pyodide is served from (browser). */
  init(indexURL: string | undefined): Promise<string>;
  /** Build the engine `engineId` for a project (`metadata` is JSON). */
  load(engineId: number, metadata: string): void;
  /** Evaluate for engine `engineId` (`context` is JSON); answers the engine's JSON result. */
  evaluate(engineId: number, context: string): string;
  destroy(engineId: number): void;
  /** Parse a project from its ODM XML and build the engine `engineId` (model and queries) in the worker; `onProgress` is told each stage as it begins. */
  loadXml(engineId: number, xml: string, onProgress?: (stage: string) => void): void;
  /** Answer one request about the loaded project (`request` is JSON, see `Engine.handle`); answers JSON text. */
  ask(engineId: number, request: string): string;
}

export type WorkerRequestBody =
  | { kind: 'init'; indexURL?: string }
  | { kind: 'load'; engineId: number; metadata: string }
  | { kind: 'evaluate'; engineId: number; context: string }
  | { kind: 'destroy'; engineId: number }
  | { kind: 'loadXml'; engineId: number; xml: string }
  | { kind: 'ask'; engineId: number; request: string };

/**
 * `latestKey` is set on a request that asked for `latestOnly`: requests with the same key supersede one another, so the worker may skip
 * a queued one (answering `stale`) once a newer one with that key has arrived.
 */
export type WorkerRequest = WorkerRequestBody & { id: number; latestKey?: string };

/**
 * A reply echoes the id of its request. Errors cross as `{error: true, message}`; the handler never throws. A request that reports
 * progress (a load) first sends any number of `{id, progress}` messages, then its one result or error.
 */
export type WorkerReply = { id: number; result: unknown } | { id: number; stale: true } | { id: number; error: true; message: string } | { id: number; progress: string };

/** The rejection of a request whose reply arrived after a newer request of the same kind (one that asked for `latestOnly`). */
export class StaleReplyError extends Error {
  constructor(readonly kind: string) {
    super('Superseded by a newer ' + kind + ' request');
    this.name = 'StaleReplyError';
  }
}

/** Worker side: answer one request at a time, in arrival order, whatever the backend takes to answer (loading is async). */
export function createWorkerHandler(backend: PythonBackend): (request: WorkerRequest, onProgress?: (reply: WorkerReply) => void) => Promise<WorkerReply> {
  let queue: Promise<unknown> = Promise.resolve();
  const newestOfKey = new Map<string, number>(); // the highest id that has arrived per `latestKey`
  async function run(request: WorkerRequest, onProgress?: (reply: WorkerReply) => void): Promise<unknown> {
    switch (request.kind) {
      case 'init': return backend.init(request.indexURL);
      case 'load': backend.load(request.engineId, request.metadata); return null;
      case 'evaluate': return backend.evaluate(request.engineId, request.context);
      case 'destroy': backend.destroy(request.engineId); return null;
      case 'loadXml':
        backend.loadXml(request.engineId, request.xml, onProgress ? function report(stage: string): void { onProgress({ id: request.id, progress: stage }); } : undefined);
        return null;
      case 'ask': return backend.ask(request.engineId, request.request);
    }
  }
  return function handle(request: WorkerRequest, onProgress?: (reply: WorkerReply) => void): Promise<WorkerReply> {
    if (request.latestKey !== undefined) newestOfKey.set(request.latestKey, Math.max(request.id, newestOfKey.get(request.latestKey) ?? 0));
    const reply = queue.then(function answer(): Promise<WorkerReply> {
      // a newer request of the same key is already queued: this answer would be dropped, so do not work it out
      if (request.latestKey !== undefined && (newestOfKey.get(request.latestKey) ?? 0) > request.id) return Promise.resolve({ id: request.id, stale: true });
      return run(request, onProgress).then(
        function succeeded(result): WorkerReply { return { id: request.id, result }; },
        function failed(error: unknown): WorkerReply { return { id: request.id, error: true, message: error instanceof Error ? error.message : String(error) }; },
      );
    });
    queue = reply;
    return reply;
  };
}

export interface WorkerClient {
  /**
   * Send a request and resolve with its result; reject with the worker's error message. With `latestOnly`, a reply that arrives
   * after a newer `latestOnly` request of the same kind (or of the same `supersedeKey`, for kinds like `ask` that carry several questions)
   * was sent is dropped and the promise rejects with `StaleReplyError`; the worker also skips the older one if it is still queued.
   */
  request(body: WorkerRequestBody, options?: { latestOnly?: boolean; supersedeKey?: string; onProgress?: (stage: string) => void }): Promise<unknown>;
  /** Feed a reply from the transport. A reply with an unknown id (already settled) is ignored. */
  receive(reply: WorkerReply): void;
  /** The transport died (worker crashed or failed to load): reject every pending request so nothing waits forever. */
  failAll(message: string): void;
}

/** Main-thread side: number requests, match replies by id, drop stale ones. */
export function createWorkerClient(send: (request: WorkerRequest) => void): WorkerClient {
  let nextId = 1;
  const pending = new Map<number, { kind: string; key: string; latestOnly: boolean; onProgress?: (stage: string) => void; resolve(value: unknown): void; reject(error: Error): void }>();
  const latestIdOfKind = new Map<string, number>();
  return {
    request(body, options = {}) {
      const id = nextId++;
      const latestOnly = options.latestOnly === true;
      const key = options.supersedeKey ?? body.kind;
      if (latestOnly) latestIdOfKind.set(key, id);
      return new Promise<unknown>(function register(resolve, reject) {
        pending.set(id, { kind: body.kind, key, latestOnly, onProgress: options.onProgress, resolve, reject });
        send((latestOnly ? { ...body, id, latestKey: key } : { ...body, id }) as WorkerRequest);
      });
    },
    receive(reply) {
      const entry = pending.get(reply.id);
      if (!entry) return;
      if ('progress' in reply) { entry.onProgress?.(reply.progress); return; }
      pending.delete(reply.id);
      if ('stale' in reply || (entry.latestOnly && (latestIdOfKind.get(entry.key) ?? 0) > reply.id)) entry.reject(new StaleReplyError(entry.key));
      else if ('error' in reply) entry.reject(new Error(reply.message));
      else entry.resolve(reply.result);
    },
    failAll(message) {
      const entries = [...pending.values()];
      pending.clear();
      entries.forEach((entry) => entry.reject(new Error(message)));
    },
  };
}
