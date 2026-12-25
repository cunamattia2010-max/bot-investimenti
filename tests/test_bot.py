import json
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bot  # noqa: E402

CFG = dict(json.loads((bot.ROOT / "config.json").read_text()), almeno_una_azione=False)
SALITA = {"prezzo": 110, "veloce": 108, "lenta": 100, "rsi": 60, "crescita_24h": 5, "crescita_6h": 2, "spinta_volume": 2}


def monete(prezzo):
    return {f"M{i}": {"moneta": f"M{i}", "compra": prezzo, "vendi": prezzo, "volume_euro": 1e6} for i in range(6)}


def nuovo():
    return {"capitale": 50, "saldo": 50, "posizioni": {}, "operazioni": [], "pause": {}, "da_inviare": [], "storico": [],
            "commissioni_totali": 0}


@mock.patch("time.sleep", lambda s: None)
class TestBot(unittest.TestCase):
    def giro(self, stato, prezzo, analisi=SALITA):
        with mock.patch.object(bot, "mercato", lambda: monete(prezzo)), \
             mock.patch.object(bot, "analizza", lambda c, m=15: analisi):
            bot.ciclo(stato, CFG)

    def test_saldo_minimo_e_stop(self):
        s = nuovo()
        self.giro(s, 10)
        self.assertEqual(len(s["posizioni"]), CFG["max_posizioni"])
        self.assertGreaterEqual(s["saldo"], 15)
        self.giro(s, 9)
        self.assertEqual(sum(o["tipo"] == "vendita" for o in s["operazioni"]), CFG["max_posizioni"])
        self.assertGreaterEqual(s["saldo"], 15)

    def test_caso_casuale_non_scende_sotto_il_minimo(self):
        random.seed(1)
        s, prezzo = nuovo(), 10.0
        for _ in range(2000):
            prezzo *= random.uniform(0.9, 1.11)
            s["pause"] = {}
            self.giro(s, prezzo)
            self.assertGreaterEqual(s["saldo"], 15 - 1e-9)

    def test_commissioni_nel_messaggio(self):
        s = nuovo()
        self.giro(s, 10)
        self.giro(s, 9)
        testo = next(t for t in s["da_inviare"] if "HO VENDUTO" in t)
        self.assertIn("Commissioni:", testo)
        self.assertIn("Risultato finale:", testo)
        vendita = next(o for o in s["operazioni"] if o["tipo"] == "vendita")
        acquisto = next(o for o in s["operazioni"] if o["tipo"] == "acquisto" and o["moneta"] == vendita["moneta"])
        # incasso = quantita * 9, commissione di vendita 0,8%
        lordo = acquisto["euro"] * 0.992 / 10 * 9
        self.assertAlmostEqual(vendita["commissione"], lordo * 0.008, places=3)
        self.assertAlmostEqual(vendita["euro"], lordo * 0.992, places=1)

    def test_guadagno_e_moneta_ferma(self):
        s = nuovo()
        self.giro(s, 10)
        self.giro(s, 10.4)
        self.assertTrue(any("incasso il guadagno" in o["motivo"] for o in s["operazioni"]))
        s = nuovo()
        self.giro(s, 10)
        for p in s["posizioni"].values():
            p["aperta"] -= 4 * 3600
        self.giro(s, 10)
        self.assertEqual(sum("ferma" in o["motivo"] for o in s["operazioni"]), CFG["max_posizioni"])

    def test_almeno_una_azione_a_ogni_controllo(self):
        random.seed(2)
        s, prezzo = nuovo(), 10.0
        with mock.patch.dict(CFG, {"almeno_una_azione": True}):
            for i in range(1500):
                prezzo *= random.uniform(0.98, 1.02)
                if not s["posizioni"] and s["saldo"] < 20:
                    break  # soldi finiti: non si può più comprare
                prima = s["commissioni_totali"]
                debole = dict(SALITA, rsi=40, crescita_6h=random.uniform(-3, 3))
                self.giro(s, prezzo, debole)
                self.assertGreater(s["commissioni_totali"], prima, f"nessuna azione al giro {i}")
                self.assertGreaterEqual(s["saldo"], 15 - 1e-9)

    def test_telegram(self):
        s, inviati = nuovo(), []
        self.giro(s, 10)

        def finto(url, dati=None):
            if url.endswith("getUpdates"):
                return {"result": [{"message": {"chat": {"type": "private", "id": 123456789}}}]}
            inviati.append(dati)
            return {"ok": True}

        with mock.patch.object(bot, "scarica", finto), mock.patch.dict("os.environ", {"TELEGRAM_TOKEN": "x:y"}, clear=True):
            bot.invia_messaggi(s)
            self.assertEqual(bot.trova_chat(s, "x:y"), "123456789")
        self.assertEqual(len(inviati), CFG["max_posizioni"] + 1)
        self.assertNotIn("123456789", json.dumps(s))

    def test_lettura_mercato_e_candele(self):
        def finto(metodo, **p):
            if metodo == "AssetPairs":
                return {"XXBTZEUR": {"wsname": "XBT/EUR"}, "USDTEUR": {"wsname": "USDT/EUR"}}
            if metodo == "Ticker":
                t = {"a": ["2"], "b": ["1"], "v": ["0", "10"], "p": ["0", "3"]}
                return {"XXBTZEUR": t, "USDTEUR": t}
            return {"XXBTZEUR": [[i, 0, 0, 0, str(100 + i), 0, "5"] for i in range(300)], "last": 1}

        with mock.patch.object(bot, "kraken", finto):
            self.assertEqual(list(bot.mercato()), ["XXBTZEUR"])
            a = bot.analizza("XXBTZEUR", 15)
            self.assertEqual(a["prezzo"], 398)
            self.assertAlmostEqual(a["crescita_24h"], (398 / 302 - 1) * 100)


if __name__ == "__main__":
    unittest.main()
