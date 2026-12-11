import json,collections,sys
M={ # ticker -> exposures
"CSPX":{"USD":100},"THOR":{"USD":58,"EUR":18,"GBP":9,"JPY":6,"OTHER":9},
"ILF":{"BRL":24,"MXN":22,"CLP":12,"COP":10,"ARS":9,"PEN":7,"USD":16},"ARGT":{"ARS":55,"USD":45},"4BRZ":{"BRL":97,"USD":3},
"MFSCV":{"USD":62,"EUR":20,"GBP":10,"JPY":5,"OTHER":3},"NBGMT":{"USD":58,"EUR":16,"GBP":8,"JPY":7,"OTHER":11},
"JHGSC":{"USD":55,"GBP":18,"EUR":14,"JPY":6,"OTHER":7},"GLD":{"ORO":100},"IBIT":{"BTC":100},"GCRED":{"USD":100},"HLEND":{"USD":100},
"CALP":{"USD":65,"EUR":25,"GBP":10},"BPCC":{"USD":100},"FLEX":{"USD":80,"EUR":15,"GBP":5},
"PIMCO-INC":{"USD":100},"PIMCO-LD":{"USD":100},"MANIG":{"USD":70,"EUR":18,"GBP":8,"OTHER":4},"TGF":{"USD":100},
"PIMCO-EM":{"BRL":18,"MXN":16,"IDR":10,"INR":9,"ZAR":8,"CLP":7,"COP":6,"USD":12,"OTHER":14},"SGCB":{"USD":100},
"GAMCB":{"USD":100},"DYNF":{"USD":100},"MAGS":{"USD":100},"HEWJ":{"USD":100},"HLGPI":{"USD":100},"CPER":{"USD":100},"MANEM":{"USD":100},"EMXC":{"OTHER":100},"NBCLO":{"USD":100}}
def run_raw(folder):
    h=json.load(open(f"data/canonical/{folder}/holdings_returns.json",encoding='utf8'))
    w={}
    for sl,v in h['sleeves'].items():
        for x in v['holdings']:
            if x.get('status')=='OPEN': w[x['ticker']]=x['mv_usd']
    tot=sum(w.values()); cur=collections.defaultdict(float)
    for t,mv in w.items():
        for c,p in M.get(t,{"USD":100}).items(): cur[c]+=mv/tot*p
    main={k:cur[k] for k in ("USD","EUR","GBP","ORO","BTC")}
    main["Otros"]=100-sum(main.values())
    return main
def run(folder):
    h=json.load(open(f"data/canonical/{folder}/holdings_returns.json",encoding='utf8'))
    w={}
    for sl,v in h['sleeves'].items():
        for x in v['holdings']:
            if x.get('status')=='OPEN': w[x['ticker']]=x['mv_usd']
    tot=sum(w.values()); cur=collections.defaultdict(float)
    for t,mv in w.items():
        for c,p in M.get(t,{"USD":100}).items(): cur[c]+=mv/tot*p
    main={k:cur[k] for k in ("USD","EUR","GBP","ORO","BTC")}
    main["Otros"]=100-sum(main.values())
    return {k:round(v,1) for k,v in main.items()}
for f in sys.argv[1:]: print(f,run(f))
