"""Mappa radar per la scheda Radar del widget "Stazione Conversano" (v6.2, 02/01/2027).

A ogni giro con una scansione nuova salva nel ramo RAMO di questo repository:
- radar.json: ora della scansione, testi per il widget, arrivo stimato, nome dell'immagine;
- un'immagine PNG a fondo scuro, +-50 km attorno alla PGL320, oppure VUOTA se non c'è nulla
  da mostrare (sempre la stessa, così non si accumulano copie).
Il ramo contiene un solo commit, sostituito ogni volta, con le ultime TENUTE immagini: chi
legge un radar.json di qualche minuto prima trova ancora la sua immagine.

È l'ultimo passo del giro, dopo avvisi, stato e registro: un errore qui non cambia nulla di
quelli. Con il radar non leggibile non si salva niente, quindi resta l'ora dell'ultima
scansione vera e il widget può dichiararla vecchia. Nessun orario è scritto nell'immagine: le
ore sono in radar.json, in millisecondi UTC.
"""
import base64
import io
import json
import os
import re
from datetime import datetime, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.path import Path
import numpy as np
import requests
from scipy import ndimage

import movimento as mv
from mappa import QUI, SOGLIE, _a_km

RAMO = "mappa-widget"
VUOTA = "senza_pioggia.png"
TENUTE = 3
RAGGIO_KM = 50
COPERTURA_MIN = 0.90      # sotto, non si può dire "nessuna pioggia"
MIN_AREA_KM2 = 4          # come in movimento.py: aree più piccole = echi isolati
ATTESA_S = 15             # per ogni richiesta a GitHub

# Riquadro del widget: 334 x 286 dp sul telefono di Michele, densità 2,625.
LARGHEZZA, ALTEZZA, DENSITA = 334, 286, 2.625
MEZZO_X = RAGGIO_KM * LARGHEZZA / ALTEZZA
FONDO, COSTA, TESTO, TENUE, GIALLO = "#1F2228", "#8E95A1", "#FFFFFF", "#C6CAD1", "#F6DA6F"
COLORI = ["#35699C", "#4AA3DF", "#52CDBB", "#63C74D", "#F6C23E", "#EF4B46", "#C55BE0"]
# Nome, latitudine, longitudine (centesimo di grado, GeoNames), lato della scritta.
LOCALITA = [("Bari", 41.12, 16.87, "o"), ("Molfetta", 41.20, 16.60, "e"), ("Altamura", 40.83, 16.55, "e"),
            ("Gioia", 40.80, 16.92, "o"), ("Monopoli", 40.95, 17.30, "e"), ("Fasano", 40.84, 17.36, "e"),
            ("Ostuni", 40.73, 17.58, "o"), ("Martina", 40.70, 17.34, "e")]
LAMPO = Path([(0.2, 1), (-0.55, -0.15), (-0.05, -0.15), (-0.25, -1), (0.55, 0.25), (0.05, 0.25), (0.2, 1)])


def _numero(v):
    return f"{v:.0f}" if v >= 9.95 else f"{v:.1f}".replace(".", ",")


def _vicina(campo, r_st, c_st, raggio):
    """(km, gradi) della pioggia più vicina entro raggio, in aree di almeno MIN_AREA_KM2; o None."""
    zone, n = ndimage.label(np.nan_to_num(campo, nan=0.0) >= SOGLIE[0])
    if not n:
        return None
    grandi = np.flatnonzero(np.bincount(zone.ravel()) >= MIN_AREA_KM2)
    righe, colonne = np.nonzero(np.isin(zone, grandi[grandi > 0]))
    if not len(righe):
        return None
    est, nord = colonne - c_st, r_st - righe
    dist = np.hypot(est, nord)
    i = int(np.argmin(dist))
    if dist[i] > raggio:
        return None
    return float(dist[i]), float(np.degrees(np.arctan2(est[i], nord[i])) % 360)


def testi(campo, r_st, c_st, moto=None, celle=(), lampi=0, scansione_ms=0):
    """Titolo, riga di dettaglio e arrivo stimato (ms UTC) per il widget."""
    rr, cc = np.indices(campo.shape)
    qui = np.hypot(cc - c_st, rr - r_st) <= RAGGIO_KM
    validi = np.isfinite(campo) & qui
    # Massimo in tutto il riquadro disegnato, cioè quello che si vede.
    visti = np.isfinite(campo) & (np.abs(cc - c_st) <= MEZZO_X) & (np.abs(rr - r_st) <= RAGGIO_KM)
    massimo = float(campo[visti].max()) if visti.any() else 0.0
    vicina = _vicina(campo, r_st, c_st, RAGGIO_KM)
    dettagli, arrivo = [], None
    if vicina:
        km, gradi = vicina
        titolo = ("Pioggia sulla stazione" if km < 1 else
                  f"Pioggia a {km:.0f} km a {mv.punto_cardinale(gradi)}")
        dettagli.append(f"fino a {_numero(massimo)} mm/h")
        if moto and moto["velocita_kmh"] >= mv.VELOCITA_MIN_KMH:
            dettagli.append(f"da {mv.punto_cardinale(moto['provenienza_gradi'])} a {moto['velocita_kmh']:.0f} km/h")
        cella = mv.cella_in_avvicinamento(list(celle))
        if cella and km > mv.RAGGIO_PASSAGGIO:
            arrivo = int(scansione_ms + cella["arrivo_min"] * 60_000)
    elif (campo[validi] >= SOGLIE[0]).any():
        titolo = f"Solo echi isolati entro {RAGGIO_KM} km"
        dettagli.append(f"fino a {_numero(massimo)} mm/h")
    elif validi.sum() < COPERTURA_MIN * qui.sum():
        titolo = "Radar: dati incompleti"
        dettagli.append("zone senza dato in grigio")
    else:
        titolo = f"Nessuna pioggia entro {RAGGIO_KM} km"
        lontana = _vicina(campo, r_st, c_st, mv.MEZZA_FINESTRA_KM)
        if lontana:
            dettagli.append(f"la più vicina a {lontana[0]:.0f} km a {mv.punto_cardinale(lontana[1])}")
    if lampi:
        dettagli.append("1 lampo" if lampi == 1 else f"{lampi} lampi")
    riga = " · ".join(dettagli)
    return {"titolo": titolo, "riga": riga[:1].upper() + riga[1:], "arrivo": arrivo}


def _lampi_xy(lampi, geo, r_st, c_st):
    """(x km est, y km nord, età in minuti) dei lampi."""
    if not lampi:
        return np.empty((3, 0))
    lat, lon, eta = (np.array(v, dtype=float) for v in zip(*lampi))
    x, y = _a_km(geo, r_st, c_st, lon, lat)
    return np.array([x, y, eta])


def disegna(campo, r_st, c_st, geo, moto=None, celle=(), lampi_xy=None):
    """Byte PNG della mappa a fondo scuro, senza titolo né orari."""
    with plt.rc_context({"font.family": "DejaVu Sans"}):  # lo stesso carattere ovunque
        return _disegna(campo, r_st, c_st, geo, moto, celle, lampi_xy)


def _disegna(campo, r_st, c_st, geo, moto, celle, lampi_xy):
    fig = plt.figure(figsize=(LARGHEZZA / 72, ALTEZZA / 72), dpi=72 * DENSITA, facecolor=FONDO)
    try:
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_axis_off()
        ax.set_xlim(-MEZZO_X, MEZZO_X)
        ax.set_ylim(-RAGGIO_KM, RAGGIO_KM)
        alone = [pe.withStroke(linewidth=2.2, foreground=FONDO)]
        a, b = int(np.ceil(MEZZO_X)) + 1, RAGGIO_KM + 1
        sub = campo[r_st - b:r_st + b + 1, c_st - a:c_st + a + 1]
        bordi = (-a - .5, a + .5, -b - .5, b + .5)
        if np.isnan(sub).any():
            ax.imshow(np.where(np.isnan(sub), 1.0, np.nan), extent=bordi, cmap=ListedColormap(["#3A3E47"]),
                      interpolation="nearest", aspect="auto", zorder=1)
        pioggia = np.where(np.nan_to_num(sub) >= SOGLIE[0], sub, np.nan)
        piove = bool(np.isfinite(pioggia).any())
        ax.imshow(pioggia, extent=bordi, cmap=ListedColormap(COLORI), norm=BoundaryNorm(SOGLIE, len(COLORI)),
                  interpolation="nearest", aspect="auto", zorder=2)
        with open(os.path.join(QUI, "costa_puglia.json")) as fh:
            for tratto in json.load(fh):
                x, y = _a_km(geo, r_st, c_st, *zip(*tratto))
                ax.plot(x, y, color=COSTA, lw=1.1, zorder=3)
        for r in (10, 20, 40):
            ax.add_patch(plt.Circle((0, 0), r, fill=False, ls=(0, (4, 4)), lw=0.8, color=TENUE, alpha=0.55, zorder=3))
            ax.text(-0.342 * r, -0.94 * r, f"{r} km", fontsize=8.5, color=TENUE, ha="center", va="center", zorder=6,
                    path_effects=alone)
        for nome, lat, lon, lato in LOCALITA:
            x, y = (float(v[0]) for v in _a_km(geo, r_st, c_st, [lon], [lat]))
            ax.plot(x, y, "o", ms=2.6, color=TENUE, zorder=6)
            ax.annotate(nome, (x, y), xytext=(5 if lato == "e" else -5, 0), textcoords="offset points", fontsize=9.5,
                        color=TENUE, ha="left" if lato == "e" else "right", va="center", zorder=6, path_effects=alone)
        if lampi_xy is not None and lampi_xy.size:
            x, y, eta = lampi_xy
            for lo, hi, tinta in ((20, 31, "#7F8692"), (10, 20, "#BFC4CC"), (-9, 10, TESTO)):
                k = (eta >= lo) & (eta < hi)
                ax.plot(x[k], y[k], ls="", marker=LAMPO, ms=14, mfc=tinta, mec="#000000", mew=0.9, zorder=7)
        arriva = mv.cella_in_avvicinamento(list(celle))
        if arriva:
            ax.plot(*arriva["punto_km"], "o", ms=11, mfc="none", mec=TESTO, mew=1.8, zorder=7,
                    path_effects=[pe.withStroke(linewidth=3.6, foreground="#000000")])
        ax.plot(0, 0, "o", ms=8, mfc=GIALLO, mec="#000000", mew=1.2, zorder=8)
        ax.annotate("Conversano", (0, 0), xytext=(0, -7), textcoords="offset points", fontsize=9.5,
                    color=TESTO, ha="center", va="top", zorder=8, path_effects=alone)
        # Da qui in dp, origine in basso a sinistra.
        px = fig.add_axes([0, 0, 1, 1])
        px.set_axis_off()
        px.set_xlim(0, LARGHEZZA)
        px.set_ylim(0, ALTEZZA)
        px.patch.set_alpha(0)
        if piove:
            px.add_patch(plt.Rectangle((0, 0), 174, 30, color=FONDO, alpha=0.82, lw=0))
            for i, (colore, soglia) in enumerate(zip(COLORI, ("0,1", "1", "2", "5", "10", "20", "50"))):
                px.add_patch(plt.Rectangle((8 + 19 * i, 18), 19, 6, color=colore, lw=0))
                px.text(8 + 19 * i, 5, soglia, fontsize=8.5, color=TENUE, ha="left", va="bottom")
            px.text(145, 15.5, "mm/h", fontsize=8.5, color=TENUE, ha="left", va="bottom")
        if piove and moto and moto["velocita_kmh"] >= mv.VELOCITA_MIN_KMH:
            u = np.array([moto["est_kmh"], moto["nord_kmh"]]) / moto["velocita_kmh"] * 11
            centro = np.array([24, ALTEZZA - 24])
            px.add_patch(plt.Circle(centro, 17, color=FONDO, alpha=0.9, lw=0))
            px.add_patch(plt.Circle(centro, 17, fill=False, color=TENUE, lw=0.8))
            px.annotate("", xy=centro + u, xytext=centro - u,
                        arrowprops=dict(arrowstyle="-|>,head_length=0.5,head_width=0.28", lw=2.2, color=TESTO,
                                        shrinkA=0, shrinkB=0))
        fonte = "Protezione Civile" + (", EUMETSAT" if lampi_xy is not None and lampi_xy.size else "")
        px.text(LARGHEZZA - 6, 5, fonte, fontsize=8, color=TENUE, ha="right", va="bottom", path_effects=alone)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor=FONDO)
    finally:
        plt.close(fig)
    from PIL import Image  # installata insieme a matplotlib
    fuori = io.BytesIO()
    Image.open(buf).convert("RGB").quantize(128, dither=Image.Dither.NONE).save(fuori, format="PNG", optimize=True)
    return fuori.getvalue()


def prepara(ctx, when, lampi=None):
    """(dati per radar.json, byte PNG) della scansione when; (None, None) se non è leggibile."""
    analisi = ctx.analysis(when)
    if analisi is None:
        return None, None
    (campo, r_st, c_st, geo), moto, celle = analisi
    xy = _lampi_xy(lampi, geo, r_st, c_st)
    xy = xy[:, (np.abs(xy[0]) <= MEZZO_X) & (np.abs(xy[1]) <= RAGGIO_KM)]   # solo quelli visibili
    dati = {"v": 1, "scan": int(when)}
    dati.update(testi(campo, r_st, c_st, moto, celle, xy.shape[1], when))
    png = disegna(campo, r_st, c_st, geo, moto, celle, xy)
    b, a = RAGGIO_KM + 1, int(np.ceil(MEZZO_X)) + 1
    sub = campo[r_st - b:r_st + b + 1, c_st - a:c_st + a + 1]
    nulla = np.isfinite(sub).all() and not (sub >= SOGLIE[0]).any() and not xy.size
    dati["img"] = VUOTA if nulla else f"{datetime.fromtimestamp(when / 1000, timezone.utc):%Y%m%d%H%M}.png"
    return dati, png


def _api(metodo, percorso, token, corpo=None, ammessi=()):
    deposito = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if "/" not in deposito:
        raise RuntimeError("GITHUB_REPOSITORY non definito")
    r = requests.request(metodo, f"https://api.github.com/repos/{deposito}/git/{percorso}", json=corpo, timeout=ATTESA_S,
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                  "X-GitHub-Api-Version": "2022-11-28"})
    if r.status_code in ammessi:
        return None
    r.raise_for_status()
    return r.json()


def salva(token, dati, png):
    """Sostituisce il contenuto del ramo RAMO con un solo commit, senza storia."""
    prima = _api("GET", f"trees/{RAMO}", token, ammessi=(404, 409)) or {}
    vecchie = {f["path"]: f["sha"] for f in prima.get("tree", []) if f.get("type") == "blob"}
    datate = sorted((n for n in vecchie if re.fullmatch(r"\d{12}\.png", n) and n != dati["img"]), reverse=True)
    tenute = {n: vecchie[n] for n in datate[:TENUTE - 1]}
    if VUOTA in vecchie:
        tenute[VUOTA] = vecchie[VUOTA]
    tenute[dati["img"]] = _api("POST", "blobs", token, {"content": base64.b64encode(png).decode("ascii"),
                                                       "encoding": "base64"})["sha"]
    voci = [{"path": n, "mode": "100644", "type": "blob", "sha": s} for n, s in sorted(tenute.items())]
    voci.append({"path": "radar.json", "mode": "100644", "type": "blob",
                 "content": json.dumps(dati, ensure_ascii=False) + "\n"})
    albero = _api("POST", "trees", token, {"tree": voci})["sha"]
    commit = _api("POST", "commits", token, {"message": "Mappa radar per il widget [skip ci]", "tree": albero,
                                             "parents": []})["sha"]
    if _api("PATCH", f"refs/heads/{RAMO}", token, {"sha": commit, "force": True}, ammessi=(404, 422)) is None:
        _api("POST", "refs", token, {"ref": f"refs/heads/{RAMO}", "sha": commit})


def aggiorna(ctx, when, lampi, token, prova=False):
    """Prepara e salva la mappa del widget. Non solleva mai errori: restituisce una nota."""
    try:
        dati, png = prepara(ctx, when, lampi)
        if dati is None:
            return "Mappa del widget non aggiornata: scansione non leggibile"
        riepilogo = f"{dati['titolo']} ({dati['img']}, {len(png) // 1024} KB)"
        if prova:
            return f"SOLO SIMULAZIONE, mappa del widget non salvata: {riepilogo}"
        salva(token, dati, png)
        return f"Mappa del widget aggiornata: {riepilogo}"
    except Exception as error:
        codice = getattr(getattr(error, "response", None), "status_code", None)
        return f"Mappa del widget non aggiornata: {type(error).__name__}" + (f" HTTP {codice}" if codice else "")
