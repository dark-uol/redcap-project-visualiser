/// <reference types="node" />
/** Hand-built projects for the tests that load one through the service: a synthetic project with several arms, a form in three events, repeating
    instruments, per-event display logic, calculation chains and undefined references, and `odmFromParsed`, which writes a parsed project as ODM XML. */
import type { Field, ParsedODM } from '../src/lib/types';

// ---------- projects ----------

export const field = (variable: string, form: string, over: Partial<Field> = {}): Field => ({
  variable, oid: variable, type: 'text', label: '', section: '', note: '', branching: '', calc: '', annotation: '',
  required: false, choices: [], form, ...over,
});

export function project(parsed: Omit<ParsedODM, 'forms'> & { forms: { id: string; label: string; repeating: boolean }[] }): ParsedODM {
  return { ...parsed, forms: parsed.forms.map((form) => ({ ...form, fields: parsed.fields.filter((item) => item.form === form.id).map((item) => item.variable) })) };
}

export const eventOf = (id: string, arm: string, forms: string[], repeating = false): ParsedODM['events'][number] =>
  ({ id, label: id.replace(/_/g, ' '), arm, armName: arm === '1' ? 'Arm 1' : '', repeating, forms });

/** Three arms of events, a form in three of them, repeating instruments, per-event display logic, calculation chains and undefined references. */
export function syntheticProject(): ParsedODM {
  return project({
    projectName: 'synthetic', redcapVersion: '',
    forms: [
      { id: 'f1', label: 'Form one', repeating: false },
      { id: 'f2', label: 'Form two', repeating: true },
      { id: 'f3', label: 'Form three', repeating: false },
      { id: 'f4', label: 'Form four', repeating: false },
    ],
    fields: [
      field('a', 'f1', { label: 'Piped [b] and {c}', note: 'Note [event-name]' }),
      field('b', 'f1', { branching: '[a] = 1 and [ghost_one] = 2' }),
      field('c', 'f1', { calc: '[b] + [d] + [c]' }),
      field('d', 'f1', { branching: '[c] = 1', type: 'radio', choices: [{ code: '1', label: 'Other {e}' }, { code: '2', label: 'Missing {nowhere}' }] }),
      field('e', 'f2', { branching: '[visit_arm_1][a] = 1 and [b] = 2 and [visit_arm_2][c]', annotation: "@DEFAULT='[a]' @HIDDEN" }),
      field('g', 'f2', { branching: '[baseline_arm_1][a][2] = 1 and [d(1)] = 1 and [previous-instance] = 3' }),
      field('h', 'f2', { branching: '[h] = 1', label: '[h]' }),
      field('i', 'f3', { branching: "[current-instance] = 1 and [event-name] = 'x' and [a]", calc: '[previous-event-name] + [next-instance]' }),
      field('j', 'f1', { branching: '[a][current-instance] = 1' }),
      field('k', 'f3', { branching: '[a] \n[b] and [visit_arm_2][e] = 4 and [next-instance]' }),
      field('l', 'f3', { annotation: '@IF([f1_complete]=2, @HIDDEN, @READONLY)', branching: '[f2_complete] = 2' }),
      field('lonely', 'f3'),
      field('feeds_alert', 'f3'),
      field('p', 'f4', { calc: '[a] * 2' }),
      field('q', 'f4', { calc: '[p] + [a]' }),
      field('r', 'f4', { branching: '[q] > 3' }),
      field('s', 'f4', { annotation: "@DEFAULT='[r]'", branching: '[a] = 1' }),
      field('t', 'f4', { branching: '[s] = 1 and [p] = 1' }),
      field('u', 'f4', { calc: '[u2] + 1' }),
      field('u2', 'f4', { calc: '[u] + 1', branching: '[a] = 2' }),
      field('w', 'f4', { branching: '[u] = 1 and [c] = 2' }),
      field('x', 'f2', { branching: '[b] = 1' }),
      field('x', 'f2', { branching: '[a] = 1' }), // a repeated variable: the later definition wins in byVar, both are scanned
    ],
    formLogic: [
      { logic: '[a] = 1', forms: ['f2'], formEvents: [{ event: 'visit_arm_1', form: 'f2' }] },
      { logic: '[a] = 1', forms: ['f2'], formEvents: [{ event: 'baseline_arm_1', form: 'f2' }] },
      { logic: '[b] = 1', forms: ['f1', 'unknown_form'], formEvents: [] },
      { logic: '[b] = 1', forms: ['f1'], formEvents: [{ event: 'baseline_arm_1', form: 'f1' }] },
      { logic: '[visit_arm_2][a] = 1 and [ghost_two] = 3 and [event-label] = 1', forms: ['f3'] },
      { logic: '[p] = 1', forms: ['f4'], formEvents: [{ event: 'visit_arm_2', form: 'f4' }] },
    ],
    logicSources: [
      { id: '1', kind: 'alert', label: 'Alert 1', logic: '[feeds_alert] = 1 and [ghost_three] = 2 and [visit_arm_1][a] = 1', refs: [] },
      { id: '2', kind: 'queue', label: 'Queue', logic: '[ghost_three] = 1', refs: [] },
      { id: '3', kind: 'alert', label: '', logic: '[a] = 1 and [d] = 2', refs: [] },
    ],
    events: [
      eventOf('baseline_arm_1', '1', ['f1', 'f2', 'f3']),
      eventOf('visit_arm_1', '1', ['f1', 'f2', 'f3', 'f4'], true),
      eventOf('followup_arm_1', '1', ['f1', 'f3']),
      eventOf('baseline_arm_2', '2', ['f1', 'f4']),
      eventOf('visit_arm_2', '2', ['f1', 'f2', 'f4']),
      eventOf('empty_arm_2', '2', []),
    ],
    arms: [{ num: '1', name: 'Arm 1' }, { num: '2', name: '' }],
    repeatingInstruments: [{ form: 'f2', event: 'visit_arm_1', label: '' }, { form: 'f4', event: 'visit_arm_2', label: '' }],
  });
}

// ---------- the same project as ODM XML, for the backends that read XML ----------

const escapeXml = (text: string): string => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

/** The ODM XML a REDCap export would hold for a parsed project: what `parseODM` and Python's parser read back. A repeated variable is written once (the parsers keep the first). */
export function odmFromParsed(parsed: ParsedODM): string {
  const seen = new Set<string>();
  const fields = parsed.fields.filter((item) => !seen.has(item.variable) && seen.add(item.variable));
  const attribute = (name: string, value: string | boolean | undefined): string => (value === undefined || value === '' || value === false ? '' : ` ${name}="${escapeXml(value === true ? 'y' : value)}"`);
  const eventDefinitions = (parsed.events || []).map((event) =>
    `<StudyEventDef OID="Event.${event.id}" Name="${escapeXml(event.label)}" Repeating="${event.repeating ? 'Yes' : 'No'}" redcap:UniqueEventName="${event.id}" redcap:ArmNum="${event.arm}"` +
    `${attribute('redcap:ArmName', event.armName)}${attribute('redcap:DayOffset', event.dayOffset === undefined ? undefined : String(event.dayOffset))}>` +
    event.forms.map((form, index) => `<FormRef FormOID="Form.${form}" OrderNumber="${index + 1}" Mandatory="No"/>`).join('') + '</StudyEventDef>');
  const repeating = parsed.repeatingInstruments.map((item) => `<redcap:RepeatingInstrument redcap:UniqueEventName="${item.event}" redcap:FormName="${item.form}"${attribute('redcap:CustomLabel', item.label)}/>`);
  const forms = parsed.forms.map((form) =>
    `<FormDef OID="Form.${form.id}" Name="${escapeXml(form.label)}" Repeating="${form.repeating ? 'Yes' : 'No'}" redcap:FormName="${form.id}"><ItemGroupRef ItemGroupOID="${form.id}.group" Mandatory="No"/></FormDef>` +
    `<ItemGroupDef OID="${form.id}.group" Name="${form.id}">${fields.filter((item) => item.form === form.id).map((item) => `<ItemRef ItemOID="${item.variable}" Mandatory="No"/>`).join('')}</ItemGroupDef>`);
  const items = fields.map((item) =>
    `<ItemDef OID="${item.variable}" Name="${item.variable}" redcap:Variable="${item.variable}" redcap:FieldType="${item.type}"${attribute('redcap:BranchingLogic', item.branching)}` +
    `${attribute('redcap:Calculation', item.calc)}${attribute('redcap:FieldAnnotation', item.annotation)}${attribute('redcap:FieldNote', item.note)}${attribute('redcap:TextValidationType', item.validation)}` +
    `><Question><TranslatedText>${escapeXml(item.label)}</TranslatedText></Question>${item.choices.length ? `<CodeListRef CodeListOID="CL.${item.variable}"/>` : ''}</ItemDef>`);
  const codeLists = fields.filter((item) => item.choices.length).map((item) =>
    `<CodeList OID="CL.${item.variable}" Name="${item.variable}">${item.choices.map((choice) => `<CodeListItem CodedValue="${escapeXml(choice.code)}"><Decode><TranslatedText>${escapeXml(choice.label)}</TranslatedText></Decode></CodeListItem>`).join('')}</CodeList>`);
  const displayLogic = (parsed.formLogic || []).map((rule) => {
    const pairs = rule.formEvents?.length ? rule.formEvents.map((pair) => `${pair.event}:${pair.form}`) : rule.forms;
    return `<redcap:FormDisplayLogicConditions redcap:control_condition="${escapeXml(rule.logic)}" redcap:forms_events="${pairs.join(',')}"/>`;
  });
  const sources = (parsed.logicSources || []).map((source) =>
    source.kind === 'queue' ? `<redcap:SurveyQueue redcap:QueueCondition="${escapeXml(source.logic)}"/>` : `<redcap:Alert redcap:AlertTitle="${escapeXml(source.label || 'Alert')}" redcap:AlertCondition="${escapeXml(source.logic)}"/>`);
  return `<?xml version="1.0" encoding="UTF-8" ?><ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:redcap="https://projectredcap.org" ODMVersion="1.3.1" SourceSystem="REDCap" SourceSystemVersion="14.0.0">` +
    `<Study OID="Project.SYNTH"><GlobalVariables><StudyName>${escapeXml(parsed.projectName)}</StudyName><ProtocolName>${escapeXml(parsed.projectName)}</ProtocolName></GlobalVariables>` +
    `<MetaDataVersion OID="Metadata.SYNTH" Name="synthetic">${eventDefinitions.join('')}` +
    `${repeating.length ? `<redcap:RepeatingInstruments>${repeating.join('')}</redcap:RepeatingInstruments>` : ''}${forms.join('')}${items.join('')}${codeLists.join('')}` +
    `${displayLogic.length ? `<redcap:FormDisplayLogicConditionsGroup>${displayLogic.join('')}</redcap:FormDisplayLogicConditionsGroup>` : ''}${sources.join('')}` +
    `</MetaDataVersion></Study></ODM>`;
}
