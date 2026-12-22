"""Nutrition convention of the team's Samokat web API export.

See SAMOKAT_NUTRITION.md for the source audit and scope. The collector copies
attributes.kilocalories/protein/fats/carbohydrates without multiplying by pack
size. These values are per 100 g, including products sold by volume or piece;
that does NOT supply a density or edible weight for those products.
"""
from foodai.models import number

ATTRIBUTES = {'kcal': 'kilocalories', 'protein': 'protein', 'fat': 'fats', 'carbs': 'carbohydrates'}


def apply_samokat_nutrition(product, raw):
    extra = raw.get('extra') or {}
    if extra.get('source') != 'samokat_web_api':
        return
    original = extra.get('raw_product') or {}
    if not isinstance(original, dict):
        return
    if str(original.get('uuid', '')) != product['sku']:
        return
    attrs = original.get('attributes') or {}
    if not isinstance(attrs, dict):
        return
    found = False
    for metric, field in ATTRIBUTES.items():
        value = raw.get(metric)
        if value in (None, ''):
            product[metric] = None
            continue
        try:
            n = number(value)
            if n != number(attrs.get(field)) or not 0 <= n <= (1000 if metric == 'kcal' else 100):
                return
        except (ValueError, TypeError):
            return
        product[metric] = str(n)
        found = True
    if found:
        product.update(nutrition_per='100_g', nutrition_source='product')
