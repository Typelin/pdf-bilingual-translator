"""Keep short TeX identifiers whose underscore is an inline stencil, not text."""
from dataclasses import replace
import re
from formula_groups import Group, _independent
from formula_rules import Rule, _numbers


_PATTERN = 'TJ ET Q q cm INLINE_IMG Q q cm BT Tf Tm TJ'.split()


def _suffix(r, op):
    if r.raw != r.text.encode('utf8') or len(r.offsets)!=len(r.raw):
        return
    items=op.operands[0][1]
    if any(k not in ('num','str') for k,v in items):
        return
    cut=max((j+1 for j,(k,v) in enumerate(items) if k=='num' and v < -180), default=0)
    if not cut:
        return r
    raw=b''.join(v for k,v in items[cut:] if k=='str')
    if not raw or len(raw)>=len(r.raw) or not r.raw.endswith(raw):
        return
    dx=r.offsets[-len(raw)][0]
    prefix=' '.join(f'<{v.hex()}>' if k=='str' else f'{v:.9f}' for k,v in items[:cut])
    return replace(r,x=r.x+dx,text=r.text[-len(raw):],raw=raw,prefix_show=f'[{prefix}] TJ '.encode(),
                   offsets=tuple((x-dx,y,gid) for x,y,gid in r.offsets[-len(raw):]))


def _without_punctuation(r, op):
    if r.text[-1] not in '.,;:':
        return r
    if len(r.raw)!=len(r.text) or len(r.offsets)!=len(r.raw) or abs(r.em-r.size)>.01:
        return
    items=list(op.operands[0][1])
    while items and items[-1][0]=='num':
        items.pop()
    if not items or items[-1]!=('str',r.raw[-1:]):
        return
    dx,dy,_=r.offsets[-1]
    if abs(dy)>.01 or not r.offsets[-2][0]<dx<r.right-r.x:
        return
    show=f' [{-1000*dx/r.em:.8f} <{r.raw[-1:].hex()}>] TJ '.encode()
    return replace(r,raw=r.raw[:-1],text=r.text[:-1],right=r.x+dx,offsets=r.offsets[:-1],suffix_show=show)


def _black_masks(ops):
    stack=[]
    black=False
    for pos,op in enumerate(ops):
        if op.name=='q':
            stack.append(black)
        elif op.name=='Q':
            if not stack:
                return
            black=stack.pop()
        elif op.name in ('g','k','rg','sc','scn','cs','gs'):
            black=op.name=='k' and _numbers(op)==(0,0,0,1)
        elif op.name=='INLINE_IMG' and black:
            yield pos


def groups(page, ops, runs, data):
    if not any(o.name=='INLINE_IMG' for o in ops):
        return
    masks=[b for t,b in page.get_bboxlog() if t=='fill-imgmask']
    candidates=[]
    black=set(_black_masks(ops))
    for a,b in zip(runs,runs[1:]):
        part=ops[a.pos:b.pos+1]
        if ([o.name for o in part]!=_PATTERN or not a.safe or not b.safe or a.math or b.math
                or a.font!=b.font or a.color!=b.color or abs(a.em-b.em)>.01 or abs(a.y-b.y)>.02
                or not _independent(ops,b) or not .2*a.em < b.x-a.right < .55*a.em
                or not re.fullmatch('[A-Za-z][a-zA-Z0-9]{1,14}[.,;:]?',b.text)):
            continue
        a=_suffix(a,part[0])
        if not a or not re.fullmatch('[a-zA-Z][a-zA-Z0-9]{1,14}',a.text):
            continue
        b=_without_punctuation(b,part[-1])
        if b is None:
            continue
        img=part[5]
        if not re.fullmatch(rb'BI\s+/IM true\s+/W 1\s+/H 1\s+/BPC 1\s+ID \x00\s+EI',data[img.start:img.end]):
            continue
        w,s,t,h,x,y=_numbers(part[4]);z,sk,sl,zz,u,v=_numbers(part[8])
        if (s or t or sk or sl or u or v or z!=zz or z<=0 or w<=0 or h>=0):
            continue
        x,y,w,h=x/z,page.rect.height-y/z,w/z,-h/z
        if not (abs(x+w-b.x)<.08*a.em and -.04*a.em<x-a.right<.12*a.em
                and .02*a.em<h<.11*a.em and abs(y+h-a.y)<.045*a.em):
            continue
        if sum(max(abs(v-q) for v,q in zip(box,(x,y,x+w,y+h)))<.01 for box in masks)!=1:
            continue
        # Preserve the original stencil, colour and current page scale, not a replacement stroke.
        payload=f'q 0 0 0 1 k {1/z:.10f} 0 0 {1/z:.10f} 0 0 cm '.encode()+data[part[3].start:part[6].end]+b' Q'
        if a.pos+5 not in black:
            continue
        rule=Rule(part[3].start,part[6].end,x,y,w,h,payload,mask=True)
        candidates.append((a,b,rule))
    # Non-monospace headings require independent corroboration in code type on this page.
    supported={(a.text,b.text.rstrip('.,;:')) for a,b,_ in candidates if re.match('cmtt|lmtt|courier',a.name,re.I)}
    for a,b,rule in candidates:
        if (a.text,b.text.rstrip('.,;:')) not in supported:
            continue
        seed=next((r for r in runs if r.safe and r.math and len(r.raw)==len(r.text)==1 and r.text.isalpha()
                   and abs(r.em-r.size)<.01 and .75*a.em<r.em<1.25*a.em and .38*r.em<r.right-r.x<.95*r.em),None)
        if not seed:
            continue
        step=(seed.right-seed.x)*a.em/seed.em
        anchor=replace(seed,pos=a.pos,x=a.x,right=a.x+step,y=a.y,size=a.size,em=a.em)
        yield Group((a,b),anchor,(rule,),copies=max(2,round((b.right-a.x)/step)),positioned=True)
