"""Preserve visible named qualifiers, including brands absent from brand fields."""
import re
from collections import defaultdict
from rapidfuzz.distance import DamerauLevenshtein

TOKENS = re.compile(r'[a-zа-яё0-9]+', re.I)
PRIVATE = {'samokat': {'самокат','samokat'}, 'vkusvill': {'вкусвилл','vkusvill'},
           'ozon_fresh': {'ozon','fresh','озон','фреш'},
           'lavka_small': {'лавки'}, 'lavka_big': {'лавки'}}


def key(word):
    return word.casefold().replace('ё','е')


class TitleEvidence:
    def __init__(self, products):
        self.known = defaultdict(set); self.brands = defaultdict(set)
        for p in products:
            words = TOKENS.findall(p.name)
            self.known[p.service].update(key(w) for w in words[1:] if len(w)>=4 and not w.islower())
            self.brands[p.service].update(key(w) for w in TOKENS.findall(p.brand) if len(w)>=3)

    def matches(self, query, product, service):
        words = TOKENS.findall(query)
        actual = {key(w) for w in TOKENS.findall(product.name + ' ' + product.brand)}
        cut = bool(re.search(r'\.{2,}|…',query))
        for i, original in enumerate(words):
            word = key(original)
            if (len(word)<4 or word in PRIVATE.get(service,set()) or word in {'кг','мл','шт'}
                    or not (i>0 and not original.islower() or word in self.brands[service]
                            or word in self.known[service])):
                continue
            if word in actual:
                continue
            if cut and i==len(words)-1 and any(w.startswith(word) for w in actual):
                continue
            # A known literal name is stronger evidence than a fuzzy neighbour.
            # One OCR typo is allowed only for a qualifier absent from the source vocabulary.
            if word not in self.known[service] | self.brands[service] and any(
                    DamerauLevenshtein.distance(word,w)<=1 for w in actual):
                continue
            return False
        return True
