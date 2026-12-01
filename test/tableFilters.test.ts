import { beforeAll, describe, expect, it } from 'vitest';
import { fieldSearchText, matchesQuery } from '../src/lib/tableFilters';
import type { Field } from '../src/lib/types';
import { loadProject } from './sampleProject';

// the sample project's fields, as Python parses them (the edge search runs in Python: golden/queries.json)
let fields: Field[] = [];
beforeAll(async () => { fields = (await loadProject()).catalogue.parsed.fields; }, 120_000);

const fieldNamed = (variable: string): Field => fields.find((f) => f.variable === variable)!;

describe('fieldSearchText', () => {
  it('joins the variable, form, type and label in lowercase', () => {
    expect(fieldSearchText(fieldNamed('record_id'))).toBe('record_id demographics text record id');
  });
});

describe('matchesQuery on fields', () => {
  it('matches by variable', () => {
    expect(matchesQuery(fieldSearchText(fieldNamed('first_name')), 'first_name')).toBe(true);
  });

  it('matches by label, ignoring case and surrounding spaces', () => {
    const text = fieldSearchText(fieldNamed('dob'));
    expect(matchesQuery(text, 'Date of Birth')).toBe(true);
    expect(matchesQuery(text, '   date of birth  ')).toBe(true);
  });

  it('matches by form id', () => {
    expect(matchesQuery(fieldSearchText(fieldNamed('sc_date')), 'SCREENING')).toBe(true);
    expect(matchesQuery(fieldSearchText(fieldNamed('sc_date')), 'followup')).toBe(false);
  });

  it('matches by type', () => {
    expect(matchesQuery(fieldSearchText(fieldNamed('pregnant')), 'yesno')).toBe(true);
    expect(matchesQuery(fieldSearchText(fieldNamed('sex')), 'yesno')).toBe(false);
  });

  it('matches every field when the query is empty or only spaces', () => {
    for (const field of fields) {
      expect(matchesQuery(fieldSearchText(field), '')).toBe(true);
      expect(matchesQuery(fieldSearchText(field), '   ')).toBe(true);
    }
  });

  it('matches no field for a query nothing contains', () => {
    expect(fields.some((f) => matchesQuery(fieldSearchText(f), 'no-such-thing-xyz'))).toBe(false);
  });
});
