"""The ODM parser: the DOM behaviour ``src/lib/parser.ts`` relies on, case by case. ``test/odmParity.test.ts`` compares the same
documents with the TypeScript parser."""

import json
import unittest
from pathlib import Path

from redcap_display.odm import parse_odm

NAMESPACES = 'xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:redcap="https://projectredcap.org"'


def wrap(body: str, attributes: str = "", globals_: str = "<GlobalVariables><StudyName>My study</StudyName></GlobalVariables>") -> str:
    return (
        f'<ODM {NAMESPACES} {attributes}><Study OID="Project.X">{globals_}'
        f'<MetaDataVersion OID="M">{body}</MetaDataVersion></Study></ODM>'
    )


def form(form_id: str, items: list) -> str:
    refs = "".join(f'<ItemRef ItemOID="{name}"/>' for name in items)
    return (
        f'<FormDef OID="Form.{form_id}" Name="{form_id}" redcap:FormName="{form_id}"><ItemGroupRef ItemGroupOID="{form_id}.g"/></FormDef>'
        f'<ItemGroupDef OID="{form_id}.g">{refs}</ItemGroupDef>'
    )


def item(variable: str, extra: str = "", children: str = "") -> str:
    return f'<ItemDef OID="{variable}" Name="{variable}" redcap:Variable="{variable}" redcap:FieldType="text" {extra}>{children}</ItemDef>'


class SampleTest(unittest.TestCase):
    def test_the_sample_project_parses_completely(self):
        sample = Path(__file__).resolve().parents[2] / "public" / "sample" / "sample.xml"
        if not sample.exists():
            self.skipTest("sample.xml is not next to the tests (test/pythonEngine.test.ts puts it there on Pyodide)")
        parsed = parse_odm(sample.read_text(encoding="utf-8"))
        self.assertGreater(len(parsed["fields"]), 5)
        self.assertGreater(len(parsed["events"]), 1)
        self.assertEqual(sorted(parsed), sorted([
            "projectName", "redcapVersion", "forms", "fields", "formLogic", "logicSources", "events", "arms",
            "repeatingInstruments", "missingDataCodes", "missingDataLabels",
        ]))
        json.dumps(parsed)  # plain data only


class TextTest(unittest.TestCase):
    def label(self, markup: str) -> str:
        return parse_odm(wrap(form("f", ["a"]) + item("a", "", f"<Question>{markup}</Question>")))["fields"][0]["label"]

    def test_text_content_spans_children_and_cdata(self):
        self.assertEqual(self.label("<TranslatedText>a<![CDATA[<b>b</b>]]> c</TranslatedText>"), "a b c")

    def test_plain_text_keeps_entities_but_formatted_text_decodes_them(self):
        self.assertEqual(self.label("<TranslatedText>x &amp;amp; y</TranslatedText>"), "x &amp; y")
        self.assertEqual(self.label("<redcap:FormattedTranslatedText>x &amp;amp; &amp;#8364; &amp;bogus;</redcap:FormattedTranslatedText>"), "x & € &bogus;")

    def test_entity_decoding_refuses_surrogates_zero_and_out_of_range(self):
        self.assertEqual(self.label("<redcap:FormattedTranslatedText>&amp;#0;&amp;#xD800;&amp;#99999999;</redcap:FormattedTranslatedText>"), "&#0;&#xD800;&#99999999;")

    def test_javascript_whitespace_is_trimmed_not_python_whitespace(self):
        self.assertEqual(self.label("<TranslatedText>﻿  x 　</TranslatedText>"), "x")
        self.assertEqual(self.label("<TranslatedText>\u0085x\u0085</TranslatedText>"), "\u0085x\u0085")

    def test_formatted_label_is_used_only_when_the_plain_one_is_blank(self):
        self.assertEqual(self.label("<TranslatedText> </TranslatedText><redcap:FormattedTranslatedText>fmt</redcap:FormattedTranslatedText>"), "fmt")


class StructureTest(unittest.TestCase):
    def test_namespace_prefixes_do_not_matter_for_lookups(self):
        parsed = parse_odm('<ODM><Study OID="s"><ItemDef OID="a" Name="a" FieldType="radio" BranchingLogic="[b]=1"/></Study></ODM>')
        self.assertEqual(parsed["fields"][0]["type"], "radio")
        self.assertEqual(parsed["fields"][0]["branching"], "[b]=1")
        self.assertEqual(parsed["forms"][0]["id"], "(no form)")

    def test_attribute_names_match_case_insensitively(self):
        parsed = parse_odm(wrap(item("a", "redcap:REQUIREDFIELD='y' redcap:branchinglogic='[x]=1'")))
        self.assertTrue(parsed["fields"][0]["required"])
        self.assertEqual(parsed["fields"][0]["branching"], "[x]=1")

    def test_repeated_variables_merge_and_checkbox_choices_split(self):
        body = form("f", ["c"]) + item("c", 'redcap:CheckboxChoices="1, A | 2, B, C | solo"') + item("c")
        parsed = parse_odm(wrap(body))
        self.assertEqual(len(parsed["fields"]), 1)
        self.assertEqual(parsed["fields"][0]["choices"], [
            {"code": "1", "label": "A"}, {"code": "2", "label": "B, C"}, {"code": "sol", "label": "solo"},
        ])
        self.assertEqual(parsed["forms"][0]["fields"], ["c"])

    def test_calculation_is_found_by_attribute_then_child_but_not_a_type_attribute(self):
        parsed = parse_odm(wrap(
            item("a", 'redcap:CalcType="t" redcap:CalcA="1+1"') + item("b", "", "<redcap:MyCalc>[z]</redcap:MyCalc>") + item("c", 'redcap:CalcType="t"')
        ))
        self.assertEqual([field["calc"] for field in parsed["fields"]], ["1+1", "[z]", ""])

    def test_media_lookup_prefers_the_exact_name_and_reads_child_elements(self):
        parsed = parse_odm(wrap(
            item("a", 'redcap:InlineImageFile="partial.png" redcap:InlineImage="exact.png"')
            + item("b", "", "<redcap:VideoUrl> http://v </redcap:VideoUrl><redcap:VideoDisplayInline>Yes</redcap:VideoDisplayInline>")
        ))
        self.assertEqual(parsed["fields"][0]["media"], {"inlineImage": "exact.png", "videoUrl": "", "videoInline": False})
        self.assertEqual(parsed["fields"][1]["media"], {"inlineImage": "", "videoUrl": "http://v", "videoInline": True})

    def test_event_offsets_follow_javascript_number_syntax_and_are_left_out_when_not_numeric(self):
        def offsets(value: str) -> dict:
            event = f'<StudyEventDef OID="Event.e" Name="E" redcap:ArmNum="1" redcap:DayOffset="{value}"/>'
            return parse_odm(wrap(item("a") + event))["events"][0]

        self.assertEqual(offsets("0x10")["dayOffset"], 16)
        self.assertEqual(offsets(" -2.5 ")["dayOffset"], -2.5)
        self.assertEqual(offsets("5.")["dayOffset"], 5)
        for text in ("", "abc", "1_0", "Infinity", "1e999"):
            self.assertNotIn("dayOffset", offsets(text), text)

    def test_events_get_arms_and_only_known_forms(self):
        body = (
            form("f", ["a"]) + item("a")
            + '<StudyEventDef OID="Event.e1" Name="One" redcap:ArmNum="1" redcap:ArmName="A"><FormRef FormOID="Form.f"/><FormRef FormOID="Form.nope"/></StudyEventDef>'
            + '<StudyEventDef OID="Event.e2" Name="Two" redcap:ArmNum="1"/><StudyEventDef OID="Event.e3" Name="Three" redcap:ArmNum="2"/>'
        )
        parsed = parse_odm(wrap(body))
        self.assertEqual(parsed["events"][0]["forms"], ["f"])
        self.assertEqual(parsed["events"][0]["id"], "e1")
        self.assertEqual(parsed["arms"], [{"num": "1", "name": "A"}, {"num": "2", "name": "Arm 2"}])

    def test_project_name_and_missing_data_codes(self):
        body = item("a") + "<redcap:MissingDataCodes>NA, Not applicable\nNI\\nUNK, Unknown, really\n , x</redcap:MissingDataCodes>"
        parsed = parse_odm(wrap(body, 'redcap:RedcapVersion="1.2"', "<GlobalVariables><StudyName> </StudyName></GlobalVariables>"))
        self.assertEqual(parsed["projectName"], "Project.X")
        self.assertEqual(parsed["redcapVersion"], "1.2")
        self.assertEqual(parsed["missingDataCodes"], ["NA", "NI", "UNK"])
        self.assertEqual(parsed["missingDataLabels"], {"NA": "Not applicable", "UNK": "Unknown, really"})


class FormDisplayLogicTest(unittest.TestCase):
    def test_conditions_elements_give_event_qualified_pairs(self):
        body = (
            form("f", ["a"]) + item("a")
            + '<redcap:FormDisplayLogicConditions redcap:control_condition="[a]=1" redcap:forms_events="e1_arm_1:f, nope, x:y:f"/>'
        )
        self.assertEqual(parse_odm(wrap(body))["formLogic"], [{
            "logic": "[a]=1", "forms": ["f"], "formEvents": [{"event": "e1_arm_1", "form": "f"}, {"event": "x:y", "form": "f"}],
        }])

    def test_fallback_takes_the_longest_bracketed_text_and_the_deepest_matching_element(self):
        body = (
            form("f", ["a"]) + form("g", ["b"]) + item("a") + item("b")
            + "<redcap:FormDisplayLogic><redcap:Rule><redcap:C>[a] = 1</redcap:C><redcap:D>[a] = 1 and [b] = 2</redcap:D><redcap:T>f; g</redcap:T></redcap:Rule></redcap:FormDisplayLogic>"
        )
        self.assertEqual(parse_odm(wrap(body))["formLogic"], [{"logic": "[a] = 1 and [b] = 2", "forms": ["f", "g"]}])

    def test_fallback_matches_form_labels_and_ignores_rules_without_known_forms(self):
        body = form("f", ["a"]) + item("a") + '<redcap:FormDisplayLogic><redcap:One logic="[a]=1">f</redcap:One><redcap:Two logic="[a]=2">zzz</redcap:Two></redcap:FormDisplayLogic>'
        self.assertEqual(parse_odm(wrap(body))["formLogic"], [{"logic": "[a]=1", "forms": ["f"]}])

    def test_duplicate_rules_are_listed_once(self):
        rule = '<redcap:R logic="[a]=1">f</redcap:R>'
        body = form("f", ["a"]) + item("a") + f"<redcap:FormDisplayLogic>{rule}{rule}</redcap:FormDisplayLogic>"
        self.assertEqual(len(parse_odm(wrap(body))["formLogic"]), 1)


class LogicSourceTest(unittest.TestCase):
    def sources(self, markup: str) -> list:
        return parse_odm(wrap(item("a") + markup))["logicSources"]

    def test_attributes_text_cdata_and_split_text_nodes_are_separate_values(self):
        sources = self.sources(
            '<redcap:Alert redcap:alert_title="Mail" cond="[a] = 1" note="plain">lead [b]<![CDATA[ [c] ]]>mid<!-- x -->[d]</redcap:Alert>'
        )
        self.assertEqual(sources, [{
            "id": "alert-1", "kind": "alert", "label": "Mail", "logic": "[a] = 1\nlead [b]\n[c]\n[d]", "refs": ["a", "b", "c", "d"],
        }])

    def test_wrappers_contribute_only_their_logic_children_and_nested_sources_are_separate(self):
        sources = self.sources(
            '<redcap:Alerts><redcap:Alert><redcap:Logic>[x]</redcap:Logic></redcap:Alert></redcap:Alerts>'
            '<redcap:SchedulerRule label="rule"><redcap:Alert title="in">[inner]</redcap:Alert>[outer]</redcap:SchedulerRule>'
        )
        self.assertEqual([(s["id"], s["label"], s["refs"]) for s in sources], [
            ("alert-1", "Alert", ["x"]), ("alert-2", "in", ["inner"]), ("scheduler-1", "rule", ["outer"]),
        ])

    def test_form_display_logic_elements_are_not_logic_sources(self):
        self.assertEqual(self.sources("<redcap:FormDisplayLogicReport>[skip]</redcap:FormDisplayLogicReport>"), [])


class InvalidInputTest(unittest.TestCase):
    def test_bad_documents_raise_value_error(self):
        for text in ("", "not xml", "<ODM><ItemDef></ODM>", "<a/><b/>", "<ODM><redcap:ItemDef OID='a'/></ODM>", "<ODM redcap:x='1'/>", "<ODM><Study/></ODM>"):
            with self.assertRaises(ValueError, msg=text):
                parse_odm(text)

    def test_the_message_for_malformed_xml_starts_like_the_typescript_one(self):
        with self.assertRaisesRegex(ValueError, "^Not valid XML: "):
            parse_odm("<ODM>")


if __name__ == "__main__":
    unittest.main()
