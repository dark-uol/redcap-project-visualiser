import '../css/style.css';
import { render } from '@solidjs/web';
import App from './components/App';

const root = document.getElementById('root');
if (!root) throw new Error('Missing #root element');
render(() => <App />, root);

// Start the Python worker and Pyodide now, so the first What if evaluation does not wait for them.
void import('./lib/pythonEngine').then((module) => module.preloadPythonRuntime({ indexURL: import.meta.env.BASE_URL + 'pyodide/' }));
