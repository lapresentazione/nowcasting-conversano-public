"""Prototipo SRI per Conversano PGL320. Sperimentale, NON allerta ufficiale."""
import argparse, json, os, re, time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import rasterio
import rasterio.errors
from rasterio.io import MemoryFile
from rasterio.windows import Window
from pyproj import Transformer
import requests

LAT, LON = 40.976, 17.13
API = "https://radar-api.protezionecivile.it"
HEADERS = {"Origin": "https://radar.protezionecivile.it", "User-Agent": "NowcastingConversano/0.2"}
ITALY = ZoneInfo("Europe/Rome")
STEP = 300_000
MAX_ETA_MIN = 25  # età massima ammessa dell'ultima scansione pubblicata
# v5.7: scaricamento diretto delle scansioni attese quando l'elenco è vecchio.
DIRECT_MIN_ETA_MIN = 8   # prima la scansione di norma non è ancora pubblicata
DIRECT_BUDGET_S = 60     # tempo massimo complessivo

class ErroreRadar(ValueError):
    """Risposta del servizio radar non utilizzabile (v5.6).

    Il testo finisce nel registro pubblico: solo descrizioni brevi, mai URL o credenziali.
    """

class ErroreElencoVecchio(ErroreRadar):
    """L'elenco risponde, ma la scansione che indica come ultima è troppo vecchia (v5.7)."""

def _pulito(valore, massimo=60):
    """Testo proveniente dall'esterno, ridotto a caratteri innocui per il registro."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(valore))[:massimo]

def observe(raw, when):
    with MemoryFile(raw) as mem:
        with mem.open() as ds:
            if ds.count != 1 or ds.crs is None or ds.crs.is_geographic:
                raise ErroreRadar("raster SRI non georeferenziato in coordinate metriche")
            tr = Transformer.from_crs("EPSG:4326", ds.crs, always_xy=True)
            x,y = tr.transform(LON,LAT)
            row,col = ds.index(x,y)
            if not (0<=row<ds.height and 0<=col<ds.width):
                raise ErroreRadar("PGL320 fuori dalla griglia del raster")
            px,py = abs(ds.transform.a),abs(ds.transform.e)
            if not (100<=px<=2000 and 100<=py<=2000):
                raise ErroreRadar("dimensione delle celle inattesa")
            w = Window(max(0,col-45),max(0,row-45),0,0)
            w = Window(w.col_off,w.row_off,min(ds.width-w.col_off,91),min(ds.height-w.row_off,91))
            arr=ds.read(1,window=w)
            rr,cc=np.indices(arr.shape)
            cc=cc+w.col_off+0.5; rr=rr+w.row_off+0.5
            xx=ds.transform.c+cc*ds.transform.a+rr*ds.transform.b
            yy=ds.transform.f+cc*ds.transform.d+rr*ds.transform.e
            dist=np.hypot(xx-x, yy-y)/1000
            valid=np.isfinite(arr)&(arr>=0)&(arr!=-9999)
            if ds.nodata is not None: valid &= arr!=ds.nodata
            point=float(arr[row-int(w.row_off),col-int(w.col_off)]) if valid[row-int(w.row_off),col-int(w.col_off)] else None
            stats={}
            for radius in (5,10,20,40):
                area=dist<=radius
                ok=area&valid
                stats[str(radius)]={
                    "coverage":float(ok.sum()/area.sum()) if area.any() else 0,
                    "max_mm_h":float(arr[ok].max()) if ok.any() else None,
                    "cells_ge_1":int((ok&(arr>=1)).sum()),
                    "cells_ge_5":int((ok&(arr>=5)).sum()),
                    "cells_ge_10":int((ok&(arr>=10)).sum())
                }
            return {"when":when,"point":point,"stats":stats}

def evaluate(a,b):
    if b["when"]-a["when"] != STEP: return 0,"scansioni non consecutive"
    if any(o["point"] is None or o["stats"]["10"]["coverage"]<0.90 for o in (a,b)):
        return 0,"copertura o cella locale insufficiente"
    def near(o): return o["stats"]["5"]["cells_ge_1"]>=2
    def heavy(o): return o["stats"]["10"]["cells_ge_5"]>=3 and o["stats"]["10"]["cells_ge_10"]>=1
    if heavy(a) and heavy(b): return 2,"precipitazioni intense entro 10 km"
    if near(a) and near(b): return 1,"pioggia entro 5 km"
    return 0,"sotto soglia"

def new_session():
    s=requests.Session(); s.headers.update(HEADERS)
    return s

def last_product_time(s):
    """Ora (ms UTC) dell'ultima scansione SRI pubblicata, con controllo di freschezza."""
    r=s.get(API+"/findLastProductByType",params={"type":"SRI"},timeout=20);r.raise_for_status()
    dati=r.json()
    items=(dati.get("lastProducts") or []) if isinstance(dati,dict) else None
    if not isinstance(items,list): raise ErroreRadar("elenco SRI in formato inatteso")
    if not items: raise ErroreRadar("elenco SRI vuoto")
    primo=items[0] if isinstance(items[0],dict) else {}
    if primo.get("productType")!="SRI":
        raise ErroreRadar(f"elenco con un altro prodotto ({_pulito(primo.get('productType'),20)})")
    try: t=int(primo["time"])
    except (KeyError,TypeError,ValueError): raise ErroreRadar("elenco SRI senza ora della scansione") from None
    now=int(datetime.now(timezone.utc).timestamp()*1000)
    eta=(now-t)/60_000
    if eta>MAX_ETA_MIN: raise ErroreElencoVecchio(f"ultima scansione in elenco vecchia di {eta:.0f} min (limite {MAX_ETA_MIN})")
    if eta<-2: raise ErroreRadar(f"ultima scansione in elenco nel futuro di {-eta:.0f} min")
    return t

def download_scan(s, ts):
    """Scarica e analizza la scansione SRI dell'ora ts (ms UTC)."""
    return observe(download_raw(s, ts), ts)

def file_name(ts):
    """Nome del file SRI dell'ora ts, in UTC (es. SRI/28-12-2026-10-10.tif)."""
    return datetime.fromtimestamp(ts/1000,timezone.utc).strftime("SRI/%d-%m-%Y-%H-%M.tif")

def download_raw(s, ts, verifica_nome=False, scadenza=None):
    """Scarica il file GeoTIFF grezzo della scansione SRI dell'ora ts (ms UTC).

    verifica_nome: il nome del file ricevuto deve corrispondere all'ora chiesta (v5.7).
    scadenza: istante time.monotonic() oltre il quale rinunciare (v5.7).
    """
    from urllib.parse import urlsplit
    def attesa(massimo):
        if scadenza is None: return massimo
        resta=scadenza-time.monotonic()
        if resta<1: raise ErroreRadar("tempo massimo raggiunto")
        return min(massimo,resta)
    r=s.post(API+"/downloadProduct",json={"productType":"SRI","productDate":ts},timeout=attesa(20))
    r.raise_for_status();dati=r.json()
    url=(dati.get("url") or "") if isinstance(dati,dict) else ""
    if not url: raise ErroreRadar("indirizzo del file radar assente")
    u=urlsplit(str(url))
    if u.scheme!="https" or not (u.hostname or "").endswith(".s3.eu-south-1.amazonaws.com"):
        raise ErroreRadar(f"indirizzo del file radar non autorizzato ({_pulito(u.hostname)})")
    if verifica_nome and u.path.lstrip("/")!=file_name(ts):
        raise ErroreRadar(f"file di un'altra ora ({_pulito(u.path.lstrip('/'),40)})")
    rr=s.get(url,timeout=attesa(45));rr.raise_for_status()
    if not (1024<=len(rr.content)<=50_000_000):raise ErroreRadar(f"file radar di dimensione inattesa ({len(rr.content)} byte)")
    return rr.content

def expected_times(now_ms):
    """Ore (ms UTC) delle scansioni che dovrebbero già esistere, dalla più recente (v5.7)."""
    t=int(now_ms)//STEP*STEP
    times=[]
    while (now_ms-t)/60_000<=MAX_ETA_MIN:
        if (now_ms-t)/60_000>=DIRECT_MIN_ETA_MIN: times.append(t)
        t-=STEP
    return times

def download_expected(s, now_ms=None):
    """Senza passare dall'elenco, scarica la più recente delle scansioni attese (v5.7).

    Restituisce (ora, file grezzo) oppure solleva ErroreRadar con il motivo di ogni prova.
    """
    now_ms=time.time()*1000 if now_ms is None else now_ms
    scadenza=time.monotonic()+DIRECT_BUDGET_S
    motivi=[]
    for ts in expected_times(now_ms):
        try:
            raw=download_raw(s,ts,verifica_nome=True,scadenza=scadenza)
            observe(raw,ts)  # deve essere un raster utilizzabile
            return ts,raw
        except (ErroreRadar,requests.RequestException,rasterio.errors.RasterioError) as error:
            codice=getattr(getattr(error,"response",None),"status_code",None)
            motivo=str(error) if isinstance(error,ErroreRadar) else (
                f"HTTP {codice}" if codice else type(error).__name__)
            motivi.append(f"{datetime.fromtimestamp(ts/1000,ITALY):%H:%M} {motivo}")
        if time.monotonic()>=scadenza-1: break
    raise ErroreRadar(", ".join(motivi) or "nessuna scansione attesa")

def get_scans():
    s=new_session()
    t=last_product_time(s)
    return [download_scan(s,ts) for ts in (t-STEP,t)]

def message(o, level,reason):
    """Avviso L1/L2 impaginato (v5.5): intestazione, dati, piede (vedi messaggi.py)."""
    import messaggi as ms
    t=datetime.fromtimestamp(o["when"]/1000,ITALY).strftime("%d/%m alle %H:%M")
    r=10 if level==2 else 5
    s=o["stats"][str(r)]
    point="non disponibile" if o["point"] is None else f'{ms.num(o["point"])} mm/h'
    return (ms.intestazione(ms.SIMBOLO.get(level,"🟠"), reason.upper(), f"Radar Conversano · scansione {t}")
            + ms.SEP
            + f"🌧️ Massimo entro {r} km: {ms.num(s['max_mm_h'])} mm/h\n"
            + f"📍 Sulla stazione PGL320: {point}"
            + ms.SEP
            + "ℹ️ Precipitazione stimata, non misura al suolo. Non implica un temporale. "
            "Avviso sperimentale non ufficiale.\n"
            + ms.collegamento("https://mappe.protezionecivile.gov.it/it/mappe-rischi/piattaforma-radar/"))

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--notify",action="store_true")
    p.add_argument("--state",default="stato_nowcasting.json")
    p.add_argument("--test",action="store_true",help="test API e lettura senza invio e senza stato")
    args=p.parse_args()
    a,b=get_scans()
    lvl,reason=evaluate(a,b)
    print(datetime.fromtimestamp(b["when"]/1000,ITALY), "PGL320",b["point"],"livello",lvl,reason)
    if args.test: return
    statepath=Path(args.state)
    st=json.loads(statepath.read_text()) if statepath.exists() else {"last":0,"active":False,"level":0,"quiet":0}
    if b["when"] <= st["last"]:return
    # Una coppia con dati inaffidabili non modifica lo stato dell'episodio.
    if reason in ("scansioni non consecutive","copertura o cella locale insufficiente"):return
    evt=lvl>0 and (not st["active"] or lvl>st["level"])
    if evt:
        msg=message(b,lvl,reason)
        if args.notify:
            token=os.environ.get("TELEGRAM_BOT_TOKEN")
            chat=os.environ.get("TELEGRAM_CHAT_ID")
            if not token or not chat:raise RuntimeError("Mancano i segreti Telegram: nessun invio")
            res=requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id":chat,"text":msg,"parse_mode":"HTML","disable_web_page_preview":True},timeout=20)
            res.raise_for_status()
            if not res.json().get("ok"):raise RuntimeError("Telegram non conferma invio")
        else:
            print("SOLO SIMULAZIONE:\n"+msg)
    if lvl:
        st.update(active=True,level=max(lvl,st["level"]),quiet=0)
    else:
        st["quiet"]+=1
        if st["quiet"]>=2:st.update(active=False,level=0,quiet=0)
    st["last"]=b["when"]
    statepath.write_text(json.dumps(st,indent=2))
if __name__=="__main__":
    main()
