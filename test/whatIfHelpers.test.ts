/* The small What if helpers the UI keeps (src/lib/whatIf.ts). What visibility a value gives is Python's to say (python/tests, checked against REDCap's own
   answers); here are the lookups over the catalogue's events and the way an evaluation reply is read back. */
import { describe, expect, it } from 'vitest';
import {
  ANY_EVENT, derivedValue, evaluationResults, eventForField, eventsForField, eventsToEvaluate, explainedParts, isSmartKey, smartKey, topLevelDefault, valueIsIgnored,
} from '../src/lib/whatIf';
import type { EvaluationReply, EventModel, VisibilityInfo } from '../src/lib/whatIf';
import type { Field, FormNode, ParsedODM } from '../src/lib/types';
import { eventOf, field, project } from './odmFixtures';

/** What the event helpers read: the parsed project with its fields and form nodes looked up by id (the catalogue has the same). */
function modelOf(parsed: ParsedODM, formNodes: FormNode[] = []): EventModel {
  return {
    parsed,
    byVar: new Map<string, Field>(parsed.fields.map((item) => [item.variable, item])),
    formNodes: new Map(formNodes.map((node) => [node.variable, node])),
  };
}

const withForms = (fields: Field[], formIds: string[], events: ParsedODM['events'] = []): ParsedODM => project({
  projectName: 'test', redcapVersion: '0', formLogic: [], logicSources: [], arms: [], repeatingInstruments: [], events, fields,
  forms: formIds.map((id) => ({ id, label: id, repeating: false })),
});

describe('eventsToEvaluate', () => {
  // baseline collects f1 (the gate); the delivery visit collects f2, whose field reads the baseline value
  const fields = [field('gate', 'f1'), field('dep', 'f2', { branching: "[baseline][gate] = '2'" })];
  const parsed = withForms(fields, ['f1', 'f2'], [eventOf('baseline', '1', ['f1']), eventOf('delivery', '1', ['f2']), eventOf('postnatal', '1', ['f2'])]);
  const formNode: FormNode = { variable: 'form:f2', type: 'formnode', label: 'f2', form: 'f2', formNode: true, logic: ["[baseline][gate] = '2'"], logicEvents: [[]] };
  const model = modelOf(parsed, [formNode]);

  it('judges a dependent in the events its form is used in when that is not the selected event', () => {
    expect(eventsToEvaluate(model, 'dep', 'baseline')).toEqual(['delivery', 'postnatal']);
    expect(eventsToEvaluate(model, 'form:f2', 'baseline')).toEqual(['delivery', 'postnatal']);
    expect(eventsToEvaluate(model, 'dep', 'delivery')).toEqual(['delivery']);
    expect(eventsToEvaluate(model, 'dep', null)).toEqual([null]);
  });

  it('keeps the selected event for a node the project does not know, and for an event that is not defined', () => {
    expect(eventsToEvaluate(model, 'nothing', 'baseline')).toEqual(['baseline']);
    expect(eventsToEvaluate(model, 'dep', 'not_an_event')).toEqual(['not_an_event']);
  });
});

describe('eventForField', () => {
  const fields = [field('gate', 'f1'), field('dep', 'f2'), field('solo', 'f3')];
  const plain = modelOf(withForms(fields, ['f1', 'f2', 'f3']));
  const model = modelOf(withForms(fields, ['f1', 'f2', 'f3'], [
    eventOf('baseline', '1', ['f1']), eventOf('delivery', '1', ['f2']), eventOf('postnatal', '1', ['f2', 'f3']),
  ]));

  it('lists the events a field is used in, in project order', () => {
    expect(eventsForField(model, 'dep')).toEqual(['delivery', 'postnatal']);
    expect(eventsForField(model, 'zzz')).toEqual([]);
    expect(eventsForField(plain, 'dep')).toEqual([]);
  });

  it('keeps the current event when valid, else the first event, else null', () => {
    expect(eventForField(model, 'dep', 'postnatal')).toBe('postnatal');
    expect(eventForField(model, 'dep', 'baseline')).toBe('delivery');
    expect(eventForField(model, 'dep', null)).toBe('delivery');
    expect(eventForField(plain, 'dep', 'baseline')).toBeNull();
  });
});

describe('valueIsIgnored', () => {
  const hidden = (...reasons: string[]): VisibilityInfo => ({ state: 'hidden', reasons, missing: [] });

  it('is true when branching logic or form display logic hides the field, so it reads as blank', () => {
    expect(valueIsIgnored(hidden('branching logic false'))).toBe(true);
    expect(valueIsIgnored(hidden('form hidden by form display logic'))).toBe(true);
  });

  it('is false for action-tag hiding, which keeps the value, and for shown or undecided fields', () => {
    expect(valueIsIgnored(hidden('@HIDDEN'))).toBe(false);
    expect(valueIsIgnored({ state: 'shown', reasons: [], missing: [] })).toBe(false);
    expect(valueIsIgnored({ state: 'unknown', reasons: [], missing: [{ variable: 'gate', event: null }] })).toBe(false);
    expect(valueIsIgnored(undefined)).toBe(false);
  });

  it('is true for a field whose form is not used in the chosen event', () => {
    expect(valueIsIgnored(hidden('form not used in this event'))).toBe(true);
  });
});

describe('reading an evaluation reply', () => {
  const text = "[a] = '1' and [b] = '2'";
  const reply: EvaluationReply = {
    results: { a: { state: 'shown', reasons: [], missing: [] } },
    blank: ['b'],
    derived: { calc: '8' },
    parts: { [text]: [{ joiner: '', text: "[a] = '1'", result: false }, { joiner: 'and', text: "[b] = '2'", result: null }] },
  };

  it('gives the results by variable', () => {
    expect(evaluationResults(reply).get('a')?.state).toBe('shown');
  });

  it('gives the values worked out for calculated fields, only for a result map that came from a reply', () => {
    expect(derivedValue(evaluationResults(reply), 'calc')).toBe('8');
    expect(derivedValue(evaluationResults(reply), 'other')).toBeUndefined();
    expect(derivedValue(new Map(), 'calc')).toBeUndefined();
    expect(derivedValue(null, 'calc')).toBeUndefined();
  });

  it("gives the evaluation's judgement of each operand, undecided as undefined", () => {
    expect(explainedParts(evaluationResults(reply), text)).toEqual([
      { joiner: '', text: "[a] = '1'", result: false },
      { joiner: 'and', text: "[b] = '2'", result: undefined },
    ]);
  });

  it('gives the whole text as one undecided operand when the reply holds nothing for it', () => {
    expect(explainedParts(evaluationResults(reply), '[z] = 1')).toEqual([{ joiner: '', text: '[z] = 1', result: undefined }]);
  });
});

describe('smart variable keys', () => {
  it('are bracketed, which keeps them apart from every field name', () => {
    expect(smartKey('user-role')).toBe('[user-role]');
    expect(isSmartKey('[user-role]')).toBe(true);
    expect(isSmartKey('age')).toBe(false);
    expect(ANY_EVENT).toBe('');
  });
});

describe('topLevelDefault', () => {
  it('finds the text of a top-level @DEFAULT, quoted either way or bare', () => {
    expect(topLevelDefault("@DEFAULT='abc'")).toBe('abc');
    expect(topLevelDefault('@HIDDEN @DEFAULT="x y"')).toBe('x y');
    expect(topLevelDefault('@DEFAULT=today')).toBe('today');
  });

  it('does not find one inside @IF, or none at all', () => {
    expect(topLevelDefault("@IF([a]=1, @DEFAULT='x', @HIDDEN)")).toBeUndefined();
    expect(topLevelDefault('@HIDDEN')).toBeUndefined();
    expect(topLevelDefault('')).toBeUndefined();
    expect(topLevelDefault("@IF([a]=1, @HIDDEN, @READONLY) @DEFAULT='z'")).toBe('z');
  });
});
