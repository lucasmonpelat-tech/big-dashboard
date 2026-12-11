import sys,os,shutil,json; sys.path.insert(0,os.environ["TEMP"]+"/oct")
from common import *
from pptx import Presentation
from pptx.chart.data import CategoryChartData
BASE=r"C:/Users/lmonp/Dropbox/Banca Privada (1)/AMC PAMPA CAPITAL/BIG Factsheets/2026/"
SRC=BASE+"Pampa Capital AM - Factsheet Septiembre26.pptx"
OUT=BASE+"Pampa Capital AM - Factsheet Octubre26.pptx"
MXF=r"C:/Users/lmonp/Downloads/factsheet-strategy-16020.pptx"
fs=Presentation(SRC); s1,s2,s3=fs.slides[0],fs.slides[1],fs.slides[2]
log=[]
# ---- fechas y benchmark ----
for s in (s1,s2,s3):
    log.append(("Septiembre->Octubre",rep_slide(s,"Septiembre 2026","Octubre 2026")))
    log.append(("60/40->40/60",rep_slide(s,"60%/40%","40%/60%")))
# ---- slide 1: tabla rentabilidades ----
R={7:("-0.3","0.4"),9:("0.5","0.0"),17:("1.3","1.6"),19:("2.3","4.6"),21:("2.6","5.0"),11:("11.3","11.8"),13:("5.9","4.6"),15:("8.5","6.4")}
for i,(a,b) in R.items(): set_shape_pars(find(s1,i),[a,b])
# ---- tabla mensual ----
t=find(s1,24).table; n=len(t.columns)
row=t.rows[5]
sep=row.cells[9]; octc=row.cells[10]
tc_o=octc._tc; tc_s=sep._tc
new_tx=copy.deepcopy(t.rows[4].cells[10]._tc.find(q('txBody'))); tc_o.replace(tc_o.find(q('txBody')),new_tx)
new_tc=copy.deepcopy(tc_s.find(q('tcPr'))); old=tc_o.find(q('tcPr'))
if old is not None: tc_o.replace(old,new_tc)
set_par_text(octc.text_frame._txBody.find(q('p')),"-0.3")
set_par_text(row.cells[13].text_frame._txBody.find(q('p')),"2.3")
# ---- pie asignacion ----
for i,v,l in ((39,"29.5%","Renta Variable"),(40,"40.4%","Renta Fija"),(41,"30.1%","Alternativos")):
    set_shape_pars(find(s1,i),[v,None])
# ---- grafico riesgo (freeforms) ----
ZERO=7716774; SC=41301
BIG=[11.27,5.88,5.54,7.22,-3.32,-13.48]; BM=[11.84,4.57,6.27,7.12,-6.53,-18.64]
def old_ends(sh,vals):
    off=sh._element.spPr.find(q('xfrm')).find(q('off')); oy=int(off.get('y')); out=[]
    for path,v in zip(sh._element.spPr.find(q('custGeom')).find(q('pathLst')),vals):
        ys=[int(pt.get('y')) for pt in path.iter(q('pt'))]
        out.append(oy+(min(ys) if v>=0 else max(ys)))
    return out
def do_bars(shid,vals,old_vals,labels,zero,scale,decfmt):
    sh=find(s1,shid); xs=read_bars(sh); oe=old_ends(sh,old_vals)
    rects=rewrite_bars(sh,[(a,b,v) for (a,b),v in zip(xs,vals)],zero,scale)
    for (xl,xr,top,bot),v,o,lid in zip(rects,vals,oe,labels):
        new_end=top if v>=0 else bot
        lab=find(s1,lid); lab.top=lab.top+(new_end-o)
        set_shape_pars(lab,[decfmt(v)])
OLD_BIG=[11.36,6.5,5.5,7.3,-3.3,-13.5]; OLD_BM=[14.7,7.2,8.8,9.8,-9.9,-21.1]
# valores viejos reales (de la geometria): se derivan del path, no del texto
def vals_from_geom(shid,zero,scale):
    sh=find(s1,shid); off=sh._element.spPr.find(q('xfrm')).find(q('off')); oy=int(off.get('y')); out=[]
    for path in sh._element.spPr.find(q('custGeom')).find(q('pathLst')):
        ys=[oy+int(pt.get('y')) for pt in path.iter(q('pt'))]
        top,bot=min(ys),max(ys)
        out.append((zero-top)/scale if bot==zero else -(bot-zero)/scale)
    return out
ob=vals_from_geom(49,ZERO,SC); om=vals_from_geom(50,ZERO,SC)
log.append(("old risk bars BIG",[round(x,2) for x in ob])); log.append(("old risk bars BM",[round(x,2) for x in om]))
do_bars(49,BIG,ob,[53,54,55,56,57,58],ZERO,SC,lambda v:fmt(v,1,True,True))
do_bars(50,BM,om,[59,60,61,62,63,64],ZERO,SC,lambda v:fmt(v,1,True,True))
# sharpe
Z2=8651722; S2=1296030
def vfg(shid):
    sh=find(s1,shid); off=sh._element.spPr.find(q('xfrm')).find(q('off')); oy=int(off.get('y')); out=[]
    for path in sh._element.spPr.find(q('custGeom')).find(q('pathLst')):
        ys=[oy+int(pt.get('y')) for pt in path.iter(q('pt'))]; out.append((Z2-min(ys))/S2)
    return out
sb=vfg(85); sm=vfg(86); log.append(("old sharpe",[round(x,2) for x in sb+sm]))
do_bars(85,[1.25,0.30],sb,[89,90],Z2,S2,lambda v:fmt(v,2))
do_bars(86,[1.20,0.12],sm,[91,92],Z2,S2,lambda v:fmt(v,2))
# ---- imagen crecimiento ----
mx=Presentation(MXF); pic=[sh for sh in mx.slides[0].shapes if sh.shape_id==13][0]
dst=find(s1,111); rid=dst._element.blipFill.find(q('blip')).get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
s1.part.related_part(rid)._blob=pic.image.blob
# ---- slide 2 ----
sh=find(s2,43); rep_shape(sh,"7.0%","7.2%"); rep_shape(sh,"4.0","4.5")
set_shape_pars(find(s2,44),["7.3"])
set_shape_pars(find(s2,45),["20.4"]); set_shape_pars(find(s2,46),["3.8"]); set_shape_pars(find(s2,47),["2.6"])
T24=find(s2,24).table; T21=find(s2,21).table; T25=find(s2,25).table
# calidad crediticia
for r,v in zip((2,3,4,5),(11.2,32.1,6.4,22.7)): table_cell_set(T24.cell(r,4),fmt(v,1,True))
for r,v in zip((0,1,2),(8.4,3.6,5.8)): table_cell_set(T21.cell(r,1),fmt(v,1,True))
# ACWI P/E P/B P/S
for c,v in zip((7,8,9),("24.7","3.9","2.8")): table_cell_set(T24.cell(0,c),v)
# sectores RV (lrm)
secn=["Tech","Ind","Fin","Others","CC","Health","Comm","BM","CD","RE"]
secv=lrm([23.18,14.26,13.75,3.81+4.38,11.85,9.40,8.29,5.14,4.93,1.01],1); sec=dict(zip(secn,secv)); log.append(("sectores",sec))
for r,k in zip((2,3,4,5),("Tech","Ind","Fin","Others")): table_cell_set(T24.cell(r,9),fmt(sec[k],1,True))
for r,k in zip((0,1,2),("CC","Health","Comm")): table_cell_set(T25.cell(r,1),fmt(sec[k],1,True))
set_shape_pars(find(s2,28),[fmt(sec["BM"],1,True)]); set_shape_pars(find(s2,30),[fmt(sec["CD"],1,True)]); set_shape_pars(find(s2,32),[fmt(sec["RE"],1,True)])
# monedas
for i,v in zip((107,109,111,113,115,117),("76.8%","6.6%","3.1%","3.1%","3.0%","7.4%")): set_shape_pars(find(s2,i),[v])
# torta alts (chart) + labels
ch=find(s2,124).chart
cd=CategoryChartData(); cd.categories=['Private Equity','Infraestructura','Private Credit','Bitcoin','Oro']
alt=lrm([12.00,5.12,6.53,3.04,3.41],1); log.append(("alts",alt))
cd.add_series('Alts',alt); ch.replace_data(cd)
set_shape_pars(find(s2,75),["Private Equity "+fmt(alt[0],1,True,True)]); set_shape_pars(find(s2,76),["Private Credit "+fmt(alt[2],1,True,True)])
set_shape_pars(find(s2,77),["Activos alternativos (30,1%)"])
set_shape_pars(find(s2,201),["Oro y cobre "+fmt(alt[4],1,True,True)]); set_shape_pars(find(s2,202),["Bitcoin "+fmt(alt[3],1,True,True)]); set_shape_pars(find(s2,203),["Infraestructura "+fmt(alt[1],1,True,True)])
# torta regional (etiquetas)
sh=find(s2,96)
for o,n in (("Japan 3,8%","Japan 3,8%"),("Others 5,1%","Others 4,7%"),("UK 5,6%","UK 5,9%"),("LatAm 10,9%","LatAm 10,1%")): rep_shape(sh,o,n)
rep_shape(find(s2,97),"63,8%","63,8%"); rep_shape(find(s2,98),"10,9%","11,7%")
fs.save(OUT); print("saved",OUT)
for l in log: print(l)
