/** Pyodide and the Python package (python/redcap_display). No Solid, no DOM: runs in the Python worker, or in-process under Node. */
import type { PythonBackend } from './pythonProtocol';

/**
 * The Python sources, read straight from python/ so the browser runs exactly the files the Python tests cover.
 * Vite inlines them as text; nothing here is a copy.
 */
const sources = import.meta.glob('../../python/redcap_display/*.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;

/** The slice of the Pyodide API used here, so the module needs no Pyodide types at import time. */
export interface PyodideRuntime {
  FS: { mkdirTree(path: string): void; writeFile(path: string, data: string): void };
  runPython(code: string): unknown;
  pyimport(name: string): { Engine: ((metadata: string) => PythonEngineProxy) & { from_xml(text: string, environment?: undefined, progress?: (stage: string) => void): PythonEngineProxy } };
}
export interface PythonEngineProxy {
  evaluate_json(context: string): string;
  handle_json(request: string): string;
  destroy(): void;
}

export interface PythonRuntimeOptions {
  /** Directory the Pyodide files are served from (browser). Left out under Node, where the package supplies them. */
  indexURL?: string;
}

const PACKAGE_ROOT = '/redcap_display_package';

let runtimePromise: Promise<PyodideRuntime> | null = null;

/** Load Pyodide once and put the Python package on its path. A failed load is not remembered, so the next call retries. */
export function loadPythonRuntime(options: PythonRuntimeOptions = {}): Promise<PyodideRuntime> {
  if (!runtimePromise) {
    runtimePromise = (async function load(): Promise<PyodideRuntime> {
      const { loadPyodide } = await import('pyodide');
      const runtime = (await loadPyodide(options.indexURL ? { indexURL: options.indexURL } : {})) as unknown as PyodideRuntime;
      runtime.FS.mkdirTree(PACKAGE_ROOT + '/redcap_display');
      Object.entries(sources).forEach(function writeSource([path, text]) {
        runtime.FS.writeFile(PACKAGE_ROOT + '/redcap_display/' + path.slice(path.lastIndexOf('/') + 1), text);
      });
      runtime.runPython('import sys\nsys.path.insert(0, "' + PACKAGE_ROOT + '")');
      return runtime;
    })();
    runtimePromise.catch(function forget() { runtimePromise = null; });
  }
  return runtimePromise;
}

/** The backend the worker (or the in-process fallback) runs requests against. */
export function createPythonBackend(): PythonBackend {
  const engines = new Map<number, PythonEngineProxy>();
  let runtime: PyodideRuntime | null = null;
  function loaded(): PyodideRuntime {
    if (!runtime) throw new Error('The Python runtime is not loaded');
    return runtime;
  }
  function engineFor(engineId: number): PythonEngineProxy {
    const engine = engines.get(engineId);
    if (!engine) throw new Error('No Python engine ' + engineId);
    return engine;
  }
  return {
    async init(indexURL) {
      runtime = await loadPythonRuntime(indexURL ? { indexURL } : {});
      return String(runtime.runPython('import sys\n".".join(map(str, sys.version_info[:3]))'));
    },
    load(engineId, metadata) {
      engines.set(engineId, loaded().pyimport('redcap_display').Engine(metadata));
    },
    evaluate(engineId, context) { return engineFor(engineId).evaluate_json(context); },
    loadXml(engineId, xml, onProgress) {
      engines.set(engineId, loaded().pyimport('redcap_display').Engine.from_xml(xml, undefined, onProgress));
    },
    ask(engineId, request) { return engineFor(engineId).handle_json(request); },
    destroy(engineId) {
      engines.get(engineId)?.destroy();
      engines.delete(engineId);
    },
  };
}
