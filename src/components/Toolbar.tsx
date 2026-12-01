/* Header: title, open-file / sample buttons and project summary. */
import { catalogue, readFile, loadSample } from '../store';
import { ToolbarView } from './ToolbarView';

export default function Toolbar() {
  const summary = (): string => {
    const m = catalogue();
    if (!m) return '';
    const p = m.parsed;
    return `${p.projectName} · ${p.fields.length} fields · ${p.forms.length} forms` + (p.redcapVersion ? ` · REDCap ${p.redcapVersion}` : '');
  };
  return <ToolbarView summary={summary()} onOpenFile={readFile} onLoadSample={loadSample} />;
}
