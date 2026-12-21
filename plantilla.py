#!/usr/bin/env python3
"""La plantilla de Coordenada 18 para los videos de Coordinate 18 News.

Es la misma de los reels del bot de Coordenada 18 (coordenada18-bot/c18_clip.py), que es la del bot
editor y la de los reels que Carlos hace en Canva: video 4:5 (1080 x 1350), las fotos de la noticia
en movimiento suave arriba (cada foto va con la oración que se está diciendo), la banda azul con la franja roja, la pestaña blanca
con la categoría en rojo, el título en blanco con amarillo, el logo del círculo arriba a la derecha,
subtítulos de 3 en 3 palabras encima de la banda (las palabras clave y las cifras en amarillo), el pulso
suave de fondo y la tarjeta final para seguir la cuenta.

Las funciones marcadas «igual que c18_clip» están copiadas tal cual; solo cambia lo necesario para
unir varias noticias en un solo video y los textos en inglés.
"""
import os
import re
import subprocess
import unicodedata

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import c18_render as R

W, H = 1080, 1350
FPS = 30
AQUI = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(AQUI, "logo_circulo.png")


def log(*a):
    print(*a, flush=True)


def _palabras(t):  # igual que c18_clip
    t = "".join(c for c in unicodedata.normalize("NFD", (t or "").lower()) if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+", t)


# ----------------------------------------------------------------------------- plantilla (igual que c18_clip)

def medidas_banda(titulo, alerta=False):
    """Mismo cálculo que la plantilla de imagen: título lo más grande posible hasta 3 líneas."""
    R.asegurar_fuentes()
    toks = R.tokens(titulo)
    ancho = W - 66 - 44
    for tam in range(46, 28, -2):
        f = R.fuente("Montserrat.ttf", tam, 720)
        trk = tam * 0.085
        em = int(tam * 1.05) if alerta else 0
        lineas = R.maquetar(toks, f, trk, ancho, em + (tam * 0.45 if alerta else 0))
        if len(lineas) <= 3:
            break
    alto_linea = int(tam * 1.38)
    banda_alto = 44 + alto_linea * len(lineas) + 30
    return {"tam": tam, "f": f, "trk": trk, "em": em, "lineas": lineas, "alto_linea": alto_linea,
            "banda_y": H - banda_alto, "banda_alto": banda_alto}


def capa(titulo, categoria, salida, alerta=False):
    """Todo lo que va encima de las fotos (el resto transparente): banda azul con franja roja, pestaña
    con la categoría, título en blanco y amarillo, y el logo (solo el círculo) arriba a la derecha.
    Devuelve banda_y."""
    m = medidas_banda(titulo, alerta)
    banda_y, banda_alto = m["banda_y"], m["banda_alto"]
    lienzo = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    banda = Image.new("RGBA", (W, banda_alto))
    db = ImageDraw.Draw(banda)
    for x in range(W):
        t = x / W
        db.line([(x, 0), (x, banda_alto)], fill=tuple(int(R.NAVY_L[i] * (1 - t) + R.NAVY_R[i] * t)
                                                      for i in range(3)) + (255,))
    db.rectangle([0, 0, 34, banda_alto], fill=R.ROJO + (255,))
    lienzo.alpha_composite(banda, (0, banda_y))
    d = ImageDraw.Draw(lienzo)

    fc = R.fuente("Montserrat.ttf", 24, 800)
    cat = categoria.upper()
    wc = R.ancho_txt(fc, cat, 2.2)
    tx0, ty0, th, sk = 66, banda_y - 20, 40, 14
    tx1 = tx0 + wc + 70
    d.polygon([(tx0 + sk, ty0), (tx1 + sk, ty0), (tx1, ty0 + th), (tx0, ty0 + th)], fill=R.BLANCO)
    R.dibujar_txt(d, tx0 + 35 + sk / 2, ty0 + 6, cat, fc, R.ROJO, 2.2)

    f, trk = m["f"], m["trk"]
    y = banda_y + 40
    for linea in m["lineas"]:
        x = 66
        for j, (w, c, pg) in enumerate(linea):
            if j > 0:
                x += trk if pg else f.getlength(" ") + 2 * trk
            x = R.dibujar_txt(d, x, y, w, f, c, trk) - trk
        y += m["alto_linea"]

    if os.path.exists(LOGO):
        lg = Image.open(LOGO).convert("RGBA")
        lg.thumbnail((170, 170), Image.LANCZOS)
        marco = Image.new("RGBA", (lg.width + 16, lg.height + 16), (0, 0, 0, 0))
        marco.alpha_composite(lg, (8, 8))
        lg = marco
        pos = (W - 50 - lg.width, 150)
        alfa = lg.split()[3].filter(ImageFilter.MaxFilter(7))
        borde = Image.new("RGBA", lg.size, (255, 255, 255, 0))
        borde.putalpha(alfa)
        sombra = Image.new("RGBA", lienzo.size, (0, 0, 0, 0))
        sombra.paste(Image.new("RGBA", lg.size, (0, 0, 0, 150)), (pos[0] + 3, pos[1] + 5), alfa)
        lienzo = Image.alpha_composite(lienzo, sombra.filter(ImageFilter.GaussianBlur(6)))
        lienzo.alpha_composite(borde, pos)
        lienzo.alpha_composite(lg, pos)

    lienzo.save(salida)
    return banda_y


MAX_PERDIDA = 0.20  # nunca se recorta más de una quinta parte del ancho o del alto de la foto


def _foto_para_mover(img, fx, fy, ancho, alto):
    """La foto al tamaño del área (al doble, para que el movimiento se vea fino), sin perderla: se recorta
    como mucho un 20 % por lado; si es muy ancha o muy alta, se ve completa y el espacio que sobra se
    llena con la misma foto difuminada y oscurecida."""
    img = img.convert("RGB")
    w, h = ancho * 2, alto * 2
    cubrir = max(w / img.width, h / img.height)
    tope = min(w / ((1 - MAX_PERDIDA) * img.width), h / ((1 - MAX_PERDIDA) * img.height))
    e = min(cubrir, tope)
    fw, fh = max(1, int(img.width * e)), max(1, int(img.height * e))
    foto = img.resize((fw, fh), Image.LANCZOS)
    cw, ch = min(w, fw), min(h, fh)
    x = min(max(int(fx * fw - cw / 2), 0), fw - cw)
    y = min(max(int(fy * fh - ch / 2), 0), fh - ch)
    foto = foto.crop((x, y, x + cw, y + ch))
    if (cw, ch) == (w, h):
        return foto
    chica = img.resize((max(1, int(img.width * cubrir / 6)) + 1, max(1, int(img.height * cubrir / 6)) + 1))
    cx, cy = (chica.width - w // 6) // 2, (chica.height - h // 6) // 2
    fondo = chica.crop((cx, cy, cx + w // 6, cy + h // 6)).filter(ImageFilter.GaussianBlur(6))
    fondo = Image.eval(fondo.resize((w, h), Image.BILINEAR), lambda v: int(v * 0.45))
    fondo.paste(foto, ((w - cw) // 2, (h - ch) // 2))
    return fondo


def _letra_gruesa(carpeta):  # igual que c18_clip
    """libass no sabe escoger el peso de la letra variable: se saca una Montserrat ExtraBold fija."""
    destino_dir = os.path.join(carpeta, "letra")
    destino = os.path.join(destino_dir, "Montserrat-ExtraBold.ttf")
    if not os.path.exists(destino):
        os.makedirs(destino_dir, exist_ok=True)
        from fontTools.ttLib import TTFont
        from fontTools.varLib import instancer
        R.asegurar_fuentes()
        fuente = TTFont(os.path.join(R.FD, "Montserrat.ttf"))
        try:
            fija = instancer.instantiateVariableFont(fuente, {"wght": 800}, updateFontNames=True)
        except Exception:  # noqa: BLE001  (sin tabla STAT: se deja el nombre como está)
            fija = instancer.instantiateVariableFont(TTFont(os.path.join(R.FD, "Montserrat.ttf")), {"wght": 800})
        fija.save(destino)
    return destino_dir


def _ass_tiempo(t):  # igual que c18_clip
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _pulso(carpeta):  # igual que c18_clip
    """Pulso de fondo suave (el mismo del reel de fotos), hecho con ffmpeg."""
    ruta = os.path.join(carpeta, "pulso.wav")
    if not os.path.exists(ruta):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "aevalsrc='0.55*sin(2*PI*(48+110*exp(-30*mod(t,0.5)))*mod(t,0.5))*exp(-10*mod(t,0.5))"
                        "+0.05*sin(2*PI*110*t)*(0.6+0.4*sin(2*PI*0.25*t))':s=48000:d=8",
                        "-af", "lowpass=f=6000,alimiter=limit=0.9", "-ac", "2", ruta], check=True, timeout=60)
    return ruta


def tarjeta_siguenos(ruta_png, w=W, h=H):
    """Tarjeta final (la de «SÍGUENOS» de Coordenada 18, en inglés): fondo azul, logo, «FOLLOW US» y una
    flecha hacia arriba (donde las redes ponen el botón de seguir)."""
    img = Image.new("RGB", (w, h), (11, 31, 75))
    d = ImageDraw.Draw(img)
    for y in range(h):  # degradado suave hacia abajo
        t = y / h
        d.line([(0, y), (w, y)], fill=(int(11 + 10 * t), int(31 + 25 * t), int(75 + 60 * t)))
    lado = int(w * 0.42)
    logo = Image.open(LOGO).convert("RGBA").resize((lado, lado))
    img.paste(logo, ((w - lado) // 2, int(h * 0.30)), logo)
    fuente = os.path.join(R.FD, "Montserrat.ttf")
    grande = ImageFont.truetype(fuente, 118)
    grande.set_variation_by_name("Black")
    chica = ImageFont.truetype(fuente, 52)
    chica.set_variation_by_name("Bold")
    y = int(h * 0.30) + lado + 50
    for texto, f, color in (("FOLLOW US", grande, (255, 214, 0)), ("for more news like this", chica, (255, 255, 255))):
        ancho = d.textlength(texto, font=f)
        d.text(((w - ancho) / 2, y), texto, font=f, fill=color, stroke_width=3 if f is grande else 0,
               stroke_fill=(0, 0, 0))
        y += (135 if f is grande else 70)
    cx, top = w // 2, int(h * 0.09)
    d.polygon([(cx, top), (cx - 70, top + 90), (cx - 25, top + 90), (cx - 25, top + 190),
               (cx + 25, top + 190), (cx + 25, top + 90), (cx + 70, top + 90)], fill=(255, 214, 0))
    img.save(ruta_png)
    return ruta_png


# ----------------------------------------------------------------------------- subtítulos

def _grupos(palabras):
    """De 3 en 3 palabras, hasta 17 letras, cortando en los signos (igual que c18_clip)."""
    grupos, act = [], []
    for p in palabras:
        letras = len(" ".join(x["t"] for x in act + [p]))
        if act and (len(act) >= 3 or letras > 17):
            grupos.append(act)
            act = []
        act.append(p)
        if re.search(r"[.,;:!?]$", p["t"]):
            grupos.append(act)
            act = []
    if act:
        grupos.append(act)
    return grupos


def subtitulos_ass(bloques, ruta):
    """bloques: [(palabras [{t, ini, fin}], claves, banda_y)], uno por parte del video, con tiempos
    del video completo. Cada parte pone sus subtítulos justo encima de su banda."""
    lineas = []
    for palabras, claves, banda_y in bloques:
        claves_n = {"".join(_palabras(c)) for c in claves}
        grupos = _grupos(palabras)
        for i, g in enumerate(grupos):
            ini = g[0]["ini"]
            fin = grupos[i + 1][0]["ini"] if i + 1 < len(grupos) else g[-1]["fin"] + 0.4
            texto = []
            for p in g:
                w = re.sub(r"[.,;:]+$", "", p["t"]).upper().replace("{", "").replace("}", "")
                n = "".join(_palabras(p["t"]))
                if n in claves_n or re.search(r"\d", n):
                    w = r"{\c&H30C4F5&}" + w + r"{\c&HFFFFFF&}"  # amarillo (BGR)
                texto.append(w)
            lineas.append(f"Dialogue: 0,{_ass_tiempo(ini)},{_ass_tiempo(max(fin, ini + 0.3))},Sub,,0,0,"
                          f"{H - banda_y + 60},,{' '.join(texto)}")
    cabeza = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1350\nWrapStyle: 0\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        "Style: Sub,Montserrat ExtraBold,82,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,1,0,1,8,3,2,"
        "60,60,300,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(cabeza + "\n".join(lineas) + "\n")
    return ruta


# ----------------------------------------------------------------------------- armado

def _movimiento(i, cuadros):
    """Movimientos suaves en turno (acercarse, alejarse, de izquierda a derecha y al revés), con un
    acercamiento de 6 % como mucho para que nunca se pierda la foto."""
    modo = i % 4
    if modo == 0:    # acercándose
        return f"1+0.06*on/{cuadros}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if modo == 1:    # alejándose
        return f"1.06-0.06*on/{cuadros}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if modo == 2:    # de izquierda a derecha
        return "1.05", f"(iw-iw/zoom)*on/{cuadros}", "ih/2-(ih/zoom/2)"
    return "1.05", f"(iw-iw/zoom)*(1-on/{cuadros})", "ih/2-(ih/zoom/2)"  # de derecha a izquierda


def _partes_de_fotos(tramos, capa_png, banda_y, cuadros_total, carpeta, prefijo, contador):
    """tramos: [(segundos, {"img", "fx", "fy"})] en orden: cada foto sale el tiempo de la oración que va
    con ella. Se reparten exacto los cuadros de la parte. Devuelve las rutas de los pedazos (1080x1350, 30 cps)."""
    area_h = (banda_y + 10) // 2 * 2
    total_seg = sum(max(0.01, t) for t, _ in tramos)
    rutas, acumulado, hechos = [], 0.0, 0
    for i, (seg, foto) in enumerate(tramos):
        acumulado += max(0.01, seg)
        cuadros = round(cuadros_total * acumulado / total_seg) - hechos
        if cuadros <= 0:
            continue
        hechos += cuadros
        ruta_img = os.path.join(carpeta, f"{prefijo}_{i}.jpg")
        _foto_para_mover(foto["img"], foto["fx"], foto["fy"], W, area_h).save(ruta_img, quality=92)
        z, x, y = _movimiento(contador + i, cuadros)
        parte = os.path.join(carpeta, f"{prefijo}_{i}.mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", ruta_img, "-i", capa_png,
                        "-filter_complex",
                        f"[0:v]zoompan=z='{z}':x='{x}':y='{y}':d={cuadros}:s={W}x{area_h}:fps={FPS},"
                        f"pad={W}:{H}:0:0:black,setsar=1[f];[f][1:v]overlay=0:0:format=auto,format=yuv420p",
                        "-frames:v", str(cuadros), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-r", str(FPS), parte], check=True, timeout=300)
        rutas.append(parte)
    return rutas


def render_video(segmentos, palabras, audio, salida, duracion, carpeta):
    """segmentos: [{tipo: portada|noticia|cierre, ini, fin, tramos [(segundos, foto)], tab, titulo, claves}]
    en orden; palabras: [(texto, ini, fin)] de toda la narración, en segundos del video."""
    R.asegurar_fuentes()
    os.makedirs(carpeta, exist_ok=True)
    pedazos, bloques, contador = [], [], 0
    hecho = 0  # cuadros ya puestos (para que el video cuadre exacto con la voz)
    for k, s in enumerate(segmentos):
        fin = min(s["fin"], duracion)
        cuadros = max(1, round(fin * FPS) - hecho)
        hecho += cuadros
        if s["tipo"] == "cierre":
            png = tarjeta_siguenos(os.path.join(carpeta, "siguenos.png"))
            parte = os.path.join(carpeta, "cierre.mp4")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", png, "-vf",
                            f"scale={W}:{H},setsar=1,format=yuv420p", "-frames:v", str(cuadros), "-c:v",
                            "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS), parte],
                           check=True, timeout=300)
            pedazos.append(parte)
            continue
        capa_png = os.path.join(carpeta, f"capa{k}.png")
        banda_y = capa(s["titulo"], s["tab"], capa_png)
        partes = _partes_de_fotos(s["tramos"], capa_png, banda_y, cuadros, carpeta, f"seg{k}", contador)
        contador += len(partes)
        pedazos += partes
        suyas = [{"t": p, "ini": a, "fin": b} for p, a, b in palabras if s["ini"] <= a < s["fin"]]
        bloques.append((suyas, s.get("claves", []), banda_y))

    lista = os.path.join(carpeta, "pedazos.txt")
    with open(lista, "w", encoding="utf-8") as f:
        f.write("".join(f"file '{p}'\n" for p in pedazos))
    fotos_mp4 = os.path.join(carpeta, "fotos.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lista,
                    "-c", "copy", fotos_mp4], check=True, timeout=300)

    ass = subtitulos_ass(bloques, os.path.join(carpeta, "subs.ass"))
    filtro = (f"[0:v]ass={ass}:fontsdir={_letra_gruesa(carpeta)}[out];"
              f"[1:a]apad,atrim=0:{duracion:.2f}[vz];[2:a]volume=0.10,atrim=0:{duracion:.2f},"
              f"afade=t=out:st={max(0.0, duracion - 0.6):.2f}:d=0.6[pl];[vz][pl]amix=inputs=2:duration=first:"
              "normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", fotos_mp4, "-i", audio,
                    "-stream_loop", "-1", "-i", _pulso(carpeta), "-filter_complex", filtro,
                    "-map", "[out]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                    "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-t", f"{duracion:.2f}", "-movflags", "+faststart",
                    salida], check=True, timeout=900)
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
    ch = cuadros[0].height
    hoja = Image.new("RGB", (cols * 370 + 10, filas * (ch + 10) + 10), (40, 40, 40))
    for k, c in enumerate(cuadros):
        hoja.paste(c, (10 + (k % cols) * 370, 10 + (k // cols) * (ch + 10)))
    hoja.save(salida, "JPEG", quality=85)
    return salida
