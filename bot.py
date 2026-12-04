#!/usr/bin/env python3
"""BeamCut Instagram autopilot.

Commands:
  python bot.py sample N      -> genera N post di prova in ./samples (foto + file laser SVG, niente Telegram/Instagram)
  python bot.py generate      -> crea una bozza e la manda su Telegram per l'approvazione
  python bot.py poll          -> legge i pulsanti premuti su Telegram e pubblica/rigenera/scarta
  python bot.py refresh-token -> rinnova il token Instagram (stampa il nuovo token su stdout)

Variabili d'ambiente: GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
IG_ACCESS_TOKEN, PUBLIC_BASE_URL (URL pubblico della cartella del repo, es.
https://raw.githubusercontent.com/<utente>/<repo>/main).
"""
import base64
import datetime as dt
import io
import json
import os
import random
import sys
import time
import uuid
from pathlib import Path

import requests
from PIL import Image

import design

ROOT = Path(__file__).resolve().parent
# i secret incollati a mano spesso hanno spazi o "a capo" in fondo: li togliamo
for _k in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "IG_ACCESS_TOKEN", "PUBLIC_BASE_URL"):
    if _k in os.environ:
        os.environ[_k] = os.environ[_k].strip()
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
STATE_FILE = ROOT / "state" / "state.json"
MEDIA_DIR = ROOT / "media"
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
IG = "https://graph.instagram.com/v23.0"


# ---------------------------------------------------------------- state
def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"tg_offset": 0, "drafts": {}, "history": []}


def save_state(st):
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- gemini
def gemini(model, body, retries=3):
    for i in range(retries):
        r = requests.post(GEMINI.format(model=model), json=body, timeout=180,
                          headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
        if r.status_code in (429, 500, 503) and i < retries - 1:
            time.sleep(20 * (i + 1))
            continue
        if r.status_code in (429, 500, 503) and model in FALLBACKS:
            return gemini(FALLBACKS[model], body, retries)
        r.raise_for_status()
        return r.json()


# modello di riserva se quello principale è sovraccarico
FALLBACKS = {"gemini-flash-latest": "gemini-flash-lite-latest"}


IDEA_PROMPT = """Sei il social media manager di {brand}, laboratorio artigianale italiano di incisione e taglio laser.
Inventa UN nuovo prodotto da mostrare su Instagram. Il titolare deve poterlo produrre subito dal file di taglio
che generiamo noi, quindi il pezzo è SEMPRE un singolo pezzo piatto, tagliato con una sagoma semplice e inciso sopra.
Sagome possibili (campo shape): "rect" (rettangolo, angoli arrotondati con corner_mm), "circle", "hexagon", "arch"
(rettangolo con la parte alta a semicerchio). Eventuale foro per anello/cordino/appendere (hole_mm 3-6, 0 = niente foro).
Materiali (campo material): betulla, noce, pioppo, mdf, pelle (tagliati al laser), ardesia, acciaio (solo incisione
su un pezzo grezzo già pronto: per l'ardesia usa rect o circle). Spessore 3-6 mm per il legno, 2 mm per la pelle.
Dimensione massima {max}x{max} cm. Niente scatole, niente pezzi a incastro o a più strati.
Tipologie tipiche: {types}
Temi possibili: {themes}
- incisione semplice e leggibile: una sagoma/illustrazione a linee nette + al massimo 2-3 parole brevi
- se c'è un nome personalizzato usa SEMPRE un nome maschile italiano (es. Marco, Luca, Davide, Matteo)
Data di oggi: {today} (se si avvicina una ricorrenza puoi usarla).
Idee già usate di recente, NON ripeterle: {history}

Rispondi solo con JSON:
{{
 "idea": "titolo breve in italiano",
 "design": {{"shape": "...", "width_mm": 0, "height_mm": 0, "corner_mm": 0, "hole_mm": 0,
            "material": "...", "thickness_mm": 0, "engrave_text": "testo inciso o stringa vuota",
            "motif": "in inglese: descrizione precisa del disegno da incidere (solo la grafica, senza il testo)"}},
 "scene": "in inglese: ambientazione della foto (superficie, oggetti di contorno, luce)",
 "caption": "didascalia Instagram in italiano, SENZA hashtag",
 "hashtags": ["da 4 a 6 hashtag scelti SOLO da questa lista: {pool}"]
}}
scene: ambientazione naturale e calda (tavolo in legno, foglie, tessuti, luce naturale morbida), profondità di campo
ridotta. Sullo sfondo NIENTE oggetti con scritte (fogli, schede, libri aperti, etichette, schermi).
caption: tono amichevole e caldo, 3-6 righe, max 3 emoji, NESSUN prezzo (lo aggiunge il titolare), invito a scrivere
in DM per personalizzarlo (chiudi con "Scrivimi in DM 📩"){site}. Gli hashtag vanno solo nel campo "hashtags".
"""


def new_idea(state):
    prompt = IDEA_PROMPT.format(
        brand=CFG["brand"], max=CFG["max_size_cm"],
        types="; ".join(CFG["product_types"]), themes="; ".join(CFG["themes"]),
        today=dt.date.today().isoformat(), history="; ".join(state["history"][-25:]) or "nessuna",
        pool=" ".join(CFG["hashtags"]["pool"]),
        site=(", link al sito " + CFG["site_url"]) if CFG["site_url"] else ", nessun link a siti esterni")
    # un tocco di casualità per variare
    prompt += f"\nSpunto casuale per oggi: {random.choice(CFG['product_types'])}, tema {random.choice(CFG['themes'])}."
    res = gemini(CFG["models"]["text"], {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 1.0},
    })
    data = json.loads(res["candidates"][0]["content"]["parts"][0]["text"])
    if isinstance(data, list):
        data = data[0]
    data["design"] = design.normalize(data["design"], CFG["max_size_cm"] * 10)
    data["design"]["title"] = data["idea"]
    data["caption"] = data["caption"].rstrip() + "\n\n" + hashtag_line(data.get("hashtags", []))
    if CFG.get("ai_disclaimer"):
        data["caption"] = data["caption"].rstrip() + "\n\n" + CFG["ai_disclaimer"]
    return data


def hashtag_line(chosen):
    """Hashtag fissi + quelli scelti dall'AI, ma solo se presenti nella lista approvata."""
    pool = CFG["hashtags"]["pool"]
    picked = [h for h in chosen if h in pool][:6]
    return " ".join(dict.fromkeys(CFG["hashtags"]["always"] + picked))


def _image_call(parts, aspect):
    res = gemini(CFG["models"]["image"], {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": aspect}},
    })
    for part in res["candidates"][0]["content"]["parts"]:
        inline = part.get("inlineData") or part.get("inline_data")
        if inline:
            return Image.open(io.BytesIO(base64.b64decode(inline["data"]))).convert("RGB")
    raise RuntimeError("Gemini non ha restituito un'immagine: " + json.dumps(res)[:500])


def make_art(d):
    """Disegno da incidere (bianco/nero) già messo in scala sul pezzo."""
    return design.fit_art(d, _image_call([{"text": design.art_prompt(d)}], design.art_aspect(d)))


LOOK = {
    "ardesia": "matte light grey laser etching on natural black slate with rough chipped edges",
    "acciaio": "fine dark laser marking on brushed stainless steel",
    "pelle": "darkened, slightly debossed laser engraving on natural tan leather, with clean dark laser-cut edges",
}


def make_photo(d, prev, scene):
    look = LOOK.get(d["material"], f"deep dark-brown burnished laser engraving on {d['material']} wood "
                                   "(birch plywood if betulla, walnut if noce, poplar plywood if pioppo, MDF if mdf), "
                                   "with dark brown slightly scorched laser-cut edges")
    edge = ("The red line is the laser-cut edge of the piece (and its hole), not a visible line."
            if d["cut"] else "The blue line is the edge of the blank piece, not a visible line.")
    prompt = (f"The attached image is the exact laser cutting file of a product. Create a photorealistic product "
              f"photograph, shot on a modern smartphone in natural light, of the finished piece: a single flat piece, "
              f"{d['width_mm']:.0f} x {d['height_mm']:.0f} mm, {d['thickness_mm']:.0f} mm thick, with exactly this "
              f"outline and exactly this engraved design and text (do not change, add or remove anything in the "
              f"design). The piece is one solid flat slab: the engraving is only on the surface, there are NO cut-outs, holes, "
              f"raised borders, frames or extra layers except those drawn in the file. {edge} The black areas are {look}. Scene: {scene} "
              "No papers, books, labels or screens with writing in the background. No watermark, no logo, no text "
              "overlays.")
    buf = io.BytesIO()
    prev.save(buf, "PNG")
    parts = [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(buf.getvalue()).decode()}},
             {"text": prompt}]
    return _image_call(parts, "4:5")

def add_logo(img):
    logo = Image.open(ROOT / "assets" / "logo.png").convert("RGBA")
    w = int(img.width * CFG["logo"]["width_ratio"])
    logo = logo.resize((w, w), Image.LANCZOS)
    m = int(img.width * CFG["logo"]["margin_ratio"])
    img = img.convert("RGBA")
    img.alpha_composite(logo, (img.width - w - m, img.height - w - m))
    return img.convert("RGB")


def build_post(state):
    """Idea -> disegno da incidere -> foto del pezzo fatta a partire dal disegno (così coincidono)."""
    idea = new_idea(state)
    art = make_art(idea["design"])
    img = add_logo(make_photo(idea["design"], design.preview(idea["design"], art), idea["scene"]))
    return idea, img, art


def save_files(base, idea, img, art):
    """Salva foto, file di taglio SVG e anteprima del disegno con lo stesso nome base."""
    img.save(f"{base}.jpg", "JPEG", quality=92)
    Path(f"{base}.svg").write_text(design.svg(idea["design"], art), encoding="utf-8")
    design.preview(idea["design"], art).save(f"{base}-disegno.png")
    art.save(f"{base}-incisione.png")


def final_caption(d):
    """Inserisce la riga del prezzo prima degli hashtag (o in fondo)."""
    if not d.get("price"):
        return d["caption"]
    price = d["price"].strip()
    if price.replace(",", ".").replace(".", "", 1).isdigit():
        price += " €"
    line = f"💰 A partire da {price}" if not price.lower().startswith(("a partire", "da ", "€", "prezzo")) else f"💰 {price}"
    lines = d["caption"].rstrip().split("\n")
    idx = next((i for i, l in enumerate(lines) if l.strip().startswith("#")), len(lines))
    return "\n".join(lines[:idx] + [line, ""] + lines[idx:]).replace("\n\n\n", "\n\n")


def looks_like_price(text):
    t = text.strip()
    return len(t) <= 40 and any(c.isdigit() for c in t) and "\n" not in t


# ---------------------------------------------------------------- telegram
def tg(method, **kw):
    files = kw.pop("files", None)
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}",
                      data=kw if files else None, json=None if files else kw, files=files, timeout=60)
    r.raise_for_status()
    return r.json()["result"]


def buttons(did):
    return {"inline_keyboard": [[
        {"text": "✅ Pubblica", "callback_data": f"pub:{did}"},
        {"text": "🔄 Rigenera", "callback_data": f"regen:{did}"},
        {"text": "❌ Scarta", "callback_data": f"skip:{did}"},
    ]]}


def send_draft(state, did):
    d = state["drafts"][did]
    path = ROOT / d["image"]
    price = "" if d.get("price") else "\n\n💰 Prezzo da aggiungere"
    caption = f"📝 Bozza: {d['idea']}\n\n{final_caption(d)}{price}"[:1024]
    msg = tg("sendPhoto", chat_id=os.environ["TELEGRAM_CHAT_ID"], caption=caption,
             reply_markup=json.dumps(buttons(did)), files={"photo": path.open("rb")})
    d["message_id"] = msg["message_id"]
    if d.get("svg"):
        dz = d["design"]
        tg("sendDocument", chat_id=os.environ["TELEGRAM_CHAT_ID"], reply_to_message_id=msg["message_id"],
           caption=(f"✂️ File laser: {dz['material']} {dz['thickness_mm']:g} mm, {dz['width_mm']:g} x {dz['height_mm']:g} mm. "
                    + ("Rosso = taglio" if dz["cut"] else "Blu = pezzo grezzo, non tagliare") + ", nero = incisione."),
           files={"document": (ROOT / d["svg"]).open("rb")})
    tg("sendMessage", chat_id=os.environ["TELEGRAM_CHAT_ID"], reply_to_message_id=msg["message_id"],
       text="Rispondi alla foto con il prezzo (es. 25 oppure 'da 25 €'). Se rispondi con un testo lungo, diventa la nuova didascalia.")


def store_draft(state, idea, img, art, did=None):
    did = did or uuid.uuid4().hex[:8]
    MEDIA_DIR.mkdir(exist_ok=True)
    base = f"media/{did}-{int(time.time())}"
    save_files(ROOT / base, idea, img, art)
    state["drafts"][did] = {"idea": idea["idea"], "design": idea["design"], "scene": idea["scene"],
                            "caption": idea["caption"], "image": base + ".jpg", "svg": base + ".svg",
                            "art": base + "-incisione.png", "status": "pending",
                            "created": dt.datetime.utcnow().isoformat()}
    state["history"].append(idea["idea"])
    return did


def cmd_generate():
    st = load_state()
    idea, img, art = build_post(st)
    did = store_draft(st, idea, img, art)
    send_draft(st, did)
    save_state(st)


# ---------------------------------------------------------------- instagram
def ig_publish(image_url, caption):
    tok = os.environ["IG_ACCESS_TOKEN"]
    r = requests.post(f"{IG}/me/media", data={"image_url": image_url, "caption": caption, "access_token": tok}, timeout=60)
    r.raise_for_status()
    cid = r.json()["id"]
    for _ in range(20):
        s = requests.get(f"{IG}/{cid}", params={"fields": "status_code", "access_token": tok}, timeout=30).json()
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") == "ERROR":
            raise RuntimeError(f"Instagram ha rifiutato l'immagine: {s}")
        time.sleep(5)
    r = requests.post(f"{IG}/me/media_publish", data={"creation_id": cid, "access_token": tok}, timeout=60)
    r.raise_for_status()
    mid = r.json()["id"]
    link = requests.get(f"{IG}/{mid}", params={"fields": "permalink", "access_token": tok}, timeout=30).json()
    return link.get("permalink", mid)


def cmd_refresh_token():
    r = requests.get(f"{IG}/refresh_access_token".replace("/v23.0", ""),
                     params={"grant_type": "ig_refresh_token", "access_token": os.environ["IG_ACCESS_TOKEN"]}, timeout=30)
    r.raise_for_status()
    print(r.json()["access_token"])


# ---------------------------------------------------------------- poll
def cmd_poll():
    st = load_state()
    chat = str(os.environ.get("TELEGRAM_CHAT_ID") or "")
    updates = tg("getUpdates", offset=st["tg_offset"], timeout=0)
    if not chat:  # primo avvio: risponde a chi scrive al bot con il suo chat id
        print(f"Bot: @{tg('getMe')['username']} - messaggi in arrivo: {len(updates)}")
        for u in updates:
            st["tg_offset"] = u["update_id"] + 1
            m = u.get("message")
            if m:
                tg("sendMessage", chat_id=m["chat"]["id"],
                   text=f"Ciao! 👋 Il tuo chat id è:\n\n{m['chat']['id']}\n\n"
                        "Copialo nel secret TELEGRAM_CHAT_ID del repository GitHub.")
        save_state(st)
        return
    for u in updates:
        st["tg_offset"] = u["update_id"] + 1
        save_state(st)  # non rielaborare un update se qualcosa fallisce dopo
        try:
            handle_update(st, u, chat)
        except Exception as e:  # avvisa su Telegram e continua
            tg("sendMessage", chat_id=chat, text=f"⚠️ Errore: {e}"[:4000])
        save_state(st)


def handle_update(st, u, chat):
    if "callback_query" in u:
        cq = u["callback_query"]
        if str(cq["message"]["chat"]["id"]) != chat:
            return
        tg("answerCallbackQuery", callback_query_id=cq["id"], text="Ricevuto, ci penso io…")
        action, did = cq["data"].split(":", 1)
        d = st["drafts"].get(did)
        if not d or d["status"] != "pending":
            tg("sendMessage", chat_id=chat, text="Questa bozza è già stata gestita.")
            return
        if action == "pub" and not os.environ.get("IG_ACCESS_TOKEN"):
            tg("sendMessage", chat_id=chat, reply_to_message_id=d["message_id"],
               text="📵 Instagram non è ancora collegato, quindi non posso pubblicare. La bozza resta qui: "
                    "appena il collegamento è pronto premi di nuovo ✅ Pubblica.")
            return
        if action == "pub" and not d.get("price"):
            tg("sendMessage", chat_id=chat, reply_to_message_id=d["message_id"],
               text="Manca il prezzo: rispondi a questa foto con il prezzo, poi premi di nuovo ✅ Pubblica.")
            return
        tg("editMessageReplyMarkup", chat_id=chat, message_id=cq["message"]["message_id"],
           reply_markup=json.dumps({"inline_keyboard": []}))
        if action == "pub":
            url = f"{os.environ['PUBLIC_BASE_URL'].rstrip('/')}/{d['image']}"
            link = ig_publish(url, final_caption(d))
            d["status"] = "published"
            tg("sendMessage", chat_id=chat, text=f"🎉 Pubblicato! {link}")
        elif action == "regen":
            d["status"] = "regenerated"
            # stesso disegno, nuova foto
            art = Image.open(ROOT / d["art"]).convert("1")
            img = add_logo(make_photo(d["design"], design.preview(d["design"], art), d["scene"]))
            nid = store_draft(st, {k: d[k] for k in ("idea", "design", "scene", "caption")}, img, art)
            st["drafts"][nid]["price"] = d.get("price")
            st["history"].pop()  # stessa idea, non contarla due volte
            send_draft(st, nid)
        elif action == "skip":
            d["status"] = "skipped"
            tg("sendMessage", chat_id=chat, text="Ok, scartata. Vuoi un'altra idea? Scrivimi /nuovo")
    elif "message" in u:
        m = u["message"]
        if str(m["chat"]["id"]) != chat or "text" not in m:
            return
        if m["text"].strip().lower().startswith("/nuovo"):
            idea, img, art = build_post(st)
            send_draft(st, store_draft(st, idea, img, art))
            return
        rep = m.get("reply_to_message")
        if rep:
            for did, d in st["drafts"].items():
                if d.get("message_id") == rep["message_id"] and d["status"] == "pending":
                    if looks_like_price(m["text"]):
                        d["price"] = m["text"]
                        what = "💰 Prezzo aggiunto"
                    else:
                        d["caption"] = m["text"]
                        what = "✏️ Didascalia aggiornata"
                    tg("sendMessage", chat_id=chat, reply_to_message_id=rep["message_id"],
                       text=f"{what}. Ecco come uscirà:\n\n{final_caption(d)}"[:4000])
                    return
        tg("sendMessage", chat_id=chat,
           text="Comandi: /nuovo per una nuova bozza. Rispondi a una foto con il prezzo, oppure con una didascalia nuova.")


# ---------------------------------------------------------------- sample
def cmd_sample(n):
    st = load_state()
    out = ROOT / "samples"
    out.mkdir(exist_ok=True)
    for i in range(n):
        idea, img, art = build_post(st)
        st["history"].append(idea["idea"])
        save_files(out / f"prova-{i + 1}", idea, img, art)
        (out / f"prova-{i + 1}.txt").write_text(
            f"{idea['idea']}\n\n{idea['caption']}\n\n---\nDESIGN: {json.dumps(idea['design'], ensure_ascii=False)}\n"
            f"SCENE: {idea['scene']}\n", encoding="utf-8")
        print("ok", i + 1, idea["idea"])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "sample":
        cmd_sample(int(sys.argv[2]) if len(sys.argv) > 2 else 3)
    elif cmd == "generate":
        cmd_generate()
    elif cmd == "poll":
        cmd_poll()
    elif cmd == "refresh-token":
        cmd_refresh_token()
    else:
        print(__doc__)
