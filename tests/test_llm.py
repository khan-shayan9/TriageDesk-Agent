"""Model adapter tests with fake models (offline, no API calls)."""
import asyncio
import unittest
from unittest.mock import patch
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from app import llm
from app.config import settings


class FakeModel:
    def __init__(self, reply=None, error=None, delay=0.0):
        self.reply, self.error, self.delay = reply, error, delay

    async def ainvoke(self, messages):
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.reply


class CallModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_text_and_usage(self):
        reply = AIMessage(content='{"status": "completed"}',
                          usage_metadata={'input_tokens': 120, 'output_tokens': 30, 'total_tokens': 150})
        result = await llm.call_model(FakeModel(reply=reply), [], timeout=1)
        self.assertEqual((result.text, result.input_tokens, result.output_tokens), ('{"status": "completed"}', 120, 30))

    async def test_cut_off_reply_is_flagged(self):
        cut = AIMessage(content='{"status": "cont', response_metadata={'finish_reason': 'MAX_TOKENS'})
        self.assertTrue((await llm.call_model(FakeModel(reply=cut), [], timeout=1)).truncated)
        whole = AIMessage(content='{}', response_metadata={'finish_reason': 'STOP'})
        self.assertFalse((await llm.call_model(FakeModel(reply=whole), [], timeout=1)).truncated)

    async def test_missing_usage_is_unknown_not_zero(self):
        result = await llm.call_model(FakeModel(reply=AIMessage(content='{}')), [], timeout=1)
        self.assertIsNone(result.input_tokens)
        self.assertIsNone(result.output_tokens)

    async def test_timeout_is_retryable(self):
        with self.assertRaises(llm.ModelUnavailable) as caught:
            await llm.call_model(FakeModel(reply=AIMessage(content='{}'), delay=1), [], timeout=0.05)
        self.assertTrue(caught.exception.retryable)

    async def test_provider_errors(self):
        for error, retryable in [(RuntimeError('429 RESOURCE_EXHAUSTED: quota'), True),
                                 (RuntimeError('403 PERMISSION_DENIED: project denied'), False)]:
            with self.subTest(str(error)):
                with self.assertRaises(llm.ModelUnavailable) as caught:
                    await llm.call_model(FakeModel(error=error), [], timeout=1)
                self.assertEqual(caught.exception.retryable, retryable)

    async def test_error_text_never_contains_the_key(self):
        with patch.object(settings, 'gemini_api_key', SecretStr('secret-test-key')):
            with self.assertRaises(llm.ModelUnavailable) as caught:
                await llm.call_model(FakeModel(error=RuntimeError('bad key secret-test-key')), [], timeout=1)
        self.assertNotIn('secret-test-key', str(caught.exception))


class ModelFactoryTests(unittest.TestCase):
    def tearDown(self):
        llm.get_model.cache_clear()

    def test_unconfigured_model_is_refused(self):
        with patch.object(settings, 'model_provider', 'unconfigured'):
            with self.assertRaises(llm.ModelUnavailable):
                llm.get_model('gemini-3.8-flash')

    def test_configured_model_is_built_without_calling_the_api(self):
        with patch.object(settings, 'model_provider', 'gemini'), \
             patch.object(settings, 'model_name', 'gemini-3.8-flash'), \
             patch.object(settings, 'gemini_api_key', SecretStr('test-key')):
            model = llm.get_model('gemini-3.8-flash')
        self.assertIn('gemini-3.8-flash', model.model)
        self.assertEqual(model.max_retries, 0)
        self.assertEqual(model.response_mime_type, 'application/json')


class CostTests(unittest.TestCase):
    def test_estimates(self):
        self.assertEqual(llm.estimate_cost('gemini-3.8-flash', 1_000_000, 0), 0.75)
        self.assertEqual(llm.estimate_cost('gemini-3.5-flash-lite', 2000, 500), 0.00185)
        self.assertIsNone(llm.estimate_cost('unknown-model', 10, 10))
        self.assertIsNone(llm.estimate_cost('gemini-3.8-flash', None, 10))


if __name__ == '__main__':
    unittest.main()
