"""Monta a base do mês mais recente e a deixa em saida/, dividida em partes para o release.

Uso: python publicar.py        (não faz nada se o mês já está em base.json)
"""
import hashlib
import json
import os
import shutil
from pathlib import Path

import httpx

import construir
from baixar import AUTH, baixar, escolher_mes

RAIZ = Path(__file__).parent
PARTE = 1_000_000_000  # o GitHub aceita até 2 GB por arquivo


def sha256(caminho: Path) -> str:
    with caminho.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dividir(banco: Path, saida: Path) -> list[dict]:
    partes = []
    with banco.open("rb") as f:
        while f.tell() < banco.stat().st_size:
            p = saida / f"{banco.name}.{len(partes):02d}"
            with p.open("wb") as d:
                falta = PARTE
                while falta and (bloco := f.read(min(falta, 1 << 24))):
                    d.write(bloco)
                    falta -= len(bloco)
            partes.append({"nome": p.name, "bytes": p.stat().st_size, "sha256": sha256(p)})
    return partes


def main():
    indice = RAIZ / "base.json"
    atual = json.loads(indice.read_text())["mes"] if indice.exists() else ""
    with httpx.Client(auth=AUTH, timeout=60) as http:
        mes, _ = escolher_mes(http)
    novo = mes > atual
    print(f"publicado: {atual or 'nenhum'}; na Receita: {mes}")
    if novo:
        pasta = baixar(RAIZ / "dados")
        mes = pasta.name
        saida = RAIZ / "saida"
        shutil.rmtree(saida, ignore_errors=True)
        saida.mkdir()
        banco = RAIZ / "dados" / "cnpj.duckdb"
        linhas = construir.construir(pasta, banco)
        if linhas < 60_000_000:  # a base só cresce; menos que isso é download ruim
            raise SystemExit(f"só {linhas} estabelecimentos: não vou publicar")
        indice.write_text(json.dumps({"mes": mes, "linhas": linhas, "bytes": banco.stat().st_size,
                                      "partes": dividir(banco, saida)}, indent=1) + "\n")
    if arq := os.getenv("GITHUB_OUTPUT"):
        with open(arq, "a") as f:
            f.write(f"novo={'sim' if novo else 'nao'}\nmes={mes}\n")


if __name__ == "__main__":
    main()
