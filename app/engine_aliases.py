"""Resolve non-injective Han glyph mappings using the current chunk's replies."""
from __future__ import annotations

from collections import defaultdict
from functools import wraps
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading

import fixes

ENV = 'PDF_TRANSLATOR_GLYPH_DIR'
FILE = 'reply-glyphs.bin'
_lock = threading.Lock()
logger = logging.getLogger(__name__)


def record(reply):
    directory = os.environ.get(ENV)
    if not directory or not isinstance(reply, str) or not fixes.on('glyphaliases'):
        return
    if reply.lstrip().startswith('['):
        try:
            items = json.loads(reply)
            reply = ''.join(item['output'] for item in items)
        except (ValueError, TypeError, KeyError):
            pass  # Bracketed prose is not necessarily a batch.
    codes = sorted(set(re.findall('[\u3400-\u4dbf\u4e00-\u9fff]', reply)))
    if codes:
        try:
            with _lock, (Path(directory) / FILE).open('ab') as f:
                f.write(''.join(codes).encode('utf-16-be'))
        except OSError:
            logger.debug('glyph repertoire unavailable', exc_info=True)


def read(directory):
    try:
        return set((directory / FILE).read_bytes().decode('utf-16-be'))
    except (OSError, UnicodeError):
        return set()


def patch():
    from pdf2zh_next.translator.base_translator import BaseTranslator

    def observe(method):
        @wraps(method)
        def wrapped(*args, **kwargs):
            result = method(*args, **kwargs)
            record(result)
            return result
        wrapped._records_glyphs = True
        return wrapped

    # Observe the public return path, including hits in the translator cache.
    for name in ('translate', 'llm_translate'):
        method = getattr(BaseTranslator, name)
        if not getattr(method, '_records_glyphs', False):
            setattr(BaseTranslator, name, observe(method))


def candidates(src, doc, pages):
    selected = {n - 1 for n in pages}
    def family(name):
        return re.sub(r'^[A-Z]{6}\+', '', name)
    source = {(f[4], family(f[3])) for page in src for f in page.get_fonts()}
    original = {key for key, _ in source}
    families = {base for _, base in source}
    skip, eligible, refs = set(), {}, set()
    for i, page in enumerate(doc):
        for ref, ext, typ, base, key, enc, *owner in page.get_fonts(full=True):
            refs.add(ref)
            if (ref <= 0 or i not in selected or key in original or family(base) in families
                    or any(owner) or (ext, typ, enc) != ('ttf', 'Type0', 'Identity-H')
                    or eligible.get(ref, key) != key):
                skip.add(ref)
            else:
                eligible[ref] = key
    # A ToUnicode stream may be shared by unrelated font dictionaries.
    if eligible and hasattr(doc, 'xref_get_key'):
        streams = defaultdict(list)
        for ref in refs:
            if ref > 0:
                streams[doc.xref_get_key(ref, 'ToUnicode')].append(ref)
        for (kind, _), owners in streams.items():
            if kind != 'xref' or len(owners) != 1:
                skip.update(owners)
        for ref in eligible.keys() - skip:
            kind, value = doc.xref_get_key(ref, 'DescendantFonts')
            child = re.fullmatch(r'\[\s*(\d+)\s+0\s+R\s*\]', value) if kind == 'array' else None
            if not child:
                skip.add(ref)
                continue
            cid = int(child[1])
            if (doc.xref_get_key(cid, 'Subtype') != ('name', '/CIDFontType2') or
                    doc.xref_get_key(cid, 'CIDToGIDMap') not in [('null', 'null'), ('name', '/Identity')]):
                skip.add(ref)
    return {ref: key for ref, key in eligible.items() if ref not in skip}


def resolve(groups, used):
    result = {}
    for gid, chars in groups.items():
        matched = chars & used
        if len(chars) > 1 and len(matched) == 1:
            result[gid] = (next(iter(matched)), chars)
    return result


def _aliases(key, used):
    from babeldoc.assets.embedding_assets_metadata import EMBEDDING_FONT_METADATA
    from babeldoc.const import CACHE_FOLDER
    from fontTools.ttLib import TTFont
    meta = EMBEDDING_FONT_METADATA.get(key)
    if not meta or not key.endswith('.ttf'):
        return None
    path = CACHE_FOLDER / 'fonts' / key
    if path.stat().st_size != meta['size'] or hashlib.sha3_256(path.read_bytes()).hexdigest() != meta['sha3_256']:
        return None
    groups = defaultdict(set)
    with TTFont(path, lazy=True) as font:
        for cp, glyph in (font.getBestCmap() or {}).items():
            if 0x3400 <= cp <= 0x4dbf or 0x4e00 <= cp <= 0x9fff:
                gid = font.getGlyphID(glyph)
                if gid:
                    groups[gid].add(chr(cp))
    return resolve(groups, used)


def restore(src, doc, pages):
    from pdf_style import canonicalize_engine_map
    directory = os.environ.get(ENV)
    if not directory or not fixes.on('glyphaliases'):
        return 0
    used = read(Path(directory))
    if not used:
        return 0
    cache, count = {}, 0
    try:
        eligible = candidates(src, doc, pages)
    except (RuntimeError, ValueError, TypeError):
        return 0
    for ref, key in eligible.items():
        try:
            if key not in cache:
                cache[key] = _aliases(key, used)
            # Even without aliases apply the renderer's compatibility-Han
            # normalization to verified, independent engine font maps.
            if cache[key] is not None:
                count += canonicalize_engine_map(doc, ref, cache[key])
        except (OSError, ImportError, ValueError, KeyError, RuntimeError):
            logger.debug('unavailable engine font map', exc_info=True)
    return count
