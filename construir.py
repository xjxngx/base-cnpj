"""Transforma os zips da Receita no banco local dados/cnpj.duckdb.

Uso: python construir.py        (usa o mês mais recente em dados/)
"""
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import duckdb

PASTA = Path(__file__).parent / "dados"
BANCO = PASTA / "cnpj.duckdb"
ZIPS = [f"Estabelecimentos{i}.zip" for i in range(10)]
MEMORIA = "4GB"          # cabe num PC de 8 GB; o que passar disso vai para o disco
PERDA_MAXIMA = 1 / 10_000  # fração de linhas ilegíveis tolerada em cada arquivo
BLOCO = 1 << 24
# Caracteres de controle que não existem em texto (NUL, CR...); só TAB e quebra de linha ficam.
CONTROLES = bytes(c for c in range(32) if c not in b"\t\n")
SITUACOES = {"01": "NULA", "02": "ATIVA", "03": "SUSPENSA", "04": "INAPTA", "08": "BAIXADA"}

COLUNAS = """basico ordem dv matriz fantasia situacao data_situacao motivo cidade_exterior pais abertura
cnae cnaes_secundarios tipo_logradouro logradouro numero complemento bairro cep uf municipio
ddd1 fone1 ddd2 fone2 ddd_fax fax email situacao_especial data_especial""".split()


class ErroBase(RuntimeError):
    """Problema nos arquivos da Receita, com mensagem para o usuário."""


def _extrair(caminho: Path, destino: Path) -> int:
    """Descompacta em UTF-8 limpo e devolve quantos registros o arquivo tem.

    A contagem (sequências aspas-quebra-aspas) não depende do leitor de CSV: é ela que
    denuncia linhas perdidas em silêncio.
    """
    registros, resto = 0, b""
    try:
        with zipfile.ZipFile(caminho) as z, destino.open("wb") as saida:
            nomes = [i for i in z.infolist() if not i.is_dir()]
            if len(nomes) != 1:
                raise ErroBase(f"{caminho.name}: esperava 1 arquivo dentro do zip, há {len(nomes)}.")
            with z.open(nomes[0]) as entrada:
                while bloco := entrada.read(BLOCO):
                    bloco = bloco.translate(None, CONTROLES)
                    if not registros and bloco:
                        registros = 1
                    registros += (resto + bloco).count(b'"\n"')
                    resto = (resto + bloco)[-2:]
                    saida.write(bloco.decode("latin-1").encode())
    except (zipfile.BadZipFile, zipfile.zlib.error, EOFError) as e:
        raise ErroBase(f"{caminho.name} está corrompido ({e}). Apague-o e rode python base.py.") from e
    if not registros:
        raise ErroBase(f"{caminho.name} está vazio. Apague-o e rode python base.py.")
    return registros


def _carregar(con, caminho: Path, csv: Path, colunas: list[str], select: str) -> tuple[int, int]:
    """Executa `select` (um INSERT que lê de {csv}) e devolve (linhas lidas, linhas perdidas)."""
    esperadas = _extrair(caminho, csv)
    tipos = ", ".join(f"'{c}': 'VARCHAR'" for c in colunas)
    fonte = (f"""read_csv(?, columns={{{tipos}}}, header=false, auto_detect=false, delim=';', quote='"',
             escape='"', new_line='\\n', store_rejects=true, rejects_limit=1000)""")
    lidas = con.execute(select.format(csv=fonte), [str(csv)]).fetchone()[0]
    rejeitadas, exemplo = con.execute(
        "SELECT count(DISTINCT line), any_value(error_message) FROM reject_errors").fetchone()
    con.execute("DROP TABLE reject_errors; DROP TABLE reject_scans")
    csv.unlink()
    perdidas = max(esperadas - lidas, rejeitadas)
    if perdidas > max(esperadas, lidas) * PERDA_MAXIMA:
        raise ErroBase(
            f"{caminho.name}: {perdidas} de {esperadas} linhas não puderam ser lidas; o arquivo está "
            f"danificado ou a Receita mudou o formato. O banco não foi alterado."
            + (f" Primeiro erro: {exemplo.splitlines()[0]}" if exemplo else ""))
    return lidas, perdidas


def _area_de_trabalho(trabalho: Path):
    """Pasta temporária limpa. O bloqueio do DuckDB impede duas construções ao mesmo tempo."""
    trabalho.mkdir(parents=True, exist_ok=True)
    try:
        duckdb.connect(trabalho / "carga.duckdb").close()
    except duckdb.Error as e:
        if re.search("(?i)conflicting lock|another process|outro processo|already open", str(e)):  # Linux e macOS | Windows
            raise ErroBase("Já existe uma construção do banco em andamento.") from e
    try:
        (trabalho / "carga.duckdb").unlink(missing_ok=True)  # no Windows falha se outra construção o usa
        shutil.rmtree(trabalho)  # sobras de uma execução interrompida
    except OSError as e:
        raise ErroBase(f"Já existe uma construção do banco em andamento, ou {trabalho} está em uso.") from e
    trabalho.mkdir()
    return duckdb.connect(trabalho / "carga.duckdb", config={
        "memory_limit": MEMORIA, "temp_directory": str(trabalho / "tmp"),
        "threads": min(4, os.cpu_count() or 1), "preserve_insertion_order": False})


def construir(pasta: Path, destino: Path = BANCO) -> int:
    """Cria `destino` com os zips de `pasta` e devolve o total de estabelecimentos."""
    pasta, destino = Path(pasta), Path(destino)
    faltam = [n for n in [*ZIPS, "Cnaes.zip", "Municipios.zip"] if not (pasta / n).is_file()]
    if faltam:
        raise ErroBase(f"Faltam arquivos em {pasta}: {', '.join(faltam)}. Rode python base.py para baixar.")
    destino.parent.mkdir(parents=True, exist_ok=True)
    preciso = 2.5 * sum((pasta / n).stat().st_size for n in ZIPS)  # medido: pico de 2x com 70 milhões
    if shutil.disk_usage(destino.parent).free < preciso:
        raise ErroBase(f"Espaço em disco insuficiente: libere pelo menos {preciso / 1e9:.0f} GB.")
    trabalho = destino.with_name(destino.name + ".construindo")
    con = _area_de_trabalho(trabalho)
    try:
        total = _construir(con, pasta, trabalho)
        con.close()  # o arquivo só está completo depois de fechado
        try:
            os.replace(trabalho / "novo.duckdb", destino)
        except PermissionError as e:  # Windows não troca arquivo aberto
            raise ErroBase(f"{destino} está em uso. Feche o painel e tente de novo.") from e
        return total
    finally:
        con.close()
        shutil.rmtree(trabalho, ignore_errors=True)


def _construir(con, pasta: Path, trabalho: Path) -> int:
    csv = trabalho / "extraido.csv"
    con.execute(f"ATTACH '{str(trabalho / 'novo.duckdb').replace(chr(39), chr(39) * 2)}' AS novo")
    con.execute("""
        CREATE TABLE novo.cnaes (codigo VARCHAR, descricao VARCHAR);
        CREATE TABLE municipios (codigo VARCHAR, descricao VARCHAR);
        CREATE TABLE novo.meta (chave VARCHAR, valor VARCHAR);
        CREATE TABLE novo.empresas (cnpj VARCHAR, situacao VARCHAR, data_situacao DATE, abertura DATE,
            matriz BOOLEAN, fantasia VARCHAR, cnae VARCHAR, cnaes_secundarios VARCHAR, uf VARCHAR,
            municipio VARCHAR);
        CREATE TABLE carga AS FROM novo.empresas""")
    for nome, tabela, digitos in ("Cnaes.zip", "novo.cnaes", 7), ("Municipios.zip", "municipios", 4):
        _carregar(con, pasta / nome, csv, ["codigo", "descricao"],
                  f"INSERT INTO {tabela} SELECT lpad(trim(codigo), {digitos}, '0'), trim(descricao) FROM {{csv}}")

    situacoes = " ".join(f"WHEN '{c}' THEN '{n}'" for c, n in SITUACOES.items())
    cnpj = "upper(lpad(trim(basico), 8, '0') || lpad(trim(ordem), 4, '0') || lpad(trim(dv), 2, '0'))"
    data = "CASE WHEN {0} BETWEEN '18000101' AND '21001231' THEN try_strptime({0}, '%Y%m%d')::DATE END"
    total = perdidas = 0
    for nome in ZIPS:
        lidas, ruins = _carregar(con, pasta / nome, csv, COLUNAS, f"""
            INSERT INTO carga
            SELECT {cnpj}, CASE lpad(trim(situacao), 2, '0') {situacoes} ELSE situacao END,
                   {data.format('data_situacao')}, {data.format('abertura')}, trim(matriz) = '1',
                   nullif(trim(replace(fantasia, chr(10), ' ')), ''),
                   lpad(nullif(trim(e.cnae), ''), 7, '0'), nullif(trim(cnaes_secundarios), ''),
                   nullif(trim(uf), ''), coalesce(m.descricao, nullif(trim(e.municipio), ''))
            FROM {{csv}} e LEFT JOIN (SELECT codigo, any_value(descricao) AS descricao FROM municipios GROUP BY codigo) m
                ON m.codigo = lpad(trim(e.municipio), 4, '0')
            WHERE regexp_full_match({cnpj}, '[0-9A-Z]{{{{12}}}}[0-9]{{{{2}}}}')""")
        total += lidas
        perdidas += ruins
        print(f"{nome}: {lidas:,} linhas".replace(",", ".")
              + (f" ({ruins} ilegíveis ignoradas)" if ruins else ""), flush=True)

    print("ordenando...", flush=True)
    con.execute("SET preserve_insertion_order=true")  # sem isto a gravação não respeita o ORDER BY
    con.execute("INSERT INTO novo.empresas FROM carga ORDER BY cnpj")
    gravadas = con.execute("SELECT count(*) FROM novo.empresas").fetchone()[0]
    if gravadas != total:
        raise ErroBase(f"Foram lidas {total} linhas, mas gravadas {gravadas}. O banco não foi alterado.")
    con.executemany("INSERT INTO novo.meta VALUES (?, ?)", [
        ("mes", pasta.name), ("linhas", str(total)), ("rejeitadas", str(perdidas)),
        ("criado_em", datetime.now().isoformat(timespec="seconds"))])
    con.execute("DETACH novo")
    return total


def main():
    meses = sorted(p for p in PASTA.glob("*") if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}", p.name))
    if not meses:
        sys.exit("Nenhum mês baixado em dados/. Rode python base.py primeiro.")
    try:
        total = construir(meses[-1])
    except (ErroBase, duckdb.Error, OSError) as e:
        sys.exit(f"Erro: {e}")
    print(f"banco pronto: {total:,} estabelecimentos de {meses[-1].name}".replace(",", "."))


if __name__ == "__main__":
    main()
