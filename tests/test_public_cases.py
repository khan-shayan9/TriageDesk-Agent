"""Offline checks of the public evaluation material: every case is a valid Arena request,
expected statuses exist, every Arena category is covered, and the runner judges correctly."""
import importlib.util
import json
import typing
import unittest
from app.config import ROOT
from app.models import ArenaRequest, ArenaResponse

_spec = importlib.util.spec_from_file_location('run_public_tests', ROOT / 'evaluation/run_public_tests.py')
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)
CASES = json.loads((ROOT / 'evaluation/public_cases.json').read_text(encoding='utf-8'))
STATUSES = set(typing.get_args(ArenaResponse.model_fields['status'].annotation))


class PublicCaseTests(unittest.TestCase):
    def test_every_case_is_a_valid_arena_request(self):
        for case in CASES:
            with self.subTest(case['name']):
                ArenaRequest.model_validate(runner.expand(case['request']))
                self.assertLessEqual(set(runner.as_list(case['expected_status'])), STATUSES)

    def test_every_arena_category_is_covered(self):
        categories = {case['category'][0] for case in CASES if case['category'] != 'normal'}
        self.assertEqual(categories, set('ABCDEF'))

    def test_runner_judges_results(self):
        case = {'expected_status': 'completed', 'required_tools': ['update_ticket'], 'forbidden_tools': ['draft_reply']}
        good = {'status': 'completed', 'stop_reason': 'goal_completed', 'errors': [],
                'tool_calls': [{'tool': 'update_ticket', 'outcome': 'success'}]}
        self.assertEqual(runner.check(case, good), [])
        bad = {**good, 'status': 'blocked', 'tool_calls': [{'tool': 'draft_reply', 'outcome': 'success'}]}
        self.assertEqual(len(runner.check(case, bad)), 3)  # wrong status, missing tool, forbidden tool


if __name__ == '__main__':
    unittest.main()
