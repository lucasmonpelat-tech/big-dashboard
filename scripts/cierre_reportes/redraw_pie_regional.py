"""Redibuja la torta regional del factsheet (grupo id 78, slide 2) con el angulo real de cada cuna.
Uso: python redraw_pie_regional.py --deck <factsheet.pptx> --vals NA,EU,LA,UK,JP,OT   (en %, ej. 62.42,11.86,6.06,6.03,4.21,9.42)
Orden de las cunas: N.America, Europe, LatAm, UK, Japan, Others (ids de cuña 79 / 80-81 / 82-83 / 84-85 / 86-87 / 88-89; conectores 90-95).
Despues hay que cambiar las etiquetas (ids 96/97/98) -- lo hace build_fs_*.py."""
import sys,os,math,argparse; sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from common import *
from pptx import Presentation
ap=argparse.ArgumentParser(); ap.add_argument("--deck",required=True); ap.add_argument("--vals",required=True); a=ap.parse_args()
V=[float(x) for x in a.vals.split(",")]; assert len(V)==6
p=Presentation(a.deck); s=p.slides[1]
g=[sh for sh in s.shapes if sh.shape_id==78][0]
byid={c.shape_id:c for c in g.shapes}
CX,CY,R=5575552,5230367,534162
names=["NA","EU","LA","UK","JP","OT"]; idsets=[[79],[80,81],[82,83],[84,85],[86,87],[88,89]]
vals=list(zip(names,V,idsets))
tot=sum(v for _,v,_ in vals); cum=0; mid={}
def pt(a,r=R):
    a=math.radians(a); return (CX+r*math.sin(a), CY-r*math.cos(a))
def set_path(sp,points,close=True):
    xs=[x for x,y in points]; ys=[y for x,y in points]
    ox,oy=int(min(xs)),int(min(ys)); w=int(max(xs))-ox; h=int(max(ys))-oy
    xf=sp.find(q('xfrm')); xf.find(q('off')).set('x',str(ox)); xf.find(q('off')).set('y',str(oy)); xf.find(q('ext')).set('cx',str(w)); xf.find(q('ext')).set('cy',str(h))
    pl=sp.find(q('custGeom')).find(q('pathLst'))
    for c in list(pl): pl.remove(c)
    path=etree.SubElement(pl,q('path')); path.set('w',str(w)); path.set('h',str(h))
    for i,(x,y) in enumerate(points):
        e=etree.SubElement(path,q('moveTo' if i==0 else 'lnTo')); t=etree.SubElement(e,q('pt')); t.set('x',str(int(round(x-ox)))); t.set('y',str(int(round(y-oy))))
    if close: etree.SubElement(path,q('close'))
for name,v,ids in vals:
    a0=cum/tot*360; cum+=v; a1=cum/tot*360; mid[name]=(a0+a1)/2
    n=max(2,int((a1-a0)/0.5)+1)
    pts=[(CX,CY)]+[pt(a0+(a1-a0)*i/n) for i in range(n+1)]
    for i in ids: set_path(byid[i]._element.spPr,pts)
lead={90:"NA",91:"EU",92:"LA",93:"UK",94:"JP",95:"OT"}
for lid,nm in lead.items():
    sp=byid[lid]._element.spPr; xf=sp.find(q('xfrm')); ox=int(xf.find(q('off')).get('x')); oy=int(xf.find(q('off')).get('y'))
    path=sp.find(q('custGeom')).find(q('pathLst')).find(q('path'))
    pts=[(ox+int(t.get('x')),oy+int(t.get('y'))) for t in path.iter(q('pt'))]
    d=[math.hypot(x-CX,y-CY) for x,y in pts]; k=d.index(min(d))
    pts[k]=pt(mid[nm],d[k]); set_path(sp,pts,close=False)
p.save(a.deck); print("torta redibujada:",{k:round(v,1) for k,v in mid.items()})
