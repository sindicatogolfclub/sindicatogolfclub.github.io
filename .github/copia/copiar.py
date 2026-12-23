#!/usr/bin/env python3
"""Copia el artefacto de la web de la liga en GitHub.

La rama «artefacto» guarda solo los ficheros del artefacto, tal cual están. De ahí se fusionan los cambios
en «main», que es la web pública, sin pisar lo que se haya cambiado solo en la web.

  copiar.py comparar LISTA         dice qué ficheros han cambiado en el artefacto desde la última copia
  copiar.py aplicar LISTA CARPETA  guarda los cambiados en la rama y actualiza la web

LISTA es el resultado de list_files guardado en un fichero. CARPETA es donde read_file ha dejado las descargas.

Salidas: 0 bien · 2 algo raro, no se ha tocado nada · 3 copia guardada, pero la web no se ha podido actualizar
"""
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
RAMA = "artefacto"
TITULO = re.compile(rb"<title>Liga Forberry Sindicato \d{4}</title>")


def git(*args, en=RAIZ, falla=True):
    r = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=en, capture_output=True)
    if falla and r.returncode:
        raise SystemExit(f"git {' '.join(args)} ha fallado:\n{r.stderr.decode()}")
    return r


def lineas(*args):
    return [n for n in git(*args).stdout.decode().split("\0") if n]


def parar(motivo):
    print(f"PARADO, no se ha tocado nada: {motivo}")
    raise SystemExit(2)


def sha(datos):
    return hashlib.sha256(datos).hexdigest()


def leer_lista(ruta):
    """Devuelve {fichero: sha256} a partir del resultado de list_files."""
    texto = Path(ruta).read_text(encoding="utf-8")
    try:
        partes = json.loads(texto)
        if isinstance(partes, list):
            texto = "".join(p.get("text", "") for p in partes)
    except ValueError:
        pass
    try:
        ficheros = json.JSONDecoder().raw_decode(texto[texto.index('{"'):])[0]["files"]
    except (ValueError, KeyError):
        parar("no entiendo la lista de ficheros del artefacto")
    lista = {}
    for f in ficheros:
        nombre = re.sub(r"</?untrusted-document-[0-9a-f]+>", "", f["path"])
        trozos = nombre.split("/")
        if any(t in ("", ".", "..") or t.startswith(".") for t in trozos):
            parar(f"ruta no permitida en el artefacto: {nombre}")
        if not f.get("sha256"):
            parar(f"{nombre} no trae su huella, no se puede comprobar")
        lista[nombre] = f["sha256"]
    return lista


def preparar(ruta):
    """Trae GitHub, revisa la lista y devuelve (lista, ficheros cambiados desde la última copia)."""
    if git("status", "--porcelain").stdout.strip():
        parar("el repositorio tiene cambios sin guardar")
    if git("rev-parse", "--is-shallow-repository").stdout.strip() == b"true":
        git("fetch", "-q", "--unshallow", "origin")
    traer()
    lista = leer_lista(ruta)
    copia = huellas_copia()
    faltan = sorted(set(copia) - set(lista))
    if "index.html" not in lista or len(faltan) > len(copia) * 0.1:
        parar(f"al artefacto le faltan {len(faltan)} de {len(copia)} ficheros; puede estar roto")
    if faltan:
        print("Ya no están en el artefacto (se conservan en GitHub):", ", ".join(faltan))
    return lista, sorted(n for n, h in lista.items() if copia.get(n) != h)


def traer():
    git("fetch", "-q", "origin", *(f"+refs/heads/{r}:refs/remotes/origin/{r}" for r in ("main", RAMA)))


def huellas_copia():
    """{fichero: sha256} de la última copia guardada."""
    with tarfile.open(fileobj=io.BytesIO(git("archive", f"origin/{RAMA}").stdout)) as t:
        return {m.name: sha(t.extractfile(m).read()) for m in t if m.isfile()}


def contenido(rama, nombre):
    return git("show", f"origin/{rama}:{nombre}", falla=False).stdout


def avisar_solo_en_web():
    """Dice qué ficheros del artefacto lleva la web pública con cambios que el artefacto no tiene."""
    traer()
    comunes = set(lineas("ls-tree", "-r", "-z", "--name-only", f"origin/{RAMA}"))
    distintos = [n for n in lineas("diff", "--name-only", "-z", f"origin/{RAMA}", "origin/main") if n in comunes]
    if "index.html" in distintos:
        a, b = (TITULO.sub(b"", contenido(r, "index.html"), count=1) for r in (RAMA, "main"))
        if a == b:
            distintos.remove("index.html")
    if distintos:
        print("La web tiene cambios que el artefacto no tiene:", ", ".join(distintos))


def comparar(ruta):
    _, pendientes = preparar(ruta)
    if pendientes:
        print("CAMBIADOS:", json.dumps(pendientes, ensure_ascii=False))
    elif not web_al_dia():
        print("CAMBIADOS: [] · la copia está al día, pero falta pasar a la web una copia anterior")
    else:
        print("SIN CAMBIOS: la copia está al día.")
        avisar_solo_en_web()


def aplicar(ruta, carpeta):
    lista, pendientes = preparar(ruta)
    if pendientes:
        guardar_copia(lista, pendientes, carpeta)
    actualizar_web()
    avisar_solo_en_web()


def guardar_copia(lista, pendientes, carpeta):
    buscados = {lista[n] for n in pendientes}
    bajados = {}
    for f in Path(carpeta).rglob("*"):
        if f.is_file():
            datos = f.read_bytes()
            if sha(datos) in buscados:
                bajados[sha(datos)] = datos
    sin_bajar = [n for n in pendientes if lista[n] not in bajados]
    if sin_bajar:
        parar(f"faltan por bajar o no coinciden: {', '.join(sin_bajar)}")
    if "index.html" in pendientes:
        nuevo = bajados[lista["index.html"]]
        if b"const DATA = {" not in nuevo or b"</html>" not in nuevo or len(nuevo) < len(contenido(RAMA, "index.html")) * 0.7:
            parar("el index.html del artefacto parece incompleto")

    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp) / "copia"
        git("worktree", "add", "-q", "-B", RAMA, str(copia), f"origin/{RAMA}")
        try:
            for n in pendientes:
                (copia / n).parent.mkdir(parents=True, exist_ok=True)
                (copia / n).write_bytes(bajados[lista[n]])
            git("add", "-A", en=copia)
            git("commit", "-q", "-m", "Copia del artefacto\n\n" + "\n".join(pendientes), en=copia)
            git("push", "-q", "origin", RAMA, en=copia)
        finally:
            git("worktree", "remove", "--force", str(copia))
    traer()
    print(f"COPIA GUARDADA en la rama {RAMA}:", ", ".join(pendientes))


def web_al_dia():
    return git("merge-base", "--is-ancestor", f"origin/{RAMA}", "origin/main", falla=False).returncode == 0


def actualizar_web():
    if web_al_dia():
        return print("SIN CAMBIOS: la copia y la web están al día.")
    git("checkout", "-q", "-B", "main", "origin/main")
    if git("merge", "-q", "--no-ff", "-m", "Actualizar la web con los cambios del artefacto", f"origin/{RAMA}", falla=False).returncode:
        choque = lineas("diff", "--name-only", "-z", "--diff-filter=U")
        git("merge", "--abort", falla=False)
        print("WEB SIN ACTUALIZAR: la web y el artefacto han cambiado lo mismo en", ", ".join(choque))
        raise SystemExit(3)
    envio = git("push", "-q", "origin", "main", falla=False)
    if envio.returncode:
        git("reset", "-q", "--hard", "origin/main")
        print("WEB SIN ACTUALIZAR: GitHub no ha aceptado el envío.", envio.stderr.decode())
        raise SystemExit(3)
    print("WEB ACTUALIZADA:", git("rev-parse", "--short", "HEAD").stdout.decode().strip())


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "comparar":
        comparar(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == "aplicar":
        aplicar(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit(__doc__)
