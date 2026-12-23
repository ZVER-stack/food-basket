"""Questions and input parsing for the daily meal form."""
import re

from .meal_validation import RUBLE_UNIT, equipment_name

QUESTIONS = {
    "goals": "Какие цели по КБЖУ на день для одного человека? Например: "
             "«2200 ккал, белка не менее 140 г, жиров до 70 г, без рыбы».",
    "budget": "Сколько готовы потратить на продукты за день на все порции? Например: 900 ₽.",
    "servings": "Сколько порций нужно для каждого блюда? Напишите число от 1 до 8.",
    "equipment": "Какая техника есть дома и на чём можно готовить? "
                 "Например: «плита», «аэрогриль» или «плита, духовка, аэрогриль».",
}


def parse_answer(field, text):
    text = text.strip()
    if field == "goals":
        if re.search(r"\d", text) and re.search(r"ккал|калори|бел|жир|углевод|кбжу|бжу", text, re.I):
            return text
    elif field == "budget":
        match = re.fullmatch(rf"(?:до\s+)?(\d{{1,8}}(?:[,.]\d{{1,2}})?)\s*(?:{RUBLE_UNIT})?",
                             text.lower())
        if match:
            return float(match[1].replace(",", ".")) or None
    elif field == "servings":
        match = re.fullmatch(r"([1-8])(?:\s*порц\w*)?", text.lower())
        if match:
            return int(match[1])
    elif field == "equipment":
        parts = [equipment_name(part) for part in re.split(r"\s*(?:[,;]|\bи\b)\s*", text, flags=re.I)
                 if part.strip()]
        if parts and len(parts) <= 10 and all(len(part) <= 40 for part in parts):
            return parts
    return None


def meal_request(answers):
    form = {key: answers[key] for key in ("budget", "servings", "equipment")}
    prompt = (f"{answers['goals']}; до {form['budget']:g} ₽; {form['servings']} порции; "
              f"{', '.join(form['equipment'])}; 1 день")
    return prompt, form
