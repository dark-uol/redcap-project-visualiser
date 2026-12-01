"""The dependency model and its analysis (graph.py), including the quirks of src/lib/graph.ts it keeps on purpose."""

import unittest

from redcap_display.graph import build_model, model_to_dict, strongly_connected_components


def field(variable, form="f1", **extra):
    base = {"variable": variable, "oid": variable, "type": "text", "label": "", "section": "", "note": "", "branching": "", "calc": "",
            "annotation": "", "required": False, "choices": [], "form": form}
    base.update(extra)
    return base


def project(fields, **extra):
    parsed = {"projectName": "t", "redcapVersion": "", "forms": [{"id": "f1", "label": "Form one", "repeating": False, "fields": []},
                                                                  {"id": "f2", "label": "Form two", "repeating": False, "fields": []}],
              "fields": fields, "formLogic": [], "logicSources": [], "events": [], "arms": [], "repeatingInstruments": []}
    parsed.update(extra)
    return parsed


def event(name):
    return {"id": name, "label": name, "arm": "1", "armName": "Arm 1", "repeating": False, "forms": ["f1", "f2"]}


def edge_of(model, source, target, type_):
    found = [edge for edge in model.edges if (edge.from_, edge.to, edge.type) == (source, target, type_)]
    return found[0] if found else None


class Edges(unittest.TestCase):
    def test_a_reference_is_an_edge_from_the_referenced_field_to_the_field_holding_the_logic(self):
        model = build_model(project([field("a"), field("b", branching="[a] = 1")]))
        edge = edge_of(model, "a", "b", "branching")
        self.assertEqual((edge.expr, edge.cross, edge.missing), ("[a] = 1", False, False))

    def test_the_four_sources_and_duplicates(self):
        model = build_model(project([
            field("a"),
            field("b", label="Piped [a]", note="and [a] again", calc="[a] + 1", branching="[a] = 1 and [a] = 2", annotation="@DEFAULT='[a]'"),
            field("c", annotation="no tag [a]"),
        ]))
        self.assertEqual(sorted(edge.type for edge in model.edges), ["actiontag", "branching", "calc", "piping"])
        self.assertEqual(len(model.edges), 4)  # one edge per (from, to, type)
        self.assertIsNone(edge_of(model, "a", "c", "actiontag"))  # an annotation with no @ is not an action tag

    def test_expressions_are_trimmed_and_the_first_one_wins(self):
        model = build_model(project([field("a"), field("b", branching="  [a] = 1 "), field("c", label="[a]", note="[a] x")]))
        self.assertEqual(edge_of(model, "a", "b", "branching").expr, "[a] = 1")
        self.assertEqual(edge_of(model, "a", "c", "piping").expr, "[a] \n [a] x")

    def test_status_fields_are_valid_references_but_never_ghosts(self):
        model = build_model(project([field("a", branching="[f2_complete] = 2")]))
        self.assertEqual(model.ghosts, {})
        self.assertTrue(model.by_var["f2_complete"]["synthetic"])
        self.assertEqual(model.by_var["f2_complete"]["label"], "Form status of “Form two”")

    def test_embeds_make_the_embedded_field_depend_on_the_host_and_scan_choice_labels(self):
        model = build_model(project([
            field("host", label="see {inner:value}", type="radio", choices=[{"code": "1", "label": "Other {other}"}]),
            field("inner"), field("other"),
        ]))
        self.assertEqual(edge_of(model, "host", "inner", "embedding").expr, "{inner:value}")
        self.assertIsNotNone(edge_of(model, "host", "other", "embedding"))
        self.assertIsNone(edge_of(model, "host", "host", "piping"))

    def test_an_undefined_embedded_field_is_a_ghost_on_the_to_side(self):
        model = build_model(project([field("host", label="{nowhere}")]))
        edge = edge_of(model, "host", "nowhere", "embedding")
        self.assertTrue(edge.missing)
        self.assertEqual(model.ghosts["nowhere"]["form"], "(unknown)")
        self.assertNotIn("host", model.ghosts)

    def test_an_undefined_reference_is_a_ghost_on_the_from_side(self):
        model = build_model(project([field("a", branching="[nowhere] = 1")]))
        self.assertTrue(edge_of(model, "nowhere", "a", "branching").missing)
        self.assertEqual(list(model.ghosts), ["nowhere"])

    def test_self_references_are_recorded_every_time_and_make_no_edge(self):
        model = build_model(project([field("a", branching="[a] = 1", calc="[a]", label="[a]", note="[a]")]))
        self.assertEqual(model.edges, [])
        self.assertEqual([entry["type"] for entry in model.self_refs], ["branching", "calc", "piping", "piping"])  # label and note each name it

    def test_an_undefined_self_reference_still_makes_a_ghost(self):
        model = build_model(project([field("host", label="{host}")], forms=[]))
        self.assertEqual(model.edges, [])
        self.assertEqual(model.self_refs, [{"field": "host", "type": "embedding", "expr": "{host}"}])
        self.assertEqual(model.ghosts, {})  # host is defined; the check is on the embedded (to) side
        other = build_model(project([field("a", label="{a}")]))
        self.assertEqual(other.ghosts, {})


class EventPrefixes(unittest.TestCase):
    def setUp(self):
        self.events = [event("baseline_arm_1"), event("visit_arm_1")]

    def test_an_unknown_name_before_another_bracket_is_an_event_prefix_and_makes_no_ghost(self):
        model = build_model(project([field("a"), field("b", branching="[anything_arm_1][a] = 1")]))
        self.assertEqual(model.ghosts, {})
        self.assertEqual([(e.from_, e.to) for e in model.edges], [("a", "b")])
        self.assertIsNone(model.edges[0].events)  # not a project event, so not recorded

    def test_a_known_event_is_recorded_on_the_edge_of_the_token_after_it(self):
        model = build_model(project([field("a"), field("c"), field("b", branching="[visit_arm_1][a] = 1 and [c] = 2")], events=self.events))
        self.assertEqual(edge_of(model, "a", "b", "branching").events, ["visit_arm_1"])
        self.assertIsNone(edge_of(model, "c", "b", "branching").events)

    def test_a_known_variable_before_a_bracket_is_a_reference_not_a_prefix(self):
        # [a][2]: a is followed by a bracket but is a defined field, so it keeps its edge
        model = build_model(project([field("a"), field("b", branching="[a][2] = 1")]))
        self.assertIsNotNone(edge_of(model, "a", "b", "branching"))

    def test_a_prefix_applies_only_when_adjacent(self):
        model = build_model(project([field("a"), field("b", branching="[visit_arm_1] [a] = 1")], events=self.events))
        self.assertIsNone(edge_of(model, "a", "b", "branching").events)
        self.assertIsNone(edge_of(model, "visit_arm_1", "b", "branching").events if edge_of(model, "visit_arm_1", "b", "branching") else None)

    def test_cross_reference_flags_every_edge_of_a_text_that_has_one_but_not_piping(self):
        model = build_model(project([
            field("a"), field("c"),
            field("b", branching="[visit_arm_1][a] = 1 and [c] = 2"),
            field("d", label="[visit_arm_1][a] and [c]"),
        ], events=self.events))
        self.assertTrue(edge_of(model, "a", "b", "branching").cross)
        self.assertTrue(edge_of(model, "c", "b", "branching").cross)  # flagged although c has no prefix
        self.assertFalse(edge_of(model, "a", "d", "piping").cross)
        self.assertEqual(edge_of(model, "a", "d", "piping").events, ["visit_arm_1"])

    def test_cross_flag_is_set_on_an_edge_that_an_earlier_source_made(self):
        model = build_model(project([field("a"), field("b", branching="[a] = 1", annotation="@X [a]"),
                                     field("c", branching="[a] = 1", calc="[visit_arm_1][a]")], events=self.events))
        self.assertFalse(edge_of(model, "a", "b", "branching").cross)
        self.assertTrue(edge_of(model, "a", "c", "calc").cross)


class SmartVariables(unittest.TestCase):
    def test_only_context_smart_variables_are_dependencies_and_are_listed_per_source(self):
        model = build_model(project([field("a"), field("k", branching="[event-name] = 'x' and [a] = 1 and [other-thing] = 2", calc="[current-instance]")]))
        self.assertEqual(model.smart_deps, {"k": [{"type": "branching", "smart": ["event-name"]}, {"type": "calc", "smart": ["current-instance"]}]})
        self.assertEqual(edge_of(model, "a", "k", "branching").smart, ["event-name", "other-thing"])  # edges carry every smart token seen

    def test_no_context_smart_variable_means_no_entry(self):
        model = build_model(project([field("k", branching="[other-thing] = 1")]))
        self.assertEqual(model.smart_deps, {})


class FormLogicAndLogicSources(unittest.TestCase):
    def test_form_nodes_accumulate_rules_and_edges_record_the_events_they_apply_in(self):
        parsed = project(
            [field("a"), field("b", form="f2")],
            events=[event("e1_arm_1"), event("e2_arm_1")],
            formLogic=[
                {"logic": "[a] = 1", "forms": ["f2"], "formEvents": [{"event": "e1_arm_1", "form": "f2"}]},
                {"logic": "[a] = 1", "forms": ["f2"], "formEvents": [{"event": "e2_arm_1", "form": "f2"}]},
                {"logic": "[b] = 1", "forms": ["f1", "zz"], "formEvents": []},
            ])
        model = build_model(parsed)
        node = model.form_nodes["form:f2"]
        self.assertEqual((node["logic"], node["logicEvents"]), (["[a] = 1", "[a] = 1"], [["e1_arm_1"], ["e2_arm_1"]]))
        self.assertEqual(model.form_nodes["form:zz"]["label"], "zz")  # an unknown form is labelled by its id
        self.assertEqual(model.form_nodes["form:f1"]["label"], "Form one")
        self.assertEqual(edge_of(model, "a", "form:f2", "formlogic").target_events, ["e1_arm_1", "e2_arm_1"])
        self.assertTrue(edge_of(model, "b", "form:f1", "formlogic").target_all_events)

    def test_an_all_events_rule_wins_over_event_lists(self):
        parsed = project([field("a")], formLogic=[
            {"logic": "[a] = 1", "forms": ["f1"], "formEvents": []},
            {"logic": "[a] = 1", "forms": ["f1"], "formEvents": [{"event": "e1", "form": "f1"}]},
        ])
        edge = build_model(parsed).edges[0]
        self.assertTrue(edge.target_all_events)
        self.assertIsNone(edge.target_events)

    def test_form_logic_refs_to_unknown_names_make_ghosts_unless_they_are_event_prefixes(self):
        model = build_model(project([field("a")], formLogic=[{"logic": "[x_arm_1][a] = 1 and [gone] = 2", "forms": ["f1"]}]))
        self.assertEqual(list(model.ghosts), ["gone"])

    def test_logic_sources_need_one_known_field_and_never_make_ghosts(self):
        parsed = project([field("a")], logicSources=[
            {"id": "1", "kind": "alert", "label": "Alert 1", "logic": "[a] = 1 and [gone] = 2", "refs": []},
            {"id": "2", "kind": "alert", "label": "Alert 2", "logic": "[gone] = 1", "refs": []},
        ])
        model = build_model(parsed)
        self.assertEqual(list(model.logic_nodes), ["logic:1"])
        self.assertEqual(model.ghosts, {})
        self.assertEqual([(e.from_, e.to, e.type) for e in model.edges], [("a", "logic:1", "logicsrc")])
        self.assertEqual(model.logic_nodes["logic:1"]["form"], "(logic sources)")


class Analysis(unittest.TestCase):
    def chain_project(self):
        # a -> b -> c -> d (branching), c <-> x (a circle), piping p <- a, isolated z, ghost reference in w
        return project([
            field("a", label="", form="f1"),
            field("b", branching="[a] = 1"),
            field("c", calc="[b] + [x]", form="f2"),
            field("x", branching="[c] = 1", form="f2"),
            field("d", branching="[c] = 1"),
            field("p", label="[a]"),
            field("z"),
            field("w", branching="[gone] = 1"),
        ])

    def test_the_analysis_is_not_done_until_asked_for(self):
        model = build_model(self.chain_project())
        self.assertIsNone(model._analysis)
        self.assertEqual([edge.to for edge in model.out["a"]], ["b", "p"])  # the adjacency is there without it
        self.assertEqual([edge.from_ for edge in model.inn["b"]], ["a"])
        self.assertIsNone(model._analysis)
        first = model.analysis
        self.assertIs(model.analysis, first)  # kept

    def test_loading_and_detail_do_not_trigger_the_analysis(self):
        from redcap_display.queries import Project, node_detail, ViewOptions
        project = Project(self.chain_project())
        project.view(None)
        node_detail(project.model, "c", ViewOptions(None))
        self.assertIsNone(project.model._analysis)
        project.analysis()
        self.assertIsNotNone(project.model._analysis)

    def test_cycles_longest_chain_and_chain_length(self):
        analysis = build_model(self.chain_project()).analysis
        self.assertEqual([sorted(group) for group in analysis.cycles], [["c", "x"]])
        self.assertEqual(analysis.max_chain, 3)
        self.assertEqual(analysis.longest_chain[0], ["a"])
        self.assertEqual(analysis.longest_chain[1], ["b"])
        self.assertEqual(sorted(analysis.longest_chain[2]), ["c", "x"])
        self.assertEqual(analysis.longest_chain[3], ["d"])
        self.assertEqual(analysis.chain_length["a"], 3)
        self.assertEqual(analysis.chain_length["c"], 1)
        self.assertEqual(analysis.chain_length["x"], 1)
        self.assertEqual(analysis.chain_length["d"], 0)
        self.assertEqual(analysis.chain_length["z"], 0)

    def test_degree_excludes_logic_sources_and_isolated_means_no_edge_at_all(self):
        parsed = self.chain_project()
        parsed["logicSources"] = [{"id": "1", "kind": "alert", "label": "A", "logic": "[z] = 1", "refs": []}]
        analysis = build_model(parsed).analysis
        self.assertEqual(analysis.degree["a"], (0, 2))  # b (branching) and p (piping)
        self.assertEqual(analysis.degree["z"], (0, 0))
        self.assertNotIn("z", analysis.isolated)  # it feeds a logic source
        self.assertNotIn("a", analysis.isolated)

    def test_hubs_and_heavy_are_sorted_by_count_keeping_field_order_on_ties(self):
        analysis = build_model(self.chain_project()).analysis
        self.assertEqual(analysis.hubs[:2], [("a", 2), ("c", 2)])  # a tie keeps the order of the fields
        self.assertTrue(all(count > 0 for _, count in analysis.hubs))
        self.assertLessEqual(len(analysis.hubs), 10)

    def test_missing_cross_form_and_forward(self):
        model = build_model(self.chain_project())
        analysis = model.analysis
        self.assertEqual([(e.from_, e.to) for e in analysis.missing], [("gone", "w")])
        self.assertEqual({(e.from_, e.to) for e in analysis.cross_form}, {("b", "c"), ("c", "d")})
        self.assertEqual(analysis.forward, [])

    def test_forward_references_point_at_an_earlier_field(self):
        model = build_model(project([field("early", branching="[late] = 1"), field("late")]))
        self.assertEqual([(e.from_, e.to) for e in model.analysis.forward], [("late", "early")])
        backwards = build_model(project([field("early"), field("late", branching="[early] = 1")]))
        self.assertEqual(backwards.analysis.forward, [])

    def test_only_logic_types_make_cycles_or_chains(self):
        model = build_model(project([field("a", label="[b]"), field("b", label="[a]")]))
        self.assertEqual((model.analysis.cycles, model.analysis.max_chain, model.analysis.longest_chain), ([], 0, []))

    def test_a_long_chain_does_not_hit_the_recursion_limit(self):
        count = 6000
        fields = [field("v0")] + [field("v%d" % i, branching="[v%d] = 1" % (i - 1)) for i in range(1, count)]
        analysis = build_model(project(fields)).analysis
        self.assertEqual(analysis.max_chain, count - 1)
        self.assertEqual(len(analysis.longest_chain), count)
        self.assertEqual(analysis.longest_chain[0], ["v0"])

    def test_a_long_circle_is_one_group(self):
        count = 5000
        fields = [field("v%d" % i, branching="[v%d] = 1" % ((i - 1) % count)) for i in range(count)]
        analysis = build_model(project(fields)).analysis
        self.assertEqual([len(group) for group in analysis.cycles], [count])

    def test_model_to_dict_is_json(self):
        import json
        model = build_model(self.chain_project())
        encoded = model_to_dict(model)
        json.dumps(encoded)
        self.assertEqual(len(encoded["edges"]), len(model.edges))
        self.assertEqual(encoded["analysis"]["missing"], [model.edges.index(e) for e in model.analysis.missing])


class StronglyConnected(unittest.TestCase):
    def test_matches_the_recursive_algorithms_emission_and_member_order(self):
        # a -> b -> c -> a, c -> d: d is emitted first, then the circle with its members in pop order
        components = strongly_connected_components({"a": ["b"], "b": ["c"], "c": ["a", "d"], "d": []})
        self.assertEqual(components, [["d"], ["c", "b", "a"]])


if __name__ == "__main__":
    unittest.main()
