"""Prova diverse regole sui prezzi passati di Revolut X. Non tocca il portafoglio del bot."""
import bisect
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bot  # noqa: E402

CFG = json.loads((bot.ROOT / "config.json").read_text())
QUARTO = 900000  # millisecondi in 15 minuti
GIORNI = 14
revolut_vero, orologio_vero, analizza_vera = bot.revolut, bot.time.time, bot.analizza


def scarica_tutto():
    mercato = bot.mercato()
    coppie = bot.liquide_in_ordine(CFG, mercato)
    fine = int(orologio_vero() * 1000)
    storia = {}
    for coppia in coppie:
        candele = {}
        inizio = fine - (GIORNI + 4) * 86400000
        try:
            while inizio < fine:
                for c in revolut_vero("candles/" + coppia, interval=15, since=inizio,
                                      until=min(fine, inizio + 4 * 86400000)):
                    candele[int(c["start"])] = c
                inizio += 4 * 86400000
        except Exception as errore:
            print("saltata", coppia, errore)
            continue
        storia[coppia] = [candele[k] for k in sorted(candele)]
    return mercato, storia, fine


def indicatori(candele):
    """Indicatori in piu rispetto a quelli del bot."""
    c = [float(x["close"]) for x in candele]
    h = [float(x.get("high", x["close"])) for x in candele]
    l = [float(x.get("low", x["close"])) for x in candele]
    v = [float(x["volume"]) for x in candele]
    ampiezze = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(-14, 0)]
    media_v = sum(v[-96:]) / 96
    orarie = c[::-1][::4][::-1]  # una chiusura ogni ora
    return {"chiusura": c[-1], "max20": max(h[-21:-1]), "rsi2": bot.rsi(c, 2), "sma5": sum(c[-5:]) / 5,
            "ema200": bot.media(c[-384:], 200), "atr": sum(ampiezze) / 14,
            "volume_forte": v[-1] > 1.5 * media_v if media_v else False,
            "ora_in_salita": bot.media(orarie, 12) > bot.media(orarie, 48)}


class Mondo:
    def __init__(self, mercato, storia, fine):
        self.mercato, self.storia = mercato, storia
        self.tempi = {k: [int(x["start"]) for x in v] for k, v in storia.items()}
        self.cache, self.fine = {}, fine
        self.t = 0

    def fino_a(self, coppia):
        n = bisect.bisect_right(self.tempi[coppia], self.t - QUARTO)
        return self.storia[coppia][max(0, n - 384):n]

    def dati(self, coppia):
        """(indicatori del bot, indicatori nuovi) al momento t, oppure None."""
        chiave = (coppia, self.t)
        if chiave not in self.cache:
            candele = self.fino_a(coppia)
            risultato = None
            if len(candele) >= 300:
                bot.revolut = lambda *a, **k: candele
                base = analizza_vera(coppia, 15)
                if base:
                    risultato = (base, indicatori(candele))
            self.cache[chiave] = risultato
        return self.cache[chiave]

    def prezzi(self):
        monete = {}
        for coppia in self.storia:
            n = bisect.bisect_right(self.tempi[coppia], self.t - QUARTO)
            if not n:
                continue
            prezzo = float(self.storia[coppia][n - 1]["close"])
            m = self.mercato[coppia]
            meta = max(0, (m["compra"] - m["vendi"]) / (m["compra"] + m["vendi"]))  # scarto di oggi
            monete[coppia] = dict(m, compra=prezzo * (1 + meta), vendi=prezzo * (1 - meta))
        return monete


def attuali(cfg):
    def passo(mondo, stato, monete, ora):
        bot.analizza = lambda c, m=15: (mondo.dati(c) or (None,))[0]
        bot.vendite(stato, cfg, monete, "", ora)
        bot.acquisti(stato, cfg, monete, "", ora)
    return passo


def btc_in_salita(mondo):
    d = mondo.dati("BTC-EUR")
    return bool(d) and d[1]["chiusura"] > d[1]["ema200"]


def nuove(cfg, ingresso, uscita, classifica, filtro_btc=True, pausa_giornaliera=True):
    """Motore per le regole nuove: stessi soldi, commissioni e saldo minimo del bot."""
    giorno = {"g": None, "valore": 0}

    def passo(mondo, stato, monete, ora):
        for coppia, pos in list(stato["posizioni"].items()):
            d = mondo.dati(coppia)
            if coppia not in monete:
                continue
            prezzo = monete[coppia]["vendi"]
            pos["massimo"] = max(pos["massimo"], prezzo)
            pos["prezzo_attuale"] = prezzo
            if d and uscita(pos, prezzo, d):
                bot.vendi(stato, cfg, coppia, prezzo, 1, "regola", "", ora)
        valore = stato["saldo"] + sum(p["quantita"] * p["prezzo_attuale"] for p in stato["posizioni"].values())
        if giorno["g"] != int(ora // 86400):
            giorno.update(g=int(ora // 86400), valore=valore)
        if pausa_giornaliera and valore < giorno["valore"] * 0.98:
            return
        if filtro_btc and not btc_in_salita(mondo):
            return
        candidate = []
        for coppia, m in monete.items():
            if coppia in stato["posizioni"] or stato["pause"].get(coppia, 0) > ora:
                continue
            if (m["compra"] - m["vendi"]) / m["compra"] > 0.006:
                continue
            d = mondo.dati(coppia)
            if d and ingresso(d):
                candidate.append((classifica(d), coppia, d))
        for _, coppia, d in sorted(candidate, reverse=True):
            spesa = bot.disponibile(stato, cfg)
            if len(stato["posizioni"]) >= cfg["max_posizioni"] or spesa < cfg["acquisto_minimo"]:
                break
            bot.compra(stato, cfg, coppia, monete[coppia], spesa, "regola", "", ora)
            stato["posizioni"][coppia]["atr"] = d[1]["atr"]
    return passo


def rottura(d):
    a, x = d
    return x["chiusura"] > x["max20"] and x["volume_forte"] and a["veloce"] > a["lenta"] and x["ora_in_salita"] \
        and a["rsi"] < 78


def uscita_atr(stop_atr, inseguimento_atr, con_trend=True):
    def uscita(pos, prezzo, d):
        a = d[0]
        entrata = pos["prezzo_acquisto"]
        distanza = min(max(stop_atr * pos["atr"], entrata * 0.015), entrata * 0.05)
        if prezzo <= entrata - distanza:
            return True
        if pos["massimo"] >= entrata + distanza and prezzo <= pos["massimo"] - max(inseguimento_atr * pos["atr"],
                                                                                    entrata * 0.01):
            return True
        return con_trend and a["veloce"] < a["lenta"] * 0.995
    return uscita


def rimbalzo(d):
    return d[1]["chiusura"] > d[1]["ema200"] and d[1]["rsi2"] <= 5


def uscita_rimbalzo(pos, prezzo, d):
    return d[1]["chiusura"] > d[1]["sma5"] or prezzo <= pos["prezzo_acquisto"] * 0.97


def trend_lento(d):
    a, x = d
    return x["ora_in_salita"] and x["chiusura"] > x["ema200"] and a["crescita_24h"] > 2 and a["veloce"] > a["lenta"]


def uscita_lenta(pos, prezzo, d):
    return (prezzo <= pos["prezzo_acquisto"] * 0.95 or prezzo <= pos["massimo"] * 0.96
            or d[1]["chiusura"] < d[1]["ema200"])


def strategie():
    forza = lambda d: d[0]["crescita_6h"]
    senza_ferma = dict(CFG, max_ore_ferma=10 ** 6)
    larghe = dict(senza_ferma, presa_guadagno_percento=10 ** 6, stop_perdita_percento=4,
                  attiva_protezione_guadagno_percento=3, calo_dal_massimo_percento=2)
    return {
        "A. Regole di adesso": lambda: attuali(CFG),
        "B. Adesso senza 'ferma 2 ore'": lambda: attuali(senza_ferma),
        "C. Senza 'ferma' e uscite larghe": lambda: attuali(larghe),
        "D. Rottura con volume + filtro Bitcoin": lambda: nuove(CFG, rottura, uscita_atr(2, 3), forza),
        "E. Rimbalzo RSI-2": lambda: nuove(CFG, rimbalzo, uscita_rimbalzo, forza, filtro_btc=False),
        "F. Trend lento, pochi scambi": lambda: nuove(CFG, trend_lento, uscita_lenta, forza),
    }


def simula(mondo, passo, da, a):
    stato = {"capitale": 50, "saldo": 50, "posizioni": {}, "operazioni": [], "pause": {}, "da_inviare": [],
             "storico": [], "commissioni_totali": 0}
    vendite = vinte = acquisti = 0
    for t in range(da, a, QUARTO):
        mondo.t = t
        bot.time.time = lambda: t / 1000
        monete = mondo.prezzi()
        stato["operazioni"].clear()
        passo(mondo, stato, monete, t / 1000)
        for o in stato["operazioni"]:
            if o["tipo"] == "vendita":
                vendite += 1
                vinte += "Risultato finale: -" not in o["dettaglio"]
            else:
                acquisti += 1
        stato["da_inviare"].clear()
    valore = stato["saldo"] + sum(p["quantita"] * p["prezzo_attuale"] for p in stato["posizioni"].values())
    return valore, acquisti + vendite, vinte, vendite, stato["commissioni_totali"]


def esegui(mercato, storia, fine):
    mondo = Mondo(mercato, storia, fine)
    fine = fine // QUARTO * QUARTO
    inizio = fine - GIORNI * 86400000
    meta = fine - GIORNI // 2 * 86400000
    print(f"RIS monete={len(storia)} candele={sum(map(len, storia.values()))} giorni={GIORNI}")
    for nome, crea in strategie().items():
        tutto = simula(mondo, crea(), inizio, fine)
        prima = simula(mondo, crea(), inizio, meta)
        dopo = simula(mondo, crea(), meta, fine)
        print(f"RIS {nome}: finale={tutto[0]:.2f} operazioni={tutto[1]} vinte={tutto[2]}/{tutto[3]} "
              f"commissioni={tutto[4]:.2f} | prima settimana={prima[0]:.2f} seconda={dopo[0]:.2f}")
    mondo.t = inizio
    p0 = mondo.prezzi().get("BTC-EUR")
    mondo.t = fine
    p1 = mondo.prezzi().get("BTC-EUR")
    if p0 and p1:
        print(f"RIS Confronto: 35 euro in Bitcoin e basta = {15 + 35 * p1['vendi'] / p0['compra']:.2f}")


if __name__ == "__main__":
    esegui(*scarica_tutto())
