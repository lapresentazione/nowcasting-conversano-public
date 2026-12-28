"""Riserva: pioggia letta dalle immagini della mappa ufficiale (v5.9 e v6.0, 28/12/2026).

Quando il servizio API della Protezione Civile è fermo, la mappa pubblica
radar.protezionecivile.it può continuare ad aggiornarsi: le sue immagini stanno in un
deposito separato, da cui il sito le legge ogni 5 minuti. Questo modulo le legge allo stesso
modo e le riporta sulla griglia del file SRI originale, così valgono gli stessi controlli.

Usata da alert_runner.py solo quando il servizio radar non è leggibile, per gli avvisi di
pioggia entro 5 km (L1) e di precipitazioni intense entro 10 km (L2).

Valore di una cella = rosso/255 x 100 mm/h (scala usata dal sito): gradini di 0,39 mm/h e
massimo 100 mm/h. Trasparente = senza dato. Confronto con il registro, 14-28/12/2026, 1705
scansioni: correlazione 0,998 sul massimo entro 40 km; livelli L1/L2 uguali in 1434 coppie
su 1444. Il percorso delle immagini di pioggia non è documentato ufficialmente e può
cambiare; il deposito conserva 14 giorni.
"""
import io
import math
import time
from datetime import datetime, timezone

import numpy as np
import requests
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from pyproj import Transformer

from nowcasting import ErroreRadar, HEADERS, ITALY, LAT, LON, STEP, evaluate, expected_times, observe

DEPOSITO = "https://s3-prod-dpc-radar-webp-cache.s3.eu-south-1.amazonaws.com"
ZOOM, LATO = 7, 256
MASSIMO_MM_H = 100.0
# Griglia del file SRI originale: celle di 1 km, Mercatore trasversa.
CRS_SRI = "+proj=tmerc +lat_0=42 +lon_0=12.5 +k=1 +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs"
ORIGINE_X, ORIGINE_Y, CELLA_M = -600_000, 650_000, 1000
MEZZO_LATO = 60           # celle attorno alla stazione (observe ne usa 45)
TEMPO_MASSIMO_S = 25      # per tutta la lettura
MAX_SCANSIONI = 4         # scansioni nuove per esecuzione: 20 minuti, cioè un giro saltato
SENZA_DATO = -9999.0


def _griglia():
    """Angolo della finestra e pixel (colonna, riga) della mappa per ogni cella SRI."""
    x, y = Transformer.from_crs("EPSG:4326", CRS_SRI, always_xy=True).transform(LON, LAT)
    c0 = int((x - ORIGINE_X) // CELLA_M) - MEZZO_LATO
    r0 = int((ORIGINE_Y - y) // CELLA_M) - MEZZO_LATO
    righe, colonne = np.indices((2 * MEZZO_LATO + 1,) * 2)
    lon, lat = Transformer.from_crs(CRS_SRI, "EPSG:4326", always_xy=True).transform(
        ORIGINE_X + (colonne + c0 + 0.5) * CELLA_M, ORIGINE_Y - (righe + r0 + 0.5) * CELLA_M)
    n = 2 ** ZOOM * LATO
    px = np.floor((lon + 180) / 360 * n).astype(int)
    py = np.floor((1 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2 * n).astype(int)
    return r0, c0, px, py


def indirizzo(ts, tx, ty):
    return (f"{DEPOSITO}/SRI/{datetime.fromtimestamp(ts / 1000, timezone.utc):%Y/%m/%d/%H%M}"
            f"/{ZOOM}/{tx}/{ty}/sri.webp")


def _immagine(contenuto):
    from PIL import Image  # installata insieme a matplotlib
    with Image.open(io.BytesIO(contenuto)) as im:
        if im.format != "WEBP" or im.size != (LATO, LATO):
            raise ErroreRadar("immagine della mappa in formato inatteso")
        rgba = np.asarray(im.convert("RGBA"))
    if rgba[..., 1:3].any():  # il sito usa solo il rosso: altri colori = scala cambiata
        raise ErroreRadar("immagine della mappa con colori inattesi")
    return rgba


def leggi_scansione(sessione, ts, scadenza):
    """Scansione dell'ora ts (ms UTC) dalle immagini della mappa, nel formato di observe()."""
    r0, c0, px, py = _griglia()
    campo = np.full(px.shape, SENZA_DATO, dtype="float32")
    for tx, ty in sorted(set(zip((px // LATO).ravel().tolist(), (py // LATO).ravel().tolist()))):
        resta = scadenza - time.monotonic()
        if resta < 1:
            raise ErroreRadar("tempo massimo raggiunto")
        r = sessione.get(indirizzo(ts, tx, ty), timeout=min(8, resta), allow_redirects=False)
        if r.status_code != 200:
            raise ErroreRadar(f"immagine non disponibile (HTTP {r.status_code})")
        if len(r.content) > 2_000_000:
            raise ErroreRadar("immagine della mappa di dimensione inattesa")
        rgba = _immagine(r.content)
        qui = (px // LATO == tx) & (py // LATO == ty)
        punti = rgba[py[qui] % LATO, px[qui] % LATO]
        campo[qui] = np.where(punti[:, 3] > 0, punti[:, 0] / 255 * MASSIMO_MM_H, SENZA_DATO)
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", height=campo.shape[0], width=campo.shape[1], count=1,
                      dtype="float32", crs=CRS_SRI, nodata=SENZA_DATO,
                      transform=from_origin(ORIGINE_X + c0 * CELLA_M, ORIGINE_Y - r0 * CELLA_M,
                                            CELLA_M, CELLA_M)) as ds:
            ds.write(campo, 1)
        return observe(mem.read(), ts)


def riassunto(prima, dopo):
    """Es. "15:25 L1 punto=0.4 5km=2.0 10km=3.1 40km=8.6" (ora italiana, mm/h); L? = dati insufficienti."""
    livello, motivo = (0, "insufficiente") if prima is None else evaluate(prima, dopo)
    simbolo = "L?" if ("insufficiente" in motivo or "consecutive" in motivo) else f"L{livello}"

    def num(v):
        return "nd" if v is None else f"{v:.1f}"
    massimi = " ".join(f"{r}km={num(dopo['stats'][r]['max_mm_h'])}" for r in ("5", "10", "40"))
    ora = datetime.fromtimestamp(dopo["when"] / 1000, ITALY).strftime("%H:%M")
    return f"{ora} {simbolo} punto={num(dopo['point'])} {massimi}"


def leggi_recenti(fatte_fino, adesso_ms=None):
    """Scansioni recenti dalle immagini, per la valutazione degli avvisi.

    fatte_fino: ora (ms) dell'ultima scansione già elaborata. Restituisce (osservazioni, ore
    nuove in ordine, ora della più recente). Le ore nuove sono al massimo MAX_SCANSIONI;
    un'osservazione vale None se la sua immagine manca. ErroreRadar se la più recente
    pubblicata non è leggibile.
    """
    adesso_ms = time.time() * 1000 if adesso_ms is None else adesso_ms
    scadenza = time.monotonic() + TEMPO_MASSIMO_S
    motivi, oss = [], {}
    with requests.Session() as sessione:
        sessione.headers["User-Agent"] = HEADERS["User-Agent"]

        def leggi(ts):
            try:
                return leggi_scansione(sessione, ts, scadenza)
            except ErroreRadar as error:
                motivo = str(error)
            except (requests.RequestException, OSError) as error:  # OSError: immagine rovinata
                motivo = type(error).__name__
            if motivo not in motivi:
                motivi.append(motivo)
            return None
        for ultima in expected_times(adesso_ms):
            oss[ultima] = leggi(ultima)
            if oss[ultima] is not None:
                break
        else:
            raise ErroreRadar(", ".join(motivi) or "nessuna scansione attesa")
        nuove = [t for t in range(ultima - (MAX_SCANSIONI - 1) * STEP, ultima + 1, STEP) if t > fatte_fino]
        for t in ([nuove[0] - STEP] + nuove if nuove else []):
            if t not in oss:
                oss[t] = leggi(t)
    return oss, nuove, ultima
