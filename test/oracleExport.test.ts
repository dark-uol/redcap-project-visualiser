// @vitest-environment jsdom
/*
 * Exports comparison cases for the REDCap oracle (php-oracle/). Skipped unless ORACLE_ODM is set.
 *
 *   ORACLE_ODM=real-projects/x.xml ORACLE_CASES=2000 ORACLE_SEED=1 npm test -- oracleExport
 *
 * For a sample of (field, event) pairs it writes the field's branching logic (or calculation) and random values for what the logic
 * reads. Only the XML parser is used here; evaluation is done by php-oracle/oracle.php (REDCap's own LogicTester) and by
 * php-oracle/compare.py (the Python engine under test).
 * The output goes to php-oracle/out/ (gitignored): with a real project it must never be committed.
 */
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, it } from 'vitest';
import { extractRefs, parseODM } from '../src/lib/parser';
import { pythonMetadata } from '../src/lib/pythonEngine';
import type { Field } from '../src/lib/types';

const odmPath = process.env.ORACLE_ODM;
const caseCount = Number(process.env.ORACLE_CASES ?? 2000);
const seed = Number(process.env.ORACLE_SEED ?? 1);
/** The fixed date `"today"` means for both engines (the PHP side freezes its clock to it). */
export const ORACLE_TODAY = '2024-02-29';

function randomGenerator(start: number): () => number {
  let state = start >>> 0;
  return function next(): number {
    state = (state + 0x6d2b79f5) >>> 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
  };
}

/** `redcap:TextValidationType` per variable, which the parser does not keep. */
function validationTypes(xml: string): Map<string, string> {
  const result = new Map<string, string>();
  for (const match of xml.matchAll(/<ItemDef\b[^>]*>/g)) {
    const tag = match[0];
    const variable = /redcap:Variable="([^"]*)"/.exec(tag)?.[1];
    const validation = /redcap:TextValidationType="([^"]*)"/.exec(tag)?.[1];
    if (variable && validation) result.set(variable, validation);
  }
  return result;
}

describe.skipIf(!odmPath)('oracle export', () => {
  it('writes cases', () => {
    const xml = readFileSync(odmPath as string, 'utf8');
    const parsed = parseODM(xml);
    const validation = validationTypes(xml);
    const random = randomGenerator(seed);
    const pick = <T>(items: readonly T[]): T => items[Math.floor(random() * items.length)]!;
    const fieldByName = new Map<string, Field>(parsed.fields.map((field) => [field.variable, field]));
    const formEvents = new Map<string, string[]>();
    for (const event of parsed.events) for (const form of event.forms) formEvents.set(form, [...(formEvents.get(form) ?? []), event.id]);
    const eventIds = new Set(parsed.events.map((event) => event.id));

    const digits = (count: number): string => String(Math.floor(random() * 10 ** count)).padStart(count, '0');
    const recordIdField = parsed.fields[0]!.variable;
    function randomValue(field: Field, index: number): string | string[] {
      if (field.variable === recordIdField) return 'c' + index;
      if (field.type === 'file') return ''; // upload fields cannot hold a typed value
      if (random() < 0.3) return field.type === 'checkbox' ? [] : '';
      if (field.type === 'checkbox') return field.choices.filter(() => random() < 0.4).map((choice) => choice.code);
      if (field.choices.length > 0) return pick(field.choices).code;
      if (field.type === 'yesno' || field.type === 'truefalse') return pick(['0', '1']);
      const kind = validation.get(field.variable) ?? '';
      const year = 1990 + Math.floor(random() * 40);
      const date = year + '-' + String(1 + Math.floor(random() * 12)).padStart(2, '0') + '-' + String(1 + Math.floor(random() * 28)).padStart(2, '0');
      if (kind === 'email') return 'person' + digits(2) + '@example.com';
      if (kind === 'phone') return '(615) 322-' + digits(4);
      if (kind === 'zipcode') return digits(5);
      if (/^(int|integer)$/.test(kind)) return String(Math.floor(random() * 200) - 20);
      if (/^(number|float)/.test(kind) || field.type === 'slider' || field.type === 'calc') return (random() * 100).toFixed(Math.floor(random() * 3));
      // REDCap stores and imports dates as YYYY-MM-DD whatever the field's display format is
      if (/^date_/.test(kind)) return date;
      if (/^datetime_seconds_/.test(kind)) return date + ' 10:30:15';
      if (/^datetime_/.test(kind)) return date + ' 10:30';
      if (/^time/.test(kind)) return String(10 + Math.floor(random() * 12)) + ':30';
      return pick(['yes', 'no', 'a', 'Other', '12', '0', '3.5']);
    }

    // candidate (field, event, logic) triples
    const candidates: { field: Field; event: string; kind: 'branching' | 'calc'; logic: string }[] = [];
    for (const field of parsed.fields) {
      if (field.synthetic) continue;
      const events = formEvents.get(field.form) ?? [];
      for (const event of events) {
        if (field.branching.trim()) candidates.push({ field, event, kind: 'branching', logic: field.branching });
        if (field.calc.trim()) candidates.push({ field, event, kind: 'calc', logic: field.calc });
      }
    }
    const chosen = candidates.length >= caseCount ? Array.from({ length: caseCount }, () => pick(candidates)) : Array.from({ length: caseCount }, (_, index) => candidates[index % candidates.length]!);

    const cases = chosen.map((candidate, index) => {
      const values: Record<string, Record<string, string | string[]>> = {};
      const smartKinds = new Set<string>();
      for (const token of extractRefs(candidate.logic)) {
        // `[event][field]`: the first token is the event when it is one and another reference follows
        const isEventPrefix = token.adjNext && eventIds.has(token.name);
        if (isEventPrefix) continue;
        const field = fieldByName.get(token.name);
        if (!field) { smartKinds.add(token.name); continue; }
        // which event: an immediately preceding event token, else the evaluated event; both are tried (cheap, harmless)
        const targets = new Set<string>([candidate.event]);
        for (const other of eventIds) if (candidate.logic.includes('[' + other + '][' + token.name)) targets.add(other);
        for (const event of targets) {
          if (!(formEvents.get(field.form) ?? []).includes(event)) continue;
          (values[event] ??= {})[field.variable] ??= randomValue(field, index);
        }
      }
      return { id: index, kind: candidate.kind, field: candidate.field.variable, event: candidate.event, logic: candidate.logic, values, smart: [...smartKinds] };
    });

    const outDirectory = join(process.cwd(), 'php-oracle', 'out');
    mkdirSync(outDirectory, { recursive: true });
    writeFileSync(join(outDirectory, 'cases.json'), JSON.stringify({ today: ORACLE_TODAY, cases }));
    writeFileSync(join(outDirectory, 'project.json'), JSON.stringify(pythonMetadata(parsed)));
    console.log('oracle cases written:', cases.length, 'of', candidates.length, 'candidates');
  });
});
