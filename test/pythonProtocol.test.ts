import { describe, expect, it } from 'vitest';
import { StaleReplyError, createWorkerClient, createWorkerHandler } from '../src/lib/pythonProtocol';
import type { PythonBackend, WorkerReply, WorkerRequest } from '../src/lib/pythonProtocol';

function backendWith(overrides: Partial<PythonBackend> = {}): PythonBackend {
  return { init: async () => '3.14.0', load: () => undefined, evaluate: (_engineId, context) => context, destroy: () => undefined, loadXml: () => undefined, ask: (_engineId, request) => request, ...overrides };
}

describe('worker handler', () => {
  it('echoes the request id and answers the backend result', async () => {
    const handle = createWorkerHandler(backendWith());
    expect(await handle({ id: 7, kind: 'init' })).toEqual({ id: 7, result: '3.14.0' });
    expect(await handle({ id: 8, kind: 'evaluate', engineId: 1, context: '{}' })).toEqual({ id: 8, result: '{}' });
  });

  it('runs requests one at a time, in order, even when an earlier one is slow', async () => {
    const log: string[] = [];
    let release: () => void = () => undefined;
    const handle = createWorkerHandler(backendWith({
      init: () => new Promise<string>((resolve) => { release = () => { log.push('init done'); resolve('v'); }; log.push('init start'); }),
      evaluate: () => { log.push('evaluate'); return '{}'; },
    }));
    const first = handle({ id: 1, kind: 'init' });
    const second = handle({ id: 2, kind: 'evaluate', engineId: 1, context: '{}' });
    await Promise.resolve();
    expect(log).toEqual(['init start']);
    release();
    await Promise.all([first, second]);
    expect(log).toEqual(['init start', 'init done', 'evaluate']);
  });

  it('turns a failure into an error reply and keeps serving', async () => {
    const handle = createWorkerHandler(backendWith({ load: () => { throw new Error('bad metadata'); } }));
    expect(await handle({ id: 1, kind: 'load', engineId: 1, metadata: '{' })).toEqual({ id: 1, error: true, message: 'bad metadata' });
    expect(await handle({ id: 2, kind: 'init' })).toEqual({ id: 2, result: '3.14.0' });
  });
});

describe('worker handler, superseded requests', () => {
  it('skips a queued latestKey request once a newer one with that key has arrived, and runs the rest', async () => {
    const asked: string[] = [];
    let release: () => void = () => undefined;
    const handle = createWorkerHandler(backendWith({
      init: () => new Promise<string>((resolve) => { release = () => resolve('v'); }),
      ask: (_engineId, request) => { asked.push(request); return request; },
    }));
    const blocker = handle({ id: 1, kind: 'init' });
    const oldView = handle({ id: 2, kind: 'ask', engineId: 1, request: 'view1', latestKey: 'view' });
    const edges = handle({ id: 3, kind: 'ask', engineId: 1, request: 'edges1', latestKey: 'edges' });
    const newView = handle({ id: 4, kind: 'ask', engineId: 1, request: 'view2', latestKey: 'view' });
    const unkeyed = handle({ id: 5, kind: 'ask', engineId: 1, request: 'node' });
    await Promise.resolve();
    release();
    expect(await Promise.all([blocker, oldView, edges, newView, unkeyed])).toEqual([
      { id: 1, result: 'v' }, { id: 2, stale: true }, { id: 3, result: 'edges1' }, { id: 4, result: 'view2' }, { id: 5, result: 'node' },
    ]);
    expect(asked).toEqual(['edges1', 'view2', 'node']);
  });

  it('answers a latestKey request that nothing newer follows', async () => {
    const handle = createWorkerHandler(backendWith());
    expect(await handle({ id: 1, kind: 'ask', engineId: 1, request: 'q', latestKey: 'view' })).toEqual({ id: 1, result: 'q' });
  });
});

describe('worker client', () => {
  function connected() {
    const sent: WorkerRequest[] = [];
    const client = createWorkerClient((request) => { sent.push(request); });
    return { sent, client };
  }

  it('numbers requests and matches replies by id, whatever order they arrive in', async () => {
    const { sent, client } = connected();
    const first = client.request({ kind: 'init' });
    const second = client.request({ kind: 'evaluate', engineId: 1, context: 'a' });
    expect(sent.map((request) => request.id)).toEqual([1, 2]);
    client.receive({ id: 2, result: 'second' });
    client.receive({ id: 1, result: 'first' });
    expect(await first).toBe('first');
    expect(await second).toBe('second');
  });

  it('rejects with the worker\'s error message', async () => {
    const { client } = connected();
    const failed = client.request({ kind: 'init' });
    client.receive({ id: 1, error: true, message: 'no wasm' });
    await expect(failed).rejects.toThrow('no wasm');
  });

  it('drops a reply older than the latest request of the same kind, when asked to', async () => {
    const { client } = connected();
    const older = client.request({ kind: 'evaluate', engineId: 1, context: 'a' }, { latestOnly: true });
    const newer = client.request({ kind: 'evaluate', engineId: 1, context: 'b' }, { latestOnly: true });
    const other = client.request({ kind: 'load', engineId: 1, metadata: '' }, { latestOnly: true });
    client.receive({ id: 1, result: 'a' });
    client.receive({ id: 2, result: 'b' });
    client.receive({ id: 3, result: null });
    await expect(older).rejects.toBeInstanceOf(StaleReplyError);
    expect(await newer).toBe('b');
    expect(await other).toBeNull();
  });

  it('supersedes by key, so different questions of one kind do not drop each other', async () => {
    const { sent, client } = connected();
    const view1 = client.request({ kind: 'ask', engineId: 1, request: 'v1' }, { latestOnly: true, supersedeKey: 'view' });
    const edges = client.request({ kind: 'ask', engineId: 1, request: 'e' }, { latestOnly: true, supersedeKey: 'edges' });
    const view2 = client.request({ kind: 'ask', engineId: 1, request: 'v2' }, { latestOnly: true, supersedeKey: 'view' });
    expect(sent.map((request) => request.latestKey)).toEqual(['view', 'edges', 'view']);
    client.receive({ id: 1, result: 'v1' });
    client.receive({ id: 2, result: 'e' });
    client.receive({ id: 3, result: 'v2' });
    await expect(view1).rejects.toBeInstanceOf(StaleReplyError);
    expect(await edges).toBe('e');
    expect(await view2).toBe('v2');
  });

  it('rejects with StaleReplyError when the worker says it skipped the request', async () => {
    const { client } = connected();
    const skipped = client.request({ kind: 'ask', engineId: 1, request: 'a' }, { latestOnly: true, supersedeKey: 'view' });
    client.receive({ id: 1, stale: true });
    await expect(skipped).rejects.toBeInstanceOf(StaleReplyError);
  });

  it('keeps every reply of a kind that did not ask for latestOnly', async () => {
    const { client } = connected();
    const older = client.request({ kind: 'evaluate', engineId: 1, context: 'a' });
    const newer = client.request({ kind: 'evaluate', engineId: 1, context: 'b' });
    client.receive({ id: 1, result: 'a' });
    client.receive({ id: 2, result: 'b' });
    expect([await older, await newer]).toEqual(['a', 'b']);
  });

  it('ignores a reply for an id it does not know', () => {
    const { client } = connected();
    const reply: WorkerReply = { id: 99, result: 1 };
    expect(() => client.receive(reply)).not.toThrow();
  });

  it('works end to end with a handler as the transport', async () => {
    const handle = createWorkerHandler(backendWith());
    const client = createWorkerClient((request) => { void handle(request).then(client.receive); });
    expect(await client.request({ kind: 'init' })).toBe('3.14.0');
    await expect(client.request({ kind: 'evaluate', engineId: 1, context: 'x' })).resolves.toBe('x');
  });
});
