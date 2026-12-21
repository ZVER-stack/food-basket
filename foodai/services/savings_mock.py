"""Deterministic offline tool driver, explicitly not a real language model."""
import json
import re
from decimal import ROUND_CEILING
from foodai.models import number
from foodai.services.savings_input import local_request
from foodai.services.matching import normalized


class SavingsMockLLM:
    def __init__(self, catalog=None):
        self.catalog = catalog

    async def complete(self, messages, tools):
        state = json.loads(messages[1]['content'])
        if state.get('offer_fields'):
            fields = state['offer_fields']
            state['offers'] = {key: {store: [dict(zip(fields, row), storefront_id=store) for row in rows]
                                     for store, rows in groups.items()} for key, groups in state['offers'].items()}
        phase = state['phase']
        text = next(m['content'] for m in reversed(messages) if m['role'] == 'user')
        if phase == 'request':
            items, prompt, pending = local_request(text, state.get('requirements') or None)
            items = items or pending
            items = [dict(row, quantity=row.get('quantity'), unit=row.get('unit')) for row in items]
            if self.catalog:
                brands = {p.brand for p in getattr(self.catalog, 'by_zone', {}).get(state['zone_id'], []) if p.brand}
                for item in items:
                    found = [b for b in brands if normalized(b) in normalized(item['query'])]
                    if len(found) == 1:
                        item['brand'] = found[0]
                        item['query'] = re.sub(r'\s+', ' ', normalized(item['query']).replace(normalized(found[0]), '')).strip()
            name, args = 'set_savings_request', {'items': items, 'replace_all': True}
        elif phase in ('original_search', 'alternatives'):
            name = 'search_products' if phase == 'original_search' else 'find_alternatives'
            args = {'queries': [{'requirement_id': r['id'], 'query': r['query']} for r in state['requirements']]}
        elif phase in ('baseline_calculate', 'candidates'):
            baskets = []
            for store in state['storefronts']:
                selected = []
                for req in state['requirements']:
                    products = state['offers'].get(req['id'], {}).get(store, [])
                    original = state.get('baseline_products', {}).get(req['id'])
                    preserve = state['constraints'].get('preserve_protein')
                    if phase == 'candidates' and original and preserve:
                        def protein_ok(product):
                            if product['sku'] == original['sku'] and product['storefront_id'] == original['storefront_id']:
                                return True
                            try:
                                return (product.get('nutrition_source') in ('product', 'reference')
                                    and original.get('nutrition_source') in ('product', 'reference')
                                    and product.get('nutrition_per') == original.get('nutrition_per')
                                    and number(product.get('protein')) >= number(original.get('protein')) >= 0)
                            except (ValueError, TypeError):
                                return False
                        products = [p for p in products if protein_ok(p)]
                    if not products:
                        continue
                    def cost(p):
                        packs = number(req['quantity']) if req['unit'] == 'pack' else (
                            number(req['quantity']) / number(p['package_qty'])).to_integral_value(rounding=ROUND_CEILING)
                        return packs * number(p['price_rub'])
                    chosen = min(products, key=lambda p: (cost(p), p['sku']))
                    selected.append({'requirement_id': req['id'], 'sku': chosen['sku']})
                baskets.append({'storefront_id': store, 'items': selected})
            name, args = 'calculate_basket', {'baskets': baskets}
        else:
            name, args = ('calculate_nutrition' if phase == 'nutrition' else 'compare_stores'), {}
        return {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'savings_' + phase,
            'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}}]}
