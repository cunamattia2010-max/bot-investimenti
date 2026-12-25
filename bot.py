"""Simulatore di investimento: prezzi veri di Kraken, soldi finti. Nessun ordine reale."""
import base64
import hashlib
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "docs" / "data.json"
API = "https://api.kraken.com/0/public/"
# valute e stablecoin: non hanno senso per cercare crescita
ESCLUSE = {"USDT", "USDC", "DAI", "EURT", "EURC", "PYUSD", "TUSD", "USDG", "RLUSD", "USDS", "USDE",
           "FDUSD", "EURQ", "USDQ", "USDR", "EURR", "EUROP", "GBP", "USD", "CHF", "CAD", "AUD",
           "JPY", "ZGBP", "ZUSD", "PAXG", "XAUT"}


def scarica(url, dati=None):
    richiesta = urllib.request.Request(url, data=dati, headers={"User-Agent": "bot-investimenti"})
    with urllib.request.urlopen(richiesta, timeout=30) as risposta:
        return json.load(risposta)


def kraken(metodo, **parametri):
    risposta = scarica(API + metodo + "?" + urllib.parse.urlencode(parametri))
    if risposta.get("error"):
        raise RuntimeError(f"Kraken: {risposta['error']}")
    return risposta["result"]


def mercato():
    """Tutte le coppie in euro, con prezzo di acquisto, di vendita e volume."""
    coppie = kraken("AssetPairs")
    prezzi = kraken("Ticker")
    risultato = {}
    for chiave, info in coppie.items():
        nome = info.get("wsname", "")
        if not nome.endswith("/EUR") or info.get("status", "online") != "online" or chiave not in prezzi:
            continue
        moneta = nome.split("/")[0]
        if moneta in ESCLUSE:
            continue
        t = prezzi[chiave]
        risultato[chiave] = {
            "moneta": "BTC" if moneta == "XBT" else moneta,
            "compra": float(t["a"][0]),
            "vendi": float(t["b"][0]),
            "volume_euro": float(t["v"][1]) * float(t["p"][1]),
        }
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
    risultato = kraken("OHLC", pair=coppia, interval=minuti)
    candele = next(v for k, v in risultato.items() if k != "last")[:-1]
    if len(candele) < 72 * ora:
        return None
    chiusure = [float(c[4]) for c in candele]
    volumi = [float(c[6]) for c in candele]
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
    in_salita = a["prezzo"] > a["veloce"] > a["lenta"]
    if not in_salita or not 45 <= a["rsi"] <= 78:
        return None
    if not 0.5 <= a["crescita_24h"] <= 20 or a["crescita_6h"] <= 0 or a["spinta_volume"] < 0.7:
        return None
    return a["crescita_6h"] + a["crescita_24h"] / 3 + min(a["spinta_volume"], 4)


def euro(x):
    return f"{x:.2f}".replace(".", ",") + " €"


def perc(x):
    return f"{x:+.2f}".replace(".", ",") + "%"


def dettaglio_vendita(spesa, comm_acquisto, comm_vendita, esito):
    """Separa quanto ha fatto il prezzo da quanto sono costate le commissioni."""
    totale = comm_acquisto + comm_vendita
    lordo = esito + totale
    return (f"Movimento del prezzo: {euro(lordo)} ({perc(lordo / spesa * 100)})\n"
            f"Commissioni: {euro(totale)} ({perc(-totale / spesa * 100)}), di cui "
            f"{euro(comm_acquisto)} all'acquisto e {euro(comm_vendita)} alla vendita\n"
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
        motivo = None
        if variazione <= -cfg["stop_perdita_percento"]:
            motivo = f"il prezzo è sceso del {-variazione:.1f}% dall'acquisto: limito la perdita."
        elif variazione >= cfg["presa_guadagno_percento"]:
            motivo = f"il prezzo è salito del {variazione:.1f}%: incasso il guadagno."
        elif guadagno_massimo >= cfg["attiva_protezione_guadagno_percento"] and calo >= cfg["calo_dal_massimo_percento"]:
            motivo = f"era salito e ora ha perso il {calo:.1f}% dal massimo: proteggo il risultato."
        else:
            a = analizza(coppia, cfg["minuti_candela"])
            if a and a["veloce"] < a["lenta"] * 0.995:
                motivo = "l'andamento si è girato al ribasso."
            elif (ora - pos.get("aperta", 0) >= cfg["max_ore_ferma"] * 3600
                  and variazione < cfg["guadagno_minimo_per_tenere_percento"]):
                motivo = f"è ferma da oltre {cfg['max_ore_ferma']} ore: libero i soldi per cercare di meglio."
        if not motivo:
            continue
        vendi(stato, cfg, coppia, prezzo, 1, motivo, adesso, ora)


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
             f"Commissione: {euro(commissione)} ({perc(cfg['commissione_percento'])[1:]}), inclusa nell'importo")


def liquide_in_ordine(cfg, monete):
    return sorted((c for c, m in monete.items() if m["volume_euro"] >= cfg["volume_minimo_24h_euro"]),
                  key=lambda c: monete[c]["volume_euro"], reverse=True)[:cfg["monete_da_analizzare"]]


def forza(a):
    """Quanto è forte una moneta adesso (può essere negativo)."""
    return (a["crescita_6h"] + a["crescita_24h"] / 3 + min(a["spinta_volume"], 4) / 2
            + (a["veloce"] / a["lenta"] - 1) * 200)


def azione_forzata(stato, cfg, monete, adesso, ora):
    """Regola scelta dalla proprietaria: a ogni controllo almeno un movimento."""
    voti = {}
    for coppia in set(liquide_in_ordine(cfg, monete)) | (set(stato["posizioni"]) & set(monete)):
        try:
            a = analizza(coppia, cfg["minuti_candela"])
        except Exception as errore:
            print(f"Analisi saltata per {coppia}: {errore}")
            continue
        time.sleep(1)
        if a:
            voti[coppia] = forza(a)
    spesa = int(min(cfg["importo_azione_forzata"], stato["saldo"] - cfg["saldo_minimo"]) * 100) / 100
    posto = len(stato["posizioni"]) < cfg["max_posizioni"]
    comprabili = [c for c in liquide_in_ordine(cfg, monete)
                  if c in voti and (c in stato["posizioni"] or (posto and stato["pause"].get(c, 0) <= ora))
                  and (monete[c]["compra"] - monete[c]["vendi"]) / monete[c]["compra"] <= 0.01]
    migliore = max(comprabili, key=voti.get, default=None) if spesa >= cfg["acquisto_minimo"] else None
    tenute = [c for c in stato["posizioni"] if c in monete]
    if not tenute and not migliore and spesa >= cfg["acquisto_minimo"]:
        # non ho niente e sono tutte in pausa: per non stare fermo ignoro la pausa
        migliore = max((c for c in voti if c in monete), key=voti.get, default=None)
    if migliore and (voti[migliore] > 0 or not tenute):
        compra(stato, cfg, migliore, monete[migliore], spesa,
               "mossa obbligatoria: è la più forte che posso comprare adesso.", adesso, ora)
    elif tenute:
        peggiore = min(tenute, key=lambda c: voti.get(c, 0))
        prezzo = monete[peggiore]["vendi"]
        frazione = 0.5 if stato["posizioni"][peggiore]["quantita"] * prezzo >= 8 else 1
        quanto = "metà" if frazione < 1 else "tutto"
        vendi(stato, cfg, peggiore, prezzo, frazione,
              f"mossa obbligatoria: è la più debole che ho, ne vendo {quanto}.", adesso, ora)


def disponibile(stato, cfg):
    """Quanto si può spendere (commissione compresa) senza toccare il saldo minimo."""
    spesa = min(cfg["importo_per_acquisto"], stato["saldo"] - cfg["saldo_minimo"])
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
        time.sleep(1)  # rispetta i limiti di Kraken
        voto = punteggio(a) if a else None
        if voto is not None:
            candidate.append((voto, coppia, a))
    for _, coppia, a in sorted(candidate, reverse=True):
        spesa = disponibile(stato, cfg)
        if len(stato["posizioni"]) >= cfg["max_posizioni"] or spesa < cfg["acquisto_minimo"]:
            break
        compra(stato, cfg, coppia, monete[coppia], spesa,
               f"è in salita ({a['crescita_24h']:+.1f}% in 24 ore, {a['crescita_6h']:+.1f}% in 6 ore) "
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


def carica(cfg):
    if STATE.exists():
        stato = json.loads(STATE.read_text(encoding="utf-8"))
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
    ultima = stato["operazioni"][0] if stato["operazioni"] else None
    vendite(stato, cfg, monete, adesso, ora)
    acquisti(stato, cfg, monete, adesso, ora)
    if cfg.get("almeno_una_azione") and (stato["operazioni"][0] if stato["operazioni"] else None) is ultima:
        azione_forzata(stato, cfg, monete, adesso, ora)
    stato["valore_totale"] = round(stato["saldo"] + sum(
        p["quantita"] * p["prezzo_attuale"] for p in stato["posizioni"].values()), 2)
    stato["saldo_minimo"] = cfg["saldo_minimo"]
    stato["ultimo_controllo"] = adesso
    stato["storico"] = (stato["storico"] + [[adesso, stato["valore_totale"]]])[-700:]


def main():
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    stato = carica(cfg)
    ciclo(stato, cfg)
    invia_messaggi(stato)
    del stato["da_inviare"][:-50]
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(stato, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Analizzate {stato['analizzate']} monete. Saldo {euro(stato['saldo'])}, "
          f"valore totale {euro(stato['valore_totale'])}.")


if __name__ == "__main__":
    main()
