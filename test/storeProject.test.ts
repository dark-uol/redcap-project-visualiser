/* The store's use of the project service: the load lifecycle, the lazy analysis, the async view and the detail panel's answers.
   The service module is wrapped so a test can hold an answer back and release it later, in any order. */
import sampleRaw from '../public/sample/sample.xml?raw';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flush } from 'solid-js';
import * as store from '../src/store';
import { turn, untilSettled } from './storeHelpers';

vi.mock('../src/lib/renderers', () => ({
  renderDot: vi.fn(), renderMermaid: vi.fn(), renderEngine: vi.fn(async () => null),
}));

/** Answers a test holds back: each queue entry is a promise the next request of that kind waits for. */
const holds = vi.hoisted(() => ({ load: [] as Promise<void>[], view: [] as Promise<void>[], analysis: [] as Promise<void>[] }));

vi.mock('../src/lib/workerProjectService', async (importOriginal) => {
  const original = await importOriginal<typeof import('../src/lib/workerProjectService')>();
  return {
    ...original,
    createWorkerProjectService(options?: Parameters<typeof original.createWorkerProjectService>[0]) {
      const real = original.createWorkerProjectService(options);
      return {
        ...real,
        load: async (xml: string, options?: { signal?: AbortSignal }) => { await holds.load.shift(); return real.load(xml, options); },
        view: async (request: Parameters<typeof real.view>[0]) => { await holds.view.shift(); return real.view(request); },
        analysis: async () => { await holds.analysis.shift(); return real.analysis(); },
      };
    },
  };
});

const sampleXml: string = sampleRaw;

const deferred = (): { promise: Promise<void>; release: () => void } => {
  let release!: () => void;
  const promise = new Promise<void>((resolve) => { release = resolve; });
  return { promise, release };
};

beforeEach(async () => {
  holds.load.length = 0; holds.view.length = 0; holds.analysis.length = 0;
  await store.loadText(sampleXml, 'sample');
  await untilSettled(store);
  store.setInstances(false);
  await untilSettled(store);
});

describe('load lifecycle', () => {
  it('shows an in-flight state while loading and clears it on success', async () => {
    const hold = deferred();
    holds.load.push(hold.promise);
    const loading = store.loadText(sampleXml, 'again');
    flush();
    expect(store.loading()).toBe(true);
    expect(store.catalogue()).not.toBeNull(); // the previous project stays on screen
    hold.release();
    await loading;
    flush();
    expect(store.loading()).toBe(false);
    expect(store.fileBase()).toBe('again');
  });

  it('a second drop cancels the first: only the second project is committed, whichever finishes last', async () => {
    const first = deferred();
    holds.load.push(first.promise); // the first load waits; the second does not
    const firstLoad = store.loadText(sampleXml, 'first');
    const secondLoad = store.loadText(sampleXml, 'second');
    await secondLoad;
    const afterSecond = store.catalogue();
    first.release();
    await firstLoad;
    flush();
    expect(store.fileBase()).toBe('second');
    expect(store.catalogue()).toBe(afterSecond);
    expect(store.loading()).toBe(false);
    expect(store.loadError()).toBe(''); // the cancelled load is not an error
  });

  it('a failed load changes nothing: not the project, the navigation, the view settings or the history', async () => {
    store.selection.setTab('matrix');
    store.selection.setLevel('field');
    store.presentation.setDir('TD');
    await untilSettled(store);
    const before = store.catalogue();
    const view = store.view();
    const replace = vi.spyOn(history, 'replaceState');
    const push = vi.spyOn(history, 'pushState');
    await store.loadText('<not xml', 'bad');
    flush();
    expect(store.loadError()).not.toBe('');
    expect(store.loading()).toBe(false);
    expect(store.catalogue()).toBe(before);
    expect(store.view()).toBe(view);
    expect(store.selection.tab()).toBe('matrix');
    expect(store.selection.level()).toBe('field');
    expect(store.presentation.dir()).toBe('TD');
    expect(store.fileBase()).toBe('sample');
    expect(replace).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
    replace.mockRestore();
    push.mockRestore();
  });

  it('a successful load bumps the history sequence: an old entry no longer applies', async () => {
    const push = vi.spyOn(history, 'pushState');
    store.selection.setTab('matrix');
    await untilSettled(store);
    const staleState = push.mock.calls.at(-1)![0] as { m: number };
    store.selection.setTab('deps');
    await untilSettled(store);
    await store.loadText(sampleXml, 'next');
    await untilSettled(store);
    window.dispatchEvent(new PopStateEvent('popstate', { state: staleState }));
    flush();
    expect(store.selection.tab()).toBe('graph'); // reset by the load; the stale entry was ignored
    push.mockRestore();
  });
});

describe('view', () => {
  it('drops an older view answer that arrives after a newer one', async () => {
    const slow = deferred();
    holds.view.push(slow.promise); // the next view request is held back
    store.selection.setLevel('field');
    flush();
    await turn();
    store.selection.setLevel('event'); // a newer request, answered at once
    await untilSettled(store);
    expect(store.view()!.level).toBe('event');
    slow.release();
    await turn();
    await turn();
    expect(store.view()!.level).toBe('event');
    expect(store.currentView()).toBe(store.view());
  });

  it('keeps showing the previous view while a new one is in flight, but draws only the current one', async () => {
    const slow = deferred();
    const before = store.view();
    holds.view.push(slow.promise);
    store.selection.setLevel('field');
    flush();
    await turn();
    expect(store.view()).toBe(before);
    expect(store.currentView()).toBeNull();
    expect(store.dotSrc()).toBe('');
    slow.release();
    await untilSettled(store);
    expect(store.view()!.level).toBe('field');
  });

  it('drops a view answered for the previous project', async () => {
    const slow = deferred();
    holds.view.push(slow.promise);
    store.selection.setLevel('field');
    flush();
    await turn();
    await store.loadText(sampleXml, 'next');
    await untilSettled(store);
    const current = store.view();
    slow.release();
    await turn();
    expect(store.view()).toBe(current);
  });
});

describe('lazy analysis', () => {
  it('is not requested at load, only when the Analysis or Fields tab needs it, and every part is pending until then', async () => {
    expect(store.analysis().pending).toEqual({ degrees: true, structure: true, references: true });
    await turn();
    expect(store.analysis().pending.degrees).toBe(true);
    store.selection.setTab('analysis');
    flush();
    expect(store.analysis().pending.degrees).toBe(true); // asked, not yet answered
    await vi.waitFor(() => expect(store.analysis().pending).toEqual({ degrees: false, structure: false, references: false }));
    expect(store.analysis().degree.size).toBeGreaterThan(0);
  });

  it('the Fields tab asks too', async () => {
    store.selection.setTab('fields');
    await vi.waitFor(() => expect(store.analysis().pending.degrees).toBe(false));
  });

  it('drops an analysis answered for the previous project', async () => {
    const slow = deferred();
    holds.analysis.push(slow.promise);
    store.selection.setTab('analysis');
    flush();
    await turn();
    await store.loadText(sampleXml, 'next');
    await untilSettled(store);
    expect(store.analysis().pending.degrees).toBe(true); // reset by the load
    slow.release();
    await turn();
    await turn();
    expect(store.analysis().pending.degrees).toBe(true); // the old answer was ignored
  });
});

describe('detail panel answers', () => {
  it('asks the service about the selected id and keeps the answer for the current filter', async () => {
    const field = store.catalogue()!.parsed.fields.find((candidate) => candidate.calc)!.variable;
    expect(store.nodeReply(field)).toBeUndefined();
    store.selection.setSelected(field);
    await vi.waitFor(() => expect(store.nodeReply(field)).toBeDefined());
    expect(store.nodeReply(field)!.incoming.length).toBeGreaterThan(0);
    store.filters.setShowMissing(false); // a different filter key: asked again
    flush();
    expect(store.nodeReply(field)).toBeUndefined();
    await vi.waitFor(() => expect(store.nodeReply(field)).toBeDefined());
  });

  it('asks about a form for a selected form box, and about a form-to-form link for a selected edge', async () => {
    const forms = store.catalogue()!.parsed.forms;
    store.selection.setSelected('@form:' + forms[0]!.id);
    await vi.waitFor(() => expect(store.nodeReply(forms[0]!.id)).toBeDefined());
    store.selection.setSelectedEdge({ from: forms[0]!.id, to: forms[1]!.id });
    await vi.waitFor(() => expect(store.linkReply(forms[0]!.id, forms[1]!.id)).toBeDefined());
  });

  it('forgets the answers when a new project is loaded', async () => {
    const field = store.catalogue()!.parsed.fields[0]!.variable;
    store.selection.setSelected(field);
    await vi.waitFor(() => expect(store.nodeReply(field)).toBeDefined());
    await store.loadText(sampleXml, 'next');
    await untilSettled(store);
    expect(store.nodeReply(field)).toBeUndefined();
  });
});
