import { need, catalogue, analysis, jumpToField } from '../store';
import { AnalysisTabView } from './AnalysisTabView';

export default function AnalysisTab() {
  return <AnalysisTabView counts={need(catalogue()).counts} summary={analysis()} onJumpToField={jumpToField} />;
}
