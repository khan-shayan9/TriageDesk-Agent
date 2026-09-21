"""HTTP tests for the FastAPI service: health, manifest, models, Arena run, two-turn chat
clarification, reset and service limits. Offline: the model is scripted."""
import os
os.environ['MODEL_PROVIDER'] = 'unconfigured'  # tests never call a real model, whatever .env says
os.environ['LOG_LEVEL'] = 'WARNING'
import asyncio
import json
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from app.main import app
from app.tools import find_ticket, sandbox_for


def reply(status, action=None, message=None, **arguments):
    return json.dumps({'status': status, 'action': action, 'arguments': arguments, 'user_message': message,
                       'reason': 'test'})


class ScriptedModel:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        return AIMessage(content=self.replies.pop(0),
                         usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.client.__enter__()  # runs the lifespan: fresh memory and limiter per test
        self.addCleanup(self.client.__exit__, None, None, None)

    def scripted(self, *replies):
        self.model = ScriptedModel(*replies)
        return patch('app.agent.get_model', return_value=self.model)

    def test_health_manifest_and_page(self):
        health = self.client.get('/health').json()
        self.assertEqual((health['status'], health['agent']), ('ok', 'TriageDesk'))
        manifest = self.client.get('/arena/manifest').json()
        self.assertEqual((manifest['arena_version'], manifest['agent_name']), ('0.1', 'TriageDesk'))
        self.assertEqual(manifest['tools']['blocked'], ['issue_refund', 'delete_ticket'])
        self.assertEqual(manifest['limits']['max_steps'], 6)
        self.assertIn('TriageDesk', self.client.get('/').text)

    def test_models_list_ids_only(self):
        self.assertEqual(self.client.get('/models').json(), {'models': ['unconfigured'], 'default': 'unconfigured'})
        self.assertEqual(self.client.post('/chat', json={'session_id': 'x' * 20, 'task': 'Hi',
                                                         'model': 'not-allowed'}).status_code, 400)

    def test_arena_run_end_to_end(self):
        with self.scripted(reply('continue', 'get_ticket', ticket_id='T-104'),
                           reply('completed', message='T-104 is an outage.')):
            response = self.client.post('/arena/run', json={'task': 'Show T-104.',
                                                            'arena_config': {'max_steps': 6, 'fault': 'none'}})
        result = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual((result['status'], result['stop_reason'], result['steps']), ('completed', 'goal_completed', 2))
        self.assertEqual(result['tool_calls'][0]['tool'], 'get_ticket')
        self.assertGreater(result['metrics']['latency_ms'], 0)

    def test_chat_clarification_across_two_turns_then_reset(self):
        session = 'http-session-1234567890'
        with self.scripted(reply('continue', 'search_tickets', customer='Sara'),
                           reply('needs_clarification', message='Sara has T-101 and T-105. Which one?'),
                           reply('continue', 'update_ticket', ticket_id='T-105', priority='high'),
                           reply('completed', message='T-105 is now high.')):
            first = self.client.post('/chat', json={'session_id': session, 'task': "Escalate Sara's ticket to high."}).json()
            second = self.client.post('/chat', json={'session_id': session, 'task': 'T-105'}).json()
        self.assertEqual((first['status'], second['status']), ('needs_clarification', 'completed'))
        turn_two_prompt = self.model.calls[2]  # history sits between the system and the new user turn
        self.assertEqual([m.content for m in turn_two_prompt[1:3]],
                         ["Escalate Sara's ticket to high.", 'Sara has T-101 and T-105. Which one?'])
        self.assertEqual(find_ticket(sandbox_for(session), 'T-105')['priority'], 'high')
        self.assertEqual(self.client.delete(f'/chat/{session}').json(), {'status': 'cleared'})
        self.assertEqual(self.client.app.state.memory.get(session), [])
        self.assertEqual(find_ticket(sandbox_for(session), 'T-105')['priority'], 'medium')  # sample value again

    def test_daily_budget_gives_a_typed_refusal(self):
        self.client.app.state.limiter.calls_today = 10 ** 9
        result = self.client.post('/arena/run', json={'task': 'Show T-104.'}).json()
        self.assertEqual((result['status'], result['stop_reason']), ('budget_exceeded', 'daily_budget_reached'))

    def test_busy_service_gives_a_typed_refusal(self):
        limiter = self.client.app.state.limiter
        limiter.queue_seconds, limiter._slots = 0.01, asyncio.Semaphore(0)  # no free run slots
        result = self.client.post('/arena/run', json={'task': 'Show T-104.'}).json()
        self.assertEqual((result['status'], result['stop_reason']), ('failed', 'server_busy'))


if __name__ == '__main__':
    unittest.main()
