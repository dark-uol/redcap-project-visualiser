import { describe, expect, it } from 'vitest';
import sampleXml from '../public/sample/sample.xml?raw';
import synthetic from '../php-oracle/fixtures/synthetic.xml?raw';
import { formIsRepeating, isRepeatingInstance } from '../src/lib/graph';
import { parseODM } from '../src/lib/parser';
import type { ParsedODM } from '../src/lib/types';

/** The sample as REDCap 16 exports it: the repeating instrument's form in `RepeatInstrument`, not `FormName` as older exports have it. */
const asRedcap16 = sampleXml.replace(/(<redcap:RepeatingInstrument\b[^>]*?)redcap:FormName=/g, '$1redcap:RepeatInstrument=');

function formOf(parsed: ParsedODM, id: string) {
  const form = parsed.forms.find((candidate) => candidate.id === id);
  if (!form) throw new Error(`no form ${id}`);
  return form;
}

describe('repeating instruments from either export attribute', () => {
  it('reads RepeatInstrument (REDCap 16) as it reads FormName (older exports)', () => {
    expect(asRedcap16).not.toBe(sampleXml);
    const older = parseODM(sampleXml);
    const newer = parseODM(asRedcap16);
    expect(newer.repeatingInstruments).toEqual(older.repeatingInstruments);
    expect(newer.repeatingInstruments).toContainEqual({ form: 'baseline', event: 'baseline_arm_1', label: '[visit_date]' });
  });

  it('marks the form repeating in its event, and only there, for the app', () => {
    const parsed = parseODM(asRedcap16);
    const baseline = formOf(parsed, 'baseline');
    expect(formIsRepeating(parsed, baseline)).toBe(true);
    expect(isRepeatingInstance(parsed, baseline, 'baseline_arm_1')).toBe(true);
    const otherEvents = parsed.events.filter((event) => event.id !== 'baseline_arm_1' && event.forms.includes('baseline'));
    for (const event of otherEvents) expect(isRepeatingInstance(parsed, baseline, event.id)).toBe(false);
  });

  it('reads the synthetic REDCap 16 export the oracle uses', () => {
    const parsed = parseODM(synthetic);
    expect(parsed.repeatingInstruments).toContainEqual(expect.objectContaining({ form: 'rep', event: 'baseline_arm_1' }));
    expect(isRepeatingInstance(parsed, formOf(parsed, 'rep'), 'baseline_arm_1')).toBe(true);
  });
});
