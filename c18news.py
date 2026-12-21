#!/usr/bin/env python3
"""Bot de Coordinate 18 News: un video diario «Top 5 Today» en inglés para TikTok.

Cada ronda:
  1. Lee los principales medios de EE. UU. (RSS) y los titulares de Google News EE. UU.
  2. Gemini escoge las noticias con más potencial viral para el público de EE. UU.
     (dinero, clima, deportes, virales, tecnología, lo más grande del día), confirmadas en varios
     medios y que no hayan salido antes.
  3. Lee los artículos y busca una foto limpia por noticia (sin logos ni marcas de agua de otros
     medios, sin texto encima, sin menores, sin sangre, sin imágenes de IA).
  4. Gemini escribe el guion (unas 205 palabras → más de 1 minuto) con las reglas de la cuenta,
     y después otra pasada revisa cada dato contra los artículos.
  5. La voz de Andrew (Microsoft, en-US-AndrewMultilingualNeural) lee el guion; cada palabra trae su
     tiempo exacto, así los subtítulos van sincronizados.
  6. Arma el video con la plantilla de Coordenada 18 (plantilla.py: la misma de los reels de
     Coordenada 18, con su logo) y lo manda a Telegram con el texto para TikTok,
     las fuentes de cada noticia y el recordatorio de la etiqueta de IA.

Variables de entorno:
  GEMINI_API_KEY    (obligatoria, salvo en la muestra)
  TELEGRAM_TOKEN    (obligatoria para recibir el video)
  TELEGRAM_CHAT_ID  (opcional; si falta, la toma del último mensaje que le mandaste al bot)
  GEMINI_MODEL      (opcional; modelo de Gemini a usar primero)
  MUESTRA           (opcional; "true" = video de muestra con textos de ejemplo, sin noticias ni Gemini)
"""
import asyncio
import base64
import datetime as dt
import html
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import wave
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import feedparser
import requests
import trafilatura
from PIL import Image, ImageDraw

import plantilla

AQUI = os.path.dirname(os.path.abspath(__file__))
ESTADO = os.path.join(AQUI, "estado")
HISTORIAL = os.path.join(ESTADO, "historial.json")
CHAT_FILE = os.path.join(ESTADO, "chat_id.txt")
SALIDA = os.path.join(AQUI, "salida")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
ET = dt.timezone(dt.timedelta(hours=-5))  # hora del este de EE. UU. (solo para la fecha del video)

VOZ = "en-US-AndrewMultilingualNeural"
CIERRE = ("That's today's Top {n}. Follow Coordinate 18 News for your daily update, "
          "and tell us which story surprised you.")
PALABRAS_META = 205        # Andrew lee unas 175 palabras por minuto: unos 70 segundos
MINIMO_SEG = 62.0          # TikTok paga solo videos de más de 1 minuto: margen de 2 segundos
MAXIMO_SEG = 95.0
NOTICIAS = 5
CANDIDATAS = 9             # se piden más por si alguna no tiene foto limpia
HORAS_VENTANA = 24
DIAS_HISTORIAL = 4
PAUSA = 0.30               # silencio entre partes del guion

MODELOS_FLASH = ["gemini-flash-latest", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
MODELOS_LITE = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-latest", "gemini-3.6-flash"]

# Medios con artículo legible. Si alguno no responde, la ronda sigue con los demás.
FUENTES = [
    ("NPR", "https://feeds.npr.org/1001/rss.xml"),
    ("CBS News", "https://www.cbsnews.com/latest/rss/main"),
    ("CBS MoneyWatch", "https://www.cbsnews.com/latest/rss/moneywatch"),
    ("ABC News", "https://abcnews.go.com/abcnews/topstories"),
    ("NBC News", "https://feeds.nbcnews.com/nbcnews/public/news"),
    ("Fox News", "https://moxie.foxnews.com/google-publisher/latest.xml"),
    ("New York Post", "https://nypost.com/feed/"),
    ("USA Today", "https://rssfeeds.usatoday.com/usatoday-NewsTopStories"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
    ("The Guardian US", "https://www.theguardian.com/us-news/rss"),
    ("BBC US & Canada", "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml"),
    ("Yahoo News", "https://www.yahoo.com/news/rss"),
    ("ESPN", "https://www.espn.com/espn/rss/news"),
    ("MLB.com", "https://www.mlb.com/feeds/news/rss.xml"),
    ("UPI Odd News", "https://rss.upi.com/news/odd_news.rss"),
]
# Titulares de Google News EE. UU.: solo sirven para ver qué está cubriendo todo el mundo.
_GN = "https://news.google.com/rss{}?hl=en-US&gl=US&ceid=US:en"
GOOGLE_NEWS = [_GN.format("")] + [_GN.format(f"/headlines/section/topic/{t}") for t in
                                  ("NATION", "BUSINESS", "SPORTS", "TECHNOLOGY", "ENTERTAINMENT", "SCIENCE")]

PESTANAS = {"MONEY", "WEATHER", "SPORTS", "POLITICS", "U.S.", "WORLD", "TECH", "SCIENCE",
            "ENTERTAINMENT", "VIRAL", "HEALTH", "CRIME", "TRAVEL"}


class ErrorGemini(RuntimeError):
    pass


AVISOS = []  # cosas que Carlos debe saber del video de hoy (van en el mensaje de las fuentes)


def log(*a):
    print(*a, flush=True)


# ----------------------------------------------------------------------------- Gemini

def _extraer_json(texto):
    texto = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto.strip())
    try:
        return json.loads(texto)
    except json.JSONDecodeError:
        m = re.search(r"[\{\[].*[\}\]]", texto, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def como_objeto(d):
    if isinstance(d, list):
        d = next((x for x in d if isinstance(x, dict)), {})
    return d if isinstance(d, dict) else {}


def _modelos(rapido):
    preferido = os.getenv("GEMINI_MODEL", "").strip()
    lista = MODELOS_LITE if rapido else MODELOS_FLASH
    return ([preferido] if preferido else []) + [m for m in lista if m != preferido]


def gemini(prompt, sistema=None, imagen_jpg=None, temperatura=0.4, rapido=False):
    """Llama a Gemini y devuelve el JSON. Si un modelo está saturado pasa al siguiente; si todos lo están,
    espera (15, 45 y 90 s) y vuelve a probar."""
    clave = os.environ["GEMINI_API_KEY"]
    partes = [{"text": prompt}]
    if imagen_jpg:
        partes.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(imagen_jpg).decode()}})
    cuerpo = {"contents": [{"role": "user", "parts": partes}],
              "generationConfig": {"responseMimeType": "application/json", "temperature": temperatura}}
    if sistema:
        cuerpo["systemInstruction"] = {"parts": [{"text": sistema}]}
    ultimo, descartados = "", set()
    for espera in (0, 15, 45, 90):
        if espera:
            log(f"  Gemini: todos los modelos ocupados; se vuelve a probar en {espera} s")
            time.sleep(espera)
        for modelo in _modelos(rapido):
            if modelo in descartados:
                continue
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
            try:
                r = requests.post(url, json=cuerpo, timeout=(10, 120),
                                  headers={"x-goog-api-key": clave, "Content-Type": "application/json"})
            except requests.RequestException as e:
                ultimo = f"{modelo}: {e}"
                continue
            if r.status_code == 200:
                datos = r.json()
                try:
                    partes_r = datos["candidates"][0]["content"]["parts"]
                    texto = "".join(p.get("text", "") for p in partes_r if not p.get("thought"))
                    time.sleep(2)  # respeta el límite por minuto del plan gratis
                    return _extraer_json(texto)
                except (KeyError, IndexError, json.JSONDecodeError) as e:
                    ultimo = f"respuesta inesperada de {modelo}: {e}"
                    continue
            ultimo = f"{modelo} HTTP {r.status_code}: {r.text[:200]}"
            log("  Gemini:", " ".join(ultimo.split())[:200])
            if r.status_code not in (429, 500, 502, 503, 504):
                descartados.add(modelo)
    raise ErrorGemini(ultimo)


# ----------------------------------------------------------------------------- historial

def cargar_historial():
    try:
        with open(HISTORIAL, encoding="utf-8") as f:
            datos = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        datos = []
    limite = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DIAS_HISTORIAL)).isoformat()
    return [d for d in datos if d.get("fecha", "") >= limite]


def guardar_historial(datos):
    os.makedirs(ESTADO, exist_ok=True)
    with open(HISTORIAL, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)


# ----------------------------------------------------------------------------- medios

def _normal(t):
    return re.sub(r"[^a-z0-9 ]", "", (t or "").lower()).strip()


def _limpio(t):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t or ""))).strip()


def _bajar_feed(medio_url):
    medio, url = medio_url
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=(8, 20))
        r.raise_for_status()
        return medio, feedparser.parse(r.content).entries
    except Exception as e:  # noqa: BLE001
        log(f"  {medio}: no respondió ({str(e)[:80]})")
        return medio, []


def leer_medios(historial):
    ya = {h["url"] for h in historial} | {_normal(h.get("titulo")) for h in historial}
    ahora = dt.datetime.now(dt.timezone.utc)
    with ThreadPoolExecutor(8) as ex:
        directos = list(ex.map(_bajar_feed, FUENTES))
        google = list(ex.map(_bajar_feed, [("Google News", u) for u in GOOGLE_NEWS]))
    items, vistos = [], set()
    for medio, entradas in directos:
        for e in entradas[:30]:
            titulo, link = _limpio(e.get("title")), e.get("link", "")
            if not titulo or not link.startswith("http") or link in ya or _normal(titulo) in ya:
                continue
            t = e.get("published_parsed") or e.get("updated_parsed")
            if t:
                fecha = dt.datetime(*t[:6], tzinfo=dt.timezone.utc)
                if ahora - fecha > dt.timedelta(hours=HORAS_VENTANA):
                    continue
            if _normal(titulo) in vistos or re.search(r"/(live|video|podcast|opinion|deals?|shopping)/", link):
                continue
            vistos.add(_normal(titulo))
            items.append({"titulo": titulo, "resumen": _limpio(e.get("summary"))[:220],
                          "link": link, "medio": medio})
    titulares = []
    for _, entradas in google:
        for e in entradas[:40]:
            t = _limpio(e.get("title"))
            if t and t not in titulares:
                titulares.append(t)
    log(f"  {len(items)} noticias de {sum(1 for _, e in directos if e)} medios; "
        f"{len(titulares)} titulares de Google News")
    return items, titulares


# ----------------------------------------------------------------------------- selección

SISTEMA_SELECCION = """You are the news editor of Coordinate 18 News, a TikTok news account for a U.S. audience.
Every day it posts one video, "Top 5 Today", with the five stories with the most potential to go viral in the
United States today. You pick the stories; you never write opinions."""


def elegir(items, titulares, historial):
    lista = "\n".join(f"[{i}] ({it['medio']}) {it['titulo']} — {it['resumen']}" for i, it in enumerate(items))
    google = "\n".join(f"- {t}" for t in titulares[:180])
    previas = "\n".join(f"- {h['titulo']}" for h in historial[-60:]) or "- (none)"
    prompt = f"""Pick the {CANDIDATAS} stories with the most potential to go viral on TikTok in the United States today,
ranked from strongest to weakest.

What works with this audience: money and prices that touch people's wallets (taxes, paychecks, gas, groceries,
rent, recalls, consumer alerts), extreme weather that affects millions, big sports moments and stars (Dominican
and Latino stars included), viral, odd and animal stories, tech and AI that people use, celebrity news with real
news value, and the biggest national events of the day. Politics only if it dominates the day, and at most one
political story.

Rules:
- Each story must be real and confirmed: prefer stories that several outlets cover (the Google News headlines
  show what everyone is covering). A single reputable outlet is enough only for odd or viral stories.
- Never pick: graphic violence, stories centered on children, sexual crimes, suicide, rumors, opinion columns,
  live blogs, deals or shopping, sponsored content, horoscopes, or local stories with no national interest.
- Never repeat a story already covered (list below), even with a different headline.
- Variety: at least 3 different categories, and no more than 2 stories from the same category.
- Group the items that are about the same story: "items" lists every [number] about that story, best article first.
- "tab" must be one of: {", ".join(sorted(PESTANAS))}.

Stories already covered in the last days:
{previas}

Google News U.S. headlines right now:
{google}

Numbered items you can choose from:
{lista}

Answer only with JSON:
{{"stories": [{{"items": [numbers], "tab": "MONEY", "viral": 1-10, "why": "one short line"}}]}}"""
    d = como_objeto(gemini(prompt, SISTEMA_SELECCION, temperatura=0.3))
    out = []
    for s in d.get("stories", []):
        idx = [i for i in s.get("items", []) if isinstance(i, int) and 0 <= i < len(items)]
        if idx:
            tab = str(s.get("tab", "")).upper().strip()
            out.append({"items": [items[i] for i in idx[:3]], "tab": tab if tab in PESTANAS else "U.S.",
                        "viral": s.get("viral"), "por_que": s.get("why", "")})
    return out


# ----------------------------------------------------------------------------- artículos y fotos

_NO_FOTO = re.compile(r"logo|avatar|icon|banner|sprite|placeholder|gravatar|emoji|pixel|button|share|\.svg|\.gif",
                      re.I)


def leer_articulo(url):
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US"}, timeout=(8, 20))
        r.raise_for_status()
    except requests.RequestException as e:
        log(f"    no se pudo abrir {url[:80]} ({str(e)[:60]})")
        return {"texto": "", "fotos": []}
    pagina = r.text
    texto = trafilatura.extract(pagina, url=url, include_comments=False, include_tables=False,
                                favor_precision=True) or ""
    fotos = []
    for patron in (r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)',
                   r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image',
                   r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)'):
        m = re.search(patron, pagina)
        if m:
            fotos.append(urljoin(url, html.unescape(m.group(1))))
    cuerpo = (re.search(r"<article[\s>].*?</article>", pagina, re.S | re.I) or [pagina])[0]
    for tag in re.findall(r"<img\b[^>]*>", cuerpo, re.I)[:30]:
        src = (re.search(r'(?:data-src|src)=["\']([^"\']+)', tag) or [None, None])[1]
        srcset = re.search(r'(?:data-srcset|srcset)=["\']([^"\']+)', tag)
        if srcset:
            partes = [x.strip().split(" ")[0] for x in srcset.group(1).split(",") if x.strip()]
            src = partes[-1] if partes else src
        if not src or src.startswith("data:") or _NO_FOTO.search(src):
            continue
        ancho = re.search(r'width=["\']?(\d+)', tag)
        if ancho and int(ancho.group(1)) < 500:
            continue
        fotos.append(urljoin(url, html.unescape(src)))
    unicas = []
    for f in fotos:
        if f not in unicas:
            unicas.append(f)
    return {"texto": texto[:5000], "fotos": unicas[:6]}


def descargar_imagen(url, referer):
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Referer": referer}, timeout=(8, 20))
        r.raise_for_status()
        if len(r.content) > 15_000_000:
            return None
        img = Image.open(io.BytesIO(r.content))
        img.load()
        return img.convert("RGB")
    except Exception:  # noqa: BLE001
        return None


def revisar_foto(img, titular):
    """Gemini revisa la foto. Devuelve (apta, foco_x, foco_y, motivo)."""
    vista = img.copy()
    vista.thumbnail((1024, 1024))
    buf = io.BytesIO()
    vista.save(buf, "JPEG", quality=85)
    prompt = (f'This photo would illustrate a news story with the headline: "{titular}".\n'
              "Answer only with JSON:\n"
              '{"related": true/false (does the photo match the story?),\n'
              '"logo_or_watermark": true/false (is there a logo, watermark or the name of a news outlet, '
              'TV channel or photo agency on top of the image?),\n'
              '"text_overlay": true/false (titles, banners, captions or graphics added on top, like a cover '
              'or a social media card; real signs in the scene do not count),\n'
              '"graphic_or_collage": true/false (a collage, a graphic, a screenshot, a map or a montage instead of a photo),\n'
              '"ai_or_illustration": true/false (an illustration or an image that looks AI-generated),\n'
              '"identifiable_child": true/false,\n'
              '"graphic_content": true/false (blood, bodies or injuries),\n'
              '"focus_x": 0 to 1 (horizontal position of the main subject; the FACE if it is a person),\n'
              '"focus_y": 0 to 1 (vertical position of the main subject; the FACE if it is a person)}')
    d = como_objeto(gemini(prompt, imagen_jpg=buf.getvalue(), temperatura=0.0, rapido=True))
    problemas = [k for k in ("logo_or_watermark", "text_overlay", "graphic_or_collage", "ai_or_illustration",
                             "identifiable_child", "graphic_content") if d.get(k)]
    if not d.get("related", True):
        problemas.append("not_related")

    def num(v, defecto):
        try:
            return min(1.0, max(0.0, float(v)))
        except (TypeError, ValueError):
            return defecto
    return not problemas, num(d.get("focus_x"), 0.5), num(d.get("focus_y"), 0.4), ",".join(problemas)


def huella(img):
    g = img.convert("L").resize((9, 8), Image.LANCZOS)
    px = list(g.getdata())
    bits = "".join("1" if px[f * 9 + c] > px[f * 9 + c + 1] else "0" for f in range(8) for c in range(8))
    return int(bits, 2)


def buscar_fotos(candidatas, titular, huellas_usadas, maximo=2):
    """candidatas: [(url_foto, url_articulo)]. Devuelve hasta «maximo» fotos limpias [(img, fx, fy)]
    (con dos fotos el movimiento de la noticia tiene más variedad, como en los reels de Coordenada 18)."""
    revisadas, vistas, out = 0, set(), []
    for url, referer in candidatas:
        if len(out) >= maximo or (revisadas >= 4 and out) or revisadas >= 6:
            break
        if url in vistas:
            continue
        vistas.add(url)
        img = descargar_imagen(url, referer)
        if img is None or img.width < 600 or img.height < 450:
            continue
        h = huella(img)
        if any(bin(h ^ u).count("1") <= 8 for u in huellas_usadas):
            continue
        revisadas += 1
        try:
            apta, fx, fy, motivo = revisar_foto(img, titular)
        except ErrorGemini:
            continue
        if not apta:
            log(f"    foto descartada: {motivo}")
            continue
        huellas_usadas.append(h)
        out.append((img, fx, fy))
    return out


def preparar_historias(elegidas):
    """Lee los artículos de cada historia y le busca foto. Se queda con las primeras NOTICIAS que tengan foto."""
    listas, huellas = [], []
    for s in elegidas:
        if len(listas) >= NOTICIAS:
            break
        principal = s["items"][0]
        log(f"  · [{s['tab']}] {principal['titulo'][:90]}")
        with ThreadPoolExecutor(3) as ex:
            articulos = list(ex.map(lambda it: leer_articulo(it["link"]), s["items"]))
        textos = [(it, a["texto"]) for it, a in zip(s["items"], articulos) if len(a["texto"]) > 400]
        if not textos:
            log("    sin texto legible: se salta")
            continue
        candidatas = [(f, it["link"]) for it, a in zip(s["items"], articulos) for f in a["fotos"]]
        fotos = buscar_fotos(candidatas, principal["titulo"], huellas)
        if not fotos:
            log("    sin foto limpia: se salta")
            continue
        listas.append({**s, "textos": textos, "fotos": fotos})
    return listas


# ----------------------------------------------------------------------------- guion

SISTEMA_GUION = """You write the scripts of Coordinate 18 News, a TikTok news account for a U.S. audience, read by an AI
narrator. Rules you never break:
- Only facts that appear in the source excerpts. Never invent or round numbers, names, dates, places or quotes.
  When a fact is a claim, say who claims it ("police say", "the company says", "according to ...").
- Neutral: no opinions, no partisan framing, no loaded adjectives about people or groups. Politics is told as what
  happened and how it affects people.
- Crime: presumption of innocence ("is accused of", "was charged with", "police say"). Never call anyone guilty
  unless a court convicted them. Never name minors or victims of sexual crimes. No graphic details.
- Spoken American English: short sentences, plain words, contractions are fine. No abbreviations the narrator could
  misread. Write numbers as digits with their unit ($5, 3 inches, 12%).
- Each story starts with its most surprising fact (never "In today's news" or "Story number two"), then why it
  matters to people, then what happens next or what to watch.
- A light touch of humor is welcome only in odd, viral or animal stories; never in deaths, disasters, crime or
  tragedies.
- Titles: at most 9 words, factual, punchy, no misleading clickbait. Wrap the 1 to 3 key words in <a></a>."""


def escribir_guion(historias):
    n = len(historias)
    por_noticia = max(28, round((PALABRAS_META - 10 - len(CIERRE.split())) / n))
    bloques = []
    for k, h in enumerate(historias, 1):
        fuentes = "\n".join(f"--- {it['medio']}: {it['titulo']}\n{texto[:2600]}" for it, texto in h["textos"][:2])
        bloques.append(f"### STORY {k} (tab: {h['tab']})\n{fuentes}")
    prompt = f"""Write today's "Top {n} Today" script with these {n} stories, in this order.

Word counts matter: the video must last more than 1 minute.
- "hook": 7 to 10 words, the first thing the narrator says. It must make people stay (for example
  "{n} stories everyone in America is talking about today."). Vary it day to day.
- "cover_title": the headline on the cover, at most 9 words, with <a></a> around the key words.
- each story "narration": {por_noticia} to {por_noticia + 4} words.
- each story "title": at most 9 words with <a></a> around 1 to 3 key words.
- each story "place": where it happened, short ("Chicago, Illinois", "Texas", "United States", "Japan"), or "".
- each story "keywords": 2 to 4 single words from that narration that carry the news (they show in yellow
  in the subtitles), for example ["recall", "Walmart", "refund"].
- "caption": the TikTok description, at most 150 characters, plus 5 hashtags (#news first).

{chr(10).join(bloques)}

Answer only with JSON:
{{"hook": "...", "cover_title": "...", "stories": [{{"title": "...", "place": "...", "narration": "...",
"keywords": ["..."]}}],
"caption": "..."}}"""
    return como_objeto(gemini(prompt, SISTEMA_GUION, temperatura=0.5))


def revisar_guion(guion, historias):
    """Segunda pasada: cada dato del guion contra los artículos. Devuelve el guion corregido."""
    bloques = []
    for k, (h, s) in enumerate(zip(historias, guion["stories"]), 1):
        fuentes = "\n".join(f"--- {it['medio']}:\n{texto[:2600]}" for it, texto in h["textos"][:2])
        bloques.append(f"### STORY {k}\nTITLE: {s.get('title')}\nNARRATION: {s.get('narration')}\nSOURCES:\n{fuentes}")
    prompt = f"""Fact-check this news script against its sources. For every number, name, date, place and claim, check
that the sources say exactly that. Fix anything that is wrong, exaggerated or not in the sources, keeping the
same length (within 3 words) and the same style. Also fix any opinion, loaded word, or anything that calls
someone guilty without a conviction. If something is fine, leave it exactly as it is.

{chr(10).join(bloques)}

Answer only with JSON:
{{"stories": [{{"title": "...", "place": "...", "narration": "..."}}], "changes": ["what you fixed and why"]}}"""
    d = como_objeto(gemini(prompt, SISTEMA_GUION, temperatura=0.0))
    nuevas = d.get("stories") or []
    if len(nuevas) == len(guion["stories"]):
        for vieja, nueva in zip(guion["stories"], nuevas):
            for campo in ("title", "place", "narration"):
                if str(nueva.get(campo, "")).strip():
                    vieja[campo] = str(nueva[campo]).strip()
    for c in d.get("changes") or []:
        log(f"    corrección: {str(c)[:160]}")
    return guion


# ----------------------------------------------------------------------------- voz

async def _andrew(texto, ruta, velocidad):
    import edge_tts
    try:
        com = edge_tts.Communicate(texto, VOZ, rate=velocidad, boundary="WordBoundary")
    except TypeError:  # versiones viejas de edge-tts
        com = edge_tts.Communicate(texto, VOZ, rate=velocidad)
    palabras = []
    with open(ruta, "wb") as f:
        async for ch in com.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                ini = ch["offset"] / 1e7
                palabras.append((ch["text"], ini, ini + ch["duration"] / 1e7))
    return palabras


def _a_wav(entrada, salida):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", entrada, "-ac", "1", "-ar", "24000",
                    "-sample_fmt", "s16", salida], check=True)


def _tiempos_aproximados(texto, total):
    palabras = texto.split()
    pesos = [len(p) + 2 for p in palabras]
    escala = (total - 0.1) / max(1, sum(pesos))
    t, out = 0.05, []
    for p, w in zip(palabras, pesos):
        out.append((p, t, t + w * escala))
        t += w * escala
    return out


def _alinear(texto, limites):
    """Pone a cada palabra del texto (con su puntuación) el tiempo que dio la voz."""
    fichas = texto.split()
    if len(limites) < len(fichas) * 0.6:
        return None
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
    tiempos, j = [None] * len(fichas), 0
    for t, ini, fin in limites:
        n = norm(t)
        if not n:
            continue
        for k in range(j, min(j + 4, len(fichas))):
            f = norm(fichas[k])
            if f and (f == n or f.startswith(n) or n.startswith(f)):
                tiempos[k] = [ini, fin]
                j = k + 1
                break
    for k in range(len(fichas)):
        if tiempos[k] is None:
            antes = next((tiempos[x][1] for x in range(k - 1, -1, -1) if tiempos[x]), 0.05)
            tiempos[k] = [antes, antes + 0.25]
    return [(f, a, b) for f, (a, b) in zip(fichas, tiempos)]


VOCES_GEMINI = ["gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]


def _voz_gemini(texto, ruta_wav):
    """Voz de respaldo (Google), por si Microsoft está caído. No trae el tiempo de cada palabra."""
    clave = os.environ["GEMINI_API_KEY"]
    cuerpo = {"contents": [{"parts": [{"text": "Read this like a friendly, confident U.S. TikTok news host, "
                                               "clear and upbeat:\n\n" + texto}]}],
              "generationConfig": {"responseModalities": ["AUDIO"],
                                   "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Charon"}}}}}
    ultimo = ""
    for modelo in VOCES_GEMINI:
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                          json=cuerpo, timeout=(10, 120), headers={"x-goog-api-key": clave})
        if r.status_code != 200:
            ultimo = f"{modelo} HTTP {r.status_code}"
            continue
        try:
            datos = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"]
        except (KeyError, IndexError, ValueError):
            ultimo = f"{modelo}: respuesta sin audio"
            continue
        with wave.open(ruta_wav, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(base64.b64decode(datos))
        return
    raise RuntimeError(f"la voz de Gemini tampoco respondió ({ultimo})")


def narrar(partes, carpeta, velocidad="+0%", motor="andrew"):
    """partes: textos en orden. Devuelve (wav, [(ini, fin) por parte], [(palabra, ini, fin)], duración)."""
    falsa = os.getenv("VOZ_FALSA", "").strip().lower() == "true"  # solo para pruebas sin internet
    pcm, limites, palabras, t = b"", [], [], 0.0
    silencio = b"\x00\x00" * int(24000 * PAUSA)
    for k, texto in enumerate(partes):
        wav_k = os.path.join(carpeta, f"parte{k}.wav")
        marcas = None
        if falsa:
            dur_k = len(texto.split()) / 2.6
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-t", f"{dur_k:.2f}", "-i",
                            "anullsrc=r=24000:cl=mono", "-sample_fmt", "s16", wav_k], check=True)
        elif motor == "gemini":
            _voz_gemini(texto, wav_k)
        else:
            mp3 = os.path.join(carpeta, f"parte{k}.mp3")
            # Microsoft a veces corta la conexión un rato: se espera cada vez más antes de rendirse
            for intento, espera in enumerate((0, 10, 30, 60, 90)):
                if espera:
                    time.sleep(espera)
                try:
                    marcas = asyncio.run(_andrew(texto, mp3, velocidad))
                    if os.path.getsize(mp3) > 2000:
                        break
                except Exception as e:  # noqa: BLE001
                    log(f"    voz: intento {intento + 1} falló ({str(e)[:80]})")
            else:
                raise RuntimeError("la voz de Andrew no respondió")
            _a_wav(mp3, wav_k)
        with wave.open(wav_k) as w:
            datos = w.readframes(w.getnframes())
        dur_k = len(datos) / 2 / 24000
        alineadas = _alinear(texto, marcas or []) or _tiempos_aproximados(texto, dur_k)
        palabras += [(p, t + a, t + b) for p, a, b in alineadas]
        limites.append((t, t + dur_k))
        pcm += datos + silencio
        t += dur_k + PAUSA
    salida = os.path.join(carpeta, "voz.wav")
    with wave.open(salida, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    return salida, limites, palabras, t


# ----------------------------------------------------------------------------- video

def armar_video(guion, historias, salida, fecha):
    n = len(historias)
    cierre = CIERRE.format(n=n)
    partes = [guion["hook"]] + [s["narration"] for s in guion["stories"]] + [cierre]
    with tempfile.TemporaryDirectory() as tmp:
        try:
            for velocidad in ("+0%", "-7%"):
                audio, limites, palabras, dur_voz = narrar(partes, tmp, velocidad)
                if dur_voz >= MINIMO_SEG - 4 or velocidad == "-7%":
                    break
                log(f"  la voz dura {dur_voz:.1f} s: se repite un poco más despacio")
            if dur_voz > MAXIMO_SEG:
                audio, limites, palabras, dur_voz = narrar(partes, tmp, "+8%")
        except RuntimeError as e:
            if not os.getenv("GEMINI_API_KEY", "").strip():
                raise
            log(f"  {e}: se usa la voz de respaldo de Gemini")
            AVISOS.append("La voz de Andrew (Microsoft) no respondió hoy: este video salió con la voz de "
                          "respaldo de Google, y los subtítulos van aproximados.")
            audio, limites, palabras, dur_voz = narrar(partes, tmp, motor="gemini")
        dur = max(dur_voz + 0.6, MINIMO_SEG)  # si falta poco, el cierre se queda unos segundos más
        log(f"  voz: {dur_voz:.1f} s · video: {dur:.1f} s")
        bordes = [0.0] + [fin + PAUSA / 2 for _, fin in limites[:-1]] + [dur + 1]
        segmentos = [{"tipo": "portada", "ini": bordes[0], "fin": bordes[1], "fotos": historias[0]["fotos"][:1],
                      "tab": f"TOP {n} TODAY", "titulo": guion["cover_title"], "claves": []}]
        for k, (h, s) in enumerate(zip(historias, guion["stories"]), 1):
            segmentos.append({"tipo": "noticia", "ini": bordes[k], "fin": bordes[k + 1], "fotos": h["fotos"],
                              "tab": h["tab"], "titulo": s["title"], "claves": s.get("keywords") or []})
        segmentos.append({"tipo": "cierre", "ini": bordes[n + 1], "fin": bordes[n + 2]})
        plantilla.render_video(segmentos, palabras, audio, salida, dur, os.path.join(tmp, "video"))
    momentos = [1.0] + [(segmentos[k]["ini"] + segmentos[k]["fin"]) / 2 for k in range(1, n + 2)]
    return salida, dur, momentos


# ----------------------------------------------------------------------------- Telegram

def tg(metodo, timeout=60, **kw):
    token = os.environ["TELEGRAM_TOKEN"]
    r = requests.post(f"https://api.telegram.org/bot{token}/{metodo}", timeout=timeout, **kw)
    datos = r.json()
    if not datos.get("ok"):
        raise RuntimeError(f"Telegram {metodo}: {datos.get('description')}")
    return datos["result"]


def chat_id():
    if os.getenv("TELEGRAM_CHAT_ID", "").strip():
        return os.environ["TELEGRAM_CHAT_ID"].strip()
    try:
        with open(CHAT_FILE, encoding="utf-8") as f:
            if f.read().strip():
                f.seek(0)
                return f.read().strip()
    except FileNotFoundError:
        pass
    for upd in reversed(tg("getUpdates")):
        msg = upd.get("message") or upd.get("channel_post")
        if msg:
            cid = str(msg["chat"]["id"])
            os.makedirs(ESTADO, exist_ok=True)
            with open(CHAT_FILE, "w", encoding="utf-8") as f:
                f.write(cid)
            return cid
    raise RuntimeError("No encuentro tu chat de Telegram. Abre TU bot nuevo con el enlace t.me/… que te dio "
                       "BotFather, escríbele /start y vuelve a correr la ronda.")


def mandar(video, dur, guion, historias, hoja=None):
    cid = chat_id()
    minutos = f"{int(dur // 60)}:{int(dur % 60):02d}"
    with open(video, "rb") as f:
        tg("sendVideo", timeout=300, data={"chat_id": cid, "supports_streaming": "true", "width": 1080,
                                            "height": 1350, "duration": int(dur),
                                            "caption": f"🎬 Coordinate 18 News · Top {len(historias)} Today ({minutos})"},
           files={"video": ("coordinate18.mp4", f, "video/mp4")})
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML",
                            "text": "📋 Texto para TikTok (tócalo para copiarlo):\n\n<code>"
                                    + html.escape(guion.get("caption", "")) + "</code>"})
    fuentes = ["🔎 <b>Fuentes</b> (revísalas antes de publicar):"]
    for k, (h, s) in enumerate(zip(historias, guion["stories"]), 1):
        titulo = re.sub(r"</?a>", "", s["title"])
        enlaces = " · ".join(f'<a href="{html.escape(it["link"])}">{html.escape(it["medio"])}</a>'
                             for it, _ in h["textos"][:2])
        fuentes.append(f"{k}. {html.escape(titulo)} — {enlaces}")
    fuentes.append("\n⚠️ Al subirlo a TikTok, activa la etiqueta de contenido generado por IA (por la voz).")
    fuentes += [f"ℹ️ {html.escape(a)}" for a in AVISOS]
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML", "disable_web_page_preview": "true",
                            "text": "\n".join(fuentes)})


def avisar(texto):
    try:
        tg("sendMessage", data={"chat_id": chat_id(), "text": texto[:4000]})
    except Exception as e:  # noqa: BLE001
        log(f"  no se pudo avisar por Telegram: {e}")


# ----------------------------------------------------------------------------- muestra

def foto_de_muestra(color, numero):
    img = Image.new("RGB", (1600, 1100), color)
    d = ImageDraw.Draw(img)
    for x in range(0, 1600, 80):
        d.line([(x, 0), (x, 1100)], fill=tuple(min(255, c + 22) for c in color), width=2)
    d.ellipse([560, 230, 1040, 710], fill=tuple(min(255, c + 55) for c in color))
    d.text((70, 60), f"SAMPLE PHOTO {numero}", font=plantilla.R.fuente("Montserrat.ttf", 90, 800),
           fill=(255, 255, 255))
    return img


def datos_de_muestra():
    colores = [(64, 74, 96), (50, 84, 72), (92, 64, 52), (70, 58, 96), (40, 80, 104)]
    tabs = ["MONEY", "WEATHER", "SPORTS", "TECH", "VIRAL"]
    historias = [{"tab": tabs[k], "fotos": [(foto_de_muestra(colores[k], k + 1), 0.5, 0.45)],
                  "textos": [({"medio": "Sample", "link": "https://example.com"}, "")]} for k in range(5)]
    numeros = ["first", "second", "third", "fourth", "fifth"]
    guion = {
        "hook": "This is a sample of your daily Top 5 video.",
        "cover_title": "This is how <a>your daily video</a> will look",
        "stories": [{"title": f"Sample story {k + 1}: <a>the title</a> goes here",
                     "place": "United States",
                     "narration": f"This is where the {numeros[k]} story goes. Every story gets about thirty words: "
                                  "what happened, why it matters to people, and what comes next, "
                                  "while the key words show up on screen."}
                    for k in range(5)],
        "caption": "Sample of the daily Top 5 video. #news #topstories #usnews #coordinate18news #dailynews",
    }
    return guion, historias


# ----------------------------------------------------------------------------- ronda

def ronda():
    os.makedirs(SALIDA, exist_ok=True)
    plantilla.R.asegurar_fuentes()
    muestra = os.getenv("MUESTRA", "").strip().lower() == "true"
    fecha = dt.datetime.now(ET)
    video = os.path.join(SALIDA, "coordinate18.mp4")
    if muestra:
        log("Muestra: textos de ejemplo con la voz de Andrew")
        guion, historias = datos_de_muestra()
    else:
        historial = cargar_historial()
        log("1. Leyendo los medios de EE. UU.")
        items, titulares = leer_medios(historial)
        if len(items) < 10:
            raise RuntimeError(f"solo {len(items)} noticias nuevas en los medios")
        log("2. Escogiendo las noticias")
        elegidas = elegir(items, titulares, historial)
        log(f"  {len(elegidas)} candidatas")
        log("3. Leyendo artículos y buscando fotos limpias")
        historias = preparar_historias(elegidas)
        if len(historias) < 3:
            raise RuntimeError(f"solo {len(historias)} noticias con foto limpia")
        log(f"4. Escribiendo el guion de {len(historias)} noticias")
        guion = escribir_guion(historias)
        if len(guion.get("stories") or []) != len(historias) or not guion.get("hook"):
            raise RuntimeError("Gemini no devolvió el guion completo")
        log("5. Revisando los datos contra los artículos")
        guion = revisar_guion(guion, historias)
    for s in guion["stories"]:
        log(f"  [{len(s['narration'].split())} palabras] {re.sub(r'</?a>', '', s['title'])}")
    log("6. Voz y video")
    video, dur, momentos = armar_video(guion, historias, video, fecha)
    hoja = plantilla.hoja_de_cuadros(video, os.path.join(SALIDA, "hoja.jpg"), momentos)
    with open(os.path.join(SALIDA, "guion.json"), "w", encoding="utf-8") as f:
        json.dump(guion, f, ensure_ascii=False, indent=1)
    log(f"  video listo: {dur:.1f} s, {os.path.getsize(video) / 1e6:.1f} MB")
    if os.getenv("TELEGRAM_TOKEN", "").strip():
        log("7. Mandando a Telegram")
        mandar(video, dur, guion, historias, hoja)
    else:
        log("7. Sin TELEGRAM_TOKEN: el video se queda en la carpeta salida/")
    if not muestra:
        historial = cargar_historial()
        ahora = dt.datetime.now(dt.timezone.utc).isoformat()
        for h in historias:
            for it, _ in h["textos"]:
                historial.append({"url": it["link"], "titulo": it["titulo"], "fecha": ahora})
        guardar_historial(historial)


def main():
    try:
        ronda()
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        if os.getenv("TELEGRAM_TOKEN", "").strip():
            avisar(f"⚠️ Coordinate 18 News: el video de hoy no se pudo hacer.\nMotivo: {str(e)[:300]}\n"
                   "Puedes volver a intentarlo en GitHub: Actions → Video diario → Run workflow.")
        sys.exit(1)


if __name__ == "__main__":
    main()
