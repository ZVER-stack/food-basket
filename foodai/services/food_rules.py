"""Permanent product rules shared by both savings modes."""
import re

DAIRY_FLAVOURS=('персик','малин','клубник','земляник','черник','вишн','манго','маракуй',
                'банан','ананас','кокос','абрикос','ежевик','груш','яблок','ванил','карамел',
                'какао','шоколад','кофе','кориц','апельсин','лимон','дын','фисташ','фундук')


def dairy_flavours(name):
    text=str(name).casefold().replace('ё','е')
    return {flavour for flavour in DAIRY_FLAVOURS if re.search(r'\b'+flavour,text)}


def labelled_age(name):
    text=str(name).casefold().replace('ё','е')
    match=re.search(r'\bс\s+(\d+)\s*(?:[-‑–]\s*)?(?:ти|ми|х)?\s*(месяц\w*|мес\.?|лет|год\w*)\b',text)
    return int(match[1])*(12 if match[2].startswith(('лет','год')) else 1) if match else None


def analogue_traits_errors(original,candidate):
    """Preserve explicitly labelled purpose/properties, not inferred nutrition."""
    from foodai.services.matching import normalized,lactose_free,sugar_free,no_added_sugar
    name=normalized(original['name']);other=normalized(candidate['name'])
    original_text=name+' '+normalized(original.get('category',''))
    candidate_text=other+' '+normalized(candidate.get('category',''))
    age=labelled_age(name);other_age=labelled_age(other)
    child=lambda text,age:age is not None or bool(re.search(r'детск|для детей',text))
    errors=[]
    if child(original_text,age)!=child(candidate_text,other_age):
        errors.append('Детское и обычное питание не взаимозаменяются')
    if age is not None and age!=other_age:
        errors.append('Возрастная маркировка отличается или не подтверждена')
    for label,test in [('без лактозы',lactose_free),('без сахара',sugar_free),
                       ('без глютена',lambda t:bool(re.search(r'\bбез\s*глютен',t)))]:
        if test(name) and not test(other):
            errors.append('Не сохранено свойство: '+label)
    if no_added_sugar(name) and not (no_added_sugar(other) or sugar_free(other)):
        errors.append('Не сохранено свойство: без добавления сахара')
    # A labelled milk species defines a different dairy product. A missing
    # species on a card cannot substantiate a replacement for goat/sheep milk.
    dairy = r'молок|творог|йогурт|сыр\b|кефир|сметан|сливк'
    if re.search(dairy, name) and re.search(dairy, other):
        species = r'\b(?:козь\w*|козий|козин\w*|овечь\w*|овеч\w*|буйвол\w*)\b'
        source_species = {match[:3] for match in re.findall(species, name)}
        candidate_species = {match[:3] for match in re.findall(species, other)}
        if source_species != candidate_species:
            errors.append('Вид молока в продукте отличается или не подтверждён')
    for label,pattern in [('панировка',r'паниров|кляр'),('маринад',r'марин'),('консервы',r'консерв|пресерв')]:
        if bool(re.search(pattern,original_text))!=bool(re.search(pattern,candidate_text)):
            errors.append('Форма продукта отличается: '+label)
    for pattern in ('охлажд','заморож|замороз'):
        if re.search(pattern,original_text) and not re.search(pattern,candidate_text):
            errors.append('Состояние хранения продукта не подтверждено')
    return errors


def is_chocolate(name):
    return bool(re.search(r'\bшоколад|\bchocolate\b', str(name).casefold()))


def egg_grade(name):
    text = str(name).casefold().replace('ё', 'е')
    if is_chocolate(text) or not re.search(r'яйц|яиц', text):
        return None
    found = re.search(r'\b[сc]\s*([оo0вb123])\b', text)
    if found:
        return {'о': '0', 'o': '0', 'в': 'b'}.get(found[1], found[1])
    return None
