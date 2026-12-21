#!/usr/bin/env python3
"""Video de Coordinate 18 News (1080x1920, 9:16).

Partes del video:
  - Portada (gancho): foto de la noticia 1, «TOP 5» grande, pestaña TOP 5 TODAY y el título del día.
  - Una parte por noticia: foto con zoom lento, logo, contador 2/5, subtítulos de 1 o 2 palabras,
    ubicación, franja azul con pestaña roja, título (blanco + amarillo) y barra de avance.
  - Cierre: logo grande y «Follow Coordinate 18 News».

Todo lo importante queda dentro de la zona segura de TikTok (lejos de los botones de la derecha,
de las pestañas de arriba y del texto de abajo).
"""
import os
import re
import subprocess
import urllib.request

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920
FPS = 30
FOTO_H = 1120                 # alto de la zona de la foto
MARGEN = 64                   # margen izquierdo
ANCHO_TXT = W - MARGEN - 150  # el texto no llega a los botones de la derecha

AZUL = (11, 59, 143)
AZUL_OSCURO = (7, 31, 77)
AMARILLO = (255, 199, 44)
ROJO = (206, 17, 38)
BLANCO = (255, 255, 255)
GRIS_CLARO = (201, 214, 242)

AQUI = os.path.dirname(os.path.abspath(__file__))
FD = os.path.join(AQUI, "fonts")
FUENTES = {
    "Anton.ttf": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    "Montserrat.ttf": "https://raw.githubusercontent.com/google/fonts/main/ofl/montserrat/Montserrat%5Bwght%5D.ttf",
}


def asegurar_fuentes():
    os.makedirs(FD, exist_ok=True)
    for nombre, url in FUENTES.items():
        ruta = os.path.join(FD, nombre)
        if not os.path.exists(ruta) or os.path.getsize(ruta) < 1000:
            urllib.request.urlretrieve(url, ruta)


_CACHE = {}


def fuente(nombre, tam, peso=None):
    clave = (nombre, tam, peso)
    if clave not in _CACHE:
        f = ImageFont.truetype(os.path.join(FD, nombre), tam)
        if peso:
            try:
                f.set_variation_by_axes([peso])
            except Exception:  # noqa: BLE001
                pass
        _CACHE[clave] = f
    return _CACHE[clave]


def anton(tam):
    return fuente("Anton.ttf", tam)


def mont(tam, peso=700):
    return fuente("Montserrat.ttf", tam, peso)


def ancho(f, t, trk=0):
    return f.getlength(t) + trk * max(0, len(t) - 1)


def escribir(d, x, y, t, f, color, trk=0):
    if not trk:
        d.text((x, y), t, font=f, fill=color)
        return x + f.getlength(t)
    for c in t:
        d.text((x, y), c, font=f, fill=color)
        x += f.getlength(c) + trk
    return x - trk


# ----------------------------------------------------------------------------- título con resaltado

def fichas(titulo):
    """«What changes in <a>your paycheck</a>» → [(PALABRA, color)]. Solo blanco y amarillo."""
    out, color = [], BLANCO
    for parte in re.split(r"(</?a>)", titulo, flags=re.I):
        p = parte.lower()
        if p == "<a>":
            color = AMARILLO
        elif p == "</a>":
            color = BLANCO
        else:
            out += [(w.upper(), color) for w in parte.split()]
    return out


def maquetar(toks, f, ancho_max):
    lineas, act, w_act = [], [], 0
    esp = f.getlength(" ")
    for w, c in toks:
        ww = f.getlength(w)
        if act and w_act + esp + ww > ancho_max:
            lineas.append(act)
            act, w_act = [], 0
        w_act += (esp if act else 0) + ww
        act.append((w, c))
    if act:
        lineas.append(act)
    return lineas


def titulo_que_cabe(titulo, ancho_max, max_lineas=3, grande=92, chico=58):
    toks = fichas(titulo)
    for tam in range(grande, chico - 1, -2):
        f = anton(tam)
        lineas = maquetar(toks, f, ancho_max)
        if len(lineas) <= max_lineas:
            return f, lineas, tam
    f = anton(chico)
    return f, maquetar(toks, f, ancho_max)[:max_lineas], chico


# ----------------------------------------------------------------------------- piezas

def logo_circulo(diam, borde=None):
    """El círculo azul con el 18 y la línea amarilla del paralelo 18."""
    esc = 4
    D = diam * esc
    img = Image.new("RGBA", (D, D), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    b = (borde or max(3, diam // 18)) * esc
    d.ellipse([0, 0, D - 1, D - 1], fill=BLANCO + (255,))
    d.ellipse([b, b, D - 1 - b, D - 1 - b], fill=AZUL + (255,))
    # línea amarilla (paralelo 18) recortada al círculo
    linea = Image.new("L", (D, D), 0)
    ImageDraw.Draw(linea).rectangle([0, int(D * 0.66), D, int(D * 0.66) + max(2, diam // 34) * esc], fill=255)
    interior = Image.new("L", (D, D), 0)
    ImageDraw.Draw(interior).ellipse([b, b, D - 1 - b, D - 1 - b], fill=255)
    from PIL import ImageChops
    img.paste(AMARILLO + (255,), (0, 0), ImageChops.multiply(linea, interior))
    f = anton(int(D * 0.5))
    t = "18"
    bb = d.textbbox((0, 0), t, font=f)
    d.text(((D - (bb[2] - bb[0])) / 2 - bb[0], (D - (bb[3] - bb[1])) / 2 - bb[1]), t, font=f, fill=BLANCO)
    return img.resize((diam, diam), Image.LANCZOS)


def pastilla_logo():
    """Logo arriba a la izquierda: círculo + COORDINATE 18 / NEWS sobre una pastilla azul oscuro."""
    circ = logo_circulo(96)
    f1, f2 = anton(38), anton(28)
    w_txt = max(ancho(f1, "COORDINATE 18", 2), ancho(f2, "NEWS", 9))
    pw, ph = int(12 + 96 + 18 + w_txt + 34), 120
    img = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, pw - 1, ph - 1], radius=ph // 2, fill=AZUL_OSCURO + (232,))
    img.alpha_composite(circ, (12, 12))
    x = 12 + 96 + 18
    escribir(d, x, 18, "COORDINATE 18", f1, BLANCO, 2)
    escribir(d, x, 66, "NEWS", f2, AMARILLO, 9)
    return img


def contador(n, total):
    D = 128
    img = Image.new("RGBA", (D * 4, D * 4), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse([0, 0, D * 4 - 1, D * 4 - 1], fill=AMARILLO + (255,))
    img = img.resize((D, D), Image.LANCZOS)
    d = ImageDraw.Draw(img)
    f = anton(52)
    t = f"{n}/{total}"
    bb = d.textbbox((0, 0), t, font=f)
    d.text(((D - (bb[2] - bb[0])) / 2 - bb[0], (D - (bb[3] - bb[1])) / 2 - bb[1]), t, font=f, fill=AZUL_OSCURO)
    return img


def chip_lugar(lugar):
    f = mont(32, 600)
    w_t = f.getlength(lugar)
    cw, ch = int(28 + 30 + 14 + w_t + 30), 64
    img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, cw - 1, ch - 1], radius=ch // 2, fill=BLANCO + (255,))
    # alfiler de ubicación
    cx, cy = 28 + 15, ch // 2 - 3
    d.ellipse([cx - 13, cy - 15, cx + 13, cy + 11], fill=ROJO)
    d.polygon([(cx - 11, cy + 2), (cx + 11, cy + 2), (cx, cy + 20)], fill=ROJO)
    d.ellipse([cx - 5, cy - 7, cx + 5, cy + 3], fill=BLANCO)
    d.text((28 + 30 + 14, (ch - 40) / 2 - 2), lugar, font=f, fill=AZUL_OSCURO)
    return img


def recortar_cubrir(img, w, h, fx=0.5, fy=0.4):
    iw, ih = img.size
    e = max(w / iw, h / ih)
    img = img.resize((max(w, round(iw * e)), max(h, round(ih * e))), Image.LANCZOS)
    x = int(min(max(fx * img.width - w / 2, 0), img.width - w))
    y = int(min(max(fy * img.height - h / 2, 0), img.height - h))
    return img.crop((x, y, x + w, y + h))


def capa_franja(tab, titulo, n=None, total=None, pie=None, alto_titulo=3):
    """Franja azul de abajo con pestaña, título y barra de avance. Devuelve RGBA de todo el cuadro."""
    capa = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(capa)
    d.rectangle([0, FOTO_H, W, H], fill=AZUL + (255,))
    # pestaña roja
    ft = mont(34, 800)
    tw = ancho(ft, tab.upper(), 3)
    d.rectangle([MARGEN, FOTO_H - 36, MARGEN + tw + 44, FOTO_H + 34], fill=ROJO + (255,))
    escribir(d, MARGEN + 22, FOTO_H - 36 + 14, tab.upper(), ft, BLANCO, 3)
    # título
    f, lineas, tam = titulo_que_cabe(titulo, ANCHO_TXT, alto_titulo)
    y = FOTO_H + 74
    alto_l = int(tam * 1.08)
    for linea in lineas:
        x = MARGEN
        for i, (w, c) in enumerate(linea):
            if i:
                x += f.getlength(" ")
            x = escribir(d, x, y, w, f, c)
        y += alto_l
    # barra de avance y pie (debajo del borde real de la última línea)
    yb = max(y + int(tam * 0.32) + 26, 1500)
    if n and total:
        gap = 12
        seg = (ANCHO_TXT - gap * (total - 1)) / total
        for k in range(total):
            x0 = MARGEN + k * (seg + gap)
            col = AMARILLO if k < n else (255, 255, 255, 80)
            d.rounded_rectangle([x0, yb, x0 + seg, yb + 12], radius=6, fill=col)
        yb += 34
    if pie:
        escribir(d, MARGEN, yb, pie, mont(30, 650), GRIS_CLARO, 2)
    return capa


def caja_subtitulo(texto):
    f = anton(112)
    t = texto.upper()
    bb = f.getbbox(t)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    while tw > W - 200 and f.size > 70:
        f = anton(f.size - 6)
        bb = f.getbbox(t)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
    cw, ch = tw + 56, th + 44
    img = Image.new("RGBA", (cw, ch), AZUL_OSCURO + (240,))
    ImageDraw.Draw(img).text((28 - bb[0], 22 - bb[1]), t, font=f, fill=BLANCO)
    return img


def grupos_subtitulos(palabras, max_palabras=2, max_letras=14):
    """palabras: [(texto, ini, fin)] → [(texto, ini, fin)] en grupos de 1 o 2 palabras."""
    grupos, act = [], []
    cortas = {"the", "a", "an", "to", "of", "in", "on", "at", "for", "and", "or", "but", "is", "it", "its",
              "it's", "be", "by", "as", "with", "from", "that", "this"}
    for p in palabras:
        texto = " ".join(x[0] for x in act + [p])
        palabra = re.sub(r"[^\w']", "", p[0].lower())
        # una palabra corta no cierra un par («WHY IT»): pasa a empezar el siguiente («IT MATTERS»)
        if act and (len(act) >= max_palabras or len(texto) > max_letras or palabra in cortas):
            grupos.append(act)
            act = []
        act.append(p)
        if p[0].endswith((".", "?", "!", ":", ",")):
            grupos.append(act)
            act = []
    if act:
        grupos.append(act)
    out = []
    for i, g in enumerate(grupos):
        ini = g[0][1]
        fin = grupos[i + 1][0][1] if i + 1 < len(grupos) else g[-1][2] + 0.3
        texto = re.sub(r"[^\w$%'’\-/.&+ ]", "", " ".join(x[0] for x in g)).strip(" .,")
        if texto:
            out.append((texto, ini, max(fin, ini + 0.25)))
    return out


def placa_cierre():
    img = Image.new("RGB", (W, H), AZUL)
    d = ImageDraw.Draw(img)
    for y in range(H):  # azul con un poco de profundidad
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(AZUL_OSCURO[i] * t + AZUL[i] * (1 - t)) for i in range(3)))
    img = img.convert("RGBA")
    circ = logo_circulo(340, borde=16)
    img.alpha_composite(circ, ((W - 340) // 2, 470))
    d = ImageDraw.Draw(img)
    for texto, f, color, y in (("COORDINATE 18 NEWS", anton(104), BLANCO, 880),
                               ("FOLLOW FOR YOUR", mont(46, 800), AMARILLO, 1040),
                               ("DAILY TOP 5", mont(46, 800), AMARILLO, 1100)):
        escribir(d, (W - ancho(f, texto, 3)) / 2, y, texto, f, color, 3)
    return img.convert("RGB")


# ----------------------------------------------------------------------------- armado

def render_video(segmentos, palabras, audio, salida, duracion):
    """segmentos: [{tipo: portada|noticia|cierre, ini, fin, foto (PIL o None), foco, tab, titulo,
    lugar, n, total, pie}] en orden. palabras: [(texto, ini, fin)] de toda la narración."""
    asegurar_fuentes()
    logo = pastilla_logo()
    subs = [(caja_subtitulo(t), ini, fin) for t, ini, fin in grupos_subtitulos(palabras)]
    top5 = None

    preparados = []
    for s in segmentos:
        p = dict(s)
        if s["tipo"] == "cierre":
            p["fondo"] = placa_cierre()
        else:
            foto = s.get("foto") or Image.new("RGB", (1200, 1300), AZUL_OSCURO)
            p["grande"] = recortar_cubrir(foto, int(W * 1.12), int(FOTO_H * 1.12), *s.get("foco", (0.5, 0.4)))
            capa = capa_franja(s["tab"], s["titulo"], s.get("n"), s.get("total"), s.get("pie"))
            capa.alpha_composite(logo, (44, 168))
            if s["tipo"] == "noticia":
                capa.alpha_composite(contador(s["n"], s["total"]), (W - 60 - 128, 164))
                if s.get("lugar"):
                    chip = chip_lugar(s["lugar"][:34])
                    capa.alpha_composite(chip, (MARGEN, FOTO_H - 36 - 30 - chip.height))
            else:  # portada
                if top5 is None:
                    f = anton(250)
                    t = s.get("grande_txt", "TOP 5")
                    bb = f.getbbox(t)
                    top5 = Image.new("RGBA", (bb[2] - bb[0] + 60, bb[3] - bb[1] + 60), (0, 0, 0, 0))
                    ds = ImageDraw.Draw(top5)
                    ds.text((30 - bb[0] + 6, 30 - bb[1] + 10), t, font=f, fill=(7, 31, 77, 255))
                    top5 = top5.filter(ImageFilter.GaussianBlur(3))
                    ImageDraw.Draw(top5).text((30 - bb[0], 30 - bb[1]), t, font=f, fill=AMARILLO)
                capa.alpha_composite(top5, ((W - top5.width) // 2, 640))
            p["capa_rgb"] = capa.convert("RGB")
            p["capa_alfa"] = capa.split()[3]
        preparados.append(p)

    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", audio,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
           "-g", str(FPS * 2), "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
           "-t", f"{duracion:.2f}", "-movflags", "+faststart", salida]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    total_frames = int(duracion * FPS)
    lienzo = Image.new("RGB", (W, H), AZUL)
    k_sub = 0
    try:
        for i in range(total_frames):
            t = i / FPS
            s = next((x for x in preparados if x["ini"] <= t < x["fin"]), preparados[-1])
            if s["tipo"] == "cierre":
                frame = s["fondo"]
            else:
                avance = (t - s["ini"]) / max(0.1, s["fin"] - s["ini"])
                z = 1.0 + 0.10 * min(1.0, avance)       # zoom lento de 1.00 a 1.10
                gw, gh = s["grande"].size
                vw, vh = gw / 1.12 / z * 1.0, gh / 1.12 / z * 1.0
                x0, y0 = (gw - vw) / 2, (gh - vh) / 2
                lienzo.paste(s["grande"].resize((W, FOTO_H), Image.BILINEAR, box=(x0, y0, x0 + vw, y0 + vh)), (0, 0))
                lienzo.paste(s["capa_rgb"], (0, 0), s["capa_alfa"])
                if s["tipo"] == "noticia":
                    while k_sub < len(subs) and subs[k_sub][2] <= t:
                        k_sub += 1
                    if k_sub < len(subs) and subs[k_sub][1] <= t < subs[k_sub][2]:
                        img = subs[k_sub][0]
                        lienzo.paste(img, ((W - img.width) // 2, 820 - img.height // 2), img)
                frame = lienzo
            proc.stdin.write(frame.tobytes())
    finally:
        proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg no pudo armar el video")
    return salida


def hoja_de_cuadros(video, salida, segundos):
    """Una hoja con un cuadro por momento, para revisar el video sin verlo entero."""
    cuadros = []
    for k, t in enumerate(segundos):
        ruta = f"{salida}.{k}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", video,
                        "-frames:v", "1", "-vf", "scale=360:-1", ruta], check=True)
        cuadros.append(Image.open(ruta).convert("RGB"))
        os.remove(ruta)
    cols = min(4, len(cuadros))
    filas = (len(cuadros) + cols - 1) // cols
    hoja = Image.new("RGB", (cols * 360 + (cols + 1) * 10, filas * 640 + (filas + 1) * 10), (40, 40, 40))
    for k, c in enumerate(cuadros):
        hoja.paste(c, (10 + (k % cols) * 370, 10 + (k // cols) * 650))
    hoja.save(salida, "JPEG", quality=85)
    return salida
