"""Baixa a base aberta de estabelecimentos da Receita (~5,5 GB) em pedaços paralelos."""
import re
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

import httpx

RAIZ = "https://arquivos.receitafederal.gov.br/public.php/webdav/"
AUTH = ("YggdBLfdninEJX9", "")  # link público de compartilhamento da Receita
ARQUIVOS = [f"Estabelecimentos{i}.zip" for i in range(10)] + ["Cnaes.zip", "Municipios.zip"]
PEDACO = 32 << 20
CONEXOES = 8  # cada conexão é lenta; mais do que isso sobrecarrega um site público


class ErroBase(RuntimeError):
    """Falha com mensagem pronta para o usuário."""


def listar(http, caminho=""):
    for falha in range(5):
        try:
            r = http.request("PROPFIND", RAIZ + caminho, headers={"Depth": "1"})
            r.raise_for_status()
            return {i.findtext("{DAV:}href").rstrip("/").rsplit("/", 1)[-1]:
                    int(i.findtext(".//{DAV:}getcontentlength") or 0)
                    for i in ElementTree.fromstring(r.content).iter("{DAV:}response")}
        except (httpx.HTTPError, ElementTree.ParseError) as e:
            erro = e
            print(f"o site da Receita não respondeu ({e!r}), tentando de novo...", flush=True)
            time.sleep(5 * 2 ** falha)
    raise ErroBase(f"Site da Receita indisponível ({erro!r}). Tente mais tarde.")


def escolher_mes(http):
    """Mês mais recente com todos os arquivos: (mes, {nome: tamanho})."""
    for mes in sorted((n for n in listar(http) if re.fullmatch(r"\d{4}-\d{2}", n)), reverse=True):
        remotos = listar(http, mes + "/")
        if all(remotos.get(n) for n in ARQUIVOS):
            return mes, {n: remotos[n] for n in ARQUIVOS}
        print(f"a base de {mes} está incompleta no site; usando a anterior", flush=True)
    raise ErroBase("Nenhum mês completo no site da Receita.")


def baixar(dados: Path) -> Path:
    """Baixa o mês mais recente e devolve a pasta. Rodar de novo continua de onde parou."""
    with httpx.Client(auth=AUTH, timeout=60) as http:
        mes, tamanhos = escolher_mes(http)
        pasta = dados / mes
        pasta.mkdir(parents=True, exist_ok=True)
        # Cada pedaço concluído vira uma linha em 'prontos'; os zips ficam .parcial até o fim.
        registro = pasta / "prontos.txt"
        prontos = set(registro.read_text().split()) if registro.exists() else set()
        faltam = [(n, i) for n in ARQUIVOS if not (pasta / n).exists()
                  for i in range(0, tamanhos[n], PEDACO) if f"{n}:{i}" not in prontos]
        for n in {n for n, _ in faltam}:
            (pasta / f"{n}.parcial").touch()
        total, falta = sum(tamanhos.values()), sum(min(PEDACO, tamanhos[n] - i) for n, i in faltam)
        print(f"base de {mes}: faltam {falta / 1e9:.1f} de {total / 1e9:.1f} GB", flush=True)
        trava, parar, ultimo = threading.Lock(), threading.Event(), -1

        def pegar(item):
            nonlocal falta, ultimo
            n, ini = item
            fim = min(ini + PEDACO, tamanhos[n])
            for falha in range(8):
                if parar.is_set():
                    return
                try:
                    r = http.get(f"{RAIZ}{mes}/{n}", headers={"Range": f"bytes={ini}-{fim - 1}"})
                    r.raise_for_status()
                    faixa = r.headers.get("content-range", "")
                    if len(r.content) == fim - ini and (faixa == f"bytes {ini}-{fim - 1}/{tamanhos[n]}"
                                                       or fim - ini == tamanhos[n]):
                        break
                    erro = "o site devolveu outro trecho do arquivo"
                except httpx.HTTPError as e:
                    erro = repr(e)
                parar.wait(min(60, 2 ** falha))
            else:
                parar.set()
                raise ErroBase(f"Não consegui baixar {n}: {erro}. Rode de novo para continuar.")
            with (pasta / f"{n}.parcial").open("r+b") as f:
                f.seek(ini)
                f.write(r.content)
            with trava:
                with registro.open("a") as f:
                    f.write(f"{n}:{ini}\n")
                falta -= fim - ini
                pct = 100 * (total - falta) // total
                if pct // 5 > ultimo // 5 or ultimo < 0:
                    ultimo = pct
                    print(f"{pct}%", flush=True)

        with ThreadPoolExecutor(CONEXOES) as ex:
            list(ex.map(pegar, faltam))
    for n in ARQUIVOS:
        parcial = pasta / f"{n}.parcial"
        if parcial.exists():
            if parcial.stat().st_size != tamanhos[n] or not zipfile.is_zipfile(parcial):
                registro.unlink(missing_ok=True)
                raise ErroBase(f"{n} veio corrompido. Rode de novo.")
            parcial.rename(pasta / n)
    return pasta
