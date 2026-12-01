import { Show } from 'solid-js';
import { catalogue, loadError, loading, loadStage } from '../store';
import Toolbar from './Toolbar';
import FileDrop, { useFileDrop } from './FileDrop';
import Workspace from './Workspace';

export default function App() {
  useFileDrop();
  return (
    <div style="display:contents">
      <Toolbar />
      <Show when={loadError()}><p style="color:var(--danger);padding:8px 16px;margin:0">{loadError()}</p></Show>
      <Show when={catalogue() && loading()}><p class="muted small" role="status" style="padding:4px 16px;margin:0">{loadStage() || 'Loading a new project…'}</p></Show>
      <Show when={!catalogue()}><FileDrop /></Show>
      <Show when={catalogue()}><Workspace /></Show>
    </div>
  );
}
