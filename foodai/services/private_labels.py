"""A retailer's name inside a product title can be an explicit product brand."""
import re

LABELS = {
    'samokat': r'\b(?:самокат|samokat)\b',
    'ozon_fresh': r'\b(?:ozon\s*fresh|озон\s*фреш)\b',
    'vkusvill': r'\b(?:вкус\s*вилл|vkusvill)\b',
    'lavka_small': r'\bиз\s+лавки\b',
    'lavka_big': r'\bиз\s+лавки\b',
}


def matches_private_label(query, name, brand, service):
    pattern = LABELS.get(service)
    if not pattern or not re.search(pattern, query, re.I):
        return True
    return bool(re.search(pattern, name + ' ' + (brand or ''), re.I))
