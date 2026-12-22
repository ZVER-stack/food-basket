"""Адаптер локального tool calling Groq и минимальный HTTP-клиент."""
import asyncio
import json
import math
import os
import socket
import ssl
import time
import urllib.error
import urllib.request

from .meal_actions import action_message, structured_action_payload


class GroqUnavailable(Exception):
    def __init__(self, reason="Модель временно недоступна. Повторите запрос позже."):
        super().__init__(reason)


def _http_reason(status):
    details = {
        400: "API отклонил запрос к модели",
        401: "ключ не принят. Проверьте GROQ_API_KEY",
        403: "API отказал в доступе",
        404: "проверьте адрес API и MODEL_NAME",
        413: "запрос слишком большой для текущего лимита Groq",
        429: "достигнут лимит запросов. Повторите позже",
    }
    return f"Groq HTTP {status} — {details.get(status, 'временная ошибка API')}."


def _provider_code(error):
    if error.code != 400:
        return None
    try:
        payload = json.loads(error.read(16384))
        return payload["error"].get("code")
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _rate_limit_reason(error):
    try:
        message = str(json.loads(error.read(16384))["error"]["message"]).lower()
    except (KeyError, TypeError, ValueError):
        message = ""
    limits = {
        "tokens per day": "суточный лимит токенов",
        "tokens per minute": "минутный лимит токенов",
        "requests per day": "суточный лимит запросов",
        "requests per minute": "минутный лимит запросов",
    }
    category = next((label for marker, label in limits.items() if marker in message), "лимит API")
    reason = f"Groq HTTP 429 — достигнут {category}."
    try:
        seconds = float(error.headers["Retry-After"])
    except (KeyError, ValueError, TypeError):
        return reason
    if math.isfinite(seconds) and seconds > 0:
        reason += f" Groq просит подождать {math.ceil(seconds)} с."
    return reason


def _retry_delay(error):
    if error.code == 429:
        try:
            seconds = float(error.headers.get("Retry-After", "1"))
        except (ValueError, TypeError):
            seconds = 1
        if not 0 <= seconds <= 60:
            return None
        return min(max(seconds + 1, 1), 60)
    if error.code in (500, 502, 503, 504):
        return 1
    return None


def _connection_reason(error):
    reason = getattr(error, "reason", error)
    if isinstance(reason, socket.gaierror):
        return "Не удалось определить адрес api.groq.com. Проверьте подключение и DNS."
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "Не удалось проверить сертификат Groq. Проверьте настройки доверия Python."
    if isinstance(reason, TimeoutError):
        return "Groq не ответил вовремя. Повторите запрос позже."
    return "Не удалось подключиться к Groq. Проверьте доступ к API."


class _InvalidGroqTool(Exception):
    pass


class Groq:
    def __init__(self, api_key):
        self.api_key = api_key
        self.structured_actions = False

    async def __call__(self, messages, tools):
        return await asyncio.to_thread(self._complete, messages, tools)

    def _complete(self, messages, tools):
        if not self.structured_actions:
            try:
                message = self._post({
                    "messages": messages, "tools": tools, "parallel_tool_calls": False,
                    "tool_choice": "auto",
                })
            except _InvalidGroqTool:
                self.structured_actions = True
            else:
                result = {"role": "assistant", "content": message.get("content")}
                if message.get("tool_calls"):
                    result["tool_calls"] = message["tool_calls"]
                return result
        message = self._post(structured_action_payload(messages, tools))
        return action_message(message, tools)

    def _post(self, fields):
        endpoint = os.getenv("GROQ_API_URL", "https://api.groq.com/openai/v1/chat/completions")
        payload = {
            "model": os.getenv("MODEL_NAME", "openai/gpt-oss-120b"),
            "include_reasoning": False, "max_completion_tokens": 2048,
            "reasoning_effort": "low", **fields,
        }
        request = urllib.request.Request(
            endpoint, data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "FoodAI/1.0",
            },
        )
        retry_budget = 60
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return json.load(response)["choices"][0]["message"]
            except urllib.error.HTTPError as error:
                with error:
                    reason = _rate_limit_reason(error) if error.code == 429 else _http_reason(error.code)
                    code = _provider_code(error)
                    history_has_calls = any(m.get("tool_calls") for m in fields["messages"])
                    if "tools" in fields and error.code == 400 and (code == "tool_use_failed" or history_has_calls):
                        raise _InvalidGroqTool from None
                    invalid_json = "response_format" in fields and code == "json_validate_failed"
                    delay = 1 if invalid_json else _retry_delay(error)
                limit = 2 if error.code == 429 else 1
                if delay is None or delay > retry_budget or attempt >= limit:
                    raise GroqUnavailable(reason) from None
            except (TimeoutError, urllib.error.URLError) as error:
                if attempt >= 1:
                    raise GroqUnavailable(_connection_reason(error)) from None
                delay = 1
            retry_budget -= delay
            time.sleep(delay)
