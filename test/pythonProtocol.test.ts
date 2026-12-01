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
