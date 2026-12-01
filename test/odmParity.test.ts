/// <reference types="node" />
/**
 * The Python ODM parser (python/redcap_display/odm.py) against the TypeScript one (src/lib/parser.ts): the same ParsedODM, as JSON,
 * for the sample project and for small synthetic documents that each exercise a DOM behaviour parser.ts relies on.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { beforeAll, describe, expect, it } from 'vitest';
import sampleXml from '../public/sample/sample.xml?raw';
import { parseODM } from '../src/lib/parser';

interface Runtime {
  FS: { mkdirTree(path: string): void; writeFile(path: string, data: string): void };
  runPython(code: string): unknown;
  globals: { set(name: string, value: unknown): void };
}

const SOURCE_DIRECTORY = join(process.cwd(), 'python', 'redcap_display');
const SLOW = 120_000;
let runtime: Runtime;

/** Load Pyodide on its own (not through src/lib/pythonEngine.ts) with the package sources from disk. */
beforeAll(async () => {
  const { loadPyodide } = await import('pyodide');
  runtime = (await loadPyodide()) as unknown as Runtime;
  runtime.FS.mkdirTree('/odm_parity/redcap_display');
  readdirSync(SOURCE_DIRECTORY).filter((name) => name.endsWith('.py')).forEach((name) => {
    runtime.FS.writeFile('/odm_parity/redcap_display/' + name, readFileSync(join(SOURCE_DIRECTORY, name), 'utf8'));
  });
  runtime.runPython('import sys\nsys.path.insert(0, "/odm_parity")');
}, SLOW);

type Outcome = { ok: true; value: unknown } | { ok: false; message: string };

/** What Python parses, as JSON, or the error message when it raises. */
function parseWithPython(text: string): Outcome {
  runtime.globals.set('odm_text', text);
  const answer = String(runtime.runPython([
    'import json',
    'from redcap_display.odm import parse_odm',
    'try:',
    '    odm_answer = json.dumps({"ok": True, "value": parse_odm(odm_text)})',
    'except ValueError as error:',
    '    odm_answer = json.dumps({"ok": False, "message": str(error)})',
    'odm_answer',
  ].join('\n')));
  return JSON.parse(answer) as Outcome;
}

/** What `JSON.stringify` makes of the TypeScript result, so an undefined property is absent as it is in Python's. */
const asJson = (value: unknown): unknown => JSON.parse(JSON.stringify(value));

function expectParity(text: string): unknown {
  const python = parseWithPython(text);
  expect(python.ok, python.ok ? '' : python.message).toBe(true);
  const typescript = asJson(parseODM(text));
  expect((python as { value: unknown }).value).toEqual(typescript);
  return typescript;
}

const NAMESPACES = 'xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:redcap="https://projectredcap.org"';
const STUDY_NAME = '<GlobalVariables><StudyName>My study</StudyName></GlobalVariables>';
const wrap = (body: string, attributes = '', globals = STUDY_NAME): string =>
  `<?xml version="1.0" encoding="UTF-8" ?><ODM ${NAMESPACES} ${attributes}><Study OID="Project.X">${globals}` +
  `<MetaDataVersion OID="Metadata.X" Name="X">${body}</MetaDataVersion></Study></ODM>`;
const item = (variable: string, extra = '', children = ''): string =>
  `<ItemDef OID="${variable}" Name="${variable}" redcap:Variable="${variable}" ${extra}>${children}</ItemDef>`;
const form = (id: string, items: string[], extra = ''): string =>
  `<FormDef OID="Form.${id}" Name="${id}" redcap:FormName="${id}" ${extra}><ItemGroupRef ItemGroupOID="${id}.group" Mandatory="No"/></FormDef>` +
  `<ItemGroupDef OID="${id}.group" Name="${id}">${items.map((name) => `<ItemRef ItemOID="${name}" Mandatory="No"/>`).join('')}</ItemGroupDef>`;
const text = (variable: string, extra = '', children = ''): string => item(variable, 'redcap:FieldType="text" ' + extra, children);

describe('Python ODM parser agrees with the TypeScript parser', () => {
  it('parses the sample project identically', () => {
    const parsed = expectParity(sampleXml) as { fields: unknown[]; events: unknown[] };
    expect(parsed.fields.length).toBeGreaterThan(5);
    expect(parsed.events.length).toBeGreaterThan(1);
  }, SLOW);

  it('reads labels with entities, nested markup, CDATA and the formatted fallback', () => {
    expectParity(wrap(
      form('f', ['a', 'b', 'c', 'd']) +
      text('a', 'redcap:SectionHeader="&lt;b&gt;Head&lt;/b&gt; &amp;nbsp; x" redcap:FieldNote="a  &#38;lt; note"',
        '<Question><TranslatedText>Hi &lt;i&gt;there&lt;/i&gt;  &amp;amp; &amp;nbsp;you</TranslatedText></Question>') +
      text('b', '', '<Question><TranslatedText>  </TranslatedText><redcap:FormattedTranslatedText>&amp;ndash; &amp;#8364; &amp;#x1F600; &amp;bogus; &amp;#0; &amp;#xD800; &amp;#99999999;</redcap:FormattedTranslatedText></Question>') +
      text('c', '', '<Question><TranslatedText><![CDATA[<b>cd</b> ata]]></TranslatedText></Question>') +
      text('d', '', '<Question><redcap:FormattedTranslatedText>  </redcap:FormattedTranslatedText><redcap:FormattedTranslatedText>&amp;copy;&amp;reg;&amp;trade; &amp;hellip;</redcap:FormattedTranslatedText></Question>'),
    ));
  });

  it('reads choices: code lists, checkbox choices, a missing comma, and merges repeated variables', () => {
    expectParity(wrap(
      form('f', ['r', 'c', 'c___1', 'm', 'r']) +
      item('r', 'redcap:FieldType="radio"', '<CodeListRef CodeListOID="r.choices"/>') +
      item('c', 'redcap:FieldType="checkbox" redcap:CheckboxChoices="1, A | 2, B, C | nocomma"', '<CodeListRef CodeListOID="c.choices"/>') +
      item('c', 'redcap:FieldType="checkbox"') +
      item('m', 'redcap:FieldType="checkbox" redcap:CheckboxChoices="x, y"') +
      '<CodeList OID="r.choices" Name="r"><CodeListItem CodedValue="1"><Decode><TranslatedText> One </TranslatedText></Decode></CodeListItem><CodeListItem CodedValue="2"/></CodeList>' +
      '<CodeList OID="c.choices" Name="c" redcap:CheckboxChoices="1, Yes | 0, No"><CodeListItem CodedValue="Checked"/></CodeList>',
    ));
  });

  it('keeps fields outside any form in a (no form) form, and falls back to OID for names', () => {
    expectParity(wrap(form('f', ['a']) + text('a') + '<ItemDef OID="orphan" DataType="text" redcap:Calculation="[a]+1"/><ItemDef OID="Form.x" Name=""/>'));
  });

  it('finds calculations by attribute, by element, and not by type attributes', () => {
    expectParity(wrap(
      form('f', ['a', 'b', 'c', 'd', 'e']) +
      item('a', 'redcap:FieldType="calc" redcap:Calculation="[x] + 1"') +
      item('b', 'redcap:FieldType="calc" other:calcType="skip" redcap:CalcFoo="[y]" xmlns:other="urn:o"') +
      item('c', 'redcap:FieldType="calc"', '<redcap:MyCalc>[z] * 2</redcap:MyCalc><redcap:Nested><redcap:Calc>no</redcap:Calc></redcap:Nested>') +
      item('d', 'redcap:CalcType="t" redcap:calcB="" redcap:CalcA="1+1"') +
      item('e', '', '<Calc>1</Calc><Calc>2</Calc>'),
    ));
  });

  it('is tolerant about media lookups (exact beats partial; attribute or child element)', () => {
    expectParity(wrap(
      form('f', ['a', 'b', 'c']) +
      text('a', 'redcap:InlineImageFile="partial.png" redcap:InlineImage="exact.png" redcap:VideoUrlX="v" redcap:VideoDisplayInline="Yes"') +
      text('b', '', '<redcap:MyInlineImageName> child.png </redcap:MyInlineImageName><redcap:VideoUrl>http://v</redcap:VideoUrl><redcap:VideoDisplayInline>TRUE</redcap:VideoDisplayInline>') +
      text('c', 'redcap:VideoDisplayInline="maybe" redcap:inlineimage="   "'),
    ));
  });

  it('reads required, validation, branching, annotation, and attribute names case-insensitively', () => {
    expectParity(wrap(
      form('f', ['a', 'b']) +
      text('a', 'redcap:RequiredField="Y" redcap:TextValidationType="date_ymd" redcap:BranchingLogic="[b] = 1" redcap:FieldAnnotation="@HIDDEN"') +
      item('b', 'redcap:fieldtype="text" redcap:requiredfield="yes" redcap:BRANCHINGLOGIC="[a]=2"'),
    ));
  });

  it('reads events, arms, offsets (JavaScript number syntax), repeating instruments and form refs', () => {
    expectParity(wrap(
      form('f', ['a'], 'redcap:Repeating="Y"') + form('g', ['b']) + text('a') + text('b') +
      '<Protocol><StudyEventRef StudyEventOID="Event.e1" OrderNumber="1" Mandatory="No"/></Protocol>' +
      '<StudyEventDef OID="Event.e1" Name="Baseline" Repeating="No" Type="Common" redcap:UniqueEventName="e1_arm_1" redcap:ArmNum="1" redcap:ArmName="Arm One" redcap:DayOffset="0x10" redcap:OffsetMin="-2.5" redcap:OffsetMax=" 1e2 "><FormRef FormOID="Form.f" Mandatory="No"/><FormRef FormOID="Form.g"/><FormRef FormOID="Form.missing"/></StudyEventDef>' +
      '<StudyEventDef OID="Event.e2" Name="Two" Repeating="Yes" redcap:ArmNum="2" redcap:DayOffset="Infinity" redcap:OffsetMin="" redcap:OffsetMax="abc"><FormRef FormOID="Form.g"/></StudyEventDef>' +
      '<StudyEventDef OID="Event.e3" Name="Three" redcap:ArmNum="1" redcap:DayOffset="1_0" redcap:OffsetMin="5." redcap:OffsetMax=".5"/>' +
      '<redcap:RepeatingInstrumentsAndEvents><redcap:RepeatingInstrument redcap:UniqueEventName="e1_arm_1" redcap:RepeatInstrument="f" redcap:CustomLabel="[a]"/><redcap:RepeatingInstrument redcap:UniqueEventName="e2" redcap:FormName="g"/></redcap:RepeatingInstrumentsAndEvents>',
    ));
  });

  it('reads project name, version and missing data codes', () => {
    const body = form('f', ['a']) + text('a');
    expectParity(wrap(body + '<redcap:MissingDataCodes>NA, Not applicable\nNI,No information\\nUNK\n , \r\nASKU, Asked, but unknown</redcap:MissingDataCodes>',
      'redcap:RedcapVersion="14.0.1" SourceSystemVersion="x"'));
    expectParity(wrap(body, '', '<GlobalVariables><StudyName>  </StudyName></GlobalVariables>'));
    expectParity(wrap(body, '', ''));
    expectParity(wrap(body, '', '<GlobalVariables><redcap:ProtocolName> Protocol </redcap:ProtocolName><StudyName>Other</StudyName></GlobalVariables>'));
  });

  it('reads FormDisplayLogicConditions with event-qualified pairs, and skips unknown forms', () => {
    expectParity(wrap(form('f', ['a']) + form('g', ['b']) + text('a') + text('b') +
      '<redcap:FormDisplayLogicConditions redcap:control_condition="[a]=1" redcap:forms_events="e1_arm_1:f, g, nope, x:y:g,  "/>' +
      '<redcap:FormDisplayLogicConditions redcap:control_condition="" redcap:forms_events="f"/>' +
      '<redcap:FormDisplayLogicConditions redcap:control_condition="[b]=2" redcap:forms_events="zzz"/>'));
  });

  it('falls back to the structure-agnostic FormDisplayLogic search when there are no conditions elements', () => {
    expectParity(wrap(form('f', ['a']) + form('g', ['b']) + text('a') + text('b') +
      '<redcap:FormDisplayLogic redcap:enabled="1">' +
      '<redcap:Rule><redcap:Condition>[a] = 1 and [b] = 2</redcap:Condition><redcap:Forms>f; g | nothing</redcap:Forms></redcap:Rule>' +
      '<redcap:Rule x="[a]=3"><redcap:Target>g</redcap:Target><redcap:Target>f</redcap:Target></redcap:Rule>' +
      '<redcap:Rule><redcap:Condition>[a] = 1 and [b] = 2</redcap:Condition><redcap:Forms>f; g</redcap:Forms></redcap:Rule>' +
      '</redcap:FormDisplayLogic>' +
      '<redcap:MyFormDisplayLogicLeaf kind="[b]=9" target="f"/>' +
      '<redcap:FormDisplayLogicWrapper><redcap:FormDisplayLogicInner>[a]=7 f</redcap:FormDisplayLogicInner>f</redcap:FormDisplayLogicWrapper>'));
  });

  it('falls back by form label too, and ignores rules with no logic or no known form', () => {
    expectParity(wrap(form('f', ['a']) + text('a') +
      '<redcap:FormDisplayLogic><redcap:One logic="[a]=1">f</redcap:One><redcap:Two logic="no brackets">f</redcap:Two><redcap:Three logic="[a]=2">unknown</redcap:Three></redcap:FormDisplayLogic>'));
  });

  it('reads logic outside fields (alerts, queues, nesting, CDATA and split text nodes, label attributes)', () => {
    expectParity(wrap(form('f', ['a']) + text('a') +
      '<redcap:Alerts><redcap:Alert redcap:alert_title="Mail me" form_name="[x]" cond="[a] = 1" note="no refs"><redcap:Message>Hello [name]</redcap:Message>text before <![CDATA[ [cdata] ]]> mid<!-- c --> [after] tail</redcap:Alert><redcap:Alert><redcap:Logic>[a]&lt;3</redcap:Logic></redcap:Alert></redcap:Alerts>' +
      '<redcap:SurveyQueue><redcap:Item name="q1" condition="[b] = 2"><redcap:Deep><redcap:More>[c]</redcap:More>[d]</redcap:Deep></redcap:Item></redcap:SurveyQueue>' +
      '<redcap:SchedulerRule label="rule" xmlns:z="urn:z"><redcap:Alert title="inner">[inner]</redcap:Alert>[outer]</redcap:SchedulerRule>' +
      '<redcap:Reports><redcap:Report><redcap:Filter>[e][a] = 1</redcap:Filter></redcap:Report></redcap:Reports>' +
      '<redcap:Dashboard dash_label="d">[f]</redcap:Dashboard><redcap:EConsent title_form="x" ec="[g]"/><redcap:PdfSnapshots><redcap:PdfSnapshot>[h:value] [i(1)]</redcap:PdfSnapshot></redcap:PdfSnapshots>' +
      '<redcap:FormDisplayLogicReport>[skip]</redcap:FormDisplayLogicReport>'));
  });

  it('works without namespaces, with rebound prefixes, and with a processing instruction and a DOCTYPE', () => {
    expectParity('<ODM><Study OID="s"><MetaDataVersion><ItemDef OID="a" Name="a" FieldType="text" BranchingLogic="[b] = 1"/></MetaDataVersion></Study></ODM>');
    expectParity('<?xml version="1.0"?><!DOCTYPE ODM><?pi data?><ODM xmlns:r="urn:r"><Study OID="s"><r:Thing xmlns:r="urn:other"><ItemDef OID="a" r:FieldType="radio" r:Variable="v"/></r:Thing></Study></ODM>');
  });

  it('handles non-ASCII text and astral characters', () => {
    expectParity(wrap(form('f', ['a']) + text('a', 'redcap:SectionHeader="Ünï 😀 　x y"', '<Question><TranslatedText>日本語 ﻿ &#x1F600;&#160;z</TranslatedText></Question>')));
  });

  it('rejects documents the same way: invalid XML, unbound prefixes, no ItemDef', () => {
    const cases = ['<ODM><ItemDef></ODM>', 'not xml', '<ODM><redcap:ItemDef OID="a"/></ODM>', '<ODM redcap:x="1"><ItemDef OID="a"/></ODM>', '<ODM><Study/></ODM>', '', '<a/><b/>'];
    cases.forEach((source) => {
      let typescriptMessage = '';
      try { parseODM(source); } catch (error) { typescriptMessage = (error as Error).message; }
      const python = parseWithPython(source);
      expect(python.ok, source).toBe(false);
      expect(typescriptMessage, source).not.toBe('');
      // the wording after the colon differs between the two XML parsers; the failure class is the same
      const head = (message: string): string => (message.startsWith('Not valid XML') ? 'Not valid XML' : message);
      expect(head((python as { message: string }).message), source).toBe(head(typescriptMessage));
    });
  });
});
