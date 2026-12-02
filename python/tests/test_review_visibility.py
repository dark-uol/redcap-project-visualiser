"""Regression tests for visibility evaluation review fixes."""

import unittest

from redcap_display.visibility import Context, FieldInfo, Model, _explained_parts, evaluate_visibility_full


class VisibilityReview(unittest.TestCase):
    def test_visibility_outcome_reports_non_convergence(self):
        model = Model(
            fields={
                "a": FieldInfo("a", "text", "form", branching="[b] = 1"),
                "b": FieldInfo("b", "text", "form", branching="[a] <> 1"),
            },
            form_nodes={},
            events=[],
        )
        context = Context(values={"": {"a": "1", "b": "1"}})

        outcome = evaluate_visibility_full(model, context)

        self.assertFalse(outcome.converged)

    def test_explained_parts_does_not_hide_unexpected_errors(self):
        def unexpected_error(_text, _cell, _form):
            raise AttributeError("unexpected evaluator error")

        with self.assertRaises(AttributeError):
            _explained_parts([("1 = 1", None, None)], unexpected_error)


if __name__ == "__main__":
    unittest.main()