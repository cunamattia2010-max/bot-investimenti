import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bot
cfg = json.loads((bot.ROOT / "config.json").read_text())
m = bot.mercato()
print("ELENCO totale", len(m), ", ".join(m[c]["moneta"] for c in bot.liquide_in_ordine(cfg, m)))
