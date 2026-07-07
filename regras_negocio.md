# Regras de Negócio e Glossário (Sistema ERP)

Use estas regras como **verdade absoluta** para compor suas queries. Se a pergunta do usuário conflitar com uma destas regras, **siga a regra**.

## 1. Faturamento e Receita
- **Sempre** calcule o Faturamento/Receita/Total de Vendas utilizando a fórmula: `SUM(quantidade * preco_unitario)`.
- **Termos de Valor**: Se a pergunta for sobre quem "mais comprou", "mais vendeu", "maior comprador" ou "ranking de vendas", isso **SEMPRE** se refere ao Faturamento (valor financeiro). Aplique a fórmula de faturamento acima e nunca some apenas a quantidade (`quantidade`), a menos que o usuário peça explicitamente "em quantidade de unidades".
- **JAMAIS** utilize colunas de valor total fechado sem calcular pelos itens. O valor de venda é SEMPRE calculado pelos itens da nota.
- **Tabelas de Vendas (JOIN OBRIGATÓRIO)**: Toda consulta de Vendas/Faturamento DEVE OBRIGATORIAMENTE fazer o JOIN entre o cabeçalho da nota (`tabela_vendas`) e as linhas da nota (`tabela_itens_venda`) usando a chave da venda: `ON tabela_vendas.id_venda = tabela_itens_venda.id_venda`.
- **Notas Canceladas**: Toda consulta de Vendas DEVE filtrar as notas canceladas. Use OBRIGATORIAMENTE `tabela_vendas.status_cancelado = 'N'` no WHERE.
- **Data de Venda**: A data da venda, faturamento ou emissão é SEMPRE a coluna `data_venda` da tabela `tabela_vendas`. Nunca adivinhe nomes como data_criacao para vendas.

## 2. Clientes e Redes
- Sempre que o usuário pedir para listar "Clientes" ou um "Top Clientes", você **obrigatoriamente** deve incluir o Código do Cliente (`id_cliente`) e o Nome do Cliente (`nome_cliente`).
- Se a tabela principal possuir apenas o `id_venda`, você precisará fazer um `JOIN` com `tabela_vendas` ou `tabela_clientes` para recuperar o `nome_cliente`.
- **Para Redes**: Se a pergunta envolver "rede" (ex: rede supermercado_exemplo), OBRIGATORIAMENTE filtre pela coluna `nome_rede` com `LIKE '%nome%'` na tabela `tabela_clientes`.
- **Se pedir endereço**: utilize as tabelas de endereço e traga formatado rua, numero, bairro e cidade.
- **Se Pedir Vendedor 1**: faça inner join com a `tabela_vendedores` e no select traga `tabela_vendedores.setor + ' - '+ tabela_vendedores.nome_vendedor`.
- **OBRIGATÓRIO Se Pedir algo relacionado a Cidade (pode ser vendas por cidade, ou algo de cidade especifica)** - Faça Inner join com a `tabela_cidades`.

## 3. Datas e Filtros Temporais
- Se o usuário perguntar por um ano específico sem definir a data de início e fim, filtre usando a função `YEAR(coluna_data) = ANO`. 
- Nos documentos, a data base para faturamento geralmente é a `data_venda`.
- Se houver mais de um período no WHERE, NUNCA conecte-os com AND. Agrupe-os com OR (ex: `(Data BETWEEN 'a' AND 'b') OR (Data BETWEEN 'c' AND 'd')`).
- **Formato de Meses**: Sempre que for filtrar por um mês específico, use APENAS o número simples e sem aspas, e NUNCA com zero à esquerda. Exemplo: use `7` e não `'07'`, use `3` e não `'03'`.
- Intervalos de data em aberto: Se o usuário pedir algo 'desde' ou 'a partir de' uma data/mês/ano, NUNCA limite a busca ao final daquele ano. Use APENAS o sinal de Maior ou Igual (`>=`), sem data limite superior (NÃO use BETWEEN). Exemplo: 'desde junho 2025' -> `data_venda >= '2025-06-01'`.
- Meses específicos: Quando o usuário pedir um mês ou período fechado (ex: Maio de 2026), calcule o último dia do mês e use BETWEEN (ex: `data_venda BETWEEN '2026-05-01' AND '2026-05-31'`).

## 4. Estrutura e Práticas de SQL
- Nunca use `SELECT *`. Selecione apenas as colunas necessárias e NUNCA ESQUEÇA DO `GROUP BY` QUANDO NECESSÁRIO.
- Em rankings (TOP N), SEMPRE calcule o valor com agregação (SUM, MAX), agrupe (GROUP BY) e ordene (ORDER BY DESC).
- Status inventados: NUNCA crie filtros inventados para tentar traduzir palavras como "vendedores ativos" ou "pedidos fechados", a menos que a coluna conste explicitamente no esquema. Na dúvida, NÃO crie o filtro.

## 5. Buscas e Filtros Textuais
- Para busca textual use `LIKE '%termo%'` sem acentos.
- Sem acentuação em filtros textuais: Ao filtrar por nomes (ex: fornecedor, cliente, rede), NUNCA corrija a acentuação e NUNCA adicione acentos. Mantenha a string de busca sem acentos.
- Para canais: Se o usuário pedir por "canal", utilize obrigatoriamente o campo `canal`.
- Para CNPJ: Se o usuário pedir por "CNPJ", utilize obrigatoriamente o campo `CNPJ` e cada CNPJ deve ter 14 digitos, se nao tiver complete com 0 a esquerda.

## 6. Tabelas e Associações Específicas
- **Número da Nota Fiscal**: Toda vez que for solicitado o número da NF, utilize EXCLUSIVAMENTE a coluna `numero_nf`.
- **Filtro por Setor**: Se o usuário mencionar ou filtrar por "setor" (ex: setor 110), isso OBRIGATORIAMENTE se refere ao setor do vendedor. Faça JOIN com a tabela `tabela_vendedores` e filtre por `tabela_vendedores.setor = 'numero'`. 
- **Para Grupos**: Se o filtro for por NOME do grupo (ex: grupo_exemplo), utilize a coluna `tabela_grupos_produto.descricao_grupo` com `LIKE '%nome%'`. Se for por CÓDIGO (ex: 18.1), utilize `tabela_grupos_produto.nome_grupo`.
- **Para Fornecedor**: Se a pergunta envolver um "fornecedor" (ex: fornecedor_exemplo), faça INNER JOIN com a tabela `tabela_produtos` e filtre OBRIGATORIAMENTE pela coluna `tabela_produtos.fornecedor = 'nome'`.
- **Join de Vendedor**: Se precisar cruzar dados com a tabela de vendedores (`tabela_vendedores`), o JOIN DEVE OBRIGATORIAMENTE ser feito a partir do cabeçalho da nota (`tabela_vendas`).
- **NCM**: Utilizar o campo `codigo_ncm` da Tabela `tabela_produtos`.
- **imposto de venda**: Utilizar o campo `codigo_imposto` da Tabela `tabela_itens_venda`.

