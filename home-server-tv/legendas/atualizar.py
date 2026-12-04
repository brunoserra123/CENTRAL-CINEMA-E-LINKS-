"""Instala a versão publicada da tela de legendas no servidor ou no Raspberry Pi."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


CANAL = "https://raw.githubusercontent.com/brunoserra123/CENTRAL-CINEMA-E-LINKS-/main/home-server-tv/legendas/versao.json"
BASE = Path("/opt/legendas-madrugada")


def fetch(url, limit=300000, timeout=10):
    with urlopen(Request(url, headers={"Cache-Control": "no-cache"}), timeout=timeout) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Resposta grande demais.")
    return data


def sha(data):
    return hashlib.sha256(data).hexdigest()


def candidate(path, spec):
    raw = path.read_bytes() if path.is_file() else b""
    old = raw.replace(b"\r\n", b"\n")
    if sha(old) == spec["sha256"]:
        return raw
    if "text" in spec and not old:
        new = spec["text"].encode()
    elif "text" in spec and sha(old) in spec.get("previous", []):
        new = spec["text"].encode()
    elif sha(old) == spec.get("base"):
        lines = old.splitlines(keepends=True)
        index, out = 0, []
        for a, b, insert in spec["changes"]:
            if not 0 <= index <= a <= b <= len(lines):
                raise ValueError("Atualização inválida.")
            out.extend(lines[index:a])
            out.append(insert.encode())
            index = b
        new = b"".join(out + lines[index:])
    else:
        raise ValueError(f"{path.name} tem uma versão local diferente. O arquivo foi preservado.")
    if sha(new) != spec["sha256"]:
        raise ValueError("Conteúdo divergente para " + path.name)
    if path.suffix == ".py":
        compile(new, str(path), "exec")
    return new.replace(b"\n", b"\r\n") if b"\r\n" in raw else new


def write(path, data, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(changes, verify):
    originals = {p: p.read_bytes() if p.exists() else None for p in changes}
    done = []
    try:
        for p, new in changes.items():
            if originals[p] == new:
                continue
            if (p.read_bytes() if p.exists() else None) != originals[p]:
                raise RuntimeError("Arquivo alterado durante a instalação: " + p.name)
            mode = p.stat().st_mode & 0o777 if p.exists() else 0o644
            if originals[p] is not None:
                backup = p.with_name("." + p.name + ".antes-" + sha(originals[p])[:12])
                if not backup.exists():
                    write(backup, originals[p], 0o600)
            write(p, new, mode)
            done.append((p,mode))
        verify(bool(done))
    except BaseException:
        for p, mode in reversed(done):
            if p.read_bytes() == changes[p]:
                if originals[p] is None:
                    p.unlink()
                else:
                    write(p, originals[p], mode)
        raise


def ctl(*args, user=False):
    subprocess.run(["systemctl", *(["--user"] if user else []), *args], check=True, timeout=35)


def endpoint(value):
    p = urlsplit(value)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.path not in ("","/") or p.query or p.fragment:
        raise ValueError("Use o endereço do relatório com a porta.")
    return value.rstrip("/")


def verify_page(url):
    for attempt in range(6):
        try:
            if b"<title>Legendas ao vivo" in fetch(url + "/legendas-ao-vivo", timeout=3):
                data = json.loads(fetch(url + "/api/atividade-tv", timeout=3))
                if isinstance(data.get("workers"),list):
                    return
        except (OSError, ValueError):
            pass
        if attempt < 5:
            time.sleep(1)
    raise RuntimeError("A nova tela ainda não respondeu no servidor.")


def mac(pkg, args):
    if os.getuid() != 0 or not (BASE/"server.py").is_file():
        raise ValueError("Execute com sudo no servidor que já tem o relatório de legendas instalado.")
    names = ("legendas-tv.html", "discos_tv.py", "capas_tv.py", "queueview.py", "server.py")
    changes = {BASE/name: candidate(BASE/name, pkg["mac"][name]) for name in names}
    config = BASE/"discos-tv.json"
    if not config.exists():
        paths = {"movies":args.ssd,"extra":args.extra}
        if any(not v or not v.startswith("/") or v == "/" for v in paths.values()):
            raise ValueError("Informe as duas montagens com --ssd e --extra.")
        changes[config] = json.dumps(paths).encode()
    units = ("legendas-madrugada-site.service","legendas-madrugada-capas.service")
    restarted = False
    def verify(changed):
        nonlocal restarted
        if changed:
            restarted = True
            ctl("restart", *units)
        verify_page(args.servidor)
    try:
        apply(changes, verify)
    except BaseException:
        if restarted:
            ctl("restart", *units)
        raise
    readings = json.loads(fetch(args.servidor + "/api/discos-tv")).get("discos", {})
    for key, label in (("movies","SSD de filmes"),("extra","HD extra")):
        row = readings.get(key,{})
        space = (f" · {row['free']/1024**3:.1f} GiB livres" if isinstance(row.get("free"),int) else "")
        print(label, "—", row.get("estado","sem leitura") + space)


def pi(pkg, args):
    if os.getuid() == 0:
        raise ValueError("No Raspberry execute como o usuário do painel, sem sudo.")
    verify_page(args.servidor)
    page = Path.home()/"tv_dashboard/frontend/index.html"
    before = page.read_bytes()
    if b"kiosk-container" not in before or b"top-bar" not in before:
        raise ValueError("Página do Home Server TV não reconhecida.")
    from html import escape
    widget = pkg["quadro"]
    if sha(widget.encode()) != pkg["quadro_sha256"]:
        raise ValueError("O quadro publicado está incompleto.")
    origin = endpoint(args.servidor)
    # Only the verified scheme, host and port are copied into this local page.
    if not re.fullmatch(r"https?://[a-zA-Z0-9.\-\[\]:]+", origin):
        raise ValueError("Endereço inválido para o quadro.")
    block = widget.replace("@@SERVIDOR@@",escape(origin)).encode()
    if b"\r\n" in before:
        block = block.replace(b"\n",b"\r\n")
    old = list(re.finditer(rb'<aside\b[^>]*\bid="atividade-legendas-tv"[^>]*>.*?</aside>',before,re.S|re.I))
    if len(old) == 1 and before.count(b'id="atividade-legendas-tv"') == 1:
        a,b = old[0].span()
    elif not old and b'id="atividade-legendas-tv"' not in before:
        header = re.search(rb'<header\b[^>]*class="[^"]*\btop-bar\b[^"]*"[^>]*>.*?</header>',before,re.S|re.I)
        if not header:
            raise ValueError("Cabeçalho da TV não reconhecido.")
        a = b = header.end()
    else:
        raise ValueError("O quadro no painel está incompleto ou duplicado.")
    changes = {page: before[:a] + block + before[b:]}
    monitor = Path.home()/".local/share/home-server-tv-avisos/monitor.py"
    restart = False
    if monitor.is_file():
        update = candidate(monitor, pkg["monitor"])
        changes[monitor] = update
        restart = update != monitor.read_bytes()
    def verify(changed):
        if restart:
            ctl("restart", "home-server-tv-avisos.service",user=True)
        if block not in fetch("http://localhost:8080/",limit=3000000,timeout=6):
            raise RuntimeError("A porta do painel está servindo outra página.")
    try:
        apply(changes, verify)
    except BaseException:
        if restart:
            ctl("restart","home-server-tv-avisos.service",user=True)
        raise
    print("Na TV, pressione F5 e selecione Atividade das Legendas → Legendas ao vivo.")


def main():
    import fcntl
    parser = argparse.ArgumentParser()
    parser.add_argument("destino",choices=("mac","pi"))
    parser.add_argument("--servidor",required=True,type=endpoint)
    parser.add_argument("--ssd")
    parser.add_argument("--extra")
    args = parser.parse_args()
    root = BASE if args.destino == "mac" else Path.home()/"tv_dashboard/frontend"
    if not root.is_dir():
        raise ValueError("Não encontrei a instalação deste painel.")
    with (root/".atualizar-legendas-tv.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        pkg = json.loads(fetch(CANAL))
        if pkg.get("formato") != 1:
            raise ValueError("Atualizador incompatível com esta versão.")
        (mac if args.destino == "mac" else pi)(pkg,args)
        print("Versão do Home Server TV instalada:", pkg["versao"])


if __name__ == "__main__":
    import sys
    try:
        main()
    except (ValueError,OSError,RuntimeError,KeyError,subprocess.SubprocessError) as exc:
        sys.exit("Atualização interrompida: " + str(exc))
