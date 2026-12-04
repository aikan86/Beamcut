# BeamCut bot

Genera 3 bozze a settimana per Instagram (@_beamcut_) con foto AI e **file laser SVG**, le manda su Telegram per l'approvazione e pubblica su Instagram.

- `python bot.py sample 3` → 3 prove in `samples/` (foto + SVG), senza Telegram
- Workflow GitHub: `generate.yml` (lun/mer/ven 9:00), `poll.yml` (legge Telegram ogni 10 min), `refresh-token.yml` (rinnova token Instagram)

Secrets richiesti (Settings → Secrets and variables → Actions): `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `IG_ACCESS_TOKEN`, `GH_PAT`.

File SVG: rosso = taglio, blu = bordo del pezzo grezzo (non tagliare), nero = incisione.
