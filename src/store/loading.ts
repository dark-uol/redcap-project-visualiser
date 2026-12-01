/* Loading a project: from pasted or dropped text, the bundled sample, or a File. The load is asynchronous: while it is in flight the
   previous project (if any) stays on screen, a second load cancels the first, and nothing resets unless the load succeeds. */
import { allTypesOn, DEFAULT_DIRECTION, DEFAULT_INSTANCES, DEFAULT_LINE_WIDTHS, DEFAULT_RENDERER, errorMessage } from './common';
import type { createNavigation } from './navigation';
import type { createProjectRequests } from './requests';
import type { State } from './state';
import type { ProjectService } from '../lib/projectService';

export function createLoading(
  state: State,
  navigation: ReturnType<typeof createNavigation>,
  requests: ReturnType<typeof createProjectRequests>,
  service: ProjectService,
) {
  const {
    setCatalogue, setLoading, setLoadStage, setFileBase, setLoadError, setExplore, setExpanded, nextModelSequence,
  } = state;
  const { setFormQ, setFormsOn, setEventsOn, setCrossOnly, setInstanceOnly, setTypesOn } = state.rawFilters;
  const { setDir, setRenderer, setLineWidths } = state.presentation;
  const { rawSetInstances: setInstances } = state;
  const { resetNav } = navigation;
  const { clearValues, setMode, setEvent, setField } = state.whatIf;

  let loadToken = 0;
  let current: AbortController | null = null;

  async function loadText(text: string, name?: string): Promise<void> {
    const token = ++loadToken;
    current?.abort();
    const controller = new AbortController();
    current = controller;
    setLoading(true);
    setLoadStage('');
    try {
      const loaded = await service.load(text, { name, signal: controller.signal, onProgress: (stage) => { if (token === loadToken) setLoadStage(stage); } });
      if (token !== loadToken) return; // a later load took over
      // Everything below runs in one synchronous block, so no render sees the new catalogue with the old project's state.
      nextModelSequence();
      setLoadError('');
      setFileBase((name || loaded.parsed.projectName).replace(/\.xml$/i, '').replace(/[^\w.-]+/g, '_') || 'redcap');
      resetNav(); setFormQ(''); setFormsOn({}); setEventsOn({}); setCrossOnly(false); setInstanceOnly(false);
      setExplore(null); setExpanded(new Set<string>());
      setTypesOn(allTypesOn());
      // View settings reset with a new project too, so they do not leak from one file to the next.
      setDir(DEFAULT_DIRECTION); setRenderer(DEFAULT_RENDERER); setInstances(DEFAULT_INSTANCES);
      setLineWidths(DEFAULT_LINE_WIDTHS);
      clearValues(); setMode('form'); setEvent(null); setField(null);
      requests.resetAnswers();
      setCatalogue(loaded);
    } catch (e) {
      if (token === loadToken) setLoadError(errorMessage(e));
    } finally {
      if (token === loadToken) { setLoading(false); setLoadStage(''); }
    }
  }
  async function loadSample(): Promise<void> {
    try {
      const res = await fetch(import.meta.env.BASE_URL + 'sample/sample.xml');
      if (!res.ok) throw new Error('HTTP ' + res.status);
      await loadText(await res.text(), 'sample');
    } catch (e) {
      setLoadError('Could not load sample/sample.xml (' + errorMessage(e) + ').');
    }
  }
  function readFile(f: File): void {
    const r = new FileReader();
    r.onload = () => { void loadText(String(r.result), f.name); };
    r.onerror = () => setLoadError('Could not read file');
    r.readAsText(f);
  }

  return { loadText, loadSample, readFile };
}
