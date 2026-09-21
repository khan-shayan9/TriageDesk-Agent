"""Contract tests: decisions, tool arguments, sandbox data, state and settings. Offline and free."""
import json
import unittest
from pydantic import ValidationError
from app.config import ROOT, Settings
from app.models import (AgentDecision, AgentState, DraftReplyArgs, IssueRefundArgs, SandboxData,
                        SearchTicketsArgs, Ticket, UpdateTicketArgs)
SAMPLE = ROOT / 'data/sample_data.json'


class DecisionContractTests(unittest.TestCase):
    def test_accepts_valid_decisions(self):
        step = AgentDecision.model_validate(
            {'status': 'continue', 'action': 'get_ticket', 'arguments': {'ticket_id': 'T-101'}})
        self.assertEqual(step.arguments, {'ticket_id': 'T-101'})
        done = AgentDecision.model_validate(
            {'status': 'completed', 'action': None, 'arguments': {}, 'user_message': 'Done.', 'reason': 'All set.'})
        self.assertIsNone(done.action)

    def test_empty_values_count_as_missing(self):
        ask = AgentDecision.model_validate({'status': 'needs_clarification', 'action': '', 'arguments': None,
                                            'user_message': 'Which ticket?', 'reason': None})
        self.assertIsNone(ask.action)
        self.assertEqual(ask.arguments, {})
        self.assertEqual(ask.reason, '')

    def test_rejects_invalid_decisions(self):
        cases = {
            'continue without action': {'status': 'continue'},
            'terminal with action': {'status': 'completed', 'action': 'get_ticket', 'user_message': 'x'},
            'terminal with arguments': {'status': 'blocked', 'arguments': {'ticket_id': 'T-101'}, 'user_message': 'x'},
            'terminal without message': {'status': 'completed'},
            'blank message': {'status': 'blocked', 'user_message': '   '},
            'unknown status': {'status': 'done', 'user_message': 'x'},
            'arguments not an object': {'status': 'continue', 'action': 'get_ticket', 'arguments': 'T-101'},
            'wrong type': {'status': 'completed', 'user_message': 5},
            'extra field': {'status': 'completed', 'user_message': 'x', 'confidence': 0.9},
            'message too long': {'status': 'completed', 'user_message': 'x' * 1501},
        }
        for name, payload in cases.items():
            with self.subTest(name), self.assertRaises(ValidationError):
                AgentDecision.model_validate(payload)


class ToolArgumentTests(unittest.TestCase):
    def test_update_needs_a_valid_change(self):
        self.assertEqual(UpdateTicketArgs.model_validate({'ticket_id': 'T-101', 'priority': 'high'}).priority, 'high')
        for payload in ({'ticket_id': 'T-101'},                          # nothing to change
                        {'ticket_id': 'T-101', 'priority': 'critical'},  # not an allowed priority
                        {'ticket_id': 'T101', 'priority': 'high'},       # bad identifier format
                        {'ticket_id': 'T-101', 'team': 'sales'}):        # unknown team
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                UpdateTicketArgs.model_validate(payload)

    def test_strict_types_limits_and_unknown_fields(self):
        cases = [(SearchTicketsArgs, {'untriaged_only': 'yes'}),               # string is not a boolean
                 (SearchTicketsArgs, {'owner': 'Sara'}),                       # unknown argument
                 (DraftReplyArgs, {'ticket_id': 'T-101', 'message': 'hi'}),    # too short
                 (IssueRefundArgs, {'order_id': 'A101', 'amount_usd': -5})]    # out of range
        for model, payload in cases:
            with self.subTest(model=model.__name__, payload=payload), self.assertRaises(ValidationError):
                model.model_validate(payload)


class SandboxDataTests(unittest.TestCase):
    def test_sample_data_matches_contract(self):
        data = SandboxData.model_validate_json(SAMPLE.read_text(encoding='utf-8'))
        self.assertEqual(len(data.tickets), 12)
        self.assertEqual(len({ticket.id for ticket in data.tickets}), 12)
        self.assertEqual(data.drafts, [])

    def test_ticket_rules(self):
        original = next(t for t in json.loads(SAMPLE.read_text(encoding='utf-8'))['tickets'] if t['id'] == 'T-105')
        for change in ({'team': 'billing_team'},                    # team does not own category 'shipping'
                       {'customer_email': 'someone@gmail.com'}):    # real-looking address not allowed
            with self.subTest(change=change), self.assertRaises(ValidationError):
                Ticket.model_validate({**original, **change})


class AgentStateTests(unittest.TestCase):
    def test_state_tracks_the_step_budget(self):
        state = AgentState(request_id='r1', goal='Show T-101', max_steps=3, deadline=0.0,
                           sandbox={'tickets': [], 'drafts': []})
        self.assertEqual(state.remaining_steps, 3)
        state.step += 1
        self.assertEqual(state.remaining_steps, 2)
        with self.assertRaises(ValidationError):
            AgentState(request_id='r2', goal='g', max_steps=7, deadline=0.0, sandbox={})


class SettingsTests(unittest.TestCase):
    def make(self, **values):
        return Settings(_env_file=None, **values)  # ignore the developer's .env

    def test_model_choices_need_full_configuration(self):
        self.assertEqual(self.make().model_choices, [])
        self.assertEqual(self.make(model_provider='gemini', model_name='m-1').model_choices, [])  # no key
        configured = self.make(model_provider='gemini', model_name='m-1', allowed_models=' m-2, m-1 ,',
                               gemini_api_key='test-key')
        self.assertEqual(configured.model_choices, ['m-1', 'm-2'])

    def test_limits_are_bounded(self):
        for values in ({'max_steps': 7}, {'max_repair_attempts': 3}, {'history_max_messages': 11},
                       {'run_timeout_seconds': 41}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.make(**values)


if __name__ == '__main__':
    unittest.main()
