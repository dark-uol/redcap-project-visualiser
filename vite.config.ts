import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { defineConfig, loadEnv } from 'vite';
import type { Plugin } from 'vite';
import solid from '@solidjs/vite-plugin';

// GitHub Pages serves project sites from a sub-path (e.g. /repo-name/). The deploy
// workflow passes it as BASE_PATH; locally it is unset and the app is served from '/'.
function normalizeBase(raw: string | undefined): string {
  const trimmed = (raw ?? '').replace(/^\/+|\/+$/g, '');
  return trimmed === '' ? '/' : '/' + trimmed + '/';
}

// The files Pyodide fetches at run time. Self-hosted from the npm package so the app stays client-only and works offline;
// the Python sources are not here: they are bundled as text (src/lib/pythonEngine.ts).
const PYODIDE_FILES: Record<string, string> = {
  'pyodide.asm.mjs': 'text/javascript',
  'pyodide.asm.wasm': 'application/wasm',
  'python_stdlib.zip': 'application/zip',
  'pyodide-lock.json': 'application/json',
};

/** Serves the Pyodide runtime at /pyodide/ in development and copies it to dist/pyodide/ in a build. */
function pyodideRuntime(): Plugin {
  const directory = dirname(createRequire(import.meta.url).resolve('pyodide/package.json')); // wherever node_modules is (a git worktree shares its parent's)
  let runtimeBase = '/';
  return {
    name: 'pyodide-runtime',
    configResolved(config) { runtimeBase = config.base; },
    configureServer(server) {
      server.middlewares.use('/pyodide/', function servePyodide(request, response, next) {
        const name = (request.url ?? '').split('?')[0]!.replace(/^\//, '');
        const type = PYODIDE_FILES[name];
        if (!type) return next();
        response.setHeader('Content-Type', type);
        response.end(readFileSync(join(directory, name)));
      });
    },
    // Preview serves dist/ with the long-lived headers a real host should send (see README, "Hosting").
    configurePreviewServer(server) {
      server.middlewares.use(function cacheHeaders(request, response, next) {
        const path = (request.url ?? '').split('?')[0]!;
        if (/\/(pyodide|assets)\/[^/]+$/.test(path)) response.setHeader('Cache-Control', 'public, max-age=31536000, immutable');
        next();
      });
    },
    // Hints so the browser starts fetching the runtime while the page's own scripts load. Hrefs follow `base` (BASE_PATH).
    transformIndexHtml: {
      order: 'post',
      handler(_html, context) {
        if (!context.bundle) return []; // dev server: no hints
        const base = context.server?.config.base ?? runtimeBase;
        return [
          { tag: 'link', injectTo: 'head', attrs: { rel: 'modulepreload', href: base + 'pyodide/pyodide.asm.mjs' } },
          { tag: 'link', injectTo: 'head', attrs: { rel: 'preload', as: 'fetch', type: 'application/wasm', crossorigin: '', href: base + 'pyodide/pyodide.asm.wasm' } },
          { tag: 'link', injectTo: 'head', attrs: { rel: 'preload', as: 'fetch', type: 'application/zip', crossorigin: '', href: base + 'pyodide/python_stdlib.zip' } },
        ];
      },
    },
    generateBundle() {
      Object.keys(PYODIDE_FILES).forEach((name) => {
        this.emitFile({ type: 'asset', fileName: 'pyodide/' + name, source: readFileSync(join(directory, name)) });
      });
    },
  };
}

export default defineConfig(function configure({ mode }) {
  const environment = loadEnv(mode, '.', '');
  return {
    base: normalizeBase(environment.BASE_PATH),
    plugins: [solid(), pyodideRuntime()],
    // the Python worker imports pyodide dynamically, which needs an ES-module worker
    worker: { format: 'es' as const },
  };
});
