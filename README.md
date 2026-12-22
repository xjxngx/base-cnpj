# base-cnpj

Base aberta de estabelecimentos (CNPJ) da Receita Federal, já montada em um banco DuckDB.
Contém só dados públicos: CNPJ, situação cadastral, datas, CNAE, nome fantasia, UF e município.

- Os arquivos ficam em [Releases](../../releases), divididos em partes de 1 GB.
- `base.json` traz o mês publicado, a lista de partes e o SHA-256 de cada uma.
- Uma rotina do GitHub confere toda terça-feira se há um mês novo e publica sozinha.

Para montar o banco, junte as partes em ordem:

```bash
cat cnpj.duckdb.* > cnpj.duckdb
```

Fonte: [dados abertos do CNPJ](https://arquivos.receitafederal.gov.br/index.php/s/YggdBLfdninEJX9).
Projeto independente, sem vínculo com a Receita Federal.
