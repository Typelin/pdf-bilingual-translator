"""Bound inline TeX expressions by prose runs, resets and line geometry."""
import re


def _part(r, em=None, base_y=None):
    if not (r.safe and r.x < r.right and r.color == (0., 0., 0.)):
        return False
    if r.math or re.fullmatch(r'[0-9.,+()=−:/]+', r.text):
        return True
    # Upright script-sized text labels attached directly to a math base
    # (e.g. r_{cg}, d_{model}, d_{ff}, P_{drop}).
    if (em is not None and base_y is not None and r.em < .82 * em
            and abs(r.y - base_y) > .06 * em and len(r.text) <= 6
            and re.fullmatch(r'[A-Za-z0-9.,+()=−:/\-]+', r.text)):
        return True
    return False


def _prose(r):
    return not r.math and re.search(r'[A-Za-z]{3,}', r.text)


def _is_math_anchor(r):
    return (r.math and r.safe and len(r.raw) == 1 and r.text.isalpha()
            and (any(0x1d400 <= ord(c) <= 0x1d7ff for c in r.text)
                 or bool(re.match(r'^(?:cmmi|cmmib|cmsy|msbm|msam|libertinemath|lmm|txmi)', r.name, re.I))))


def _split_trailing_symbol(r, op):
    """Isolate a single trailing math letter after a wide kerning gap inside TJ (e.g. `Nd` -> `N`, `d`)."""
    from dataclasses import replace
    if (op.name != 'TJ' or not r.safe or not r.math or len(r.raw) < 2
            or len(r.raw) != len(r.text) or len(r.offsets) != len(r.text) or r.em <= 0):
        return None
    if not r.text[-1].isalpha():
        return None
    gap_pt = r.offsets[-1][0] - r.offsets[-2][0]
    if gap_pt < 0.8 * r.em or abs(r.offsets[-1][1] - r.offsets[-2][1]) > 0.05:
        return None
    items = list(op.operands[0][1])
    trail_nums = []
    while items and items[-1][0] == 'num':
        trail_nums.append(items.pop())
    if not items or items[-1] != ('str', r.raw[-1:]):
        return None
    last_item = items.pop()
    if any(k not in ('num', 'str') for k, _ in items):
        return None
    raw_head = b''.join(v for k, v in items if k == 'str')
    if raw_head != r.raw[:-1]:
        return None
    dx, dy, gid = r.offsets[-1]
    parts = [f'<{v.hex()}>' if k == 'str' else f'{v:.10f}' for k, v in items]
    return replace(
        r,
        x=r.x + dx,
        y=r.y + dy,
        text=r.text[-1],
        raw=r.raw[-1:],
        offsets=((0., 0., gid),),
        prefix_show=('[' + ' '.join(parts) + '] TJ ').encode(),
    )


def groups(page, ops, runs):
    from formula_groups import Group
    from text_order import _SHOW
    # Do not move a group through a rule or image. Owned strokes are handled
    # by formula_rules instead, including their original graphics operators.
    ink = [box for kind, box in page.get_bboxlog() if kind in ('fill-imgmask', 'stroke-path')]
    i = 0
    while i < len(runs):
        a = runs[i]
        lead_paren = False
        if not _part(a):
            i += 1
            continue
        if not a.math or len(a.raw) != 1:
            if a.text.startswith('(') and i + 2 < len(runs):
                lead_paren = True
            elif a.math and len(a.raw) >= 2 and i + 1 < len(runs) and runs[i + 1].em < .82 * a.em:
                split_a = _split_trailing_symbol(a, ops[a.pos])
                if split_a is not None:
                    a = split_a
                else:
                    i += 1
                    continue
            else:
                i += 1
                continue
        em = a.em
        j = i+1
        right = a.right
        depth = a.text.count('(') - a.text.count(')')
        while j < min(i+40, len(runs)):
            b = runs[j]
            if (not _part(b, em, a.y) or not .45*em < b.em < 1.1*em
                    or abs(b.y-a.y) > .78*em or b.x < a.x-.1*em
                    or not -2.4*em < b.x-right < .65*em or b.right-a.x > 14*em):
                break
            if not b.math and b.em < .82 * em and b.text.isalpha() and b.x - right > .28 * em:
                break
            # Do not bridge a baseline prose list comma outside delimiters (e.g. "R^2, \theta_0").
            if (depth == 0 and not b.math and b.text == ',' and abs(b.y - a.y) < .05 * em):
                break
            if any(o.name not in ('Tf', 'Tm', 'Td', 'TD') for o in ops[runs[j-1].pos+1:b.pos]):
                break
            depth += b.text.count('(') - b.text.count(')')
            right = max(right, b.right)
            j += 1
        members = [a] + list(runs[i+1:j])
        before = i and _prose(runs[i-1]) and abs(runs[i-1].y-a.y) < .85*em
        after = j < len(runs) and _prose(runs[j]) and abs(runs[j].y-a.y) < .85*em
        # Also protect standalone subscripted math symbols in table headers (e.g. d_{model}, d_{ff}, P_{drop})
        # when clearly separated from neighbouring cells on both sides.
        standalone_sub = (
            not lead_paren
            and len(members) == 2
            and _is_math_anchor(a)
            and .45 * em < members[1].em < .82 * em
            and members[1].y > a.y + .06 * em
            and (members[1].text.isalnum())
            and (a.prefix_show is not None or i == 0 or abs(runs[i-1].y - a.y) > .85 * em or a.x - runs[i-1].right >= .45 * em)
            and (j >= len(runs) or abs(runs[j].y - a.y) > .85 * em or runs[j].x - right >= .45 * em)
        )
        i = j
        if not (before or after or standalone_sub):
            continue
        text = ''.join(r.text for r in members)
        if (any(ch in text for ch in ('√', '�', 'ˆ', '¯', '˜')) or
                text.count('{') != text.count('}') or text.count('(') != text.count(')') or text.count('[') != text.count(']')):
            continue
        if not any(_is_math_anchor(r) for r in members):
            continue
        has_script = (len(members) >= 3 and any(r.em < .86*em and abs(r.y - a.y) > .05*em for r in members[1:])) or (
            len(members) == 2 and members[1].em < .86*em and abs(members[1].y - a.y) > .05*em
            and not members[1].text.startswith(',') and not members[1].text.endswith(','))
        # Keep a single math base with a comma-separated subscript (e.g. B_{T,d})
        # atomic so translation cannot turn the comma into a CJK ideographic mark.
        comma_sub = (len(members) == 2 and members[1].math and .45*em < members[1].em < .86*em
                     and members[1].y > a.y + .06*em and ',' in members[1].text
                     and members[1].x >= a.right - .24*em
                     and not members[1].text.startswith(',') and not members[1].text.endswith(','))
        # Keep short balanced math calls without scripts (e.g. O(N), O(F)) atomic
        # so parentheses are not converted to fullwidth marks and broken across lines.
        math_call = False
        if (not has_script and not comma_sub and 4 <= len(members) <= 12
                and members[1].text == '(' and members[1].math
                and members[-1].text == ')' and members[-1].math):
            depth, balanced = 0, True
            for k, r in enumerate(members[1:]):
                depth += r.text.count('(') - r.text.count(')')
                if depth < 0 or (depth == 0 and k != len(members) - 2):
                    balanced = False
                    break
            math_call = balanced and any(_is_math_anchor(r) for r in members[2:-1])
        if not (has_script or comma_sub or math_call):
            continue
        if lead_paren and not (has_script and ')' in text):
            continue
        if any(x0 < right and a.x < x1 and y0 < a.y+.4*em and y1 > a.y-em
               for x0,y0,x1,y1 in ink):
            continue
        if any(op.name in _SHOW for op in ops[members[-1].pos+1:members[-1].pos+2]):
            continue
        # Do not pack a fragment ending in an incomplete relation.
        if text.endswith(('=', '≤', '≥', '≡', '∈', '−', '×')):
            continue
        if lead_paren:
            from formula_fragments import _chain
            g = _chain(members, a.y, em)
            if g:
                yield g
            continue
        if not _is_math_anchor(a):
            continue
        copies = 1
        if right-a.x >= 2*em and a.x == min(r.x for r in members):
            copies = max(2, round((right-a.x)/(a.right-a.x)))
            if copies > 48:
                continue
        yield Group(tuple(members), a, copies=copies)


def clean_boxes(page, boxes):
    """Do not classify complete prose lines as equations or duplicate paragraphs."""
    from display_math import _rect
    prose = [(b, _rect(b)) for b in boxes if b[2] == 'plain text']
    if not prose:
        return boxes
    kept = []
    for b in boxes:
        if b[2] not in ('plain text', 'formula'):
            kept.append(b)
            continue
        r = _rect(b)
        if r.is_empty or not any(p is not b and (p[1] > b[1] or b[2] == 'formula')
                and (r & pr).get_area() > .76*r.get_area()
                and (b[2] == 'formula' or (r & pr).get_area() > .76*pr.get_area()) for p,pr in prose):
            kept.append(b)
            continue
        text = page.get_textbox(r + (-.2,-1,.2,1))
        if len(re.findall(r'[a-zA-Z]{4,}', text)) < 3:
            kept.append(b)
    if not any(f[4].startswith('BtxGroup') for f in page.get_fonts()):
        return kept
    import formula_groups as fg
    try:
        runs = fg.read_runs(page, fg.order.parse_ops(page.read_contents()))
    except (fg.order.Unsupported, ValueError, IndexError):
        return kept
    return separate_rows(kept, runs)


def separate_rows(boxes, runs):
    """Stop the native parser joining two left-aligned formulas across prose.

    Only split the layout hint. Keep the original page, baselines and the
    entire horizontal extent of each line. Adjacent reservations on one
    physical line and multi-line display equations are not paragraph cuts.
    """
    from display_math import _rect
    items = [r for i, r in enumerate(runs) if not r.font.startswith('BtxGroup')
             or i == 0 or runs[i-1].font != r.font]
    cuts = {}
    for i, a in enumerate(items[:-4]):
        if not a.font.startswith('BtxGroup'):
            continue
        prose, end, start, after = items[i+1:i+5]
        em = a.em
        if not (end.font.startswith('BtxGroup') and start.font.startswith('BtxGroup')
                and _prose(prose) and _prose(after) and prose.right-prose.x > 6*em
                and a.x < prose.x < prose.right <= end.x and end.x-a.x > 12*em
                and abs(start.x-a.x) < .6*em and start.x < after.x < end.x
                and max(abs(a.y-end.y), abs(prose.y-a.y), abs(start.y-after.y)) < .15*em
                and 1.05*em < start.y-a.y < 1.55*em):
            continue
        for j, box in enumerate(boxes):
            if box[2] != 'plain text':
                continue
            r = _rect(box)
            if (abs(r.x0-a.x) < .8*em and abs(r.x1-end.right) < 1.2*em
                    and r.y0 < a.y-.7*em and r.y1 > start.y):
                cuts.setdefault(j, set()).add((a.y+start.y)/2 - .44*em)
    if not cuts:
        return boxes
    out = []
    for j, box in enumerate(boxes):
        if j not in cuts:
            out.append(box)
            continue
        coords, score, label = box
        edges = [coords[1][1], *sorted(cuts[j]), coords[3][1]]
        for top, bottom in zip(edges, edges[1:]):
            out.append(((coords[0], (coords[1][0], top), coords[2], (coords[3][0], bottom)), score, label))
    return out
