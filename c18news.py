#!/usr/bin/env python3
"""Bot de Coordinate 18 News: videos «Top 5 Today» en inglés para TikTok (2 al día) y clips con video real.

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
import argparse
import asyncio
import base64
import datetime as dt
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import wave
import xml.etree.ElementTree as XmlET
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from urllib.parse import urljoin

import feedparser
import requests
import trafilatura
from PIL import Image, ImageDraw

import clips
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
CANDIDATAS_CLIP = 6        # noticias que se prueban para el clip, hasta que una tenga video que sirva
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


def gemini(prompt, sistema=None, imagen_jpg=None, temperatura=0.4, rapido=False, media=None):
    """Llama a Gemini y devuelve el JSON. Si un modelo está saturado pasa al siguiente; si todos lo están,
    espera (15, 45 y 90 s) y vuelve a probar."""
    clave = os.environ["GEMINI_API_KEY"]
    partes = [{"text": prompt}]
    if imagen_jpg:
        partes.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(imagen_jpg).decode()}})
    if media:  # (tipo, bytes): un video para que Gemini lo vea y lo escuche
        partes.append({"inlineData": {"mimeType": media[0], "data": base64.b64encode(media[1]).decode()}})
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


# Lo que los estadounidenses están buscando en Google AHORA (Google Trends, en vivo en cada ronda), como el
# «olfato» de Código Actual. Las tendencias suben la nota de las noticias de ese tema, y la noticia que Google
# enlaza a cada tendencia entra como una opción más (por si ningún medio de la lista la tiene todavía).
TENDENCIAS_URL = "https://trends.google.com/trending/rss?geo=US"
TENDENCIA_MIN = int(os.getenv("TENDENCIA_MIN", "") or 5000)  # búsquedas mínimas para tomarla en cuenta
_HT = "{https://trends.google.com/trending/rss}"
TENDENCIAS = []  # se llena en leer_medios; elegir() la usa


def _busquedas(t):
    """'2,000+' / '20K+' / '1M+' → número."""
    t = (t or "").replace(",", "").replace("+", "").strip().upper()
    m = re.match(r"([\d.]+)\s*([KM]?)", t)
    return int(float(m.group(1)) * {"K": 1000, "M": 1000000}.get(m.group(2), 1)) if m else 0


def tendencias_eeuu():
    """[{tema, busquedas, noticias: [{titulo, link, medio}]}] de mayor a menor."""
    try:
        r = requests.get(TENDENCIAS_URL, headers={"User-Agent": UA}, timeout=15)
        r.raise_for_status()
        out = []
        for item in XmlET.fromstring(r.content).iter("item"):
            tema = (item.findtext("title") or "").strip()
            busq = _busquedas(item.findtext(f"{_HT}approx_traffic"))
            if not tema or busq < TENDENCIA_MIN:
                continue
            noticias = []
            for n in item.findall(f"{_HT}news_item"):
                titulo = _limpio(n.findtext(f"{_HT}news_item_title"))
                link = (n.findtext(f"{_HT}news_item_url") or "").strip()
                if titulo and link.startswith("http"):
                    noticias.append({"titulo": titulo, "link": link,
                                     "medio": _limpio(n.findtext(f"{_HT}news_item_source")) or "Google Trends"})
            out.append({"tema": tema, "busquedas": busq, "noticias": noticias})
        return sorted(out, key=lambda t: -t["busquedas"])[:20]
    except Exception as e:  # noqa: BLE001  (sin tendencias se sigue igual que antes)
        log(f"  Google Trends: no respondió ({e})")
        return []


def bloque_tendencias():
    if not TENDENCIAS:
        return ""
    lineas = [f"- {t['tema']} ({t['busquedas']:,}+ searches)"
              + (f": {t['noticias'][0]['titulo']}" if t["noticias"] else "") for t in TENDENCIAS]
    return ("""
What Americans are searching on Google RIGHT NOW (Google Trends U.S.). If a numbered item is about one of these
topics, raise its viral score (8 or more) and rank it near the top: being early on what people are already
searching is what wins followers. EXCEPTION: game scores, lottery numbers and TV show results trend only because
people look up the result; do not raise those for trending. A trend is never a reason to break the rules above.
""" + "\n".join(lineas) + "\n")


# Coberturas en vivo, marcadores y apuestas: no son noticia para publicar horas después
_EN_VIVO = re.compile(r"\b(live updates?|live blog|live score|live stream|how to watch|where to watch|odds|"
                      r"predictions?|betting|spread)\b|\bvs\.?\s.*\bscore\b", re.I)


def leer_medios(historial):
    ya = {h["url"] for h in historial} | {_normal(h.get("titulo")) for h in historial}
    ahora = dt.datetime.now(dt.timezone.utc)
    with ThreadPoolExecutor(8) as ex:
        directos = list(ex.map(_bajar_feed, FUENTES))
        google = list(ex.map(_bajar_feed, [("Google News", u) for u in GOOGLE_NEWS]))
        tendencias = ex.submit(tendencias_eeuu)
    TENDENCIAS[:] = tendencias.result()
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
            if (_normal(titulo) in vistos or _EN_VIVO.search(titulo)
                    or re.search(r"/(live|video|podcast|opinion|deals?|shopping)/", link)):
                continue
            vistos.add(_normal(titulo))
            items.append({"titulo": titulo, "resumen": _limpio(e.get("summary"))[:220],
                          "link": link, "medio": medio})
    de_tendencias = 0
    for t in TENDENCIAS:
        for n in t["noticias"][:2]:
            if (n["link"] in ya or _normal(n["titulo"]) in ya or _normal(n["titulo"]) in vistos
                    or _EN_VIVO.search(n["titulo"]) or re.search(r"/(live|video|podcast|opinion|deals?|shopping)/", n["link"])):
                continue
            vistos.add(_normal(n["titulo"]))
            items.append({"titulo": n["titulo"], "link": n["link"], "medio": n["medio"],
                          "resumen": f"Trending on Google in the U.S. ({t['busquedas']:,}+ searches for «{t['tema']}»)"})
            de_tendencias += 1
    titulares = []
    for _, entradas in google:
        for e in entradas[:40]:
            t = _limpio(e.get("title"))
            if t and t not in titulares:
                titulares.append(t)
    log(f"  {len(items)} noticias de {sum(1 for _, e in directos if e)} medios; "
        f"{len(titulares)} titulares de Google News; {len(TENDENCIAS)} tendencias de Google en EE. UU. "
        f"({de_tendencias} noticias suyas añadidas)")
    for t in TENDENCIAS[:8]:
        log(f"    tendencia: {t['tema']} ({t['busquedas']:,}+)")
    return items, titulares


# ----------------------------------------------------------------------------- selección

SISTEMA_SELECCION = """You are the news editor of Coordinate 18 News, a TikTok news account for a U.S. audience.
Every day it posts one video, "Top 5 Today", with the five stories with the most potential to go viral in the
United States today. You pick the stories; you never write opinions."""


def elegir(items, titulares, historial, clip=False):
    lista = "\n".join(f"[{i}] ({it['medio']}) {it['titulo']} — {it['resumen']}" for i, it in enumerate(items))
    google = "\n".join(f"- {t}" for t in titulares[:180])
    previas = "\n".join(f"- {h['titulo']}" for h in historial[-60:]) or "- (none)"
    cuantas = CANDIDATAS_CLIP if clip else CANDIDATAS
    extra_clip = ("""
This time the stories are for SHORT CLIPS with real video of the moment: prefer stories where there is original
footage people want to see (a statement or a confrontation on camera, a rescue, extreme weather, a viral moment,
an animal, a celebrity's own post, a police or official video). Never pick stories whose only video would be a
TV broadcast, a game broadcast, a movie, a trailer or a music video.
- "video_search": a short English web search to find the original video (for example
  "Kansas tornado video", "senator heated exchange hearing video").""" if clip else "")
    prompt = f"""Pick the {cuantas} stories with the most potential to go viral on TikTok in the United States today,
ranked from strongest to weakest.{extra_clip}

What works with this audience: money and prices that touch people's wallets (taxes, paychecks, gas, groceries,
rent, recalls, consumer alerts), extreme weather that affects millions, big sports moments and stars (Dominican
and Latino stars included), viral, odd and animal stories, tech and AI that people use, celebrity news with real
news value, and the biggest national events of the day. Politics only if it dominates the day, and at most one
political story.

Rules:
- Each story must be real and confirmed: prefer stories that several outlets cover (the Google News headlines
  show what everyone is covering). A single reputable outlet is enough only for odd or viral stories.
- Never pick: graphic violence, stories centered on children, sexual crimes, suicide, rumors, opinion columns,
  live blogs, live game coverage, scores, previews, odds or "how to watch" pieces (a big sports moment that already
  happened is fine), deals or shopping, sponsored content, horoscopes, or local stories with no national interest.
- Never repeat a story already covered (list below), even with a different headline.
- Variety: at least 3 different categories, and no more than 2 stories from the same category.
- Group the items that are about the same story: "items" lists every [number] about that story, best article first.
- "tab" must be one of: {", ".join(sorted(PESTANAS))}.
- "image_search": 1 or 2 short search terms to find real photos of the people, places or things of the story
  on Wikimedia Commons (a name, a team, a city, a landmark, a product), for example ["Juan Soto", "Citi Field"].

Stories already covered in the last days:
{previas}

Google News U.S. headlines right now:
{google}
{bloque_tendencias()}
Numbered items you can choose from:
{lista}

Answer only with JSON:
{{"stories": [{{"items": [numbers], "tab": "MONEY", "viral": 1-10, "why": "one short line",
"image_search": ["..."], "video_search": "..."}}]}}"""
    out = []
    for intento in (1, 2):  # si Gemini contesta en otra forma y no sale ninguna noticia, se pide otra vez
        out = _historias_de(gemini(prompt, SISTEMA_SELECCION, temperatura=0.3), items)
        if out:
            break
        log(f"  Gemini no devolvió noticias que se puedan usar (intento {intento})")
    return out


def _numero(x):
    """Gemini a veces manda los números como texto ("12" o "[12]")."""
    if isinstance(x, bool):
        return None
    if isinstance(x, int):
        return x
    m = re.fullmatch(r"\s*\[?\s*(\d+)\s*\]?\s*", str(x))
    return int(m.group(1)) if m else None


def _historias_de(d, items):
    """Saca la lista de historias de la respuesta de Gemini, venga como {"stories": [...]} o como lista suelta."""
    if isinstance(d, dict):
        if d.get("stories"):
            lista = d["stories"]
        elif d.get("items"):  # una sola historia suelta
            lista = [d]
        else:
            lista = next((v for v in d.values() if isinstance(v, list)), [])
    elif isinstance(d, list):
        lista = d
    else:
        lista = []
    out = []
    for s in lista:
        if not isinstance(s, dict):
            continue
        crudos = s.get("items", [])
        if not isinstance(crudos, list):
            crudos = [crudos]
        idx = [i for i in (_numero(x) for x in crudos) if i is not None and 0 <= i < len(items)]
        if idx:
            tab = str(s.get("tab", "")).upper().strip()
            out.append({"items": [items[i] for i in idx[:3]], "tab": tab if tab in PESTANAS else "U.S.",
                        "viral": s.get("viral"), "por_que": s.get("why", ""),
                        "buscar": [str(t)[:60] for t in (s.get("image_search") or []) if str(t).strip()][:2],
                        "consulta_video": str(s.get("video_search") or "").strip()[:80]})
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
        return {"texto": "", "fotos": [], "videos": [], "reproductor": False}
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
    reproductor = bool(re.search(r'og:video|<video[\s>]|jwplayer|jwplatform|brightcove|player\.vimeo|'
                                 r'"@type"\s*:\s*"VideoObject"', pagina, re.I))
    return {"texto": texto[:5000], "fotos": unicas[:8], "videos": clips.videos_en_pagina(pagina, texto),
            "reproductor": reproductor}


COMMONS_UA = "Coordinate18NewsBot/1.0 (https://github.com/carlR3/Coordenada18news-bot)"


def descargar_imagen(url, referer):
    ua = COMMONS_UA if "wikimedia.org" in url else UA  # Wikimedia pide que el bot diga quién es
    try:
        r = requests.get(url, headers={"User-Agent": ua, "Referer": referer}, timeout=(8, 20))
        r.raise_for_status()
        if len(r.content) > 15_000_000:
            return None
        img = Image.open(io.BytesIO(r.content))
        img.load()
        return img.convert("RGB")
    except Exception:  # noqa: BLE001
        return None


def revisar_foto(img, titular):
    """Gemini revisa la foto. Devuelve (apta, foco_x, foco_y, motivo, qué muestra)."""
    vista = img.copy()
    vista.thumbnail((1024, 1024))
    buf = io.BytesIO()
    vista.save(buf, "JPEG", quality=85)
    prompt = (f'This photo would illustrate a news story with the headline: "{titular}".\n'
              "Answer only with JSON:\n"
              '{"related": true/false (does the photo show the people, place or thing of the story?),\n'
              '"shows": "what the photo shows, in at most 10 words (who or what, doing what)",\n'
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
    return (not problemas, num(d.get("focus_x"), 0.5), num(d.get("focus_y"), 0.4), ",".join(problemas),
            str(d.get("shows", "")).strip()[:90] or "photo of the story")


def huella(img):
    g = img.convert("L").resize((9, 8), Image.LANCZOS)
    px = list(g.getdata())
    bits = "".join("1" if px[f * 9 + c] > px[f * 9 + c + 1] else "0" for f in range(8) for c in range(8))
    return int(bits, 2)


def buscar_fotos(candidatas, titular, huellas_usadas, maximo=5):
    """candidatas: [(url_foto, url_de_donde_sale, crédito o None)]. Devuelve hasta «maximo» fotos limpias
    [{img, fx, fy, desc, credito}]: más fotos = un video más dinámico."""
    revisadas, vistas, out = 0, set(), []
    for url, referer, credito in candidatas:
        if len(out) >= maximo or revisadas >= maximo + 3:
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
            apta, fx, fy, motivo, desc = revisar_foto(img, titular)
        except ErrorGemini:
            continue
        if not apta:
            log(f"    foto descartada: {motivo}")
            continue
        huellas_usadas.append(h)
        out.append({"img": img, "fx": fx, "fy": fy, "desc": desc, "credito": credito})
    return out


def fotos_commons(termino, maximo=4):
    """Fotos reales y de uso libre de Wikimedia Commons (personas, lugares, cosas de la noticia), con su
    crédito. Devuelve [(url, página, crédito)]."""
    try:
        r = requests.get("https://commons.wikimedia.org/w/api.php", timeout=(8, 20),
                         headers={"User-Agent": COMMONS_UA},
                         params={"action": "query", "format": "json", "generator": "search",
                                 "gsrsearch": f"{termino} filetype:bitmap", "gsrnamespace": 6, "gsrlimit": 10,
                                 "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": 1600})
        paginas = r.json().get("query", {}).get("pages", {})
    except Exception as e:  # noqa: BLE001
        log(f"    Wikimedia Commons no respondió ({str(e)[:60]})")
        return []
    out = []
    for p in sorted(paginas.values(), key=lambda x: x.get("index", 99)):
        ii = (p.get("imageinfo") or [{}])[0]
        if ii.get("width", 0) < 900 or ii.get("height", 0) < 600:
            continue
        meta = ii.get("extmetadata", {})
        licencia = _limpio(meta.get("LicenseShortName", {}).get("value", ""))
        if not licencia or re.search(r"fair use|non-free", licencia, re.I):
            continue
        autor = _limpio(meta.get("Artist", {}).get("value", ""))[:50] or "unknown"
        out.append((ii.get("thumburl") or ii.get("url"), ii.get("descriptionurl", "https://commons.wikimedia.org"),
                    f"{autor} ({licencia})"))
        if len(out) >= maximo:
            break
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
        # las fotos se intercalan entre los medios, para no gastar las revisiones en un solo artículo
        por_medio = [[(f, it["link"], None) for f in a["fotos"]] for it, a in zip(s["items"], articulos)]
        candidatas = [c for grupo in zip_longest(*por_medio) for c in grupo if c]
        fotos = buscar_fotos(candidatas, principal["titulo"], huellas)
        for termino in s.get("buscar", []):
            if len(fotos) >= 3:
                break
            log(f"    {len(fotos)} foto(s) de los medios: se buscan más en Wikimedia Commons («{termino}»)")
            fotos += buscar_fotos(fotos_commons(termino), principal["titulo"], huellas, maximo=5 - len(fotos))
        if not fotos:
            log("    sin foto limpia: se salta")
            continue
        log(f"    {len(fotos)} foto(s)")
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
    """partes: textos en orden. Devuelve (wav, [(ini, fin) por parte], [(palabra, ini, fin)], duración,
    [[(palabra, ini, fin)] de cada parte])."""
    falsa = os.getenv("VOZ_FALSA", "").strip().lower() == "true"  # solo para pruebas sin internet
    pcm, limites, palabras, t, por_parte = b"", [], [], 0.0, []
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
        suyas = [(p, t + a, t + b) for p, a, b in alineadas]
        palabras += suyas
        por_parte.append(suyas)
        limites.append((t, t + dur_k))
        pcm += datos + silencio
        t += dur_k + PAUSA
    salida = os.path.join(carpeta, "voz.wav")
    with wave.open(salida, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    return salida, limites, palabras, t, por_parte


# ----------------------------------------------------------------------------- video

def _oraciones(texto):
    return [o for o in re.split(r"(?<=[.!?])\s+", texto.strip()) if o]


def asignar_fotos(guion, historias):
    """Gemini escoge qué foto va con cada oración de la narración, para que la imagen siempre vaya con
    lo que se está diciendo. Deja en cada noticia del guion «_fotos»: un número de foto por oración."""
    bloques = []
    for k, (h, s) in enumerate(zip(historias, guion["stories"]), 1):
        fotos = "\n".join(f"  photo {i}: {f.get('desc', 'photo')}" for i, f in enumerate(h["fotos"]))
        frases = "\n".join(f"  sentence {i}: {o}" for i, o in enumerate(_oraciones(s["narration"])))
        bloques.append(f"### STORY {k}\nPHOTOS:\n{fotos}\nSENTENCES:\n{frases}")
    prompt = f"""For each story, choose the photo that best matches what each sentence says, so the image on screen
always goes with the words being spoken. Use as many different photos as you can; repeat a photo only when there
are fewer photos than sentences. The first sentence gets the most striking photo that fits it.

{chr(10).join(bloques)}

Answer only with JSON, one photo number per sentence, in order:
{{"stories": [{{"sentences": [0, 2, 1]}}]}}"""
    try:
        planes = como_objeto(gemini(prompt, temperatura=0.0, rapido=True)).get("stories") or []
    except ErrorGemini:
        planes = []
    for k, (h, s) in enumerate(zip(historias, guion["stories"])):
        n_or, n_f = len(_oraciones(s["narration"])), len(h["fotos"])
        plan = planes[k].get("sentences") if k < len(planes) and isinstance(planes[k], dict) else None
        if not (isinstance(plan, list) and len(plan) == n_or and all(isinstance(x, int) and 0 <= x < n_f for x in plan)):
            plan = [i % n_f for i in range(n_or)]
        s["_fotos"] = plan


MAX_TOMA = 3.0  # segundos máximos que una foto se queda en pantalla


def _tramos_noticia(h, s, palabras_parte, ini, fin):
    """[(segundos, foto)] de una noticia: cada oración con su foto; si una oración dura más de 3 s, se
    parte y entra otra foto de la noticia que todavía no haya salido (para que se mueva más)."""
    oraciones = _oraciones(s["narration"])
    plan = s.get("_fotos") or [i % len(h["fotos"]) for i in range(len(oraciones))]
    inicios, idx = [], 0
    for o in oraciones:
        inicios.append(palabras_parte[idx][1] if idx < len(palabras_parte) else fin)
        idx += len(o.split())
    sobrantes = [j for j in range(len(h["fotos"])) if j not in plan]
    tramos, k_extra = [], 0
    for i, foto in enumerate(plan):
        a = ini if i == 0 else inicios[i]
        b = inicios[i + 1] if i + 1 < len(oraciones) else fin
        if b - a <= 0:
            continue
        cortes = max(1, math.ceil((b - a) / MAX_TOMA))
        for c in range(cortes):
            if c and sobrantes:
                elegida = sobrantes[k_extra % len(sobrantes)]
                k_extra += 1
            else:
                elegida = foto
            tramos.append(((b - a) / cortes, h["fotos"][elegida]))
    return tramos or [(fin - ini, h["fotos"][0])]


def armar_video(guion, historias, salida, fecha):
    n = len(historias)
    cierre = CIERRE.format(n=n)
    partes = [guion["hook"]] + [s["narration"] for s in guion["stories"]] + [cierre]
    with tempfile.TemporaryDirectory() as tmp:
        try:
            for velocidad in ("+0%", "-7%"):
                audio, limites, palabras, dur_voz, por_parte = narrar(partes, tmp, velocidad)
                if dur_voz >= MINIMO_SEG - 4 or velocidad == "-7%":
                    break
                log(f"  la voz dura {dur_voz:.1f} s: se repite un poco más despacio")
            if dur_voz > MAXIMO_SEG:
                audio, limites, palabras, dur_voz, por_parte = narrar(partes, tmp, "+8%")
        except RuntimeError as e:
            if not os.getenv("GEMINI_API_KEY", "").strip():
                raise
            log(f"  {e}: se usa la voz de respaldo de Gemini")
            AVISOS.append("La voz de Andrew (Microsoft) no respondió hoy: este video salió con la voz de "
                          "respaldo de Google, y los subtítulos van aproximados.")
            audio, limites, palabras, dur_voz, por_parte = narrar(partes, tmp, motor="gemini")
        dur = max(dur_voz + 0.6, MINIMO_SEG)  # si falta poco, el cierre se queda unos segundos más
        log(f"  voz: {dur_voz:.1f} s · video: {dur:.1f} s")
        bordes = [0.0] + [fin + PAUSA / 2 for _, fin in limites[:-1]] + [dur + 1]
        portada = historias[0]["fotos"][0]
        segmentos = [{"tipo": "portada", "ini": bordes[0], "fin": bordes[1],
                      "tramos": [(bordes[1] - bordes[0], portada)],
                      "tab": f"TOP {n} TODAY", "titulo": guion["cover_title"], "claves": []}]
        cambios = 0
        for k, (h, s) in enumerate(zip(historias, guion["stories"]), 1):
            tramos = _tramos_noticia(h, s, por_parte[k], bordes[k], bordes[k + 1])
            cambios += len(tramos)
            segmentos.append({"tipo": "noticia", "ini": bordes[k], "fin": bordes[k + 1], "tramos": tramos,
                              "tab": h["tab"], "titulo": s["title"], "claves": s.get("keywords") or []})
        segmentos.append({"tipo": "cierre", "ini": bordes[n + 1], "fin": bordes[n + 2]})
        log(f"  {cambios} cambios de foto en {n} noticias (uno cada {dur / max(1, cambios):.1f} s)")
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
    texto = guion.get("caption", "")
    creditos = []
    for h in historias:
        for f in h["fotos"]:
            if f.get("credito") and f["credito"] not in creditos:
                creditos.append(f["credito"])
    if creditos:  # las fotos de Wikimedia Commons piden el crédito del autor
        texto += "\n📷 Wikimedia Commons: " + "; ".join(creditos)
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML",
                            "text": "📋 Texto para TikTok (tócalo para copiarlo):\n\n<code>"
                                    + html.escape(texto) + "</code>"})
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


# ----------------------------------------------------------------------------- TikTok (por Zernio)
# Igual que el bot de Coordenada 18: publica en TikTok por Zernio, sin app propia de TikTok.
# Se activa solo con los dos secretos ZERNIO_API_KEY y ZERNIO_TIKTOK_ID. El id de la cuenta es
# obligatorio a propósito: en Zernio también está @coordenada18, y el noticiero en inglés nunca
# debe publicar en esa cuenta por equivocación.

ZERNIO = "https://zernio.com/api/v1"


def tiktok_activo():
    return bool(os.getenv("ZERNIO_API_KEY", "").strip() and os.getenv("ZERNIO_TIKTOK_ID", "").strip())


def zernio(metodo, ruta, **kw):
    r = requests.request(metodo, f"{ZERNIO}/{ruta}", timeout=120,
                         headers={"Authorization": f"Bearer {os.environ['ZERNIO_API_KEY'].strip()}"}, **kw)
    try:
        datos = r.json()
    except ValueError:
        datos = {}
    if r.status_code >= 400:
        msg = (datos.get("error") or datos.get("message")) if isinstance(datos, dict) else None
        if isinstance(msg, dict):
            msg = msg.get("message") or json.dumps(msg)[:200]
        raise RuntimeError(f"Zernio HTTP {r.status_code}: {msg or r.text[:200]}")
    return datos


def _buscar(dato, clave):
    """Busca una clave en cualquier parte de la respuesta (las respuestas de Zernio vienen anidadas)."""
    if isinstance(dato, dict):
        if dato.get(clave):
            return dato[clave]
        dato = list(dato.values())
    if isinstance(dato, list):
        for x in dato:
            v = _buscar(x, clave)
            if v:
                return v
    return None


def _titulo_tiktok(t):
    """TikTok deja 90 letras de título en las fotos, sin hashtags."""
    t = re.sub(r"\s+", " ", re.sub(r"#\S+", "", t or "")).strip()
    if len(t) > 90:
        t = t[:88].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"
    return t


def publicar_tiktok(ruta, texto, titulo=None, video=False):
    """Publica en TikTok (por Zernio) el video o la imagen. Devuelve el enlace o un aviso de que se está procesando."""
    cuenta = os.environ["ZERNIO_TIKTOK_ID"].strip()
    with open(ruta, "rb") as f:
        datos = f.read()
    nombre, tipo = ("coordinate18.mp4", "video/mp4") if video else ("coordinate18.jpg", "image/jpeg")
    p = zernio("POST", "media/presign", json={"filename": nombre, "contentType": tipo, "size": len(datos)})
    r = requests.put(p["uploadUrl"], data=datos, headers={"Content-Type": tipo}, timeout=600)
    r.raise_for_status()
    if video:
        contenido = texto[:2200]
        ajustes = {"privacy_level": "PUBLIC_TO_EVERYONE", "allow_comment": True, "allow_duet": True,
                   "allow_stitch": True, "content_preview_confirmed": True, "express_consent_given": True}
    else:
        contenido = _titulo_tiktok(titulo or texto)
        ajustes = {"privacy_level": "PUBLIC_TO_EVERYONE", "allow_comment": True,
                   "media_type": "photo", "photo_cover_index": 0, "description": texto[:4000],
                   "auto_add_music": True, "content_preview_confirmed": True, "express_consent_given": True}
    d = zernio("POST", "posts", json={
        "content": contenido,
        "mediaItems": [{"type": "video" if video else "image", "url": p["publicUrl"]}],
        "platforms": [{"platform": "tiktok", "accountId": cuenta}],
        "tiktokSettings": ajustes,
        "publishNow": True,
    })
    post_id = _buscar(d, "_id") or _buscar(d, "id")
    for _ in range(8):  # TikTok tarda un poco en procesarla
        enlace = _buscar(d, "platformPostUrl")
        if enlace:
            return enlace
        estado = str(_buscar(d, "status") or "").lower()
        if estado in ("failed", "error"):
            raise RuntimeError(str(_buscar(d, "errorMessage") or _buscar(d, "error") or "TikTok la rechazó")[:250])
        if not post_id:
            break
        time.sleep(15)
        d = zernio("GET", f"posts/{post_id}")
    return "enviada (TikTok la está procesando)"


def subir_a_tiktok(que, ruta, texto, titulo=None, video=False):
    """Publica en TikTok y avisa por Telegram cómo salió. Si TikTok falla, la ronda no falla:
    lo de Telegram ya llegó y se puede subir a mano."""
    if not tiktok_activo():
        return
    log("  Publicando en TikTok (Zernio)")
    try:
        enlace = publicar_tiktok(ruta, texto, titulo, video)
        log(f"  TikTok: {enlace}")
        mensaje = f"✅ {que} publicado en TikTok: {enlace}"
        if video:
            mensaje += "\n⚠️ Revisa en TikTok que tenga la etiqueta de contenido generado por IA (por la voz)."
        avisar(mensaje)
    except Exception as e:  # noqa: BLE001
        log(f"  TikTok falló: {e}")
        avisar(f"⚠️ {que} no se pudo publicar en TikTok: {str(e)[:250]}\nSúbelo a mano con lo que te llegó arriba.")


# ----------------------------------------------------------------------------- muestra

def foto_de_muestra(color, numero, tamano=(1600, 1067)):
    w, h = tamano
    img = Image.new("RGB", (w, h), color)
    d = ImageDraw.Draw(img)
    for x in range(0, w, 80):
        d.line([(x, 0), (x, h)], fill=tuple(min(255, c + 22) for c in color), width=2)
    r = min(w, h) // 4
    d.ellipse([w // 2 - r, h // 2 - r, w // 2 + r, h // 2 + r], fill=tuple(min(255, c + 55) for c in color))
    d.rectangle([4, 4, w - 5, h - 5], outline=(255, 255, 255), width=8)  # el borde muestra si se recorta
    d.text((60, 50), f"SAMPLE PHOTO {numero}", font=plantilla.R.fuente("Montserrat.ttf", 80, 800),
           fill=(255, 255, 255))
    return img


LUGARES_MUESTRA = ["Times Square", "Golden Gate Bridge", "Yankee Stadium", "Grand Canyon", "Statue of Liberty"]


def datos_de_muestra():
    colores = [(64, 74, 96), (50, 84, 72), (92, 64, 52), (70, 58, 96), (40, 80, 104)]
    tamanos = [(1600, 1067), (1200, 1200), (1000, 1400)]
    tabs = ["MONEY", "WEATHER", "SPORTS", "TECH", "VIRAL"]
    historias = []
    for k in range(5):
        fotos = [{"img": foto_de_muestra(tuple(min(255, c + 18 * j) for c in colores[k]), f"{k + 1}.{j + 1}",
                                         tamanos[j]), "fx": 0.5, "fy": 0.45, "desc": f"sample photo {j + 1}",
                  "credito": None} for j in range(3)]
        # fotos reales de Wikimedia Commons (para probar esa búsqueda y ver el movimiento con fotos de verdad)
        reales = []
        for url, pagina, credito in fotos_commons(LUGARES_MUESTRA[k], maximo=3):
            img = descargar_imagen(url, pagina)
            if img is not None:
                reales.append({"img": img, "fx": 0.5, "fy": 0.45, "desc": LUGARES_MUESTRA[k], "credito": credito})
            if len(reales) >= 2:
                break
        log(f"  muestra {k + 1}: {len(reales)} foto(s) de Wikimedia Commons («{LUGARES_MUESTRA[k]}»)")
        historias.append({"tab": tabs[k], "fotos": (reales + fotos)[:3],
                          "textos": [({"medio": "Sample", "link": "https://example.com"}, "")]})
    numeros = ["first", "second", "third", "fourth", "fifth"]
    guion = {
        "hook": "This is a sample of your daily Top 5 video.",
        "cover_title": "This is how <a>your daily video</a> will look",
        "stories": [{"title": f"Sample story {k + 1}: <a>the title</a> goes here",
                     "place": "United States", "_fotos": [0, 1, 2],
                     "narration": f"This is where the {numeros[k]} story goes, with its own photos. "
                                  "Every story gets about thirty words: what happened and why it matters to people. "
                                  "Then what comes next, while the key words show up on screen."}
                    for k in range(5)],
        "caption": "Sample of the daily Top 5 video. #news #topstories #usnews #coordinate18news #dailynews",
    }
    return guion, historias


# ----------------------------------------------------------------------------- clips con video real

PALABRAS_CLIP = (45, 65)  # con la voz de Andrew, unos 16 a 23 segundos


def escribir_guion_clip(h, analisis, segundos_video):
    fuentes = "\n".join(f"--- {it['medio']}: {it['titulo']}\n{texto[:2600]}" for it, texto in h["textos"][:2])
    prompt = f"""Write the narration for a short TikTok news clip. The narrator speaks over real video of the story.

What the video shows: {analisis.get("que_se_ve", "")}
What is said in the video: {analisis.get("que_se_dice", "")}
The usable video lasts about {int(segundos_video)} seconds.

- "narration": {PALABRAS_CLIP[0]} to {PALABRAS_CLIP[1]} words. The first sentence is the hook: the most surprising fact,
  said so that it matches what is on screen. Then what happened, then why it matters or what comes next.
  Describe what people are watching when it helps, but only facts from the sources.
- "title": at most 9 words, with <a></a> around 1 to 3 key words.
- "keywords": 2 to 4 single words from the narration that carry the news.
- "caption": the TikTok description, at most 150 characters, plus 5 hashtags (#news first).

SOURCES:
{fuentes}

Answer only with JSON:
{{"title": "...", "narration": "...", "keywords": ["..."], "caption": "..."}}"""
    return como_objeto(gemini(prompt, SISTEMA_GUION, temperatura=0.5))


def mandar_clip(video, dur, guion, h, red, url_video):
    cid = chat_id()
    with open(video, "rb") as f:
        tg("sendVideo", timeout=300, data={"chat_id": cid, "supports_streaming": "true", "width": 1080,
                                            "height": 1350, "duration": int(dur),
                                            "caption": f"🎥 Coordinate 18 News · Clip ({int(dur // 60)}:{int(dur % 60):02d})"},
           files={"video": ("clip.mp4", f, "video/mp4")})
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML",
                            "text": "📋 Texto para TikTok (tócalo para copiarlo):\n\n<code>"
                                    + html.escape(guion.get("caption", "")) + "</code>"})
    enlaces = " · ".join(f'<a href="{html.escape(it["link"])}">{html.escape(it["medio"])}</a>' for it, _ in h["textos"][:2])
    texto = [f"🔎 <b>Fuentes</b>: {enlaces}",
             f'🎬 Video original: <a href="{html.escape(url_video)}">{html.escape(red)}</a>',
             "",
             "ℹ️ Es un clip de menos de 1 minuto: no entra al programa de recompensas, sirve para ganar seguidores.",
             "⚠️ Al subirlo a TikTok, activa la etiqueta de contenido generado por IA (por la voz)."]
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML", "disable_web_page_preview": "true",
                            "text": "\n".join(texto)})


class SinVideo(RuntimeError):
    """El clip no encontró ningún video que sirva: en ese turno se hace una noticia en imagen."""


def ronda_clip():
    """Un clip con el video real de una noticia viral de EE. UU., la voz de Andrew encima y la plantilla
    de Coordenada 18. Prueba las noticias en orden hasta que una tenga un video que sirva."""
    os.makedirs(SALIDA, exist_ok=True)
    plantilla.R.asegurar_fuentes()
    historial = cargar_historial()
    log("1. Leyendo los medios de EE. UU.")
    items, titulares = leer_medios(historial)
    if len(items) < 10:
        raise RuntimeError(f"solo {len(items)} noticias nuevas en los medios")
    log("2. Escogiendo noticias con video")
    elegidas = elegir(items, titulares, historial, clip=True)
    salida = os.path.join(SALIDA, "clip.mp4")
    motivos = []
    for s in elegidas[:CANDIDATAS_CLIP]:
        principal = s["items"][0]
        log(f"  · [{s['tab']}] {principal['titulo'][:90]}")
        with ThreadPoolExecutor(3) as ex:
            articulos = list(ex.map(lambda it: leer_articulo(it["link"]), s["items"]))
        textos = [(it, a["texto"]) for it, a in zip(s["items"], articulos) if len(a["texto"]) > 400]
        if not textos:
            log("    sin texto legible: se salta")
            continue
        candidatos = []
        for it, a in zip(s["items"], articulos):
            candidatos += [c for c in a["videos"] if c[0] != "TikTok"]
            if a["reproductor"]:
                candidatos.append((it["medio"], it["link"]))  # el video de la propia página
        carpeta = os.path.join(SALIDA, "clip_tmp")
        shutil.rmtree(carpeta, ignore_errors=True)
        resumen = textos[0][1][:700]
        original, info, analisis, red, url = clips.buscar_clip(candidatos, principal["titulo"], resumen,
                                                               s.get("consulta_video", ""), carpeta, gemini)
        if not original:
            motivos.append(f"{principal['titulo'][:60]}: {'; '.join(analisis['motivos'][:2])}")
            continue
        h = {**s, "textos": textos}
        ini, largo, _ = clips.escoger_corte(analisis, min(info["dur"], clips.MAX_ANALISIS) or clips.TOPE_REEL)
        log("3. Escribiendo y revisando la narración")
        guion = escribir_guion_clip(h, analisis, largo)
        if not guion.get("narration") or not guion.get("title"):
            motivos.append("Gemini no devolvió la narración")
            continue
        uno = {"stories": [{"title": guion["title"], "place": "", "narration": guion["narration"]}]}
        uno = revisar_guion(uno, [h])
        guion.update(title=uno["stories"][0]["title"], narration=uno["stories"][0]["narration"])
        log(f"  [{len(guion['narration'].split())} palabras] {re.sub(r'</?a>', '', guion['title'])}")
        log("4. Voz y clip")
        try:
            fx = float(analisis.get("sujeto_x", 0.5))
            fx = min(1.0, max(0.0, fx / 1000 if fx > 1 else fx))
        except (TypeError, ValueError):
            fx = 0.5
        try:
            audio, _, palabras, dur_voz, _ = narrar([guion["narration"]], carpeta)
        except RuntimeError as e:
            log(f"  {e}: se usa la voz de respaldo de Gemini")
            audio, _, palabras, dur_voz, _ = narrar([guion["narration"]], carpeta, motor="gemini")
        voz = (audio, [{"t": p, "ini": a, "fin": b} for p, a, b in palabras], dur_voz)
        ruta, dur = clips.armar_reel(original, guion["title"], s["tab"], salida, fx, ini, None, carpeta,
                                     voz=voz, claves=guion.get("keywords") or [])
        ruta, extra = clips.agregar_siguenos(ruta, 1.5)
        dur += extra
        log(f"  clip listo: {dur:.1f} s, {os.path.getsize(ruta) / 1e6:.1f} MB (video de {red})")
        with open(os.path.join(SALIDA, "clip.json"), "w", encoding="utf-8") as f:
            json.dump({**guion, "video": url, "red": red}, f, ensure_ascii=False, indent=1)
        if os.getenv("TELEGRAM_TOKEN", "").strip():
            log("5. Mandando a Telegram")
            mandar_clip(ruta, dur, guion, h, red, url)
        subir_a_tiktok("El clip", ruta, guion.get("caption", ""), video=True)
        historial = cargar_historial()
        ahora = dt.datetime.now(dt.timezone.utc).isoformat()
        for it, _ in textos:
            historial.append({"url": it["link"], "titulo": it["titulo"], "fecha": ahora})
        guardar_historial(historial)
        shutil.rmtree(carpeta, ignore_errors=True)
        return
    raise SinVideo("ninguna noticia tuvo un video que sirva. " + " | ".join(motivos[:3]))


# ----------------------------------------------------------------------------- noticias en imagen

CANDIDATAS_IMAGEN = 4  # noticias que se prueban para la imagen, hasta que una tenga foto limpia


def escribir_texto_imagen(h):
    fuentes = "\n".join(f"--- {it['medio']}: {it['titulo']}\n{texto[:2600]}" for it, texto in h["textos"][:2])
    prompt = f"""Write a news post in image format for TikTok (photo post). The image shows a photo of the story and the
title on a blue band.

- "title": the title on the image, at most 12 words, factual and punchy, with <a></a> around the 1 to 3 key words.
- "tiktok_title": the title of the TikTok photo post, at most 80 characters, no hashtags.
- "text": the description, 40 to 70 words: the most surprising fact first, then what happened, then why it matters
  or what comes next.
- "hashtags": 5 hashtags, #news first.

SOURCES:
{fuentes}

Answer only with JSON:
{{"title": "...", "tiktok_title": "...", "text": "...", "hashtags": ["#news", "..."]}}"""
    return como_objeto(gemini(prompt, SISTEMA_GUION, temperatura=0.5))


def mandar_imagen(ruta, nota, h, foto):
    cid = chat_id()
    with open(ruta, "rb") as f:
        tg("sendPhoto", timeout=120, data={"chat_id": cid, "caption": "🖼 Coordinate 18 News · noticia en imagen"},
           files={"photo": ("noticia.jpg", f, "image/jpeg")})
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML",
                            "text": "📌 Título para TikTok (tócalo para copiarlo):\n\n<code>"
                                    + html.escape(nota["tiktok_title"]) + "</code>"})
    texto = nota["text"] + "\n\n" + " ".join(nota["hashtags"])
    if foto.get("credito"):  # las fotos de Wikimedia Commons piden el crédito del autor
        texto += "\n📷 Wikimedia Commons: " + foto["credito"]
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML",
                            "text": "📋 Descripción para TikTok (tócala para copiarla):\n\n<code>" + html.escape(texto) + "</code>"})
    enlaces = " · ".join(f'<a href="{html.escape(it["link"])}">{html.escape(it["medio"])}</a>' for it, _ in h["textos"][:2])
    tg("sendMessage", data={"chat_id": cid, "parse_mode": "HTML", "disable_web_page_preview": "true",
                            "text": f"🔎 <b>Fuentes</b>: {enlaces}"})


def ronda_imagen():
    """Una noticia viral de EE. UU. en imagen, con la plantilla de imagen de Coordenada 18 (la de sus
    publicaciones: foto arriba, banda azul con franja roja, pestaña, título en blanco y amarillo, logo)."""
    os.makedirs(SALIDA, exist_ok=True)
    plantilla.R.asegurar_fuentes()
    historial = cargar_historial()
    log("1. Leyendo los medios de EE. UU.")
    items, titulares = leer_medios(historial)
    if len(items) < 10:
        raise RuntimeError(f"solo {len(items)} noticias nuevas en los medios")
    log("2. Escogiendo la noticia")
    elegidas = elegir(items, titulares, historial)
    if not elegidas:
        raise RuntimeError("Gemini no escogió ninguna noticia (probablemente estaba saturado)")
    huellas = []
    for s in elegidas[:CANDIDATAS_IMAGEN]:
        principal = s["items"][0]
        log(f"  · [{s['tab']}] {principal['titulo'][:90]}")
        with ThreadPoolExecutor(3) as ex:
            articulos = list(ex.map(lambda it: leer_articulo(it["link"]), s["items"]))
        textos = [(it, a["texto"]) for it, a in zip(s["items"], articulos) if len(a["texto"]) > 400]
        if not textos:
            log("    sin texto legible: se salta")
            continue
        candidatas = [(f, it["link"], None) for it, a in zip(s["items"], articulos) for f in a["fotos"]]
        fotos = buscar_fotos(candidatas, principal["titulo"], huellas, maximo=1)
        for termino in s.get("buscar", []):
            if fotos:
                break
            fotos = buscar_fotos(fotos_commons(termino), principal["titulo"], huellas, maximo=1)
        if not fotos:
            log("    sin foto limpia: se salta")
            continue
        h = {**s, "textos": textos}
        log("3. Escribiendo y revisando el texto")
        nota = escribir_texto_imagen(h)
        if not nota.get("title") or not nota.get("text"):
            log("    Gemini no devolvió el texto: se salta")
            continue
        uno = revisar_guion({"stories": [{"title": nota["title"], "place": "", "narration": nota["text"]}]}, [h])
        nota.update(title=uno["stories"][0]["title"], text=uno["stories"][0]["narration"])
        nota["tiktok_title"] = (nota.get("tiktok_title") or re.sub(r"</?a>", "", nota["title"]))[:90]
        etiquetas = [t if str(t).startswith("#") else f"#{t}" for t in (nota.get("hashtags") or [])][:5]
        nota["hashtags"] = etiquetas or ["#news", "#usnews", "#breakingnews", "#trending", "#coordinate18news"]
        log("4. Armando la imagen")
        foto = fotos[0]
        ruta_foto = os.path.join(SALIDA, "foto.jpg")
        foto["img"].save(ruta_foto, "JPEG", quality=95)
        ruta = os.path.join(SALIDA, "noticia.jpg")
        plantilla.R.render(argparse.Namespace(
            titulo=nota["title"], categoria=s["tab"], foto=ruta_foto, foco=foto["fy"],
            logo=plantilla.LOGO, sin_logo=False, alerta=False, urgente=False, credito=None,
            dato=None, dato_sub=None, salida=ruta))
        os.remove(ruta_foto)
        log(f"  imagen lista: {re.sub(r'</?a>', '', nota['title'])}")
        with open(os.path.join(SALIDA, "noticia.json"), "w", encoding="utf-8") as f:
            json.dump(nota, f, ensure_ascii=False, indent=1)
        if os.getenv("TELEGRAM_TOKEN", "").strip():
            log("5. Mandando a Telegram")
            mandar_imagen(ruta, nota, h, foto)
        descripcion = nota["text"] + "\n\n" + " ".join(nota["hashtags"])
        if foto.get("credito"):
            descripcion += "\n📷 Wikimedia Commons: " + foto["credito"]
        subir_a_tiktok("La noticia en imagen", ruta, descripcion, titulo=nota["tiktok_title"])
        historial = cargar_historial()
        ahora = dt.datetime.now(dt.timezone.utc).isoformat()
        for it, _ in textos:
            historial.append({"url": it["link"], "titulo": it["titulo"], "fecha": ahora})
        guardar_historial(historial)
        return
    raise RuntimeError("ninguna de las noticias escogidas tuvo una foto limpia")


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
        log("6. Escogiendo qué foto va con cada oración")
        asignar_fotos(guion, historias)
    for s in guion["stories"]:
        log(f"  [{len(s['narration'].split())} palabras] {re.sub(r'</?a>', '', s['title'])}")
    log("7. Voz y video")
    video, dur, momentos = armar_video(guion, historias, video, fecha)
    hoja = plantilla.hoja_de_cuadros(video, os.path.join(SALIDA, "hoja.jpg"), momentos)
    with open(os.path.join(SALIDA, "guion.json"), "w", encoding="utf-8") as f:
        json.dump(guion, f, ensure_ascii=False, indent=1)
    log(f"  video listo: {dur:.1f} s, {os.path.getsize(video) / 1e6:.1f} MB")
    if os.getenv("TELEGRAM_TOKEN", "").strip():
        log("8. Mandando a Telegram")
        mandar(video, dur, guion, historias, hoja)
    else:
        log("8. Sin TELEGRAM_TOKEN: el video se queda en la carpeta salida/")
    if not muestra:
        subir_a_tiktok("El video Top 5", video, guion.get("caption", ""), video=True)
    if not muestra:
        historial = cargar_historial()
        ahora = dt.datetime.now(dt.timezone.utc).isoformat()
        for h in historias:
            for it, _ in h["textos"]:
                historial.append({"url": it["link"], "titulo": it["titulo"], "fecha": ahora})
        guardar_historial(historial)


def main():
    tipo = os.getenv("TIPO", "").strip().lower()
    try:
        if tipo == "clip":
            try:
                ronda_clip()
            except SinVideo as e:
                log(f"El clip no salió ({str(e)[:200]}). En su lugar va una noticia en imagen.")
                if os.getenv("TELEGRAM_TOKEN", "").strip():
                    avisar("ℹ️ Coordinate 18 News: esta vez ninguna noticia tuvo un video que sirva para el clip. "
                           "En su lugar te llega una noticia en imagen.")
                tipo = "imagen"
                ronda_imagen()
        else:
            {"imagen": ronda_imagen}.get(tipo, ronda)()
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        if os.getenv("TELEGRAM_TOKEN", "").strip():
            que, flujo = {"clip": ("el clip", "Clip con video"),
                          "imagen": ("la noticia en imagen", "Noticia en imagen")}.get(tipo, ("el video Top 5", "Video Top 5"))
            avisar(f"⚠️ Coordinate 18 News: {que} no se pudo hacer.\nMotivo: {str(e)[:300]}\n"
                   f"Puedes volver a intentarlo en GitHub: Actions → {flujo} → Run workflow.")
        sys.exit(1)


if __name__ == "__main__":
    main()
