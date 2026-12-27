"""Simulatore di investimento: prezzi veri di Revolut X, soldi finti. Nessun ordine reale."""
import base64
import functools
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "docs" / "data.json"
API = "https://revx.revolut.com/api/1.0/public/"
# valute e stablecoin: non hanno senso per cercare crescita
ESCLUSE = {"USDT", "USDC", "DAI", "EURT", "EURC", "PYUSD", "TUSD", "USDG", "RLUSD", "USDS", "USDE",
           "FDUSD", "EURQ", "USDQ", "USDR", "EURR", "EUROP", "GBP", "USD", "CHF", "CAD", "AUD",
           "JPY", "ZGBP", "ZUSD", "PAXG", "XAUT"}


def scarica(url, dati=None):
    richiesta = urllib.request.Request(url, data=dati, headers={"User-Agent": "bot-investimenti"})
    with urllib.request.urlopen(richiesta, timeout=30) as risposta:
        return json.load(risposta)


def revolut(percorso, **parametri):
    """Dati pubblici di Revolut X: non serve un conto. Al massimo una richiesta al secondo."""
    url = API + percorso + "?" + urllib.parse.urlencode(dict(parametri, region="EEA"))
    for tentativo in range(3):
        time.sleep(1.1)
        try:
            return scarica(url)["data"]
        except urllib.error.HTTPError as errore:
            if errore.code != 429 or tentativo == 2:
                raise
            time.sleep(5)


def mercato():
    """Tutte le monete di Revolut X. Quelle quotate solo in dollari vengono convertite in euro."""
    righe = {t.get("symbol", "").replace("/", "-"): t for t in revolut("tickers")}
    # cambio dollaro/euro ricavato dal prezzo di Bitcoin nelle due valute
    cambio = None
    if "BTC-EUR" in righe and "BTC-USD" in righe:
        cambio = float(righe["BTC-EUR"]["bid"]) / float(righe["BTC-USD"]["bid"])
    risultato = {}
    for nome, t in righe.items():
        moneta, _, valuta = nome.partition("-")
        if valuta == "EUR":
            tasso = 1
        elif valuta == "USD" and cambio and f"{moneta}-EUR" not in righe:
            tasso = cambio
        else:
            continue
        compra, vendi_a = float(t.get("ask") or 0) * tasso, float(t.get("bid") or 0) * tasso
        if moneta in ESCLUSE or compra <= 0 or vendi_a <= 0:
            continue
        volume = float(t.get("quote_volume_24h") or 0) * tasso or float(t.get("volume_24h") or 0) * vendi_a
        risultato[nome] = {"moneta": moneta, "compra": compra, "vendi": vendi_a, "volume_euro": volume}
    if not risultato:
        raise RuntimeError("Revolut X non ha restituito monete.")
    return risultato


def media(valori, periodo):
    k = 2 / (periodo + 1)
    m = valori[0]
    for v in valori[1:]:
        m = v * k + m * (1 - k)
    return m


def rsi(chiusure, periodo=14):
    diff = [b - a for a, b in zip(chiusure[-periodo - 1:], chiusure[-periodo:])]
    su = sum(d for d in diff if d > 0)
    giu = -sum(d for d in diff if d < 0)
    return 100 * su / (su + giu) if su + giu else 50


def analizza(coppia, minuti=15):
    """Indicatori calcolati sulle candele già chiuse."""
    ora = 60 // minuti  # candele in un'ora
    adesso_ms = int(time.time() * 1000)
    candele = revolut("candles/" + coppia, interval=minuti, since=adesso_ms - 4 * 86400 * 1000, until=adesso_ms)
    candele = sorted((c for c in candele if int(c["start"]) + minuti * 60000 <= adesso_ms),
                     key=lambda c: int(c["start"]))
    if len(candele) < 72 * ora:
        return None
    chiusure = [float(c["close"]) for c in candele]
    volumi = [float(c["volume"]) for c in candele]
    media_volume = sum(volumi[-72 * ora:]) / (72 * ora)
    return {
        "prezzo": chiusure[-1],
        "veloce": media(chiusure[-100:], 12),
        "lenta": media(chiusure[-200:], 48),
        "rsi": rsi(chiusure),
        "crescita_24h": (chiusure[-1] / chiusure[-24 * ora - 1] - 1) * 100,
        "crescita_6h": (chiusure[-1] / chiusure[-6 * ora - 1] - 1) * 100,
        "spinta_volume": (sum(volumi[-6 * ora:]) / (6 * ora)) / media_volume if media_volume else 0,
    }


def punteggio(a):
    """None = non comprare. Più alto = occasione migliore."""
    in_salita = a["prezzo"] > a["lenta"] and a["veloce"] > a["lenta"]
    if not in_salita or not 40 <= a["rsi"] <= 78:
        return None
    if not -1 <= a["crescita_24h"] <= 25 or a["crescita_6h"] <= 0 or a["spinta_volume"] < 0.4:
        return None
    return a["crescita_6h"] + a["crescita_24h"] / 3 + min(a["spinta_volume"], 4)


def regole(cfg):
    """La tabella delle regole mostrata nella pagina: si aggiorna da sola quando cambia config.json.
    Le soglie di acquisto sono quelle scritte in punteggio()."""
    n = lambda x: f"{x:g}".replace(".", ",")
    righe = [
        ("Soldi di partenza", f"{n(cfg['capitale_iniziale'])} € virtuali"),
        ("Saldo sempre da parte", f"almeno {n(cfg['saldo_minimo'])} €"),
        ("Obbligo di investire", "nessuno: compra solo se una moneta supera tutte le condizioni"),
        ("Monete controllate", "tutte quelle di Revolut X (quelle in dollari convertite in euro)"),
        ("Monete insieme", f"fino a {cfg['max_posizioni']}"),
        ("Soldi per ogni acquisto", f"da {n(cfg['acquisto_minimo'])} € a {n(cfg['importo_massimo'])} €: "
                                    "di più se l'occasione è forte"),
        ("Importo dimezzato", "se la moneta è già salita molto o ha prezzi di acquisto e vendita distanti"),
        ("Commissione", f"{n(cfg['commissione_percento'])}% a ogni acquisto e vendita"),
        ("Compra: andamento", "prezzo in salita (sopra la sua media, e media breve sopra media lunga)"),
        ("Compra: forza (RSI)", "tra 40 e 78"),
        ("Compra: ultime 24 ore", "tra -1% e +25%"),
        ("Compra: ultime 6 ore", "in aumento"),
        ("Compra: scambi", "almeno 0,4 volte la media"),
        ("Compra: differenza tra prezzo di acquisto e vendita", "al massimo 1%"),
        ("Vende: perdita", f"se scende del {n(cfg['stop_perdita_percento'])}% dall'acquisto"),
        ("Vende: protegge il guadagno", f"dopo almeno +{n(cfg['attiva_protezione_guadagno_percento'])}%, "
                                        f"se perde il {n(cfg['calo_dal_massimo_percento'])}% dal massimo"),
        ("Vende in parte: guadagno", f"a +{n(cfg['vendita_parziale_da_percento'])}% incassa il 50% o il 75%, "
                                     "secondo quanto è ancora forte"),
        ("Vende in parte: andamento", "se peggiora un poco, vende il 75%"),
        ("Vende tutto: andamento", "se si gira nettamente al ribasso"),
        ("Guadagno fisso da incassare", f"{n(cfg['presa_guadagno_percento'])}%" if cfg["presa_guadagno_percento"]
         else "nessuno: lascia correre chi sale"),
        ("Vende le monete ferme", f"dopo {cfg['max_ore_ferma']} ore" if cfg["max_ore_ferma"] else "no"),
        ("Dopo una vendita", f"non ricompra la stessa moneta per {n(cfg['ore_pausa_dopo_vendita'])} ora"),
    ]
    if cfg.get("al_contrario"):
        rovescio = {
            "Compra: andamento": "prezzo in DISCESA (sotto la sua media, e media breve sotto media lunga)",
            "Compra: forza (RSI)": "tra 22 e 60",
            "Compra: ultime 24 ore": "tra -25% e +1%",
            "Compra: ultime 6 ore": "in calo",
            "Soldi per ogni acquisto": f"da {n(cfg['acquisto_minimo'])} € a {n(cfg['importo_massimo'])} €: "
                                       "di più se la discesa è forte",
            "Importo dimezzato": "se la moneta è già scesa molto o ha prezzi di acquisto e vendita distanti",
            "Vende: perdita": f"tutto se SALE del {n(cfg['stop_perdita_percento'])}% dall'acquisto",
            "Vende: protegge il guadagno": f"dopo almeno -{n(cfg['attiva_protezione_guadagno_percento'])}%, "
                                           f"se risale del {n(cfg['calo_dal_massimo_percento'])}% dal minimo",
            "Vende in parte: guadagno": f"a -{n(cfg['vendita_parziale_da_percento'])}% vende il 50% o il 75%",
            "Vende in parte: andamento": "se risale un poco, vende il 75%",
            "Vende tutto: andamento": "se si gira nettamente al rialzo",
            "Guadagno fisso da incassare": "nessuno",
        }
        nomi = {"Vende: perdita": "Vende: prezzo in salita", "Vende: protegge il guadagno": "Vende: rimbalzo",
                "Vende in parte: guadagno": "Vende in parte: prezzo in discesa"}
        righe = [("Modalità", "AL CONTRARIO")] + [(nomi.get(k, k), rovescio.get(k, v)) for k, v in righe]
    return [list(r) for r in righe]


def importo(cfg, a, m):
    """Quanto investire: più l'occasione è forte, più soldi. Meno se la moneta è rischiosa."""
    forza = min(max(punteggio(a) / 10, 0), 1)
    cifra = cfg["acquisto_minimo"] + (cfg["importo_massimo"] - cfg["acquisto_minimo"]) * forza
    if (m["compra"] - m["vendi"]) / m["compra"] > 0.005:  # prezzi di acquisto e vendita distanti
        cifra /= 2
    if a["rsi"] > 70 or a["crescita_24h"] > 15:  # è già salita molto
        cifra /= 2
    return max(cfg["acquisto_minimo"], round(cifra * 2) / 2)  # a passi di 50 centesimi


def specchio(a):
    """Capovolge gli indicatori: ciò che scende appare come se salisse (regole al contrario)."""
    if not a:
        return a
    l = a["lenta"]
    return dict(a, prezzo=l * l / a["prezzo"], veloce=l * l / a["veloce"], rsi=100 - a["rsi"],
                crescita_24h=-a["crescita_24h"], crescita_6h=-a["crescita_6h"])


def vista(cfg, a):
    return specchio(a) if cfg.get("al_contrario") else a


def euro(x):
    return f"{x:.2f}".replace(".", ",") + " €"


def comm(x):
    return f"{x:.3f}".replace(".", ",") + " €"


def perc(x):
    return f"{x:+.2f}".replace(".", ",") + "%"


def dettaglio_vendita(spesa, comm_acquisto, comm_vendita, esito):
    """Separa quanto ha fatto il prezzo da quanto sono costate le commissioni."""
    totale = comm_acquisto + comm_vendita
    lordo = esito + totale
    return (f"Movimento del prezzo: {euro(lordo)} ({perc(lordo / spesa * 100)})\n"
            f"Commissioni: {comm(totale)} ({perc(-totale / spesa * 100)}), di cui "
            f"{comm(comm_acquisto)} all'acquisto e {comm(comm_vendita)} alla vendita\n"
            f"Risultato finale: {euro(esito)} ({perc(esito / spesa * 100)})")


def registra(stato, tipo, moneta, importo, prezzo, motivo, adesso, commissione, dettaglio):
    stato["operazioni"].insert(0, {"quando": adesso, "tipo": tipo, "moneta": moneta,
                                   "euro": round(importo, 2), "prezzo": prezzo, "motivo": motivo,
                                   "commissione": round(commissione, 4), "dettaglio": dettaglio})
    stato["commissioni_totali"] += commissione
    del stato["operazioni"][200:]
    icona = "🟢 HO COMPRATO" if tipo == "acquisto" else "🔴 HO VENDUTO"
    stato["da_inviare"].append(f"{icona} {moneta} per {euro(importo)} (soldi virtuali)\n"
                               f"Prezzo: {prezzo:g} €\n{dettaglio}\nPerché: {motivo}\nSaldo libero: {euro(stato['saldo'])}")


def vendite(stato, cfg, monete, adesso, ora):
    for coppia, pos in list(stato["posizioni"].items()):
        if coppia not in monete:
            continue
        prezzo = monete[coppia]["vendi"]
        pos["massimo"] = max(pos["massimo"], prezzo)
        pos["prezzo_attuale"] = prezzo
        variazione = (prezzo / pos["prezzo_acquisto"] - 1) * 100
        guadagno_massimo = (pos["massimo"] / pos["prezzo_acquisto"] - 1) * 100
        calo = (1 - prezzo / pos["massimo"]) * 100
        contrario = cfg.get("al_contrario")
        if contrario:  # tutto capovolto: il "guadagno" per le regole è quando il prezzo scende
            pos["minimo"] = min(pos.get("minimo", prezzo), prezzo)
            variazione = -variazione
            guadagno_massimo = (1 - pos["minimo"] / pos["prezzo_acquisto"]) * 100
            calo = (prezzo / pos["minimo"] - 1) * 100
        motivo, frazione = None, 1
        if variazione <= -cfg["stop_perdita_percento"]:
            motivo = (f"il prezzo è salito del {-variazione:.1f}% dall'acquisto: vendo." if contrario else
                      f"il prezzo è sceso del {-variazione:.1f}% dall'acquisto: limito la perdita.")
        elif cfg["presa_guadagno_percento"] and variazione >= cfg["presa_guadagno_percento"]:
            motivo = f"il prezzo è salito del {variazione:.1f}%: incasso il guadagno."
        elif guadagno_massimo >= cfg["attiva_protezione_guadagno_percento"] and calo >= cfg["calo_dal_massimo_percento"]:
            motivo = (f"era sceso e ora è risalito del {calo:.1f}% dal minimo: vendo." if contrario else
                      f"era salito e ora ha perso il {calo:.1f}% dal massimo: proteggo il risultato.")
        elif not pos.get("parziale") and variazione >= cfg["vendita_parziale_da_percento"]:
            a = vista(cfg, analizza(coppia, cfg["minuti_candela"]))
            forte = a and a["veloce"] > a["lenta"] and a["crescita_6h"] > 0
            frazione = 0.5 if forte else 0.75
            motivo = (f"è sceso del {variazione:.1f}%: vendo il {frazione:.0%} e tengo il resto." if contrario else
                      f"è salito del {variazione:.1f}%: incasso il {frazione:.0%} e lascio correre il resto.")
        else:
            a = vista(cfg, analizza(coppia, cfg["minuti_candela"]))
            # ribasso netto: vendo tutto; ribasso leggero: vendo una parte, una volta sola
            if a and a["veloce"] < a["lenta"] * 0.985:
                motivo = f"l'andamento si è girato nettamente al {'rialzo' if contrario else 'ribasso'}."
            elif a and a["veloce"] < a["lenta"] * 0.995 and not pos.get("parziale"):
                frazione = 0.75
                motivo = f"l'andamento sta {'risalendo' if contrario else 'peggiorando'}: vendo il 75% e tengo il resto."
            elif (cfg["max_ore_ferma"] and ora - pos.get("aperta", 0) >= cfg["max_ore_ferma"] * 3600
                  and variazione < cfg["guadagno_minimo_per_tenere_percento"]):
                motivo = f"è ferma da oltre {cfg['max_ore_ferma']} ore: libero i soldi per cercare di meglio."
        if not motivo:
            continue
        # se una delle due parti sarebbe troppo piccola, vende tutto
        if frazione < 1 and pos["quantita"] * prezzo * min(frazione, 1 - frazione) < cfg["acquisto_minimo"]:
            frazione, motivo = 1, motivo.split(":")[0] + ": la somma è piccola, vendo tutto."
        vendi(stato, cfg, coppia, prezzo, frazione, motivo, adesso, ora)


def vendi(stato, cfg, coppia, prezzo, frazione, motivo, adesso, ora):
    """Vende tutta la posizione (frazione 1) o solo una parte."""
    pos = stato["posizioni"][coppia]
    quantita = pos["quantita"] * frazione
    spesa = pos["costo"] * frazione
    comm_acquisto = pos["commissione_acquisto"] * frazione
    comm_vendita = quantita * prezzo * cfg["commissione_percento"] / 100
    incasso = quantita * prezzo - comm_vendita
    stato["saldo"] += incasso
    if frazione >= 1:
        del stato["posizioni"][coppia]
        stato["pause"][coppia] = ora + cfg["ore_pausa_dopo_vendita"] * 3600
    else:
        pos["parziale"] = True
        pos["quantita"] -= quantita
        pos["costo"] -= spesa
        pos["commissione_acquisto"] -= comm_acquisto
    registra(stato, "vendita", pos["moneta"], incasso, prezzo, motivo, adesso, comm_vendita,
             dettaglio_vendita(spesa, comm_acquisto, comm_vendita, incasso - spesa))


def compra(stato, cfg, coppia, m, spesa, motivo, adesso, ora):
    """Apre una posizione nuova o aggiunge soldi a una che c'è già."""
    commissione = spesa * cfg["commissione_percento"] / 100
    quantita = (spesa - commissione) / m["compra"]
    stato["saldo"] -= spesa
    pos = stato["posizioni"].get(coppia)
    if pos:
        pos["quantita"] += quantita
        pos["costo"] += spesa
        pos["commissione_acquisto"] += commissione
        pos["prezzo_acquisto"] = (pos["costo"] - pos["commissione_acquisto"]) / pos["quantita"]
    else:
        stato["posizioni"][coppia] = {"moneta": m["moneta"], "quantita": quantita, "costo": spesa,
                                      "prezzo_acquisto": m["compra"], "prezzo_attuale": m["vendi"],
                                      "massimo": m["compra"], "aperta": ora,
                                      "commissione_acquisto": commissione}
    registra(stato, "acquisto", m["moneta"], spesa, m["compra"], motivo, adesso, commissione,
             f"Commissione: {comm(commissione)} ({perc(cfg['commissione_percento'])[1:]}), inclusa nell'importo")


def liquide_in_ordine(cfg, monete):
    return sorted((c for c, m in monete.items() if m["volume_euro"] >= cfg["volume_minimo_24h_euro"]),
                  key=lambda c: monete[c]["volume_euro"], reverse=True)[:cfg["monete_da_analizzare"]]


def disponibile(stato, cfg):
    """Quanto si può spendere (commissione compresa) senza toccare il saldo minimo."""
    spesa = min(cfg["importo_massimo"], stato["saldo"] - cfg["saldo_minimo"])
    return int(spesa * 100) / 100


def acquisti(stato, cfg, monete, adesso, ora):
    liquide = liquide_in_ordine(cfg, monete)
    stato["analizzate"] = len(liquide)
    if len(stato["posizioni"]) >= cfg["max_posizioni"] or disponibile(stato, cfg) < cfg["acquisto_minimo"]:
        return
    candidate = []
    for coppia in liquide:
        if coppia in stato["posizioni"] or stato["pause"].get(coppia, 0) > ora:
            continue
        m = monete[coppia]
        if (m["compra"] - m["vendi"]) / m["compra"] > 0.01:  # differenza troppo alta
            continue
        try:
            a = analizza(coppia, cfg["minuti_candela"])
        except Exception as errore:
            print(f"Analisi saltata per {coppia}: {errore}")
            continue
        voto = punteggio(vista(cfg, a)) if a else None
        if voto is not None:
            candidate.append((voto, coppia, a))
    if not candidate:
        return
    # l'analisi di centinaia di monete dura minuti: si compra con i prezzi riletti adesso
    monete = mercato()
    for _, coppia, a in sorted(candidate, reverse=True):
        m = monete.get(coppia)
        if not m or (m["compra"] - m["vendi"]) / m["compra"] > 0.01:
            continue
        spesa = min(disponibile(stato, cfg), importo(cfg, vista(cfg, a), m))
        if len(stato["posizioni"]) >= cfg["max_posizioni"] or spesa < cfg["acquisto_minimo"]:
            break
        compra(stato, cfg, coppia, m, spesa,
               f"è in {'discesa' if cfg.get('al_contrario') else 'salita'} ({a['crescita_24h']:+.1f}% in 24 ore, {a['crescita_6h']:+.1f}% in 6 ore) "
               f"e gli scambi sono {a['spinta_volume']:.1f} volte la media.", adesso, ora)


def chiave_chat(token):
    return hashlib.sha256(token.encode()).digest()


def trova_chat(stato, token):
    """Il numero della chat viene salvato cifrato, perché il progetto è pubblico."""
    if os.environ.get("TELEGRAM_CHAT_ID"):
        return os.environ["TELEGRAM_CHAT_ID"].strip()
    chiave = chiave_chat(token)
    if stato.get("chat"):
        dati = base64.b64decode(stato["chat"])
        testo = bytes(a ^ b for a, b in zip(dati, chiave))
        if testo.lstrip(b"-").isdigit():
            return testo.decode()
    for u in scarica(f"https://api.telegram.org/bot{token}/getUpdates").get("result", []):
        chat = u.get("message", {}).get("chat", {})
        if chat.get("type") == "private":
            numero = str(chat["id"])
            stato["chat"] = base64.b64encode(bytes(a ^ b for a, b in zip(numero.encode(), chiave))).decode()
            stato["da_inviare"].insert(0, "✅ Collegamento riuscito! Ti scriverò solo quando compro o vendo "
                                          "(soldi virtuali).")
            return numero
    return None


def invia_messaggi(stato):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    if not token:
        print("Manca il segreto TELEGRAM_TOKEN.")
        return
    try:
        chat = trova_chat(stato, token)
        if not chat:
            print("Chat non trovata: apri il tuo bot su Telegram e scrivi 'ciao'.")
            return
        while stato["da_inviare"]:
            dati = urllib.parse.urlencode({"chat_id": chat, "text": stato["da_inviare"][0]}).encode()
            scarica(f"https://api.telegram.org/bot{token}/sendMessage", dati)
            stato["da_inviare"].pop(0)
        print("Telegram a posto.")
    except Exception as errore:  # non stampare l'indirizzo: contiene il token
        print(f"Telegram non raggiunto: {type(errore).__name__} {getattr(errore, 'code', '')}")


def carica(cfg, percorso):
    if percorso.exists():
        stato = json.loads(percorso.read_text(encoding="utf-8"))
    else:
        stato = {"capitale": cfg["capitale_iniziale"], "saldo": cfg["capitale_iniziale"], "posizioni": {},
                 "operazioni": [], "pause": {}, "da_inviare": [], "storico": []}
    # se cambia il capitale in config.json, la differenza si aggiunge (o toglie) al saldo
    stato["saldo"] += cfg["capitale_iniziale"] - stato["capitale"]
    stato["capitale"] = cfg["capitale_iniziale"]
    stato.setdefault("commissioni_totali", sum(o.get("commissione", 0) for o in stato["operazioni"]))
    return stato


def ciclo(stato, cfg):
    ora = time.time()
    adesso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    monete = mercato()
    vendite(stato, cfg, monete, adesso, ora)
    acquisti(stato, cfg, monete, adesso, ora)
    stato["valore_totale"] = round(stato["saldo"] + sum(
        p["quantita"] * p["prezzo_attuale"] for p in stato["posizioni"].values()), 2)
    stato["saldo_minimo"] = cfg["saldo_minimo"]
    stato["ultimo_controllo"] = adesso
    stato["regole"] = regole(cfg)
    stato["storico"] = (stato["storico"] + [[adesso, stato["valore_totale"]]])[-4500:]


# due portafogli separati, stessi prezzi: (nome, file, regole al contrario)
ESPERIMENTI = [("NORMALE", "data.json", False), ("AL CONTRARIO", "data-contrario.json", True)]


def main():
    global analizza
    base = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    originale = analizza
    analizza = functools.lru_cache(maxsize=None)(originale)  # ogni moneta si scarica una volta sola
    try:
        STATE.parent.mkdir(exist_ok=True)
        chat = None
        for nome, file, contrario in ESPERIMENTI:
            cfg = dict(base, al_contrario=contrario)
            percorso = STATE.with_name(file)
            stato = carica(cfg, percorso)
            stato["chat"] = stato.get("chat") or chat
            ciclo(stato, cfg)
            stato["da_inviare"] = [t if t.startswith("[") else f"[{nome}] {t}" for t in stato["da_inviare"]]
            invia_messaggi(stato)
            chat = stato.get("chat")
            del stato["da_inviare"][:-50]
            percorso.write_text(json.dumps(stato, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{nome}: analizzate {stato['analizzate']} monete. Saldo {euro(stato['saldo'])}, "
                  f"valore totale {euro(stato['valore_totale'])}.")
    finally:
        analizza = originale


if __name__ == "__main__":
    main()
