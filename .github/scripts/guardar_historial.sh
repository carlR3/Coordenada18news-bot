#!/usr/bin/env bash
# Sube estado/historial.json. Si otro flujo lo cambió mientras tanto (la imagen corre aparte de los
# videos), junta las dos listas en vez de pelear con git: no se pierde ninguna noticia ya usada.
set -u
MENSAJE="$1"
git config user.name "coordinate18-bot"
git config user.email "coordinate18-bot@users.noreply.github.com"
git add estado/historial.json
git diff --cached --quiet && exit 0
git commit -qm "$MENSAJE"
for intento in 1 2 3 4; do
  git push -q && exit 0
  cp estado/historial.json /tmp/historial_mio.json
  git fetch -q origin "$GITHUB_REF_NAME"
  git reset -q --hard "origin/$GITHUB_REF_NAME"
  python3 - <<'PY'
import json
def leer(ruta):
    try:
        return json.load(open(ruta, encoding="utf-8"))
    except Exception:
        return []
juntos, vistos = [], set()
for d in leer("estado/historial.json") + leer("/tmp/historial_mio.json"):
    clave = (d.get("url"), d.get("titulo"))
    if clave not in vistos:
        vistos.add(clave)
        juntos.append(d)
json.dump(juntos, open("estado/historial.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
PY
  git add estado/historial.json
  git diff --cached --quiet && exit 0
  git commit -qm "$MENSAJE"
  sleep $((intento * 5))
done
echo "No se pudo subir el historial"
exit 1
