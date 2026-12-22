import json
from io import BytesIO
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError

from foodai.agents.meal_plan import TOOLS
from foodai.services.meal_llm import Groq, GroqUnavailable


class GroqProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def test_local_tool_call_and_rate_limit_retry(self):
        tool_calls = [{
            "id": "call_1", "type": "function",
            "function": {"name": "search_products", "arguments": '{"queries":["рис"]}'},
        }]
        completion = {"choices": [{"message": {"tool_calls": tool_calls,
                                             "reasoning": "private", "content": None}}]}
        response = BytesIO(json.dumps(completion, ensure_ascii=False).encode())
        rate_limits = [
            HTTPError("https://example.test", 429, "rate limit", {"Retry-After": seconds}, None)
            for seconds in ("5", "2")
        ]
        messages = [{"role": "user", "content": "Найди рис"}]
        with (
            patch("foodai.services.meal_llm.urllib.request.urlopen", side_effect=[*rate_limits, response]) as http,
            patch("foodai.services.meal_llm.time.sleep") as delay,
            patch.dict("os.environ", {"MODEL_NAME": "openai/gpt-oss-120b"}),
        ):
            result = await Groq("fixture-key")(messages, TOOLS)
        self.assertEqual(http.call_count, 3)
        self.assertEqual(delay.call_args_list, [call(6), call(3)])
        request = http.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.get_header('User-agent'), 'FoodAI/1.0')
        self.assertEqual(body["model"], "openai/gpt-oss-120b")
        self.assertFalse(body["include_reasoning"])
        self.assertEqual(body["messages"], messages)
        self.assertEqual(body["tools"], TOOLS)
        self.assertEqual(result, {"role": "assistant", "content": None, "tool_calls": tool_calls})

    async def test_http_denial_reports_status_without_response_body(self):
        error = HTTPError("https://example.test", 403, "forbidden", {}, BytesIO(b"private"))
        with patch("foodai.services.meal_llm.urllib.request.urlopen", side_effect=error) as http:
            with self.assertRaisesRegex(GroqUnavailable, r"^Groq HTTP 403 — API отказал в доступе\.$"):
                await Groq("fixture-key")([], TOOLS)
        http.assert_called_once()

    async def test_groq_switches_to_structured_actions_after_malformed_tool_call(self):
        error_body = BytesIO(b'{"error":{"code":"tool_use_failed"}}')
        error = HTTPError("https://example.test", 400, "tool use failed", {}, error_body)
        action = {"action": {"name": "set_request", "arguments": {
            "targets": {"kcal": {"value": 2200, "mode": "exact"}, "protein": None},
            "budget": 900, "replace_meal": None,
        }}}
        responses = [
            BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(payload)}}]}).encode())
            for payload in (action, {"action": {"name": "finish"}})
        ]
        messages = [{"role": "user", "content": "Рацион на 2200 ккал до 900 рублей."}]
        client = Groq("fixture-key")
        with patch("foodai.services.meal_llm.urllib.request.urlopen", side_effect=[error, *responses]) as http:
            result = await client(messages, TOOLS)
            call = result["tool_calls"][0]
            messages.extend([result, {
                "role": "tool", "tool_call_id": call["id"], "content": '{"budget":900}',
            }])
            finished = await client(messages, TOOLS)

        self.assertEqual(http.call_count, 3)
        first, fallback, continued = [json.loads(request.args[0].data) for request in http.call_args_list]
        self.assertIn("tools", first)
        self.assertNotIn("tools", fallback)
        self.assertTrue(fallback["response_format"]["json_schema"]["strict"])
        self.assertEqual(continued["response_format"], fallback["response_format"])
        self.assertTrue(all(message["role"] != "tool" for message in continued["messages"]))
        self.assertIn('Результат set_request: {"budget":900}', continued["messages"][-1]["content"])
        self.assertEqual(call["function"]["name"], "set_request")
        self.assertEqual(json.loads(call["function"]["arguments"]), {
            "targets": {"kcal": {"value": 2200, "mode": "exact"}}, "budget": 900,
        })
        self.assertEqual(finished["content"], "Готово.")

    async def test_groq_retries_transient_structured_validation_error(self):
        native_error = HTTPError("https://example.test", 400, "tool use failed", {},
                                 BytesIO(b'{"error":{"code":"tool_use_failed"}}'))
        json_error = HTTPError("https://example.test", 400, "invalid generated JSON", {},
                               BytesIO(b'{"error":{"code":"json_validate_failed"}}'))
        content = json.dumps({"action": {"name": "finish"}})
        response = BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())
        with (
            patch("foodai.services.meal_llm.urllib.request.urlopen",
                  side_effect=[native_error, json_error, response]) as http,
            patch("foodai.services.meal_llm.time.sleep") as delay,
        ):
            answer = await Groq("fixture-key")([], TOOLS)

        self.assertEqual(answer, {"role": "assistant", "content": "Готово."})
        self.assertEqual(http.call_count, 3)
        delay.assert_called_once_with(1)

    async def test_generic_400_after_invalid_plan_preserves_validation_feedback(self):
        messages = [{"role": "assistant", "tool_calls": [{"id": "p", "type": "function",
                     "function": {"name": "plan_day", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "p", "content": "Добавьте ужин"}]
        error = HTTPError("https://example.test", 400, "", {}, BytesIO(b'{"error":{}}'))
        response = {"choices": [{"message": {"content": '{"action":{"name":"finish"}}'}}]}
        with patch("foodai.services.meal_llm.urllib.request.urlopen",
                   side_effect=[error, BytesIO(json.dumps(response).encode())]) as http:
            await Groq("fixture-key")(messages, TOOLS)
        fallback = json.loads(http.call_args.args[0].data)
        self.assertIn("Добавьте ужин", fallback["messages"][-1]["content"])
        self.assertIn("response_format", fallback)

    async def test_long_daily_quota_wait_is_reported_without_retry(self):
        body = BytesIO(b'{"error":{"message":"Rate limit reached on tokens per day (TPD)"}}')
        error = HTTPError("https://example.test", 429, "", {"Retry-After": "178"}, body)
        with patch("foodai.services.meal_llm.urllib.request.urlopen", side_effect=error) as http:
            with self.assertRaisesRegex(GroqUnavailable, "суточный лимит токенов.*178 с"):
                await Groq("fixture-key")([], TOOLS)
        http.assert_called_once()
