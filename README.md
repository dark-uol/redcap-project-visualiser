# REDCap dependency graph

A SolidJS 2 + Vite app that draws the field, form and event dependencies of a REDCap project.

```
npm install
npm run dev      # dev server with hot reload (http://localhost:5173)
npm run build    # production build into dist/
```

One-time setup per clone: `git config core.hooksPath .githooks`. The pre-commit hook runs the typecheck (plus actionlint and zizmor when workflow files are staged); pre-push runs the tests, a build and an online zizmor audit. Needs `actionlint` (`brew install actionlint`) and `uvx` (`brew install uv`) for the workflow checks.

Opening `index.html` directly via `file://` is no longer supported: the app is built with Vite and needs to be served over http (`npm run dev`, or `npm run preview` / any static server pointed at `dist/`).

1. Export from REDCap: *Project Setup → Other Functionality → Download metadata only (XML)* (CDISC ODM).
2. Open/drop the XML (or click **Load sample**).
3. Explore the graph (Graphviz or Mermaid renderer), Matrix, Analysis, Dependencies and Fields tabs.
4. Download Mermaid (`.mmd`), Graphviz (`.dot`), SVG or a CSV of dependencies.

Dependencies detected: branching logic, calculated fields, piping in labels/notes/headers, field embedding (`{field}` in labels, notes, section headers and answer choices), action tags (`@CALCTEXT`, `@DEFAULT`, `@IF`…).

Field embedding edges point from the host field to the embedded field, because hiding the host hides what is embedded.

## Hosting
The app is static (`dist/`, deployed to GitHub Pages under `BASE_PATH`). The first visit downloads the self-hosted Pyodide runtime from `dist/pyodide/`: `pyodide.asm.wasm` (9.6 MB raw, about 2.8 MB brotli, 3.5 MB gzip), `python_stdlib.zip` (2.5 MB, already compressed) and `pyodide.asm.mjs` (1.25 MB raw, 0.2 MB brotli); the built `index.html` carries `modulepreload`/`preload` hints for them that follow `BASE_PATH`. For a host you control:
- Send `Cache-Control: public, max-age=31536000, immutable` for `/assets/*` (content-hashed) and `/pyodide/*` (pinned by the `pyodide` package version; change the file names or the path if you upgrade it without a cache bust). `npm run preview` does this.
- Compress `application/wasm` (brotli or gzip), `text/javascript` and `application/json`; `vite preview` does not compress the wasm or zip.
- Serve `.wasm` as `application/wasm`. GitHub Pages sets its own short cache lifetime and gzip, and its headers cannot be changed, so there is no `_headers` file here.

## Project layout
- `src/main.tsx` – entry point; `src/store/` – app state (signals, memos, graph-render effect, actions), entry `index.ts`.
- `src/components/` – Solid components (Toolbar, FileDrop, Sidebar, Workspace, GraphView, Detail, MatrixTab, AnalysisTab, DepsTab, FieldsTab, Legend, DownloadMenu).
- `src/lib/` – framework-free TypeScript modules: the project service (`projectService.ts`, `workerProjectService.ts`), `exporters.ts` (Mermaid/DOT), the layouts, plus `renderers.ts` (lazy-loads `@viz-js/viz` and `mermaid`).
- `python/redcap_display/` – a standard-library Python engine that reads the XML, builds the dependency model and answers every query and What if evaluation; it runs in a Web Worker through Pyodide (and under CPython for pipelines).
- `public/sample/sample.xml` – the sample project; `css/style.css` – styles.
- `solid-js` is pinned to 2.0.3 and compiled with `@solidjs/vite-plugin` (the Solid 2 successor of `vite-plugin-solid`, which only supports Solid 1.x).
