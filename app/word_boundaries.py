"""Recover word gaps from source evidence, not a dictionary of guessed word splits."""
from collections import defaultdict
from functools import lru_cache
import json
import os
import re

ENV = 'PDF_TRANSLATOR_WORD_GAPS'
ENV_UNDERSCORES = 'PDF_TRANSLATOR_UNDERSCORE_PAIRS'
_TRIPLE = re.compile(r'(?<![\w./:@-])([A-Z][a-zA-Z]{2,32}) ([a-z]{1,5}) ([a-z]{1,6}\.)(?!\w)')
_WORD = re.compile(r'[a-zA-Z]+')
_US_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]*_[A-Za-z0-9][A-Za-z0-9_-]*')


_TITLE = re.compile(r'^(\d{1,3}(?:\.\d{1,3}){0,5}\.?) *[ \n]([A-Z][A-Za-z ,\-]{7,110})$', re.M)


MODEL_SIZE = re.compile(
    r"(?<![A-Za-z0-9_./-])([A-Z][A-Za-z0-9]{1,15}-\d{1,4})[ \t\xa0]+"
    r"(\d{1,6}(?:\.\d+)?(?:[KMBT]|GB|MB|GHz|MHz))(?![A-Za-z0-9_/])"
)


_JOINED_MODEL = re.compile(
    r"(?<![A-Za-z0-9_./:@-])[A-Z][A-Za-z0-9]{1,15}-\d{2,10}(?:\.\d+)?"
    r"(?:[KMBT]|GB|MB|GHz|MHz)(?![A-Za-z0-9_/])"
)


def collect(path, pages):
    import pymupdf as fitz
    variants = defaultdict(set)
    words = set()
    titles = set()
    with fitz.open(path) as doc:
        for number in pages:
            for block in doc[number-1].get_text('blocks'):
                if block[6] != 0:
                    continue
                text = block[4].replace("‑", "-").replace("‐", "-")
                for name, size in MODEL_SIZE.findall(text):
                    variants[name + size].add(name + " " + size)
                words.update(m.casefold() for m in _JOINED_MODEL.findall(text))
                words.update(w.casefold() for w in _WORD.findall(block[4]))
                if len(titles) <= 200:
                    for number_text, heading in _TITLE.findall(block[4]):
                        titles.add(number_text + ' ' + heading.rstrip())
                for m in _TRIPLE.finditer(block[4]):
                    left, middle, last = m.groups()
                    variants[left+middle+' '+last].add(m[0])
            if len(variants)>2000 or len(words)>150000:
                return ''
    # If the unsplit spelling also exists, even on another page, abstain.
    pairs = {k:next(iter(v)) for k,v in variants.items()
             if len(v)==1 and k.split()[0].casefold() not in words}
    data = json.dumps(pairs,sort_keys=True,separators=(',',':')) if pairs else ''
    if 0 < len(titles) <= 200:
        combined = json.dumps(dict(pairs, titles=sorted(titles)), sort_keys=True, separators=(',', ':'))
        if len(combined) <= 8192:
            return combined
    return data if len(data)<=8192 else ''


def collect_underscore_pairs(path, pages):
    """Collect exact adjacent token pairs joined by `_` in source PDF pages.

    Returns a compact JSON list (including `'[]'` when scanned with zero hits)
    so downstream identifier masking can distinguish real split identifiers
    (e.g. `slim_solve`) from ordinary prose adjacent to `{vN}` formulas.
    """
    import pymupdf as fitz
    pairs = set()
    with fitz.open(path) as doc:
        for number in pages:
            text = doc[number - 1].get_text('text')
            for tok in _US_TOKEN.findall(text):
                segs = [s.lower() for s in tok.split('_') if s]
                for a, b in zip(segs, segs[1:]):
                    pairs.add(f'{a}_{b}')
            if len(pairs) > 400:
                break
    data = json.dumps(sorted(pairs), separators=(',', ':'))
    if len(data) > 8192:
        trimmed = []
        size = 2
        for item in sorted(pairs):
            cost = len(json.dumps(item)) + (1 if trimmed else 0)
            if size + cost > 8192:
                break
            trimmed.append(item)
            size += cost
        data = json.dumps(trimmed, separators=(',', ':'))
    return data


@lru_cache(maxsize=4)
def _underscore_set(payload):
    try:
        items = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(items, list):
        return None
    return frozenset(x.lower() for x in items if isinstance(x, str) and '_' in x)


def has_underscore_pair(left: str, right: str) -> bool | None:
    """True/False when source evidence env is present, None when unscanned."""
    payload = os.environ.get(ENV_UNDERSCORES)
    if payload is None:
        return None
    allowed = _underscore_set(payload)
    if allowed is None:
        return None
    a, b = left.lower(), right.lower()
    if f'{a}_{b}' in allowed:
        return True
    # Also tolerate a trailing punctuation prefix stripped before the word (e.g. "(slim").
    a_tail = re.sub(r'^[^a-z0-9]+', '', a)
    b_head = re.sub(r'[^a-z0-9]+$', '', b)
    if a_tail and b_head and f'{a_tail}_{b_head}' in allowed:
        return True
    return False


@lru_cache(maxsize=1)
def _index(payload):
    try:
        pairs = json.loads(payload)
    except ValueError:
        return {}
    if not isinstance(pairs,dict):
        return {}
    return {k:v for k,v in pairs.items() if isinstance(v,str) and (_TRIPLE.fullmatch(v) or MODEL_SIZE.fullmatch(v))
            and v.replace(' ','',1)==k}


_JOINED = re.compile(r'(?<![\w./:@-])[A-Z][a-zA-Z]{3,37} [a-z]{1,6}\.(?![\w/])')



_SENTENCE = re.compile(r"(?<![\w./:@-])[a-z]{3,60}\.[A-Z][a-z]{1,59}(?![\w./:@(-])")
_STYLE_BREAK = re.compile(r"(?<![\w./:@-])([a-z]{3,60}\.)(</style>)([A-Z][a-z]{1,59})(?![\w./:@(-])")
_SENTENCE_FILE = 'source-sentences.txt'


def write_sentence_source(path, pages, folder):
    """Make original whitespace available to the engine for this chunk only."""
    import pymupdf as fitz
    with fitz.open(path) as doc:
        lines = [doc[n-1].get_text() for n in pages]
    text = '\n\n'.join(lines)
    if len(text) <= 2_000_000 and re.search(r'[a-z]{3}\.\s+[A-Z][a-z]', text):
        (folder / _SENTENCE_FILE).write_text(text, encoding='utf8')


@lru_cache(maxsize=1)
def _sentence_map(path, stamp):
    try:
        source = path.read_text(encoding='utf8')
    except (OSError, UnicodeError):
        return {}
    candidates = defaultdict(set)
    for m in re.finditer(r'(?<![\w./:@-])[a-z]{3,}\.[ \t\n]+[A-Z][a-z]+(?!\w)', source):
        left, right = m[0].split()
        before = re.search(r'(?:\b[a-z]+[ \t]+){1,3}$', source[max(0,m.start()-60):m.start()])
        after = re.match(r'(?:[ \t]+[a-z]+\b){1,3}', source[m.end():m.end()+60])
        prefix = before[0].split() if before else []
        suffix = after[0].split() if after else []
        for i in range(len(prefix)+1):
            for j in range(len(suffix)+1):
                words = prefix[i:] + [left, right] + suffix[:j]
                candidates[''.join(words)].add(' '.join(words))
    joined = set(re.findall(r'[a-z]{3,60}\.[A-Z][a-z]{1,59}', source))
    return {k: next(iter(v)) for k,v in candidates.items() if len(v)==1 and k not in joined}


def repair_sentences(text):
    # Engine aliases and source evidence share the current temporary chunk directory.
    from pathlib import Path
    folder = os.environ.get('PDF_TRANSLATOR_GLYPH_DIR')
    if not folder or '<code' in text.lower() or not (_SENTENCE.search(text) or _STYLE_BREAK.search(text)):
        return text
    path = Path(folder) / _SENTENCE_FILE
    try:
        pairs = _sentence_map(path, path.stat().st_mtime_ns)
    except OSError:
        return text
    def separate_style(match):
        left, tag, right = match.groups()
        if pairs.get(left + right) == left + ' ' + right:
            return left + tag + ' ' + right
        return match[0]

    text = _STYLE_BREAK.sub(separate_style, text)
    return _SENTENCE.sub(lambda m: pairs.get(m[0], m[0]), text)

def repair(text):
    payload=os.environ.get(ENV,'')
    if not payload or len(payload)>8192:
        return text
    pairs=_index(payload)
    if pairs and '-' in text:
        text = _JOINED_MODEL.sub(lambda m: pairs.get(m[0], m[0]), text)
    return _JOINED.sub(lambda m:pairs.get(m[0],m[0]),text) if pairs else text


@lru_cache(maxsize=1)
def _titles(payload):
    try:
        hints = json.loads(payload)
    except ValueError:
        return {}
    titles = hints.get('titles') if isinstance(hints, dict) else None
    if not isinstance(titles, list):
        return {}
    choices = defaultdict(set)
    for title in titles:
        if isinstance(title, str) and _TITLE.fullmatch(title) and not re.search(r'[^\x20-\x7e]|  ', title):
            choices[title.replace(' ', '')].add(title)
    return {key: next(iter(values)) for key, values in choices.items() if len(values) == 1}


def repair_title(text):
    """Only insert missing spaces from a unique, complete numbered source heading."""
    payload = os.environ.get(ENV, '')
    if not payload or len(payload) > 8192 or not _TITLE.fullmatch(text):
        return text
    target = _titles(payload).get(text.replace(' ', ''))
    if not target or len(text) >= len(target):
        return text
    # Existing separators must not move (including inside names and acronyms).
    def breaks(value):
        return {len(value[:i].replace(' ', '')) for i, ch in enumerate(value) if ch == ' '}
    return target if breaks(text) < breaks(target) else text


def restore_gaps(source, page):
    """Native glyph reuse can put both word gaps at one boundary. Keep both endpoints."""
    import formula_groups as fg
    if page.rotation or len(page.get_contents()) != 1 or page.get_xobjects():
        return 0
    src = source.get_text()
    triples = defaultdict(set)
    for match in _TRIPLE.finditer(src):
        triples[''.join(match.groups())].add(match.groups())
    if not triples:
        return 0
    doc = page.parent
    ref, = page.get_contents()
    data = doc.xref_stream(ref)
    ops = fg.order.parse_ops(data)
    runs = fg.read_runs(page, ops)
    text = ''.join(r.text if len(r.text) == 1 else '!' for r in runs)
    edits = []
    for m in re.finditer(r'(?<![A-Za-z0-9_./@-])[A-Z][a-zA-Z]{5,43}\.(?![A-Za-z0-9_/])',text):
        if len(triples.get(m[0], ())) != 1 or m[0] in src:
            continue
        a,b,c = next(iter(triples[m[0]]))
        if any(v in src for v in (a+b+' '+c, a+' '+b+c)):
            continue
        row = runs[m.start():m.end()]
        anchor = row[0]
        em = anchor.em
        if not 5 <= em <= 24 or anchor.math or any(
                r.font != anchor.font or not r.safe or abs(r.y-anchor.y)>.01
                or abs(r.size-em)>.01 or abs(r.em-em)>.01 or r.color!=anchor.color
                or [o.name for o in ops[r.pos-3:r.pos+2]] != ['BT','Tf','TD','Tj','ET']
                or abs(ops[r.pos-1].operands[0][1]-r.x)>.01
                or abs(ops[r.pos-1].operands[1][1]+r.y-page.rect.height)>.01 for r in row):
            continue
        i,j = len(a),len(a)+len(b)
        gaps = [0.] + [v.x-u.right for u,v in zip(row,row[1:])]
        if any(abs(x)>.03*em for k,x in enumerate(gaps) if k not in (i,j)):
            continue
        small,large = sorted((gaps[i],gaps[j]))
        if not (-.02*em <= small <= .025*em and .29*em <= large <= .48*em):
            continue
        shift = (gaps[j]-gaps[i])/2
        for r in row[i:j]:
            td = ops[r.pos-1]
            edits.append((td.start,td.end,f' {r.x+shift:.6f} {td.operands[1][1]:.6f} TD '.encode()))
    if edits:
        chunks = []
        prev = 0
        for start,end,replacement in edits:
            chunks += [data[prev:start],replacement]
            prev = end
        doc.update_stream(ref, b''.join(chunks)+data[prev:])
    return len(edits)
