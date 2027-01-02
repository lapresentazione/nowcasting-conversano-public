"""Mappa per la scheda Radar del widget (v6.2): testi, immagine, salvataggio nel ramo."""
import argparse
import base64
import io
import json
import os
import unittest
from unittest import mock

import numpy as np
import requests

import alert_runner as ar
import mappa_widget as mw
from test_alert_runner import ctx_from_fixture, fixture

R, C = 120, 120


def campo(*macchie):
    """Campo di 241 x 241 km; macchie = (km est, km nord, mezzo lato in km, mm/h)."""
    a = np.zeros((241, 241))
    for est, nord, m, v in macchie:
        a[R - nord - m:R - nord + m + 1, C + est - m:C + est + m + 1] = v
    return a


class TestiTest(unittest.TestCase):
    def _t(self, a, **k):
        return mw.testi(a, R, C, **k)

    def test_nessuna_pioggia(self):
        t = self._t(campo())
        self.assertEqual(t, {"titolo": "Nessuna pioggia entro 50 km", "riga": "", "arrivo": None})

    def test_pioggia_fuori_dal_cerchio(self):
        t = self._t(campo((-83, 0, 2, 4)))
        self.assertEqual(t["titolo"], "Nessuna pioggia entro 50 km")
        self.assertEqual(t["riga"], "la più vicina a 81 km a ovest")

    def test_pioggia_vicina(self):
        moto = {"velocita_kmh": 31.6, "provenienza_gradi": 225.0}
        t = self._t(campo((-10, -10, 1, 0.4), (30, 0, 2, 12.4)), moto=moto, lampi=3)
        self.assertEqual(t["titolo"], "Pioggia a 13 km a sud-ovest")
        self.assertEqual(t["riga"], "fino a 12 mm/h · da sud-ovest a 32 km/h · 3 lampi")

    def test_pioggia_sulla_stazione(self):
        t = self._t(campo((0, 0, 2, 0.4)), lampi=1)
        self.assertEqual((t["titolo"], t["riga"]), ("Pioggia sulla stazione", "fino a 0,4 mm/h · 1 lampo"))

    def test_echi_isolati(self):
        t = self._t(campo((20, 0, 0, 0.3)))
        self.assertEqual(t["titolo"], "Solo echi isolati entro 50 km")

    def test_dati_mancanti_non_sono_assenza_di_pioggia(self):
        a = campo()
        a[:, :C - 30] = np.nan
        self.assertEqual(self._t(a)["titolo"], "Radar: dati incompleti")
        a[:] = np.nan
        self.assertEqual(self._t(a)["titolo"], "Radar: dati incompleti")

    def test_arrivo_stimato(self):
        cella = {"arrivo_min": 25.0, "quota_concordi": 1.0}
        k = dict(celle=[cella], scansione_ms=1_000_000)
        self.assertEqual(self._t(campo((-20, 0, 2, 3)), **k)["arrivo"], 1_000_000 + 25 * 60_000)
        # Pioggia già entro 5 km, o stime non concordi: nessun orario.
        self.assertIsNone(self._t(campo((-20, 0, 2, 3), (3, 0, 1, 1)), **k)["arrivo"])
        cella["quota_concordi"] = 0.4
        self.assertIsNone(self._t(campo((-20, 0, 2, 3)), **k)["arrivo"])


class ImmagineTest(unittest.TestCase):
    def apri(self, png):
        from PIL import Image
        im = Image.open(io.BytesIO(png))
        self.assertEqual(im.format, "PNG")
        return im.convert("RGB")

    def test_scansione_vera(self):
        ctx, when = ctx_from_fixture()
        dati, png = mw.prepara(ctx, when, [(41.10, 17.30, 3.0), (43.0, 12.0, 5.0)])
        self.assertEqual(dati["img"], "202610302150.png")     # ora UTC
        self.assertEqual(dati["scan"], when)
        self.assertIn("1 lampo", dati["riga"])                # quello fuori dal riquadro non conta
        self.assertLess(len(png), 120_000)
        larghezza, altezza = self.apri(png).size
        self.assertGreater(larghezza, 850)
        self.assertAlmostEqual(larghezza / altezza, mw.LARGHEZZA / mw.ALTEZZA, delta=0.01)

    def test_senza_pioggia_sempre_la_stessa(self):
        _, _, r, c, geo = fixture()
        nomi = set()
        for when in (1_793_397_000_000, 1_793_397_600_000):
            ctx = ar.RadarContext(None, {when: b""})
            ctx.crops = {when: (np.zeros((241, 241)), r, c, geo)}
            dati, png = mw.prepara(ctx, when, None)
            self.assertEqual(dati["img"], mw.VUOTA)
            nomi.add(png)
        self.assertEqual(len(nomi), 1)
        dati, _ = mw.prepara(ctx, when, [(41.0, 17.0, 3.0)])  # con un lampo c'è qualcosa da mostrare
        self.assertNotEqual(dati["img"], mw.VUOTA)

    def test_scansione_non_leggibile(self):
        ctx = ar.RadarContext(None, {})
        self.assertIn("non leggibile", mw.aggiorna(ctx, 1_793_397_000_000, None, "t"))


class FintoGitHub:
    """Le cinque chiamate usate da salva(), con il ramo in memoria."""

    def __init__(self, file=None, guasto=None):
        self.file, self.guasto, self.chiamate, self.blob, self.padri = file, guasto, [], {}, None

    def __call__(self, metodo, url, json=None, headers=None, timeout=None):
        passo = url.split("/git/")[1]
        self.chiamate.append((metodo, passo))
        r = requests.Response()
        r.status_code, corpo = 200, {}
        if self.guasto == passo.split("/")[0]:
            r.status_code = 500
        elif metodo == "GET":
            if self.file is None:
                r.status_code = 404
            else:
                corpo = {"tree": [{"path": n, "type": "blob", "sha": s} for n, s in self.file.items()]}
        elif passo == "blobs":
            sha = f"b{len(base64.b64decode(json['content']))}"
            corpo = {"sha": sha}
        elif passo == "trees":
            self.albero = json["tree"]
            corpo = {"sha": "albero"}
        elif passo == "commits":
            self.padri = json["parents"]
            corpo = {"sha": "commit"}
        elif metodo == "PATCH":
            if self.file is None:
                r.status_code = 422
            self.forzato = json["force"]
        r._content = __import__("json").dumps(corpo).encode()
        return r


class SalvataggioTest(unittest.TestCase):
    def salva(self, github, img="202701021230.png"):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "a/b"}), \
                mock.patch.object(mw.requests, "request", github):
            mw.salva("t", {"v": 1, "img": img}, b"12345")
        return [v["path"] for v in github.albero]

    def test_primo_salvataggio_crea_il_ramo(self):
        g = FintoGitHub()
        self.assertEqual(self.salva(g), ["202701021230.png", "radar.json"])
        self.assertEqual(g.chiamate[-1], ("POST", "refs"))
        self.assertEqual(g.padri, [])

    def test_restano_le_ultime_immagini_e_nessuna_storia(self):
        g = FintoGitHub({"202701021200.png": "x0", "202701021210.png": "x1", "202701021220.png": "x2",
                         mw.VUOTA: "v", "radar.json": "j", "altro.txt": "z"})
        self.assertEqual(self.salva(g), ["202701021210.png", "202701021220.png", "202701021230.png",
                                         mw.VUOTA, "radar.json"])
        self.assertEqual(g.padri, [])
        self.assertTrue(g.forzato)
        self.assertEqual(g.chiamate[-1], ("PATCH", f"refs/heads/{mw.RAMO}"))
        self.assertEqual(json.loads(g.albero[-1]["content"])["img"], "202701021230.png")

    def test_errori_mai_sollevati(self):
        ctx, when = ctx_from_fixture()
        for guasto in ("trees", "blobs", "commits", "refs"):
            with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "a/b"}), \
                    mock.patch.object(mw.requests, "request", FintoGitHub({}, guasto)):
                self.assertEqual(mw.aggiorna(ctx, when, None, "segreto"),
                                 "Mappa del widget non aggiornata: HTTPError HTTP 500")

    def test_simulazione_non_scrive(self):
        ctx, when = ctx_from_fixture()
        att = mock.Mock(disponibile=False)
        with mock.patch.object(mw.requests, "request", side_effect=AssertionError), \
                mock.patch("builtins.print") as stampa:
            ar.update_widget_map(argparse.Namespace(dry_run=True), ctx, when, att)
        self.assertIn("SOLO SIMULAZIONE", stampa.call_args[0][0])

    def test_giro_non_disturbato_da_un_guasto_del_modulo(self):
        with mock.patch.object(mw, "aggiorna", side_effect=MemoryError):
            ar.update_widget_map(argparse.Namespace(dry_run=False), None, 0, mock.Mock(disponibile=False))


if __name__ == "__main__":
    unittest.main()
