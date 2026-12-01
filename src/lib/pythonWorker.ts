/// <reference lib="webworker" />
/* The Python worker: Pyodide and the engine run here, off the main thread. It answers WorkerRequests (pythonProtocol.ts) one at a time. */
import { createWorkerHandler } from './pythonProtocol';
import type { WorkerRequest } from './pythonProtocol';
import { createPythonBackend } from './pythonRuntime';

const handle = createWorkerHandler(createPythonBackend());
self.onmessage = function receive(event: MessageEvent<WorkerRequest>): void {
  void handle(event.data, function progress(report) { self.postMessage(report); }).then(function reply(answer) { self.postMessage(answer); });
};
