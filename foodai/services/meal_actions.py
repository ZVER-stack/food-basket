"""Схема и представление действий для резервного режима Groq."""
import json
from uuid import uuid4


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _strict(schema):
    if schema["type"] == "object":
        required = set(schema.get("required", []))
        properties = {}
        for key, value in schema["properties"].items():
            value = _strict(value)
            properties[key] = value if key in required else {"anyOf": [value, {"type": "null"}]}
        return _object(properties)
    if schema["type"] == "array":
        return {"type": "array", "items": _strict(schema["items"])}
    return {key: schema[key] for key in ("type", "enum") if key in schema}


def structured_action_payload(messages, tools):
    alternatives = []
    for tool in tools:
        function = tool["function"]
        alternatives.append({
            **_object({
                "name": {"type": "string", "enum": [function["name"]]},
                "arguments": _strict(function["parameters"]),
            }),
            "description": function["description"],
        })
    alternatives.append(_object({"name": {"type": "string", "enum": ["finish"]}}))
    instruction = (
        'В этом режиме действие передаётся только объектом по схеме JSON, без вызова '
        'встроенных функций и без обычного текста. Для завершения верни '
        '{"action":{"name":"finish"}}. Для действия верни action с name и arguments. '
        'Приложение выполнит его и передаст результат как данные.'
    )
    system_text = "\n\n".join(
        message["content"] for message in messages if message["role"] == "system"
    )
    history = [{"role": "system", "content": f"{system_text}\n\n{instruction}".strip()}]
    names = {}
    for message in messages:
        if message["role"] == "system":
            continue
        if message["role"] == "tool":
            label = names.get(message["tool_call_id"], "инструмент")
            history.append({"role": "user", "content": f"Результат {label}: {message['content']}"})
        elif message.get("tool_calls"):
            calls = [
                {"name": call["function"]["name"], "arguments": call["function"]["arguments"]}
                for call in message["tool_calls"]
            ]
            names.update((call["id"], call["function"]["name"]) for call in message["tool_calls"])
            history.append({"role": "assistant", "content": json.dumps({"actions": calls}, ensure_ascii=False)})
        elif message.get("content"):
            history.append({"role": message["role"], "content": message["content"]})
    return {
        "messages": history,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "foodai_next_action", "strict": True,
                "schema": _object({"action": {"anyOf": alternatives}}),
            },
        },
    }


def _remove_nulls(value):
    if isinstance(value, dict):
        return {key: _remove_nulls(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_remove_nulls(item) for item in value]
    return value


def action_message(message, tools):
    action = json.loads(message["content"])["action"]
    name = action["name"]
    if name == "finish":
        return {"role": "assistant", "content": "Готово."}
    if name not in {tool["function"]["name"] for tool in tools}:
        raise ValueError("Неизвестное действие.")
    arguments = _remove_nulls(action["arguments"])
    if not isinstance(arguments, dict):
        raise ValueError("Некорректные аргументы действия.")
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"foodai-{uuid4().hex}", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }]}
