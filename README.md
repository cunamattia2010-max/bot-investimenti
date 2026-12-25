# bot-investimenti
Simulatore con soldi **virtuali** e prezzi veri di Revolut X. Non invia ordini reali.

- Le regole si cambiano in `config.json`.
- Il bot gira con GitHub Actions ogni 10 minuti (avviato da cron-job.org) e avvisa su Telegram quando compra o vende.
- La pagina è in `docs/` (GitHub Pages).
- Prova locale: `python3 -m unittest discover tests`
