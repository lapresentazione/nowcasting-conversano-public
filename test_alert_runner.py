import unittest

import csv
import io
from datetime import datetime, timezone

from alert_runner import (decide, DEFAULT, STALE_MS, append_csv, build_rows,
                          LOG_FIELDS, log_path, plan_new_times, process_scans,
                          last_processed_in_log, PartialFailure, late_note)
from nowcasting import STEP


def state():
    return dict(DEFAULT)


class RadarStateTest(unittest.TestCase):
    def test_first_alert(self):
        st, alert, save = decide(state(), 1, 300000)
        self.assertTrue(alert)
        self.assertTrue(save)
        self.assertTrue(st["active"])
        self.assertEqual(st["level"], 1)

    def test_duplicate_suppressed(self):
        active, _, _ = decide(state(), 1, 300000)
        same, alert, save = decide(active, 1, 600000)
        self.assertFalse(alert)
        self.assertTrue(save)
        self.assertEqual(same["last_scan"], 600000)
        self.assertEqual(same["level"], 1)

    def test_stronger_event_alert(self):
        active, _, _ = decide(state(), 1, 300000)
        stronger, alert, save = decide(active, 2, 600000)
        self.assertTrue(alert)
        self.assertTrue(save)
        self.assertEqual(stronger["level"], 2)

    def test_clear_after_four_distinct_scans(self):
        # v5.1: l'episodio si chiude dopo QUIET_SCANS (4) scansioni distinte sotto soglia
        active, _, _ = decide(state(), 1, 300000)
        first_clear, alert, save = decide(active, 0, 600000)
        self.assertFalse(alert)
        self.assertTrue(save)
        self.assertTrue(first_clear["active"])
        same, alert, save = decide(first_clear, 0, 600000)
        self.assertFalse(save)
        self.assertEqual(same["quiet"], 1)
        s = first_clear
        for k, t in enumerate((900000, 1200000), start=2):
            s, alert, _ = decide(s, 0, t)
            self.assertTrue(s["active"], f"ancora attivo dopo {k} scansioni")
            self.assertFalse(alert)
        s, alert, _ = decide(s, 0, 1500000)
        self.assertFalse(s["active"])
        new_episode, alert, save = decide(s, 1, 1800000)
        self.assertTrue(alert)

    def test_reopening_within_20_minutes_is_same_episode(self):
        active, _, _ = decide(state(), 1, 300000)
        s = active
        for t in (600000, 900000, 1200000):
            s, _, _ = decide(s, 0, t)
        again, alert, _ = decide(s, 1, 1500000)
        self.assertFalse(alert)
        self.assertTrue(again["active"])

    def test_brief_clear_not_new_episode(self):
        active, _, _ = decide(state(), 1, 300000)
        one_clear, _, _ = decide(active, 0, 600000)
        wet_again, alert, save = decide(one_clear, 1, 900000)
        self.assertFalse(alert)
        self.assertTrue(save)
        self.assertEqual(wet_again["quiet"], 0)

    def test_no_writes_when_dry(self):
        s, alert, save = decide(state(), 0, 300000)
        self.assertFalse(alert)
        self.assertFalse(save)
        self.assertEqual(s, DEFAULT)

    def test_same_frame_twice_cannot_raise_new_event(self):
        active, _, _ = decide(state(), 1, 300000)
        again, alert, save = decide(active, 2, 300000)
        self.assertFalse(alert)
        self.assertFalse(save)
        self.assertEqual(again, active)

    def test_continuous_rain_is_not_notified_again(self):
        active, _, _ = decide(state(), 1, 300000)
        for timestamp in (600000, 900000, 1200000, 1500000):
            active, alert, save = decide(active, 1, timestamp)
            self.assertFalse(alert)
            self.assertTrue(save)
        self.assertEqual(active["last_scan"], 1500000)
        self.assertEqual(active["last_alert_scan"], 300000)

    def test_stale_episode_allows_new_alert(self):
        active, _, _ = decide(state(), 1, 300000)
        later = 300000 + STALE_MS + 300000
        st, alert, save = decide(active, 1, later)
        self.assertTrue(alert)
        self.assertTrue(save)
        self.assertEqual(st["last_alert_scan"], later)

    def test_stale_episode_closed_when_dry(self):
        active, _, _ = decide(state(), 2, 300000)
        later = 300000 + STALE_MS + 300000
        st, alert, save = decide(active, 0, later)
        self.assertFalse(alert)
        self.assertTrue(save)
        self.assertFalse(st["active"])
        self.assertEqual(st["level"], 0)
        self.assertEqual(st["last_alert_scan"], 300000)

    def test_not_stale_within_limit(self):
        active, _, _ = decide(state(), 1, 300000)
        st, alert, _ = decide(active, 1, 300000 + STALE_MS)
        self.assertFalse(alert)
        self.assertTrue(st["active"])


def fake_obs(when, point=0.0):
    stats = {r: {"coverage": 1.0, "max_mm_h": 0.0, "cells_ge_1": 0,
                 "cells_ge_5": 0, "cells_ge_10": 0} for r in ("5", "10", "20", "40")}
    return {"when": when, "point": point, "stats": stats}


class RegistroTest(unittest.TestCase):
    RUN = datetime(2026, 10, 16, 9, 19, tzinfo=timezone.utc)

    def test_header_once_and_rows(self):
        base = {"run_utc": "2026-10-16T09:19:00Z", "esito": "ok", "livello": 0}
        t0 = int(self.RUN.timestamp() * 1000) - 15 * 60_000
        rows = build_rows(base, [fake_obs(t0 - 300000), fake_obs(t0, None)], self.RUN)
        text = append_csv("", rows)
        text = append_csv(text, rows)
        data = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(len(data), 4)
        self.assertEqual(text.count("run_utc,"), 1)
        self.assertEqual(data[1]["ruolo_scansione"], "ultima")
        self.assertEqual(data[1]["punto_mm_h"], "")
        self.assertEqual(data[1]["ritardo_scan_min"], "15.0")
        self.assertEqual(list(data[0].keys()), LOG_FIELDS)

    def test_error_row_without_scans(self):
        rows = build_rows({"esito": "errore_radar", "dettaglio": "ValueError"}, [], self.RUN)
        data = list(csv.DictReader(io.StringIO(append_csv("", rows))))
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["esito"], "errore_radar")

    def test_daily_path(self):
        self.assertEqual(log_path(self.RUN), "registro/2026/2026-10-16.csv")


def wet_obs(when, ge1_5=0, ge5_10=0, ge10_10=0, point=0.5):
    o = fake_obs(when, point)
    o["stats"]["5"]["cells_ge_1"] = ge1_5
    o["stats"]["5"]["max_mm_h"] = 2.0 if ge1_5 else 0.0
    o["stats"]["10"]["cells_ge_5"] = ge5_10
    o["stats"]["10"]["cells_ge_10"] = ge10_10
    o["stats"]["10"]["max_mm_h"] = 12.0 if ge10_10 else 0.0
    return o


T0 = int(datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)


def run_dt_after(when, minutes=10):
    return datetime.fromtimestamp((when + minutes * 60_000) / 1000, timezone.utc)


class PlanTest(unittest.TestCase):
    def test_nothing_new(self):
        self.assertEqual(plan_new_times(T0, T0), [])

    def test_two_new_in_order(self):
        self.assertEqual(plan_new_times(T0, T0 - 2 * STEP), [T0 - STEP, T0])

    def test_catch_up_is_capped_to_most_recent(self):
        times = plan_new_times(T0, 0, max_new=12)
        self.assertEqual(len(times), 12)
        self.assertEqual(times[-1], T0)
        self.assertEqual(times[0], T0 - 11 * STEP)

    def test_stale_limit_is_120_minutes(self):
        self.assertEqual(STALE_MS, 120 * 60_000)


class ProcessTest(unittest.TestCase):
    BASE = {"run_utc": "x", "dettaglio": "evento=workflow_dispatch"}

    def obs(self, levels):
        """levels: lista di (ora, osservazione) -> dict."""
        return dict(levels)

    def test_catch_up_alerts_l1_then_l2_in_order(self):
        times = [T0 + k * STEP for k in range(1, 5)]
        o = {T0: wet_obs(T0, ge1_5=3),
             times[0]: wet_obs(times[0], ge1_5=3),            # L1
             times[1]: wet_obs(times[1], ge1_5=3, ge5_10=4, ge10_10=1),
             times[2]: wet_obs(times[2], ge1_5=3, ge5_10=4, ge10_10=1),  # L2
             times[3]: wet_obs(times[3], ge1_5=3, ge5_10=4, ge10_10=1)}
        sent = []
        st, save, rows = process_scans(dict(DEFAULT), o, times,
                                       run_dt_after(times[-1]), self.BASE, lambda t, w: sent.append(t))
        self.assertEqual(len(sent), 2)
        self.assertTrue(save)
        self.assertEqual(st["level"], 2)
        self.assertEqual(st["last_alert_scan"], times[2])
        self.assertEqual(st["last_scan"], times[3])
        self.assertEqual([r["notifica_inviata"] for r in rows], [1, 0, 1, 0])
        self.assertEqual([r["ruolo_scansione"] for r in rows],
                         ["intermedia"] * 3 + ["ultima"])

    def test_dry_scans_change_nothing(self):
        times = [T0 + STEP, T0 + 2 * STEP]
        o = {t: fake_obs(t) for t in [T0] + times}
        sent = []
        st, save, rows = process_scans(dict(DEFAULT), o, times,
                                       run_dt_after(times[-1]), self.BASE, lambda t, w: sent.append(t))
        self.assertEqual(sent, [])
        self.assertFalse(save)
        self.assertEqual(st, DEFAULT)
        self.assertTrue(all(r["esito"] == "ok" for r in rows))

    def test_missing_scan_breaks_only_its_pairs(self):
        times = [T0 + k * STEP for k in range(1, 4)]
        o = {T0: wet_obs(T0, ge1_5=3), times[0]: None,
             times[1]: wet_obs(times[1], ge1_5=3), times[2]: wet_obs(times[2], ge1_5=3)}
        sent = []
        st, save, rows = process_scans(dict(DEFAULT), o, times,
                                       run_dt_after(times[-1]), self.BASE, lambda t, w: sent.append(t))
        self.assertEqual([r["esito"] for r in rows],
                         ["dati_insufficienti", "dati_insufficienti", "ok"])
        self.assertEqual(rows[0]["motivo"], "scansione mancante")
        self.assertEqual(rows[0]["punto_mm_h"] if "punto_mm_h" in rows[0] else "", "")
        self.assertEqual(len(sent), 1)
        self.assertEqual(st["last_alert_scan"], times[2])

    def test_continuing_episode_not_renotified_across_runs(self):
        # Prima esecuzione: avviso L1.
        t1 = [T0 + STEP]
        o1 = {T0: wet_obs(T0, ge1_5=3), t1[0]: wet_obs(t1[0], ge1_5=3)}
        sent = []
        st, _, _ = process_scans(dict(DEFAULT), o1, t1, run_dt_after(t1[0]),
                                 self.BASE, lambda t, w: sent.append(t))
        # Seconda esecuzione, 25 minuti dopo, con pioggia continua: nessun nuovo avviso.
        t2 = [T0 + k * STEP for k in range(2, 7)]
        o2 = {t: wet_obs(t, ge1_5=3) for t in [t1[0]] + t2}
        st, save, rows = process_scans(st, o2, t2, run_dt_after(t2[-1]),
                                       self.BASE, lambda t, w: sent.append(t))
        self.assertEqual(len(sent), 1)
        self.assertTrue(save)
        self.assertEqual(st["last_scan"], t2[-1])

    def test_telegram_failure_keeps_earlier_alert(self):
        times = [T0 + k * STEP for k in range(1, 4)]
        o = {T0: wet_obs(T0, ge1_5=3),
             times[0]: wet_obs(times[0], ge1_5=3),
             times[1]: wet_obs(times[1], ge1_5=3, ge5_10=4, ge10_10=1),
             times[2]: wet_obs(times[2], ge1_5=3, ge5_10=4, ge10_10=1)}
        calls = []

        def flaky(text, when=None):
            calls.append(text)
            if len(calls) == 2:
                raise RuntimeError("rete")
        with self.assertRaises(PartialFailure) as ctx:
            process_scans(dict(DEFAULT), o, times, run_dt_after(times[-1]),
                          self.BASE, flaky)
        f = ctx.exception
        self.assertTrue(f.save)
        self.assertEqual(f.state["level"], 1)              # L1 già inviato e consolidato
        self.assertEqual(f.state["last_alert_scan"], times[0])
        self.assertEqual(f.rows[-1]["esito"], "errore_telegram")

    def test_late_note(self):
        dt = run_dt_after(T0, 35)
        self.assertIn("35 min dopo", late_note("x", T0, dt))
        self.assertEqual(late_note("x", T0, run_dt_after(T0, 12)), "x")


class LogReadTest(unittest.TestCase):
    def test_last_processed_old_and_new_formats(self):
        rows = [
            {"esito": "ok", "ruolo_scansione": "precedente", "scan_utc": "2026-10-30T12:20:00Z"},
            {"esito": "ok", "ruolo_scansione": "ultima", "scan_utc": "2026-10-30T12:15:00Z"},
            {"esito": "dati_insufficienti", "ruolo_scansione": "intermedia",
             "scan_utc": "2026-10-30T12:10:00Z"},
            {"esito": "nessuna_novita", "ruolo_scansione": "gia_elaborata",
             "scan_utc": "2026-10-30T12:30:00Z"},
            {"esito": "errore_radar", "ruolo_scansione": "", "scan_utc": ""},
        ]
        text = append_csv("", rows)
        expected = int(datetime(2026, 10, 30, 12, 15, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(last_processed_in_log(text), expected)

    def test_empty_log(self):
        self.assertEqual(last_processed_in_log(""), 0)

    def test_real_log_file_if_present(self):
        import os
        path = "registro/2026/2026-10-30.csv"
        if not os.path.exists(path):
            self.skipTest("registro reale non presente")
        with open(path, encoding="utf-8") as fh:
            self.assertGreater(last_processed_in_log(fh.read()), 0)


class RiservaMappaTest(unittest.TestCase):
    """v5.9: riserva in prova dalle immagini della mappa ufficiale."""

    ORA = 1_798_466_700_000   # 28/12/2026 14:05 UTC

    def setUp(self):
        import riserva_mappa
        self.rm = riserva_mappa
        self.vera = riserva_mappa.requests.Session
        self.chieste = []

    def tearDown(self):
        self.rm.requests.Session = self.vera

    def deposito(self, rosso, alfa=255, codice=lambda url: 200, verde=0):
        """Sessione finta: immagini uniformi, con rosso(url) come valore."""
        import numpy as np
        from PIL import Image
        prova = self

        class S:
            def __init__(self):
                self.headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get(self, url, **k):
                prova.chieste.append(url)
                im = np.zeros((256, 256, 4), dtype="uint8")
                im[..., 0], im[..., 1], im[..., 3] = rosso(url), verde, alfa
                buf = io.BytesIO()
                Image.fromarray(im, "RGBA").save(buf, "WEBP", lossless=True, exact=True)
                return type("R", (), {"status_code": codice(url), "content": buf.getvalue()})()
        self.rm.requests.Session = S

    def leggi(self, fatte_fino=0):
        oss, nuove, ultima = self.rm.leggi_recenti(fatte_fino, self.ORA + 9 * 60_000)
        return oss, nuove, [self.rm.riassunto(oss[t - STEP], oss[t]) for t in reversed(nuove) if oss[t]]

    def test_asciutto_e_indirizzi(self):
        self.deposito(lambda url: 0)
        oss, nuove, note = self.leggi()
        self.assertEqual(nuove, [self.ORA - k * STEP for k in (3, 2, 1, 0)])
        self.assertEqual(note[0], "15:05 L0 punto=0.0 5km=0.0 10km=0.0 40km=0.0")
        self.assertTrue(self.chieste[0].endswith("/SRI/2026/12/28/1405/7/69/47/sri.webp"), self.chieste[0])
        self.assertLessEqual(len(self.chieste), 20)

    def test_solo_scansioni_nuove(self):
        self.deposito(lambda url: 0)
        self.assertEqual(self.leggi(self.ORA - STEP)[1], [self.ORA])
        self.assertEqual(self.leggi(self.ORA)[1], [])

    def test_livelli(self):
        self.deposito(lambda url: 5)       # 1,96 mm/h ovunque
        self.assertTrue(self.leggi()[2][0].startswith("15:05 L1 punto=2.0"))
        self.deposito(lambda url: 51)      # 20 mm/h ovunque
        self.assertTrue(self.leggi()[2][0].startswith("15:05 L2 punto=20.0"))
        self.deposito(lambda url: 51 if "/1405/" in url else 0)   # una sola scansione non basta
        self.assertTrue(self.leggi()[2][0].startswith("15:05 L0 punto=20.0"))

    def test_senza_dato(self):
        self.deposito(lambda url: 0, alfa=0)
        self.assertTrue(self.leggi()[2][0].startswith("15:05 L? punto=nd 5km=nd"))

    def test_immagini_mancanti(self):
        self.deposito(lambda url: 0, codice=lambda url: 403 if "/1405/" in url else 200)
        self.assertTrue(self.leggi()[2][0].startswith("15:00 L0"))
        self.deposito(lambda url: 0, codice=lambda url: 403 if "/1400/" in url else 200)
        oss, nuove, note = self.leggi()
        self.assertIsNone(oss[self.ORA - STEP])
        self.assertTrue(note[0].startswith("15:05 L?"))

    def test_deposito_fermo_o_cambiato(self):
        from nowcasting import ErroreRadar
        self.deposito(lambda url: 0, codice=lambda url: 403)
        with self.assertRaisesRegex(ErroreRadar, "^immagine non disponibile .HTTP 403.$"):
            self.leggi()
        self.deposito(lambda url: 9, verde=9)
        with self.assertRaisesRegex(ErroreRadar, "colori inattesi"):
            self.leggi()


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------- moto, avvicinamento, mappa
import numpy as np
import movimento as mv
from alert_runner import (approach_allowed, evaluate_approach, make_sender,
                          RadarContext, APPROACH_COOLDOWN_MS, APPROACH_EXPIRY_MIN,
                          APPROACH_EXPIRY_MIN_MMH)

FIXTURE = "test_sri_2026-10-30_2220-2250.npz"  # scansioni reali 22:20-22:50 del 30/10/2026


def fixture():
    z = np.load(FIXTURE)
    campi = [a.astype(float) for a in z["campi"]]
    from rasterio.crs import CRS
    from affine import Affine
    geo = (CRS.from_wkt(str(z["crs_wkt"])), Affine(*z["transform"]), int(z["r0"]), int(z["c0"]))
    return campi, [int(t) for t in z["tempi"]], int(z["r_st"]), int(z["c_st"]), geo


def ctx_from_fixture(upto=None):
    campi, tempi, r, c, geo = fixture()
    n = len(campi) if upto is None else upto
    ctx = RadarContext(None, {t: b"" for t in tempi[:n]})
    ctx.crops = {t: (a, r, c, geo) for t, a in zip(tempi[:n], campi[:n])}
    return ctx, tempi[n - 1]


class MotoTest(unittest.TestCase):
    def test_synthetic_shift(self):
        from scipy import ndimage
        rng = np.random.default_rng(1)
        base = ndimage.gaussian_filter(rng.random((241, 241)), 6)
        base = np.where(base > np.quantile(base, .8), (base - base.min()) * 80, 0)
        moved = np.roll(np.roll(base, 3, axis=1), -2, axis=0)   # 3 km a est, 2 a nord
        dx, dy = mv.spostamento(base, moved)
        self.assertAlmostEqual(dx, 3, delta=0.2)
        self.assertAlmostEqual(dy, 2, delta=0.2)

    def test_no_rain_no_motion(self):
        z = np.zeros((241, 241))
        self.assertIsNone(mv.stima_moto([z] * 7))

    def test_real_motion_30_oct(self):
        campi, _, _, _, _ = fixture()
        m = mv.stima_moto(campi)
        self.assertEqual(len(m["vettori_kmh"]), 5)
        self.assertAlmostEqual(m["est_kmh"], -10.8, delta=1.5)    # verso ovest
        self.assertAlmostEqual(m["nord_kmh"], -1.4, delta=1.5)
        self.assertLess(m["dispersione_kmh"], 6)
        self.assertEqual(mv.punto_cardinale(m["provenienza_gradi"]), "est")

    def test_missing_frames_tolerated(self):
        campi, _, _, _, _ = fixture()
        campi[3] = None
        m = mv.stima_moto(campi)
        self.assertEqual(len(m["vettori_kmh"]), 3)

    def test_real_cell_ne_not_concordant_at_2250(self):
        campi, _, r, c, _ = fixture()
        m = mv.stima_moto(campi)
        cl = mv.celle(campi[-1], r, c, m)
        ne = cl[0]
        self.assertEqual(mv.punto_cardinale(ne["direzione_gradi"]), "nord-est")
        self.assertTrue(40 <= ne["arrivo_min"] <= 90)     # 22:50: arrivo stimato ~61 min
        self.assertLess(ne["quota_concordi"], 2 / 3)      # solo 3 vettori su 5 concordi
        self.assertIsNone(mv.cella_in_avvicinamento(cl))  # quindi nessun avviso

    def test_eta_is_entry_into_5_km_circle(self):
        # cella puntiforme 20 km a est che va verso ovest a 30 km/h sulla stazione:
        # entra nel cerchio di 5 km dopo 15 km, cioè 30 minuti
        est = np.array([20.0]); nord = np.array([0.0])
        self.assertAlmostEqual(mv._arrivo(est, nord, 20.0, -30.0, 0.0), 30.0, places=6)

    def test_approach_rule_thresholds(self):
        base = {"arrivo_min": 30.0, "arrivo_range_min": (25, 40), "quota_concordi": 0.8}
        self.assertIsNotNone(mv.cella_in_avvicinamento([base]))
        self.assertIsNone(mv.cella_in_avvicinamento([dict(base, arrivo_min=61.0)]))
        self.assertIsNone(mv.cella_in_avvicinamento([dict(base, arrivo_min=3.0)]))
        self.assertIsNone(mv.cella_in_avvicinamento([dict(base, quota_concordi=0.6)]))


class AvvicinamentoTest(unittest.TestCase):
    def test_allowed_rules(self):
        s = dict(DEFAULT)
        self.assertTrue(approach_allowed(s, T0))
        self.assertFalse(approach_allowed(dict(s, active=True), T0))
        s2 = dict(s, approach_scan=T0)
        self.assertFalse(approach_allowed(s2, T0 + 60 * 60_000))
        self.assertTrue(approach_allowed(s2, T0 + APPROACH_COOLDOWN_MS + STEP))
        self.assertTrue(approach_allowed(dict(s2, last_alert_scan=T0 + STEP), T0 + 2 * STEP))

    def test_avviso_scaduto_v54(self):
        """Pausa chiusa prima se l'avviso precedente è scaduto e la nuova cella è >= 2 mm/h."""
        MIN = 60_000
        s = dict(DEFAULT, approach_scan=T0, approach_eta_min=56.0)  # caso reale 23/11 09:45
        forte, debole = {"max_mm_h": 5.2}, {"max_mm_h": 1.0}
        # 23/11 11:35: 110 minuti dopo, arrivo stimato + 45 = 101 minuti -> ammesso
        self.assertTrue(approach_allowed(s, T0 + 110 * MIN, forte))
        self.assertFalse(approach_allowed(s, T0 + 110 * MIN, debole))
        # prima della scadenza: ancora in pausa, anche con cella forte
        self.assertFalse(approach_allowed(s, T0 + 100 * MIN, forte))
        # senza la cella (chiamata vecchio stile) vale la sola pausa
        self.assertFalse(approach_allowed(s, T0 + 110 * MIN))
        # stato senza approach_eta_min (salvato prima della v5.4): sola pausa di 120 minuti
        vecchio = dict(DEFAULT, approach_scan=T0)
        self.assertFalse(approach_allowed(vecchio, T0 + 110 * MIN, forte))
        self.assertTrue(approach_allowed(vecchio, T0 + APPROACH_COOLDOWN_MS + STEP, debole))
        # mai durante un episodio attivo
        self.assertFalse(approach_allowed(dict(s, active=True), T0 + 110 * MIN, forte))
        # soglia esatta: 2 mm/h ammesso, scadenza esatta non ammessa (serve "più di")
        self.assertTrue(approach_allowed(s, T0 + 110 * MIN, {"max_mm_h": APPROACH_EXPIRY_MIN_MMH}))
        self.assertFalse(approach_allowed(s, T0 + (56 + APPROACH_EXPIRY_MIN) * MIN, forte))

    def test_arrival_line_dall_invio(self):
        """v5.4: ora d'arrivo e minuti contati dall'invio, non dalla scansione."""
        from alert_runner import arrival_line
        from datetime import datetime as _dt, timezone as _tz
        scan = int(_dt(2026, 11, 23, 10, 35, tzinfo=_tz.utc).timestamp() * 1000)   # 11:35 italiane
        invio = _dt(2026, 11, 23, 10, 46, tzinfo=_tz.utc)                          # 11 minuti dopo
        self.assertEqual(arrival_line(16.0, scan, invio), ("11:51", "⏱️ Fra circa 5 min, margine ±10 min"))
        ora, tardi = arrival_line(8.0, scan, invio)   # 11:43, già passata all'invio
        self.assertEqual(ora, "11:43")
        self.assertIn("può essere già arrivata", tardi)

    def test_caso_reale_19_11(self):
        """19/11: avviso alle 17:45 con arrivo stimato 41 min; cella delle 19:15 (3,0 mm/h)."""
        MIN = 60_000
        s = dict(DEFAULT, approach_scan=T0, approach_eta_min=41.0)
        self.assertFalse(approach_allowed(s, T0 + 80 * MIN, {"max_mm_h": 6.2}))   # 19:05: 80 <= 86
        self.assertTrue(approach_allowed(s, T0 + 90 * MIN, {"max_mm_h": 3.0}))    # 19:15
        self.assertFalse(approach_allowed(s, T0 + 100 * MIN, {"max_mm_h": 0.6}))  # 19:25, debole

    def test_evaluate_sends_once(self):
        ctx, latest = ctx_from_fixture()
        sent = []
        cella = {"arrivo_min": 30.0, "arrivo_range_min": (25.0, 40.0), "quota_concordi": 0.8,
                 "dist_km": 9.0, "direzione_gradi": 45.0, "max_mm_h": 3.2, "area_km2": 20,
                 "punto_km": (6.0, 6.0)}
        orig = mv.cella_in_avvicinamento
        mv.cella_in_avvicinamento = lambda cl: cella
        try:
            st, save, info = evaluate_approach(ctx, dict(DEFAULT), latest, run_dt_after(latest),
                                               lambda t, w: sent.append(t))
            self.assertTrue(save)
            self.assertEqual(st["approach_scan"], latest)
            self.assertEqual(st["approach_eta_min"], 30.0)
            self.assertIn("avviso_avvicinamento=1", info)
            self.assertTrue(sent[0].startswith("🟡 <b>PIOGGIA IN ARRIVO verso le "))
            self.assertIn("🌧️ Cella a 9 km a nord-est, massimo 3,2 mm/h", sent[0])
            self.assertIn("margine ±10 min", sent[0])
            self.assertNotIn("intervallo", sent[0])
            st2, save2, info2 = evaluate_approach(ctx, st, latest, run_dt_after(latest),
                                                  lambda t, w: sent.append(t))
            self.assertFalse(save2)
            self.assertEqual(len(sent), 1)
            self.assertIn("avviso_avvicinamento=0", info2)
        finally:
            mv.cella_in_avvicinamento = orig

    def test_no_approach_when_rain_already_within_5_km(self):
        ctx, latest = ctx_from_fixture()
        sent = []
        cella = {"arrivo_min": 30.0, "arrivo_range_min": (25.0, 40.0), "quota_concordi": 0.8,
                 "dist_km": 9.0, "direzione_gradi": 45.0, "max_mm_h": 3.2, "area_km2": 20,
                 "punto_km": (6.0, 6.0)}
        vicina = dict(cella, dist_km=3.0, arrivo_min=0.0)
        orig_c, orig_s = mv.cella_in_avvicinamento, mv.celle
        mv.cella_in_avvicinamento = lambda cl: cella
        mv.celle = lambda *a, **k: [vicina, cella]
        try:
            st, save, info = evaluate_approach(ctx, dict(DEFAULT), latest, run_dt_after(latest),
                                               lambda t, w: sent.append(t))
            self.assertEqual(sent, [])
            self.assertFalse(save)
            self.assertIn("avviso_avvicinamento=0 (pioggia già entro 5 km)", info)
            self.assertIn("avvicinamento=30 min", info)  # la cella resta nel registro
        finally:
            mv.cella_in_avvicinamento, mv.celle = orig_c, orig_s

    def test_real_case_no_approach_at_2250(self):
        ctx, latest = ctx_from_fixture()
        sent = []
        st, save, info = evaluate_approach(ctx, dict(DEFAULT), latest, run_dt_after(latest),
                                           lambda t, w: sent.append(t))
        self.assertEqual(sent, [])
        self.assertFalse(save)
        self.assertIn("in moto da est", info)


class MappaInvioTest(unittest.TestCase):
    def test_map_png_real(self):
        ctx, latest = ctx_from_fixture()
        png, moto = ctx.map_png(latest, "Prova")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIsNotNone(moto)

    def test_sender_photo_with_motion(self):
        ctx, latest = ctx_from_fixture()
        photos, texts = [], []
        send = make_sender(ctx, texts.append, lambda png, t: photos.append(t), log=lambda m: None)
        send("Titolo\nsottotitolo\n\n🌧️ dati\n\npiede", latest)
        self.assertEqual(texts, [])
        self.assertIn("🌧️ dati\n🧭 Pioggia in moto da est", photos[0])

    def test_sender_falls_back_to_text(self):
        ctx, latest = ctx_from_fixture()
        texts = []

        def broken(png, text):
            raise RuntimeError("rete")
        send = make_sender(ctx, texts.append, broken, log=lambda m: None)
        send("Radar Conversano: pioggia entro 5 km\nScansione: x", latest)
        self.assertEqual(len(texts), 1)

    def test_sender_without_scan_sends_text(self):
        ctx = RadarContext(None, {})
        texts = []
        send = make_sender(ctx, texts.append, lambda p, t: None, log=lambda m: None)
        send("testo", T0)
        self.assertEqual(texts, ["testo"])


class SalvataggioStatoTest(unittest.TestCase):
    """v5.1 (09/11/2026): codice HTTP nel registro e un secondo tentativo."""

    class Resp:
        def __init__(self, code, sha=None):
            self.status_code = code
            self._sha = sha

        def json(self):
            return {"sha": self._sha}

    def run_with(self, risposte):
        import alert_runner as ar
        chiamate = []

        def finto(method, path, token, body=None):
            chiamate.append((method, (body or {}).get("sha")))
            r = risposte.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        orig = ar.github_request
        ar.github_request = finto
        try:
            return ar.persist_state("t", {"a": 1}, "sha0", wait_s=0), chiamate
        finally:
            ar.github_request = orig

    def test_primo_tentativo_riuscito(self):
        nota, chiamate = self.run_with([self.Resp(200)])
        self.assertIsNone(nota)
        self.assertEqual(chiamate, [("PUT", "sha0")])

    def test_conflitto_poi_riuscito_con_sha_riletto(self):
        nota, chiamate = self.run_with([self.Resp(409), self.Resp(200, "sha1"), self.Resp(200)])
        self.assertEqual(nota, "salvataggio_ritentato=HTTP 409")
        self.assertEqual(chiamate, [("PUT", "sha0"), ("GET", None), ("PUT", "sha1")])

    def test_errore_di_rete_poi_riuscito(self):
        import requests
        nota, _ = self.run_with([requests.ConnectionError("x"), self.Resp(200, "sha0"), self.Resp(201)])
        self.assertEqual(nota, "salvataggio_ritentato=ConnectionError")

    def test_credenziali_non_riprova(self):
        import alert_runner as ar
        with self.assertRaises(ar.StateSaveError) as ctx:
            self.run_with([self.Resp(401)])
        self.assertEqual(str(ctx.exception), "HTTP 401")
        self.assertEqual(ar.describe_error(ctx.exception), "StateSaveError HTTP 401")

    def test_due_fallimenti(self):
        import alert_runner as ar
        with self.assertRaises(ar.StateSaveError) as ctx:
            self.run_with([self.Resp(502), self.Resp(200, "sha1"), self.Resp(503)])
        self.assertEqual(str(ctx.exception), "HTTP 502, poi HTTP 503")

    def test_descrizione_errore_http(self):
        import alert_runner as ar
        import requests
        e = requests.HTTPError("https://segreto")
        e.response = self.Resp(409)
        self.assertEqual(ar.describe_error(e), "HTTPError HTTP 409")
        self.assertEqual(ar.describe_error(ValueError("x")), "ValueError")


class ImpaginazioneTest(unittest.TestCase):
    """v5.5 (07/12/2026): messaggi a sezioni, simboli colorati, HTML di Telegram."""

    OBS = {"when": 1793487300000, "stats": {"5": {"max_mm_h": 3.21}, "10": {"max_mm_h": 24.6}}, "point": None}

    def html_valido(self, testo):
        from html.parser import HTMLParser
        aperti = []

        class P(HTMLParser):
            def handle_starttag(self, tag, attrs):
                aperti.append(tag)

            def handle_endtag(self, tag):
                assert aperti and aperti.pop() == tag, tag
        P().feed(testo)
        self.assertEqual(aperti, [])
        for tag in __import__("re").findall(r"</?([a-z]+)", testo):
            self.assertIn(tag, ("b", "i", "a"))   # solo tag ammessi da Telegram

    def test_livelli_e_sezioni(self):
        from nowcasting import message
        l1, l2 = message(self.OBS, 1, "pioggia entro 5 km"), message(self.OBS, 2, "precipitazioni intense entro 10 km")
        self.assertTrue(l1.startswith("🟠 <b>PIOGGIA ENTRO 5 KM</b>"))
        self.assertTrue(l2.startswith("🔴 <b>PRECIPITAZIONI INTENSE ENTRO 10 KM</b>"))
        self.assertIn("🌧️ Massimo entro 10 km: 24,6 mm/h", l2)
        self.assertIn("📍 Sulla stazione PGL320: non disponibile", l1)
        self.assertEqual(len(l1.split("\n\n")), 3)
        for t in (l1, l2):
            self.html_valido(t)

    def test_ritardo_nel_piede(self):
        from nowcasting import message
        from datetime import datetime as _dt, timezone as _tz
        invio = _dt.fromtimestamp(self.OBS["when"] / 1000 + 35 * 60, _tz.utc)
        t = late_note(message(self.OBS, 1, "pioggia entro 5 km"), self.OBS["when"], invio)
        self.assertTrue(t.split("\n\n")[-1].endswith("⏳ Inviato 35 min dopo la scansione (recupero di scansioni arretrate)."))

    def test_testo_semplice(self):
        import messaggi as ms
        t = ms.intestazione("🟠", "a < b & c", "sotto") + ms.SEP + ms.collegamento("https://x/?a=1&b=2")
        self.html_valido(t)
        self.assertEqual(ms.testo_semplice(t), "🟠 a < b & c\nsotto\n\n🔗 Radar Protezione Civile: https://x/?a=1&b=2")

    def test_invio_ripiega_senza_formattazione(self):
        import alert_runner as ar
        chiamate = []

        class R:
            def __init__(self, code):
                self.status_code = code

            def json(self):
                return {"ok": self.status_code == 200}

        def finto_post(url, json=None, timeout=None):
            chiamate.append(json)
            return R(400 if "parse_mode" in json else 200)
        import os
        orig, env = ar.requests.post, dict(os.environ)
        os.environ.update(TELEGRAM_BOT_TOKEN="t", TELEGRAM_CHAT_ID="c")
        ar.requests.post = finto_post
        try:
            ar.send_telegram_html("🟠 <b>X</b>\nY")
            self.assertEqual([c.get("parse_mode") for c in chiamate], ["HTML", None])
            self.assertEqual(chiamate[1]["text"], "🟠 X\nY")
            chiamate.clear()
            ar.send_telegram("METAR: vis <5 km")          # METAR: testo semplice, invariato
            self.assertEqual(chiamate, [{"chat_id": "c", "text": "METAR: vis <5 km",
                                         "disable_web_page_preview": True}])
        finally:
            ar.requests.post = orig
            os.environ.clear()
            os.environ.update(env)


class ErroriRadarTest(unittest.TestCase):
    """v5.6 (24/12/2026): tentativi, motivo nel registro; v5.8: guasti lunghi."""

    class Resp:
        status_code = 200

        def __init__(self, dati=None, content=b""):
            self.dati, self.content = dati, content

        def raise_for_status(self):
            pass

        def json(self):
            return self.dati

    class Sessione:
        """Risponde all'elenco e al download con le risposte indicate."""

        def __init__(self, elenco=None, download=None, file=None):
            self.elenco, self.download, self.file = elenco, download, file

        def get(self, url, **k):
            return self.elenco if "findLast" in url else self.file

        def post(self, url, **k):
            return self.download

    def setUp(self):
        import os
        import alert_runner as ar
        self.ar, self.env = ar, dict(os.environ)
        self.orig = {n: getattr(ar, n) for n in (
            "new_session", "last_product_time", "download_raw", "observe", "read_log_text", "append_log",
            "load_state", "persist_state", "start_lightning", "send_telegram_html", "RADAR_RETRY_WAIT_S", "RadarContext",
            "RADAR_RETRY_BUDGET_S", "download_expected", "update_widget_map")}
        ar.RADAR_RETRY_WAIT_S = 0
        self.mappe_widget = []
        ar.update_widget_map = lambda args, ctx, when, att: self.mappe_widget.append(when)

    def tearDown(self):
        import os
        for n, v in self.orig.items():
            setattr(self.ar, n, v)
        os.environ.clear()
        os.environ.update(self.env)

    # --- motivi precisi

    def elenco(self, dati):
        from nowcasting import last_product_time
        return last_product_time(self.Sessione(elenco=self.Resp(dati)))

    def test_motivi_elenco(self):
        import time
        from nowcasting import ErroreRadar
        ora = int(time.time() * 1000)
        casi = [({"lastProducts": []}, "elenco SRI vuoto"), ({}, "elenco SRI vuoto"),
                ([], "elenco SRI in formato inatteso"),
                ({"lastProducts": [{"productType": "VMI;x"}]}, "elenco con un altro prodotto (VMI_x)"),
                ({"lastProducts": [{"productType": "SRI"}]}, "elenco SRI senza ora della scansione"),
                ({"lastProducts": [{"productType": "SRI", "time": ora - 47 * 60_000}]},
                 "ultima scansione in elenco vecchia di 47 min (limite 25)"),
                ({"lastProducts": [{"productType": "SRI", "time": ora + 10 * 60_000}]},
                 "ultima scansione in elenco nel futuro di 10 min")]
        for dati, atteso in casi:
            with self.assertRaises(ErroreRadar) as c:
                self.elenco(dati)
            self.assertEqual(str(c.exception), atteso)
        buona = ora - 8 * 60_000
        self.assertEqual(self.elenco({"lastProducts": [{"productType": "SRI", "time": buona}]}), buona)

    def test_motivi_download_senza_url(self):
        from nowcasting import ErroreRadar, download_raw
        ok = "https://x.s3.eu-south-1.amazonaws.com/f?X-Amz-Signature=segreto"
        casi = [({}, None, "indirizzo del file radar assente"), ({"url": None}, None, "indirizzo del file radar assente"),
                ({"url": "https://altro.it/f?firma=segreto"}, None, "indirizzo del file radar non autorizzato (altro.it)"),
                ({"url": ok}, b"123", "file radar di dimensione inattesa (3 byte)")]
        for dati, contenuto, atteso in casi:
            with self.assertRaises(ErroreRadar) as c:
                download_raw(self.Sessione(download=self.Resp(dati), file=self.Resp(content=contenuto)), 0)
            self.assertEqual(str(c.exception), atteso)
            self.assertNotIn("segreto", str(c.exception))
        buono = b"x" * 2000
        self.assertEqual(download_raw(self.Sessione(download=self.Resp({"url": ok}), file=self.Resp(content=buono)), 0), buono)

    # --- tentativi

    def sequenza(self, *esiti):
        esiti, viste = list(esiti), []

        def f(sessione):
            viste.append(sessione)
            e = esiti.pop(0)
            if isinstance(e, Exception):
                raise e
            return e
        return f, viste

    def test_riesce_al_terzo_tentativo(self):
        import requests
        self.ar.new_session = lambda: "nuova"
        f, viste = self.sequenza(self.ar.ErroreRadar("elenco SRI vuoto"), requests.ConnectionError("https://segreto"), 7)
        r = self.ar.RadarRetry()
        self.assertEqual(r.run(f, "prima"), 7)
        self.assertEqual(viste, ["prima", "nuova", "nuova"])
        self.assertEqual(r.note(), "radar_tentativi_falliti=2 (elenco SRI vuoto | ConnectionError)")

    def test_tre_errori_e_altri_errori(self):
        f, viste = self.sequenza(*[self.ar.ErroreRadar("elenco SRI vuoto")] * 3)
        r = self.ar.RadarRetry()
        with self.assertRaises(self.ar.ErroreRadar):
            r.run(f, "s")
        self.assertEqual((len(viste), r.note()), (3, "radar_tentativi_falliti=3 (elenco SRI vuoto)"))
        f, viste = self.sequenza(TypeError("difetto del programma"))
        with self.assertRaises(TypeError):       # un difetto del programma non si ripete
            self.ar.RadarRetry().run(f, "s")
        self.assertEqual(len(viste), 1)

    def test_tempo_massimo(self):
        self.ar.RADAR_RETRY_BUDGET_S = -1
        f, viste = self.sequenza(*[self.ar.ErroreRadar("x")] * 3)
        with self.assertRaises(self.ar.ErroreRadar):
            self.ar.RadarRetry().run(f, "s")
        self.assertEqual(len(viste), 1)

    def test_ultima_lettura(self):
        testo = append_csv("", [
            {"run_utc": "2026-12-24T14:05:37Z", "esito": "ok"},
            {"run_utc": "2026-12-24T14:08:00Z", "esito": "nessuna_novita"},
            {"run_utc": "2026-12-24T14:15:48Z", "esito": "errore_radar"}])
        self.assertEqual(self.ar.last_radar_read(testo), datetime(2026, 12, 24, 14, 8, tzinfo=timezone.utc))
        self.assertIsNone(self.ar.last_radar_read(""))

    # --- esecuzione completa con --notify

    def esegui(self, minuti_fa, elenco=None, osserva=None, modo="--notify", att=None, stato=None,
               invio=None, salva=None, leggi=None, riserva=None, dettaglio=""):
        """Esegue main(); restituisce (eccezione o None, righe di registro scritte)."""
        import contextlib
        import os
        import sys
        from datetime import timedelta
        ar, righe = self.ar, []
        os.environ.update(GITHUB_TOKEN="t", GITHUB_REPOSITORY="a/b", GITHUB_EVENT_NAME="prova")
        ar.new_session = lambda: "s"
        ar.start_lightning = lambda run_dt: type("A", (), {
            "risultato": lambda self, ora: att or ar.fl.Attivita.non_disponibile("prova")})()
        self.inviati, self.salvati = [], []
        import riserva_mappa

        def ferma(fatte_fino):
            raise ar.ErroreRadar("X")
        ar.riserva_mappa = type("R", (), {"leggi_recenti": staticmethod(riserva or ferma),
                                          "riassunto": staticmethod(riserva_mappa.riassunto)})
        ar.load_state = leggi or (lambda token: (dict(DEFAULT, **(stato or {})), "sha"))
        ar.persist_state = salva or (lambda token, s, sha: self.salvati.append((s, sha)))
        ar.send_telegram_html = invio or self.inviati.append
        ar.append_log = lambda token, rows, run_dt: righe.extend(dict(r) for r in rows)
        adesso = datetime.now(timezone.utc)

        def registro(token, path):
            if minuti_fa is None:
                raise RuntimeError("registro non leggibile")
            t = adesso - timedelta(minutes=minuti_fa)
            return append_csv("", [{"run_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "esito": "ok",
                                    "dettaglio": dettaglio}]) \
                if path == log_path(t) else ""
        ar.read_log_text = registro
        self.scansione = int(adesso.timestamp() * 1000) // STEP * STEP - STEP
        ar.last_product_time = elenco or (lambda s: self.scansione)
        ar.download_raw = lambda s, when, **k: b""
        stats = {r: {"coverage": 1.0, "max_mm_h": 0.0, "cells_ge_1": 0, "cells_ge_5": 0, "cells_ge_10": 0}
                 for r in ("5", "10", "20", "40")}
        ar.observe = osserva or (lambda raw, when: {"when": when, "point": 0.0, "stats": stats})
        self.obs_ok = lambda raw, when: {"when": when, "point": 0.0, "stats": stats}
        ar.RadarContext = type("C", (), {"__init__": lambda self, *a: None, "rain_nearby": lambda self, w: False,
                                         "analysis": lambda self, w: None})
        argv, sys.argv = sys.argv, ["alert_runner.py", modo]
        try:
            with contextlib.redirect_stdout(io.StringIO()) as self.uscita, contextlib.redirect_stderr(io.StringIO()):
                ar.main()
            return None, righe
        except Exception as e:
            return e, righe
        finally:
            sys.argv = argv

    def vuoto(self, s):
        raise self.ar.ErroreRadar("elenco SRI vuoto")

    def test_errore_breve_non_fallisce(self):
        errore, righe = self.esegui(10, self.vuoto)
        self.assertIsNone(errore)
        self.assertEqual([r["esito"] for r in righe], ["errore_radar"])
        self.assertEqual(righe[0]["dettaglio"],
                         "evento=prova; radar_tentativi_falliti=3 (elenco SRI vuoto); radar_assente_da=10 min; "
                         "fulmini=non disponibili (prova); avviso_fulmini=0; riserva=non riuscita (X)")
        self.assertEqual((self.inviati, self.salvati), ([], []))
        self.assertIn("::warning::Radar non leggibile (elenco SRI vuoto)", self.uscita.getvalue())

    def test_mappa_del_widget_solo_con_il_radar(self):
        errore, righe = self.esegui(10)
        self.assertIsNone(errore)
        self.assertTrue(righe)
        self.assertEqual(self.mappe_widget, [self.scansione])   # l'ultima scansione, una volta
        self.mappe_widget.clear()
        self.esegui(10, self.vuoto)
        self.assertEqual(self.mappe_widget, [])                 # guasto: resta la mappa di prima

    def test_registro_illeggibile_fallisce(self):
        errore, righe = self.esegui(None, self.vuoto)
        self.assertIsInstance(errore, self.ar.ErroreRadar)
        self.assertEqual([r["esito"] for r in righe], ["errore_radar"])
        self.assertIn("(elenco SRI vuoto)", righe[0]["dettaglio"])
        self.assertEqual(self.inviati, [])

    # --- v5.8: guasto lungo, un messaggio Telegram invece del fallimento

    def test_guasto_lungo_un_solo_messaggio(self):
        for minuti in (31, 200, 4000):     # 4000: nessuna lettura nel registro di oggi e di ieri
            errore, righe = self.esegui(minuti, self.vuoto)
            self.assertIsNone(errore, minuti)
            self.assertEqual([r["esito"] for r in righe], ["errore_radar"])
            self.assertEqual(len(self.inviati), 1)
            self.assertTrue(self.inviati[0].startswith("⚠️ <b>RADAR NON DISPONIBILE</b>\n"))
            self.assertIn("Avvisi di pioggia sospesi", self.inviati[0])
            self.assertIn("avviso_guasto=1", righe[0]["dettaglio"])
            self.assertGreater(self.salvati[0][0]["radar_outage"], 0)
        errore, righe = self.esegui(300, self.vuoto, stato={"radar_outage": 1})   # già segnalato
        self.assertIsNone(errore)
        self.assertEqual((self.inviati, self.salvati), ([], []))
        self.assertNotIn("avviso_guasto", righe[0]["dettaglio"])

    def test_guasto_con_fulmini(self):
        errore, righe = self.esegui(200, self.vuoto, att=self.lampi())
        self.assertIsNone(errore)
        self.assertEqual(len(self.inviati), 2)
        self.assertIn("ATTIVITÀ ELETTRICA", self.inviati[0])
        self.assertIn("Avvisi di fulmini dal satellite attivi", self.inviati[1])
        stato = self.salvati[0][0]
        self.assertTrue(stato["lightning_active"] and stato["radar_outage"])
        self.assertEqual(len(self.salvati), 1)

    def test_guasto_invio_non_riuscito_si_ripete(self):
        def invio(testo):
            raise RuntimeError("Telegram")
        errore, righe = self.esegui(200, self.vuoto, invio=invio)
        self.assertIsNone(errore)
        self.assertEqual(self.salvati, [])
        self.assertIn("avviso_guasto=errore RuntimeError", righe[0]["dettaglio"])

    def test_ripristino_un_solo_messaggio(self):
        for ultima in (0, None):           # con scansioni nuove / senza scansioni nuove
            stato = {"radar_outage": 5}
            if ultima is None:
                stato["last_scan"] = 9_999_999_999_999
            errore, righe = self.esegui(200, stato=stato)
            self.assertIsNone(errore)
            self.assertEqual(len(self.inviati), 1)
            self.assertTrue(self.inviati[0].startswith("✅ <b>RADAR DI NUOVO DISPONIBILE</b>"))
            self.assertEqual(self.salvati[-1][0]["radar_outage"], 0)
            self.assertIn("avviso_ripristino=1", righe[-1]["dettaglio"])
        errore, righe = self.esegui(10, stato={"radar_outage": 0})
        self.assertEqual(self.inviati, [])
        self.assertNotIn("ripristino", righe[-1]["dettaglio"])

    def test_ripristino_non_inviato_si_ripete(self):
        def invio(testo):
            raise RuntimeError("Telegram")
        errore, righe = self.esegui(200, stato={"radar_outage": 5}, invio=invio)
        self.assertIsNone(errore)
        self.assertTrue(all(s["radar_outage"] == 5 for s, _ in self.salvati))
        self.assertIn("avviso_ripristino=errore RuntimeError", righe[-1]["dettaglio"])

    def test_simulazione_fallisce_sempre(self):
        errore, _ = self.esegui(10, self.vuoto, modo="--dry-run")
        self.assertIsInstance(errore, self.ar.ErroreRadar)

    def test_altri_errori_falliscono_subito(self):
        def difetto(s):
            raise TypeError("difetto")
        errore, righe = self.esegui(10, difetto)
        self.assertIsInstance(errore, TypeError)
        self.assertEqual(righe[0]["esito"], "errore_radar")

    def test_file_rotto_poi_buono(self):
        volte = []

        def osserva(raw, when):
            if when == self.scansione:
                volte.append(when)
                if len(volte) == 1:
                    raise self.ar.ErroreRadar("dimensione delle celle inattesa")
            return self.obs_ok(raw, when)
        errore, righe = self.esegui(10, osserva=osserva)
        self.assertIsNone(errore)
        self.assertEqual(len(volte), 2)
        self.assertEqual({r["esito"] for r in righe}, {"ok"})
        self.assertIn("radar_tentativi_falliti=1 (dimensione delle celle inattesa)", righe[-1]["dettaglio"])

    def test_file_sempre_rotto(self):
        def osserva(raw, when):
            raise self.ar.RasterioError("https://segreto")
        errore, righe = self.esegui(10, osserva=osserva)
        self.assertIsNone(errore)
        self.assertEqual([r["esito"] for r in righe], ["errore_radar"])
        self.assertIn("radar_tentativi_falliti=3 (RasterioError)", righe[0]["dettaglio"])
        self.assertNotIn("segreto", righe[0]["dettaglio"])

    def test_tutto_regolare_registro_invariato(self):
        errore, righe = self.esegui(10)
        self.assertIsNone(errore)
        self.assertNotIn("radar_tentativi_falliti", righe[-1]["dettaglio"])
        self.assertNotIn("riserva", righe[-1]["dettaglio"])   # solo a radar fermo

    # --- v5.7: elenco vecchio, scaricamento diretto

    def vecchio(self, s):
        self.elenchi = getattr(self, "elenchi", 0) + 1
        raise self.ar.ErroreElencoVecchio("ultima scansione in elenco vecchia di 18906 min (limite 25)")

    def test_elenco_vecchio_recuperato(self):
        self.ar.download_expected = lambda s: (self.scansione, b"raster")
        errore, righe = self.esegui(10, self.vecchio)
        self.assertIsNone(errore)
        self.assertEqual({r["esito"] for r in righe}, {"ok"})
        self.assertEqual(self.elenchi, 1)       # nessuna attesa e nessun nuovo tentativo
        ora = datetime.fromtimestamp(self.scansione / 1000, self.ar.ITALY).strftime("%H:%M")
        self.assertIn(f"radar_diretto={ora} (ultima scansione in elenco vecchia di 18906 min (limite 25))",
                      righe[-1]["dettaglio"])
        self.assertNotIn("radar_tentativi_falliti", righe[-1]["dettaglio"])

    def test_elenco_vecchio_non_recuperato(self):
        volte = []

        def diretto(s):
            volte.append(s)
            raise self.ar.ErroreRadar("12:35 HTTP 503, 12:30 HTTP 503")
        self.ar.download_expected = diretto
        errore, righe = self.esegui(10, self.vecchio)
        self.assertIsNone(errore)
        self.assertEqual((len(volte), self.elenchi), (1, 3))   # diretto una volta, elenco come nella 5.6
        self.assertEqual([r["esito"] for r in righe], ["errore_radar"])
        self.assertIn("scaricamento diretto non riuscito: 12:35 HTTP 503, 12:30 HTTP 503", righe[0]["dettaglio"])
        self.assertIn("radar_tentativi_falliti=3", righe[0]["dettaglio"])
        self.assertNotIn("radar_diretto=", righe[0]["dettaglio"])
        errore, _ = self.esegui(40, self.vecchio)
        self.assertIsNone(errore)                # v5.8: oltre 30 minuti un messaggio, non un fallimento
        self.assertEqual(len(self.inviati), 1)

    def test_altri_errori_senza_scaricamento_diretto(self):
        def diretto(s):
            raise AssertionError("non deve essere chiamato")
        self.ar.download_expected = diretto
        errore, righe = self.esegui(10, self.vuoto)
        self.assertIsNone(errore)
        self.assertNotIn("diretto", righe[0]["dettaglio"])

    def test_file_diretto_usato_una_volta_e_nome_controllato(self):
        chieste, r = [], self.ar.RadarRetry()
        self.ar.new_session = lambda: "s"
        t = 40 * STEP
        r.direct_raws[t] = b"diretto"

        def scarica(s, when, verifica_nome=False):
            chieste.append((when, verifica_nome))
            return b"altro"
        self.ar.download_raw, volte = scarica, []

        def osserva(raw, when):
            if when == t and not volte:
                volte.append(raw)
                raise self.ar.ErroreRadar("rotto")
            return {"when": when, "raw": raw}
        self.ar.observe = osserva
        obs, raws, mancanti = self.ar.fetch_observations("s", [t], r)
        self.assertEqual((volte, raws[t], mancanti), ([b"diretto"], b"altro", []))
        self.assertEqual(chieste, [(t - STEP, True), (t, True)])

    def test_scansioni_attese(self):
        from nowcasting import expected_times
        minuti = lambda ora: [(ora - t) / 60_000 for t in expected_times(ora)]
        base = 1_000_000 * STEP
        self.assertEqual(minuti(base), [10, 15, 20, 25])
        self.assertEqual(minuti(base + 3 * 60_000), [8, 13, 18, 23])
        self.assertEqual(minuti(base + 4 * 60_000), [9, 14, 19, 24])

    def scarica_attese(self, risposte, ora, osserva=None):
        """download_expected con risposte per ora: codice HTTP o nome del file ricevuto."""
        import requests
        import nowcasting as n
        prova = self

        class S:
            def post(self, url, json=None, timeout=None):
                prova.assertLessEqual(timeout, 20)
                esito = risposte.get(json["productDate"], 500)
                r = requests.Response()
                r.status_code = esito if isinstance(esito, int) else 200
                r._content = b"" if isinstance(esito, int) else __import__("json").dumps(
                    {"url": f"https://s3-prod-dpc-radar.s3.eu-south-1.amazonaws.com/{esito}?X-Amz-Signature=segreto"}).encode()
                return r

            def get(self, url, timeout=None):
                return prova.Resp(content=b"x" * 2000)
        orig = n.observe
        n.observe = osserva or (lambda raw, when: {})
        try:
            return n.download_expected(S(), ora)
        finally:
            n.observe = orig

    def test_scaricamento_diretto(self):
        from nowcasting import ErroreRadar, file_name
        ora = int(datetime(2026, 12, 28, 10, 21, tzinfo=timezone.utc).timestamp() * 1000)
        t = ora // STEP * STEP - 2 * STEP
        self.assertEqual(file_name(t), "SRI/28-12-2026-10-10.tif")   # formato visto nelle risposte reali
        buono = lambda k: file_name(t - k * STEP)
        self.assertEqual(self.scarica_attese({t: buono(0)}, ora)[0], t)
        self.assertEqual(self.scarica_attese({t: 503, t - STEP: buono(1)}, ora)[0], t - STEP)
        # file di un'altra ora: rifiutato, si passa alla scansione precedente
        self.assertEqual(self.scarica_attese({t: buono(200), t - STEP: buono(1)}, ora)[0], t - STEP)
        with self.assertRaises(ErroreRadar) as c:
            self.scarica_attese({t: 503, t - STEP: buono(3), t - 2 * STEP: 403}, ora)
        self.assertEqual(str(c.exception), "11:10 HTTP 503, 11:05 file di un'altra ora (SRI_28-12-2026-09-55.tif), "
                                           "11:00 HTTP 403")
        self.assertNotIn("segreto", str(c.exception))

    def test_scaricamento_diretto_tempo_massimo(self):
        import nowcasting as n
        orig, n.DIRECT_BUDGET_S = n.DIRECT_BUDGET_S, 0
        try:
            with self.assertRaises(n.ErroreRadar) as c:
                self.scarica_attese({}, 1_000_000 * STEP)
        finally:
            n.DIRECT_BUDGET_S = orig
        self.assertIn("tempo massimo raggiunto", str(c.exception))

    # --- fulmini con il radar non leggibile

    def lampi(self):
        from test_fulmini import att_sintetica
        return att_sintetica([(3, 16, 0), (6, 21, 10)])

    def rotto(self, raw, when):
        raise self.ar.ErroreRadar("dimensione delle celle inattesa")

    def test_fulmini_avviso_senza_radar(self):
        # errore nell'elenco (stato non ancora letto) o nel file (stato già letto)
        for guasto in ({"elenco": self.vuoto}, {"osserva": self.rotto}):
            errore, righe = self.esegui(10, att=self.lampi(), **guasto)
            self.assertIsNone(errore)
            self.assertEqual(len(self.inviati), 1)
            self.assertTrue(self.inviati[0].startswith(
                "⚡ <b>ATTIVITÀ ELETTRICA ENTRO 30 KM</b>\nRadar Conversano · radar non disponibile"))
            self.assertIn("2 lampi entro 30 km", self.inviati[0])
            self.assertEqual(len(self.salvati), 1)
            stato, sha = self.salvati[0]
            self.assertTrue(stato["lightning_active"])
            self.assertEqual((sha, stato["last_scan"], stato["active"]), ("sha", 0, False))
            self.assertEqual([r["esito"] for r in righe], ["errore_radar"])
            self.assertIn("fulmini=2 entro 40 km, 2 entro 30 km in 20 min", righe[0]["dettaglio"])
            self.assertTrue(righe[0]["dettaglio"].endswith("avviso_fulmini=1; riserva=non riuscita (X)"))

    def test_fulmini_nessun_doppione(self):
        att = self.lampi()
        gia = {"lightning_active": True, "lightning_last_inside": int(att.ultimo_entro(30) * 1000)}
        errore, righe = self.esegui(10, self.vuoto, att=att, stato=gia)
        self.assertIsNone(errore)
        self.assertEqual(self.inviati, [])
        self.assertIn("avviso_fulmini=0", righe[0]["dettaglio"])

    def test_fulmini_invio_non_riuscito_si_ripete(self):
        def invio(testo):
            raise RuntimeError("Telegram")
        errore, righe = self.esegui(10, self.vuoto, att=self.lampi(), invio=invio)
        self.assertIsNone(errore)
        self.assertEqual(self.salvati, [])     # stato invariato: nuovo tentativo al prossimo giro
        self.assertIn("avviso_fulmini=errore RuntimeError", righe[0]["dettaglio"])

    def test_fulmini_errore_dello_stato_fa_fallire(self):
        def salva(*a):
            raise self.ar.StateSaveError("HTTP 502, poi HTTP 503")
        errore, righe = self.esegui(10, self.vuoto, att=self.lampi(), salva=salva)
        self.assertIsNotNone(errore)
        self.assertIn("avviso_fulmini=1; riserva=non riuscita (X); StateSaveError HTTP 502, poi HTTP 503", righe[0]["dettaglio"])

        def leggi(token):
            raise ValueError("Versione stato non riconosciuta")
        errore, righe = self.esegui(10, self.vuoto, att=self.lampi(), leggi=leggi)
        self.assertIsNotNone(errore)
        self.assertEqual(self.inviati, [])
        self.assertIn("avviso_fulmini=errore stato non letto ValueError", righe[0]["dettaglio"])

    # --- v6.0: avvisi di pioggia dalla riserva

    def riserva(self, *livelli, buona=True):
        """leggi_recenti finta: una scansione per livello (l'ultima è la più recente)."""
        ultima = int(datetime.now(timezone.utc).timestamp() * 1000) // STEP * STEP - 2 * STEP
        celle = {0: (0.0, 0, 0, 0), 1: (2.0, 9, 0, 0), 2: (20.0, 9, 9, 9)}

        def oss(t, liv):
            m, a, b, c = celle[liv]
            st = {r: {"coverage": 1.0 if buona else 0.2, "max_mm_h": m, "cells_ge_1": a,
                      "cells_ge_5": b, "cells_ge_10": c} for r in ("5", "10", "20", "40")}
            return {"when": t, "point": m, "stats": st}
        ore = [ultima - k * STEP for k in range(len(livelli) - 1, -1, -1)]
        self.ultima = ultima

        def leggi(fatte_fino):
            self.fatte_fino = fatte_fino
            tutte = {t: oss(t, l) for t, l in zip(ore, livelli)}
            return tutte, [t for t in ore[1:] if t > fatte_fino], ultima
        return leggi

    def test_riserva_avvisa_e_dichiara_la_fonte(self):
        for livello, titolo in ((1, "🟠 <b>PIOGGIA ENTRO 5 KM</b>"),
                                (2, "🔴 <b>PRECIPITAZIONI INTENSE ENTRO 10 KM</b>")):
            errore, righe = self.esegui(10, self.vuoto, riserva=self.riserva(livello, livello))
            self.assertIsNone(errore)
            self.assertEqual(len(self.inviati), 1)
            self.assertTrue(self.inviati[0].startswith(titolo), self.inviati[0])
            self.assertIn("Dati di riserva dalla mappa ufficiale: servizio radar fermo", self.inviati[0])
            stato = self.salvati[0][0]
            self.assertEqual((stato["active"], stato["level"], stato["last_scan"]), (True, livello, self.ultima))
            self.assertEqual([r["esito"] for r in righe], ["errore_radar", "ok_riserva"])
            self.assertRegex(righe[0]["dettaglio"], rf"; riserva=\d\d:\d\d L{livello} .*; avviso_riserva=L{livello}$")
            # la verifica settimanale legge scan_utc e livello di ogni riga con notifica_inviata=1
            self.assertFalse(righe[0]["notifica_inviata"])
            self.assertEqual((righe[1]["notifica_inviata"], righe[1]["livello"]), (1, livello))
            self.assertTrue(righe[1]["scan_utc"])
            # le righe della riserva non contano come letture del radar
            testo = append_csv("", righe)
            self.assertIsNone(self.ar.last_radar_read(testo))
            self.assertEqual(last_processed_in_log(testo), 0)

    def test_riserva_nessun_doppione(self):
        lettura = self.riserva(1, 1)
        attivo = {"active": True, "level": 1, "last_scan": self.ultima - STEP}
        errore, righe = self.esegui(10, self.vuoto, stato=attivo, riserva=lettura)
        self.assertEqual((errore, self.inviati, len(righe)), (None, [], 1))
        errore, righe = self.esegui(10, self.vuoto, stato=dict(attivo, last_scan=self.ultima), riserva=lettura)
        self.assertEqual((self.inviati, self.salvati), ([], []))
        self.assertRegex(righe[0]["dettaglio"], r"riserva=\d\d:\d\d già elaborata$")

    def test_ritorno_del_radar_non_ripete_l_avviso(self):
        self.esegui(10, self.vuoto, riserva=self.riserva(1, 1))
        dopo = self.salvati[0][0]

        def pioggia(raw, when):
            return dict(self.obs_ok(raw, when), stats={r: {"coverage": 1.0, "max_mm_h": 2.0, "cells_ge_1": 9,
                                                           "cells_ge_5": 0, "cells_ge_10": 0}
                                                       for r in ("5", "10", "20", "40")})
        errore, righe = self.esegui(10, osserva=pioggia, stato=dopo)
        self.assertEqual((errore, self.inviati), (None, []))

    def test_riserva_asciutta_o_insufficiente(self):
        _, righe = self.esegui(10, self.vuoto, riserva=self.riserva(0, 0))
        self.assertEqual((self.inviati, self.salvati, len(righe)), ([], [], 1))
        self.assertRegex(righe[0]["dettaglio"], r"riserva=\d\d:\d\d L0 ")
        _, righe = self.esegui(10, self.vuoto, riserva=self.riserva(2, 2, buona=False))
        self.assertEqual(self.inviati, [])
        self.assertIn("riserva=non utilizzabile (", righe[0]["dettaglio"])

    def test_riserva_invio_non_riuscito_si_ripete(self):
        def invio(testo):
            raise RuntimeError("Telegram")
        errore, righe = self.esegui(10, self.vuoto, riserva=self.riserva(1, 1), invio=invio)
        self.assertEqual((errore, self.salvati, len(righe)), (None, [], 1))
        self.assertIn("avviso_riserva=errore RuntimeError", righe[0]["dettaglio"])

    def test_riserva_difetto_non_ferma_i_fulmini(self):
        def difetto(fatte_fino):
            raise TypeError("https://segreto")
        errore, righe = self.esegui(10, self.vuoto, att=self.lampi(), riserva=difetto)
        self.assertIsNone(errore)
        self.assertEqual(len(self.inviati), 1)
        self.assertIn("avviso_fulmini=1; riserva=errore TypeError", righe[0]["dettaglio"])

    def test_riserva_e_fulmini_un_solo_messaggio(self):
        errore, righe = self.esegui(10, self.vuoto, att=self.lampi(), riserva=self.riserva(1, 1))
        self.assertIsNone(errore)
        self.assertEqual(len(self.inviati), 1)
        self.assertIn("ANCHE ATTIVITÀ ELETTRICA", self.inviati[0])
        self.assertIn("avviso_fulmini=1 (unito al messaggio radar)", righe[0]["dettaglio"])
        self.assertTrue(self.salvati[0][0]["lightning_active"] and self.salvati[0][0]["active"])

    def test_messaggio_di_guasto_con_riserva(self):
        self.esegui(200, self.vuoto, riserva=self.riserva(0, 0))
        self.assertEqual(len(self.inviati), 1)
        self.assertIn("Avvisi di pioggia attivi con i dati di riserva", self.inviati[0])
        self.assertNotIn("Avvisi di pioggia sospesi", self.inviati[0])
        self.assertEqual(self.salvati[0][0]["rain_suspended"], 0)

    def test_cambi_di_situazione_durante_il_guasto(self):
        buona = self.riserva(0, 0)
        # guasto già segnalato dalla 5.8 come "sospesi": un solo messaggio di riattivazione
        _, righe = self.esegui(200, self.vuoto, stato={"radar_outage": 5}, riserva=buona)
        self.assertEqual(len(self.inviati), 1)
        self.assertIn("AVVISI DI PIOGGIA RIATTIVATI", self.inviati[0])
        self.assertIn("avviso_riserva_attiva=1", righe[0]["dettaglio"])
        stato = self.salvati[0][0]
        self.assertEqual((stato["radar_outage"], stato["rain_suspended"]), (5, 0))
        self.esegui(200, self.vuoto, stato=stato, riserva=buona)
        self.assertEqual((self.inviati, self.salvati), ([], []))
        # riserva illeggibile: messaggio solo oltre 30 minuti dall'ultima lettura
        letta = "evento=prova; riserva=10:00 L0 punto=0.0"
        self.esegui(20, self.vuoto, stato=stato, dettaglio=letta)
        self.assertEqual(self.inviati, [])
        self.esegui(45, self.vuoto, stato=stato, dettaglio=letta)
        self.assertEqual(len(self.inviati), 1)
        self.assertIn("AVVISI DI PIOGGIA SOSPESI", self.inviati[0])
        self.assertEqual(self.salvati[0][0]["rain_suspended"], 1)

    def test_riserva_in_simulazione_non_invia(self):
        self.esegui(10, self.vuoto, riserva=self.riserva(1, 1), modo="--dry-run")
        self.assertEqual((self.inviati, self.salvati), ([], []))
        self.assertIn("PIOGGIA ENTRO 5 KM", self.uscita.getvalue())

    def test_fulmini_simulazione_non_invia(self):
        self.esegui(10, self.vuoto, att=self.lampi(), modo="--dry-run")
        self.assertEqual((self.inviati, self.salvati), ([], []))
        self.assertIn("ATTIVITÀ ELETTRICA ENTRO 30 KM", self.uscita.getvalue())
