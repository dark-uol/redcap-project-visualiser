import { beforeAll, describe, expect, it, vi } from 'vitest';
import { AnalysisTabView } from '../src/components/AnalysisTabView';
import { pendingAnalysis } from '../src/lib/projectService';
import type { AnalysisSummary } from '../src/lib/projectService';
import { renderComponent } from './renderComponent';
import { loadProject } from './sampleProject';

// the sample project's catalogue counts and analysis, as Python answers them
let sampleCounts: { fields: number; dependencies: number };
let sampleFieldCount: number;
let sampleSummary: AnalysisSummary;
beforeAll(async () => {
  const project = await loadProject();
  sampleCounts = project.catalogue.counts;
  sampleFieldCount = project.catalogue.parsed.fields.length;
  sampleSummary = await project.analysis();
}, 120_000);

/** Finds the summary card whose text label (the node after the count) matches. */
function cardFor(container: HTMLElement, label: string): HTMLElement {
  const card = Array.from(container.querySelectorAll<HTMLElement>('.card')).find((c) => c.lastChild?.textContent === label);
  if (!card) throw new Error(`no card labelled ${label}`);
  return card;
}

function renderView(summary: AnalysisSummary, onJumpToField = vi.fn()) {
  const container = renderComponent(() => <AnalysisTabView counts={sampleCounts} summary={summary} onJumpToField={onJumpToField} />);
  return { container, onJumpToField };
}

describe('AnalysisTabView', () => {
  it('shows summary cards with the counts and the analysis', () => {
    const { container } = renderView(sampleSummary);
    expect(cardFor(container, 'fields').querySelector('b')!.textContent).toBe(String(sampleFieldCount));
    expect(cardFor(container, 'dependencies').querySelector('b')!.textContent).toBe(String(sampleCounts.dependencies));
    expect(cardFor(container, 'isolated fields').querySelector('b')!.textContent).toBe(String(sampleSummary.isolated.length));
  });

  it('marks the circular-groups card as a warning and lists its cycles as field links', () => {
    const { container } = renderView({ ...sampleSummary, cycles: [['alpha', 'beta']] });
    expect(cardFor(container, 'circular groups').classList).toContain('warn');
    expect(cardFor(container, 'circular groups').querySelector('b')!.textContent).toBe('1');
    const links = Array.from(container.querySelectorAll('#an-cycles + ul .fieldlink')).map((b) => b.textContent);
    expect(links).toEqual(['alpha', 'beta']);
  });

  it('calls onJumpToField with the variable when a field link is clicked', async () => {
    const { container, onJumpToField } = renderView({ ...sampleSummary, cycles: [['alpha', 'beta']] });
    const betaLink = Array.from(container.querySelectorAll<HTMLButtonElement>('.fieldlink')).find((b) => b.textContent === 'beta')!;
    betaLink.click();
    await Promise.resolve();
    expect(onJumpToField).toHaveBeenCalledOnce();
    expect(onJumpToField).toHaveBeenCalledWith('beta');
  });

  it('shows "None" in every list section when the analysis is empty', () => {
    const empty: AnalysisSummary = { ...sampleSummary, selfRefs: [], cycles: [], missing: [], forward: [], hubs: [], heavy: [] };
    const { container } = renderView(empty);
    expect(container.querySelectorAll('.muted').length).toBeGreaterThanOrEqual(5);
    expect(Array.from(container.querySelectorAll('p.muted')).every((p) => p.textContent === 'None 🎉')).toBe(true);
    expect(container.querySelectorAll('p.muted').length).toBe(5);
    expect(cardFor(container, 'circular groups').classList).not.toContain('warn');
  });

  it('scrolls to the section when a clickable card is activated with Enter', () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    try {
      const { container } = renderView(sampleSummary);
      const card = cardFor(container, 'circular groups');
      expect(card.getAttribute('role')).toBe('button');
      card.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      expect(scroll).toHaveBeenCalledOnce();
      expect(scroll.mock.contexts[0]).toBe(container.querySelector('#an-cycles'));
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });

  it('lists the longest chain as one step per item, matching the card count', () => {
    const { container } = renderView(sampleSummary);
    const steps = container.querySelectorAll('#an-chain + ol li');
    expect(steps.length).toBe(sampleSummary.maxChain + 1);
    expect(sampleSummary.longestChain.length).toBe(sampleSummary.maxChain + 1);
  });

  it('shows a circular group within the chain as one step and jumps on click', () => {
    const { container, onJumpToField } = renderView({ ...sampleSummary, maxChain: 1, longestChain: [['a'], ['b', 'c']] });
    const steps = Array.from(container.querySelectorAll('#an-chain + ol li')).map((item) => item.textContent);
    expect(steps).toEqual(['a', 'b ⇄ c']);
    container.querySelectorAll<HTMLElement>('#an-chain + ol .fieldlink')[2].click();
    expect(onJumpToField).toHaveBeenCalledWith('c');
  });

  it('says so when there is no chain', () => {
    const { container } = renderView({ ...sampleSummary, maxChain: 0, longestChain: [] });
    expect(container.querySelector('#an-chain + p')?.textContent).toContain('No chains');
  });

  it('while the analysis is pending: counts show, analysis cards show a placeholder, every section says Calculating', () => {
    const { container } = renderView(pendingAnalysis());
    expect(cardFor(container, 'fields').querySelector('b')!.textContent).toBe(String(sampleCounts.fields));
    expect(cardFor(container, 'dependencies').querySelector('b')!.textContent).toBe(String(sampleCounts.dependencies));
    ['longest logic chain', 'isolated fields', 'circular groups', 'undefined refs', 'forward branching refs'].forEach((label) => {
      expect(cardFor(container, label).querySelector('b')!.textContent).toBe('…');
    });
    expect(container.querySelectorAll('[role="status"]').length).toBeGreaterThanOrEqual(6);
    expect(container.textContent).not.toContain('None 🎉');
    expect(container.textContent).not.toContain('No chains');
  });

  it('shows a part as soon as that part is no longer pending', () => {
    const summary: AnalysisSummary = { ...sampleSummary, pending: { degrees: true, structure: false, references: true } };
    const { container } = renderView(summary);
    expect(cardFor(container, 'isolated fields').querySelector('b')!.textContent).toBe(String(sampleSummary.isolated.length));
    expect(cardFor(container, 'undefined refs').querySelector('b')!.textContent).toBe('…');
  });
});
