from sqlalchemy import create_engine, text
from config import get_settings

def update_db():
    settings = get_settings()
    engine = create_engine(settings.get_database_url(), echo=True)

    try:
        with engine.begin() as conn:
            # Regra de negócio para tabela_itens_venda (Itens da NF)
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: Para calcular o FATURAMENTO ou RECEITA, use SEMPRE a fórmula SUM(quantidade * preco_unitario). NUNCA use valor total fechado sem somar itens.'
                WHERE nomeTabela = 'tabela_itens_venda'
            """))
            
            # Regra de negócio para Clientes
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: Sempre que listar informações de clientes, retorne obrigatoriamente o código (id_cliente) e o nome do cliente (nome_cliente).'
                WHERE nomeTabela IN ('tabela_vendas', 'tabela_clientes')
            """))

            # Regras para Vendas (Notas Fiscais)
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: Toda vez que for solicitado o número da NF, utilize EXCLUSIVAMENTE a coluna numero_nf. Para dados de Vendedor, faça o JOIN a partir daqui, nunca dos itens.'
                WHERE nomeTabela = 'tabela_vendas'
            """))

            # Regras para Grupos de Itens
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: Filtro por NOME do grupo use descricao_grupo com LIKE. Filtro por CÓDIGO do grupo use nome_grupo.'
                WHERE nomeTabela = 'tabela_grupos_produto'
            """))

            # Regras para Clientes / Redes
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: Se envolver "rede" (ex: rede supermercado_exemplo), filtre OBRIGATORIAMENTE por nome_rede LIKE.'
                WHERE nomeTabela = 'tabela_clientes'
            """))

            # Regras para Produtos / Fornecedor
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: Se envolver "fornecedor", faça INNER JOIN com tabela_produtos e filtre por tabela_produtos.fornecedor.'
                WHERE nomeTabela = 'tabela_produtos'
            """))

            # Regras para Vendedores e Remuneração
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: PROIBIDO retornar apenas id_vendedor. Faça JOIN com tabela_vendedores e retorne a expressão tabela_vendedores.setor + '' - '' + tabela_vendedores.nome_vendedor.'
                WHERE nomeTabela = 'tabela_remuneracao'
            """))
            
            # Regras para Endereços de Clientes
            conn.execute(text("""
                UPDATE dicionario_dados
                SET resumo = resumo + CHAR(13) + CHAR(10) + 'REGRA DE NEGÓCIO: Se pedir endereço, utilize a tabela_enderecos_cliente e traga logradouro, numero, bairro e cidade.'
                WHERE nomeTabela = 'tabela_enderecos_cliente'
            """))
            
        print("Regras de negócio injetadas no dicionário com sucesso!")
    except Exception as e:
        print(f"Erro ao atualizar: {e}")

if __name__ == '__main__':
    update_db()
