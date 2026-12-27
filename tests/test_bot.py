import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bot  # noqa: E402

CFG = dict(json.loads((bot.ROOT / "config.json").read_text()), al_contrario=False)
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
        self.assertEqual(len(s["posizioni"]), 6)
        self.assertGreaterEqual(s["saldo"], 15)
        self.giro(s, 9)
        self.assertEqual(sum(o["tipo"] == "vendita" for o in s["operazioni"]), 6)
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
        lordo = acquisto["euro"] * 0.9991 / 10 * 9
        self.assertAlmostEqual(vendita["commissione"], lordo * 0.0009, places=3)
        self.assertAlmostEqual(vendita["euro"], lordo * 0.9991, places=1)

    def test_guadagno_e_moneta_ferma(self):
        vecchie = dict(CFG, presa_guadagno_percento=2.5, max_ore_ferma=2)
        patch = mock.patch.dict(CFG, vecchie)
        patch.start()
        self.addCleanup(patch.stop)
        s = nuovo()
        self.giro(s, 10)
        self.giro(s, 10.4)
        self.assertTrue(any("incasso il guadagno" in o["motivo"] for o in s["operazioni"]))
        s = nuovo()
        self.giro(s, 10)
        for p in s["posizioni"].values():
            p["aperta"] -= 4 * 3600
        self.giro(s, 10)
        self.assertEqual(sum("ferma" in o["motivo"] for o in s["operazioni"]), 6)

    def test_importi_e_vendita_parziale(self):
        m = {"compra": 10, "vendi": 10}
        debole = dict(SALITA, crescita_24h=0, crescita_6h=0.1, spinta_volume=0.4)
        forte = dict(SALITA, crescita_6h=8)
        self.assertEqual(bot.importo(CFG, debole, m), 1)
        self.assertEqual(bot.importo(CFG, forte, m), CFG["importo_massimo"])
        s = nuovo()
        self.giro(s, 10)
        prima = {k: p["costo"] for k, p in s["posizioni"].items()}
        self.giro(s, 10.35)
        self.assertEqual(sorted(s["posizioni"]), sorted(prima))
        for k, p in s["posizioni"].items():
            self.assertAlmostEqual(p["costo"], prima[k] * 0.5)
        n = len(s["operazioni"])
        self.giro(s, 10.35)
        self.assertEqual(len([o for o in s["operazioni"] if o["tipo"] == "vendita"]), 6)
        self.giro(s, 10)  # scende dal massimo: vende il resto
        self.assertFalse(set(s["posizioni"]) & set(prima))

    def test_al_contrario(self):
        discesa = {"prezzo": 90, "veloce": 92, "lenta": 100, "rsi": 40, "crescita_24h": -5, "crescita_6h": -2,
                   "spinta_volume": 2}
        with mock.patch.dict(CFG, al_contrario=True):
            s = nuovo()
            self.giro(s, 10)  # in salita: non compra
            self.assertFalse(s["posizioni"])
            self.giro(s, 10, discesa)
            self.assertEqual(len(s["posizioni"]), 6)
            self.giro(s, 10.5, discesa)  # sale: vende tutto
            self.assertFalse(s["posizioni"])
            self.assertIn("salito", s["operazioni"][0]["motivo"])
            s = nuovo()
            self.giro(s, 10, discesa)
            self.giro(s, 9.6, discesa)  # scende: vende una parte
            self.assertTrue(all(p["parziale"] for p in s["posizioni"].values()))
            self.giro(s, 9.9, discesa)  # rimbalza: vende il resto
            self.assertFalse(s["posizioni"])
            self.assertEqual(bot.regole(CFG)[0], ["Modalità", "AL CONTRARIO"])

    def test_due_esperimenti_separati(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bot, "STATE", Path(d) / "data.json"), \
             mock.patch.object(bot, "mercato", lambda: monete(10)), \
             mock.patch.object(bot, "analizza", lambda c, m=15: SALITA), \
             mock.patch.dict("os.environ", {}, clear=True):
            bot.main()
            normale = json.loads((Path(d) / "data.json").read_text())
            contrario = json.loads((Path(d) / "data-contrario.json").read_text())
        self.assertEqual(len(normale["posizioni"]), 6)
        self.assertFalse(contrario["posizioni"])
        self.assertEqual(contrario["regole"][0], ["Modalità", "AL CONTRARIO"])
        self.assertTrue(all(t.startswith("[NORMALE]") for t in normale["da_inviare"]))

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
        self.assertEqual(len(inviati), 6 + 1)
        self.assertNotIn("123456789", json.dumps(s))

    def test_lettura_mercato_e_candele(self):
        inizio = int(__import__("time").time() * 1000) - 301 * 900000

        def finto(percorso, **p):
            if percorso == "tickers":
                t = {"ask": "2", "bid": "1", "volume_24h": "10", "quote_volume_24h": ""}
                return [dict(t, symbol="BTC/EUR"), dict(t, symbol="BTC/USD", bid="2", ask="4"), dict(t, symbol="USDT-EUR"),
                        dict(t, symbol="ABC-USD", bid="10", ask="12")]
            return [{"start": inizio + i * 900000, "close": str(100 + i), "volume": "5"} for i in range(300)]

        with mock.patch.object(bot, "revolut", finto):
            m = bot.mercato()
            self.assertEqual(sorted(m), ["ABC-USD", "BTC-EUR"])
            self.assertEqual((m["ABC-USD"]["compra"], m["ABC-USD"]["vendi"]), (6, 5))
            self.assertEqual(bot.analizza("BTC-EUR", 15)["prezzo"], 399)


if __name__ == "__main__":
    unittest.main()
