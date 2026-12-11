import sys,os,json; sys.path.insert(0,os.environ["TEMP"]+"/oct")
from common import *
from pptx import Presentation
from pptx.chart.data import CategoryChartData
ROOT=r"C:/Users/lmonp/OneDrive/Desktop/Code/big-dashboard/"
BASE=r"C:/Users/lmonp/Dropbox/Banca Privada (1)/AMC PAMPA CAPITAL/BIG Pitch book/"
SRC=BASE+"Pampa Capital AM - BIG Septiembre 26.pptx"; OUT=BASE+"Pampa Capital AM - BIG Octubre 26.pptx"
pb=Presentation(SRC); S=pb.slides
log=[]
# --- sub-asset class BIG con pesos del 31-Oct ---
h=json.load(open(ROOT+"data/canonical/2026-10-31/holdings_returns.json",encoding='utf8'))
lk=json.load(open(ROOT+"data/fi_subasset_lookup.json",encoding='utf8'))
fi=[x for x in h['sleeves']['fixed_income']['holdings'] if x.get('status')=='OPEN']; tot=sum(x['mv_usd'] for x in fi)
cats=["US Treasury","Govt-related","Govt Agency MBS","Securitized Non-Agency","Corporate IG","Corporate HY","EM Local + Hard","Cat Bonds","Bank Loans","Other"]
acc={c:0.0 for c in cats}; missing=[]
for x in fi:
    f=lk['funds'].get(x['isin'])
    if not f: missing.append(x['ticker']); continue
    for c,v in f['subasset'].items(): acc[c]=acc.get(c,0)+x['mv_usd']/tot*v
log.append(("fondos FI sin lookup",missing)); 
acc["Govt-related"]+=acc.pop("US Treasury",0)
order=["Govt-related","Govt Agency MBS","Securitized Non-Agency","Corporate IG","Corporate HY","EM Local + Hard","Cat Bonds","Bank Loans","Other"]
vals=[acc[c] for c in order]; s=sum(vals); vals=[v/s*100 for v in vals]
sub=dict(zip(order,lrm(vals,1))); log.append(("sub-asset BIG",sub))
# --- datos Maximus Oct ---
CQ=[("AAA",11.23),("AA",32.07),("A",6.38),("BBB",22.69),("BB",8.43),("B",3.56),("CCC",5.84)]
SECT=["Financial","Industrials","Technology","Cons. Cyc.","Health","Utilities","Basic Mat.","Cons. Def.","Comm. Serv.","Other (RE + Energy)"]
SB=lrm([13.75,14.26,23.18,11.85,9.40,3.81,5.14,4.93,8.29,5.39],1); SA=lrm([16.16,10.29,33.21,8.24,8.42,2.24,3.52,4.52,8.00,5.39],1)
REG=["North Am.","Latin Am.","Europe dev.","UK","Japan","China","Africa/ME","Otros"]
RB=lrm([63.83,10.07,11.67,5.87,3.80,1.67,0.85,2.26],1); RA=lrm([67.13,0.79,10.33,3.02,5.21,2.73,1.17,9.62],1)
log.append(("sect",dict(zip(SECT,SB)))); log.append(("reg",dict(zip(REG,RB))))
# --- slide 8 ---
s8=S[7]
rep_slide(s8,"60%/40%","40%/60%")
Z=1862138; SC=41910
def pair(ids,vals,labs):
    for sid,v,lid in zip(ids,vals,labs):
        r=find(s8,sid); lab=find(s8,lid)
        h=int(round(abs(v)*SC))
        if v>=0: newtop=Z-h; d=newtop-r.top; r.top=newtop
        else: newbot=Z+h; d=newbot-(r.top+r.height); r.top=Z
        r.height=h; lab.top=lab.top+d
        set_shape_pars(lab,[fmt(v,1,True,True)])
ids=[17,18,19,20,21,22,23,24,25,26,27,28]; labs=[47,48,49,50,51,52,53,54,55,56,57,58]
vals=[11.27,11.84, 5.88,4.57, 5.54,6.27, 7.22,7.12, -3.32,-6.53, -13.48,-18.64]
pair(ids,vals,labs)
# sharpe: rects 66/67 (3y) 68/69 (5y); base 4548188, 1397000/unit
ZB=4548188; SS=1397000
for sid,v,lid in zip((66,67,68,69),(1.25,1.20,0.30,0.12),(82,83,84,85)):
    r=find(s8,sid); lab=find(s8,lid); h=int(round(v*SS)); newtop=ZB-h; d=newtop-r.top; r.top=newtop; r.height=h; lab.top=lab.top+d
    set_shape_pars(lab,[fmt(v,2)])
# capturas: 3y Maximus; 5y sin dato
for sid,v in ((98,"87.34"),(100,"-"),(102,"70.29"),(104,"-")): set_shape_pars(find(s8,sid),[v])
rep_shape(find(s8,112),"Menor volatilidad a 3 y 5 años","Menor volatilidad a 3 años")
# --- slide 10 ---
s10=S[9]
for sid,txt in ((27,"7.2%"),(29,"4.5"),(31,"7.3")): set_shape_pars(find(s10,sid),[txt])
def chart_by_id(sl,i):
    for sh in sl.shapes:
        if getattr(sh,'has_chart',False) and sh.has_chart and sh.shape_id==i: return sh.chart
c1=chart_by_id(s10,211)
old_agg={'AAA':2.21,'AA':73.6,'A':11.85,'BBB':11.63,'BB':0.0,'B':0.0,'CCC':0.0}
cd=CategoryChartData(); cd.categories=[c for c,_ in CQ]; cd.add_series('BIG',[v for _,v in CQ]); cd.add_series('AGG',[old_agg[c] for c,_ in CQ]); c1.replace_data(cd)
c2=chart_by_id(s10,500)
agg_sub={'Govt-related':48.9,'Govt Agency MBS':23.4,'Securitized Non-Agency':1.4,'Corporate IG':24.7,'Corporate HY':0.0,'EM Local + Hard':0.0,'Cat Bonds':0.0,'Bank Loans':0.0,'Other':1.6}
cd=CategoryChartData(); cd.categories=order; cd.add_series('BIG',[sub[c] for c in order]); cd.add_series('AGG',[agg_sub[c] for c in order]); c2.replace_data(cd)
# --- slide 12 ---
s12=S[11]
for sid,txt in ((22,"28%"),(29,"43%"),(36,"29%"),(53,"20.4"),(55,"3.8"),(57,"2.6"),(62,"24.7"),(64,"3.9"),(66,"2.8")): set_shape_pars(find(s12,sid),[txt])
c3=chart_by_id(s12,108); cd=CategoryChartData(); cd.categories=SECT; cd.add_series('BIG',SB); cd.add_series('ACWI',SA); c3.replace_data(cd)
c4=chart_by_id(s12,109); cd=CategoryChartData(); cd.categories=REG; cd.add_series('BIG',RB); cd.add_series('ACWI',RA); c4.replace_data(cd)
# fechas
for sl in S: rep_slide(sl,"Septiembre 2026","Octubre 2026")
pb.save(OUT); print("saved",OUT)
for l in log: print(l)
json.dump({"sub":sub,"CQ":CQ,"SECT":dict(zip(SECT,SB)),"SECTA":dict(zip(SECT,SA)),"REG":dict(zip(REG,RB)),"REGA":dict(zip(REG,RA))},open(os.environ["TEMP"]+"/oct/pb_vals.json","w"))
