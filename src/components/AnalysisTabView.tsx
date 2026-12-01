import type { Element as SolidElement } from 'solid-js';
import type { AnalysisSummary } from '../lib/projectService';
import { Tag } from './Tag';

const FieldLink = (props: { v: string; onJump: (variable: string) => void }) => <button class="fieldlink" onClick={() => props.onJump(props.v)}>{props.v}</button>;

const CALCULATING = 'Calculating…';

function List<T>(props: { items: T[]; pending?: boolean; children: (x: T) => SolidElement }) {
  return (
    <>
      {props.pending
        ? <p class="muted" role="status">{CALCULATING}</p>
        : props.items.length
          ? <ul>{props.items.map((x) => <li>{props.children(x)}</li>)}</ul>
          : <p class="muted">None 🎉</p>}
    </>
  );
}

// A card with a `target` section id scrolls to that section when clicked (or activated from the keyboard).
const goToSection = (id: string): void => {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
};

/** A summary card; `n` is null while its number is still being calculated. */
function Card(props: { n: number | null; label: string; warn?: number | boolean; target?: string }) {
  const clickable = !!props.target;
  return (
    <div
      class={'card' + (props.warn ? ' warn' : '') + (clickable ? ' clickable' : '')}
      role={clickable ? 'button' : undefined}
      tabindex={clickable ? 0 : undefined}
      title={clickable ? 'Go to section' : undefined}
      onClick={() => { if (props.target) goToSection(props.target); }}
      onKeyDown={(e) => {
        if (props.target && (e.key === 'Enter' || e.key === ' ')) {
          e.preventDefault();
          goToSection(props.target);
        }
      }}
    ><b>{props.n ?? '…'}</b>{props.label}</div>
  );
}

/** Counts known as soon as the project is loaded, so the cards can be drawn before the analysis arrives. */
export type AnalysisCounts = { fields: number; dependencies: number };

export type AnalysisTabViewProps = { counts: AnalysisCounts; summary: AnalysisSummary; onJumpToField: (variable: string) => void };

/**
 * Presentational: summary cards and dependency analysis for the loaded project. The analysis is calculated lazily: each part of
 * `summary` is flagged in `summary.pending`, and a pending part shows "Calculating…" (its cards show "…"). Field links call `onJumpToField`.
 */
export function AnalysisTabView(props: AnalysisTabViewProps) {
  const pending = () => props.summary.pending;
  const structure = (value: number): number | null => (pending().structure ? null : value);
  const references = (value: number): number | null => (pending().references ? null : value);
  return (
    <div class="an">
      <div class="cards">
        <Card n={props.counts.fields} label="fields" /><Card n={props.counts.dependencies} label="dependencies" /><Card n={structure(props.summary.maxChain)} label="longest logic chain" target="an-chain" />
        <Card n={structure(props.summary.isolated.length)} label="isolated fields" /><Card n={structure(props.summary.cycles.length)} label="circular groups" warn={props.summary.cycles.length} target="an-cycles" />
        <Card n={references(props.summary.missing.length)} label="undefined refs" warn={props.summary.missing.length} target="an-missing" /><Card n={references(props.summary.forward.length)} label="forward branching refs" target="an-forward" />
      </div>
      <h3 id="an-cycles">Circular dependencies <span class="muted small">(branching / calc / action-tag logic)</span></h3>
      <List items={props.summary.cycles} pending={pending().structure}>{(c) => c.map((v, i) => <span>{i ? ' ⇄ ' : ''}<FieldLink v={v} onJump={props.onJumpToField} /></span>)}</List>
      <h3 id="an-missing">References to undefined fields</h3>
      <List items={props.summary.missing} pending={pending().references}>{(e) => e.type === 'embedding'
        ? <span><FieldLink v={e.from} onJump={props.onJumpToField} /> embeds undefined field <code>{'{' + e.to + '}'}</code></span>
        : <span><FieldLink v={e.to} onJump={props.onJumpToField} /> → <code>[{e.from}]</code> in <Tag type={e.type} /></span>}</List>
      <h3 id="an-forward">Branching on a field that appears later in the project</h3>
      <List items={props.summary.forward} pending={pending().references}>{(e) => <span><FieldLink v={e.to} onJump={props.onJumpToField} /> is shown depending on <FieldLink v={e.from} onJump={props.onJumpToField} />, which is asked later</span>}</List>
      <h3 id="an-chain">Longest logic chain <span class="muted small">(branching / calc / action-tag logic, first dependency to last dependant)</span></h3>
      {pending().structure
        ? <p class="muted" role="status">{CALCULATING}</p>
        : props.summary.longestChain.length
          ? <ol class="chain">{props.summary.longestChain.map((step) => <li>{step.map((v, i) => <span>{i ? ' ⇄ ' : ''}<FieldLink v={v} onJump={props.onJumpToField} /></span>)}</li>)}</ol>
          : <p class="muted">No chains: no field depends on another.</p>}
      <h3>Most influential fields (most dependants)</h3>
      <List items={props.summary.hubs} pending={pending().structure}>{([v, n]) => <span><FieldLink v={v} onJump={props.onJumpToField} /> — {n}</span>}</List>
      <h3>Most dependent fields (most inputs)</h3>
      <List items={props.summary.heavy} pending={pending().structure}>{([v, n]) => <span><FieldLink v={v} onJump={props.onJumpToField} /> — {n}</span>}</List>
      <h3>Cross-form dependencies</h3>
      {pending().references
        ? <p class="muted" role="status">{CALCULATING}</p>
        : <p>{props.summary.crossFormCount} of {props.counts.dependencies} dependencies link different forms. Use the “Forms” level to see them aggregated.</p>}
      {props.summary.selfRefs.length ? <div><h3>Self-references ignored</h3><List items={props.summary.selfRefs}>{(r) => <span><FieldLink v={r.field} onJump={props.onJumpToField} /> ({r.type})</span>}</List></div> : ''}
    </div>
  );
}
