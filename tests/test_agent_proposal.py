import unittest

from self_improve.agent import validated_proposal
from self_improve.project import LoopError


class ProposalValidationTests(unittest.TestCase):
    def setUp(self):
        self.context = {"sources": {"report.py": "amount = 1\n"}}
        self.edit = {"path": "report.py", "old": "amount = 1", "new": "amount = 2"}

    def test_exact_edits_and_empty_proposals_keep_the_existing_contract(self):
        self.assertEqual(
            validated_proposal(self.context, {"summary": "Change amount", "edits": [self.edit]}),
            {"summary": "Change amount", "files": {"report.py": "amount = 2\n"}},
        )
        self.assertEqual(
            validated_proposal(self.context, {"summary": "No change", "edits": []}),
            {"summary": "No change", "files": {}},
        )

    def test_malformed_provider_responses_are_rejected(self):
        for response in ([], {}, {"summary": 1, "edits": []}):
            with self.subTest(response=response), self.assertRaisesRegex(LoopError, "summary and edits"):
                validated_proposal(self.context, response)

        for edits in (
            None,
            {},
            [None],
            [{"path": "report.py", "old": "amount = 1"}],
            [{**self.edit, "new": 2}],
            [{**self.edit, "other": "unexpected"}],
        ):
            with self.subTest(edits=edits), self.assertRaisesRegex(LoopError, "every edit"):
                validated_proposal(self.context, {"summary": "Invalid", "edits": edits})

    def test_source_context_and_edit_matching_are_still_required(self):
        proposal = {"summary": "Change amount", "edits": [self.edit]}
        with self.assertRaisesRegex(LoopError, "source content"):
            validated_proposal({"sources": []}, proposal)
        with self.assertRaisesRegex(LoopError, "one exact excerpt"):
            validated_proposal({"sources": {"report.py": "different\n"}}, proposal)
