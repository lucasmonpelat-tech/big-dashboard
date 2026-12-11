import copy, re
from decimal import Decimal, ROUND_HALF_UP
from lxml import etree
A='http://schemas.openxmlformats.org/drawingml/2006/main'
def q(t): return '{%s}%s'%(A,t)
def walk(shs):
    for sh in shs:
        if sh.shape_type==6: yield from walk(sh.shapes)
        else: yield sh
def find(slide,i):
    for sh in walk(slide.shapes):
        if sh.shape_id==i: return sh
    raise KeyError(i)
def fmt(v,dec=1,pct=False,comma=False):
    d=Decimal(str(v)).quantize(Decimal(1).scaleb(-dec),rounding=ROUND_HALF_UP)
    s=f"{d:.{dec}f}"
    if comma: s=s.replace(".",",")
    return s+("%" if pct else "")
def lrm(vals,dec=1):
    """largest remainder rounding so the displayed values sum to the exact total"""
    sc=10**dec; tot=round(sum(vals)*sc)
    fl=[int(v*sc+1e-9) for v in vals]; rem=[v*sc-f for v,f in zip(vals,fl)]
    k=tot-sum(fl)
    order=sorted(range(len(vals)),key=lambda i:-rem[i])
    for i in order[:max(k,0)]: fl[i]+=1
    return [f/sc for f in fl]
def set_par_text(p,text):
    """p: a:p element. Put text in first run, blank the rest (keeps formatting)."""
    runs=p.findall(q('r'))
    if not runs:
        raise ValueError("par sin runs")
    runs[0].find(q('t')).text=text
    for r in runs[1:]: r.find(q('t')).text=""
def set_shape_pars(sh,texts):
    ps=sh.text_frame._txBody.findall(q('p'))
    for p,t in zip(ps,texts):
        if t is not None: set_par_text(p,t)
def replace_in_pars(slide_or_shapes,old,new):
    n=0
    shs=walk(slide_or_shapes.shapes) if hasattr(slide_or_shapes,'shapes') else slide_or_shapes
    for sh in shs:
        if sh.has_text_frame:
            ps=sh.text_frame._txBody.findall(q('p'))
        elif sh.has_table:
            ps=[p for r in sh.table.rows for c in r.cells for p in c.text_frame._txBody.findall(q('p'))]
        else: continue
        for p in ps:
            runs=p.findall(q('r')); txt="".join(r.find(q('t')).text or "" for r in runs)
            if old in txt:
                new_txt=txt.replace(old,new)
                # put whole paragraph text in first run that carries old start; blank others
                runs[0].find(q('t')).text=new_txt
                for r in runs[1:]: r.find(q('t')).text=""
                n+=1
    return n
def table_cell_set(cell,text):
    p=cell.text_frame._txBody.find(q('p'))
    set_par_text(p,text)
def rewrite_bars(sh,bars,zero_abs,scale):
    """sh: freeform with N rect paths. bars: [(x_left,x_right,value)] relative to shape off.x (existing).
    rewrites geometry keeping x; y from value (value*scale up from zero_abs)."""
    off=sh._element.spPr.find(q('xfrm')).find(q('off')); ext=sh._element.spPr.find(q('xfrm')).find(q('ext'))
    ox,oy=int(off.get('x')),int(off.get('y'))
    rects=[]
    for xl,xr,v in bars:
        h=int(round(abs(v)*scale))
        top,bot=(zero_abs-h,zero_abs) if v>=0 else (zero_abs,zero_abs+h)
        rects.append((xl,xr,top,bot))
    miny=min(r[2] for r in rects); maxy=max(r[3] for r in rects)
    cy=maxy-miny; cx=int(ext.get('cx'))
    off.set('y',str(miny)); ext.set('cy',str(cy))
    pl=sh._element.spPr.find(q('custGeom')).find(q('pathLst'))
    for p in list(pl): pl.remove(p)
    for xl,xr,top,bot in rects:
        path=etree.SubElement(pl,q('path')); path.set('w',str(cx)); path.set('h',str(cy))
        pts=[(xr,top-miny),(xl,top-miny),(xl,bot-miny),(xr,bot-miny),(xr,top-miny)]
        for i,(x,y) in enumerate(pts):
            e=etree.SubElement(path,q('moveTo' if i==0 else 'lnTo')); pt=etree.SubElement(e,q('pt')); pt.set('x',str(x)); pt.set('y',str(y))
        etree.SubElement(path,q('close'))
    return rects
def read_bars(sh):
    """existing x extents of each rect path (relative)"""
    out=[]
    for path in sh._element.spPr.find(q('custGeom')).find(q('pathLst')):
        xs=[int(pt.get('x')) for pt in path.iter(q('pt'))]
        out.append((min(xs),max(xs)))
    return out

def rep_across(p,old,new):
    """replace first occurrence of old in paragraph text, keeping run formatting (edit across runs)."""
    runs=p.findall(q('r')); ts=[r.find(q('t')).text or "" for r in runs]
    txt="".join(ts); i=txt.find(old)
    if i<0: return False
    j=i+len(old); pos=0; done=False
    for r,t in zip(runs,ts):
        s,e=pos,pos+len(t); pos=e
        if e<=i or s>=j: continue
        a=max(i,s)-s; b=min(j,e)-s
        nt=t[:a]+(new if not done else "")+t[b:]
        done=True
        r.find(q('t')).text=nt
    return True
def rep_shape(sh,old,new):
    n=0
    ps=sh.text_frame._txBody.findall(q('p')) if sh.has_text_frame else [p for r in sh.table.rows for c in r.cells for p in c.text_frame._txBody.findall(q('p'))]
    for p in ps:
        if new!=old and old not in new:
            while rep_across(p,old,new): n+=1
        elif new!=old:
            n+=1 if rep_across(p,old,new) else 0
    return n
def rep_slide(slide,old,new):
    n=0
    for sh in walk(slide.shapes):
        if sh.has_text_frame or sh.has_table: n+=rep_shape(sh,old,new)
    return n
