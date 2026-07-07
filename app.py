"""
app.py
------
Interface de linha de comando (CLI) interativa para o sistema Text-to-SQL.

Funcionalidades:
  - Modo interativo: loop de perguntas até o usuário digitar 'sair'.
  - Modo single-shot: python app.py "Qual é o total de vendas por mês?"
  - Flag --ingest: executa a ingestão de metadados antes de iniciar o chat.
  - Flag --reset: reseta o ChromaDB e re-ingere (usar junto com --ingest).
  - Exibição formatada dos resultados em tabela ASCII.
  - Exibe o SQL gerado e o número de tentativas utilizadas.
"""

import argparse
import logging
import sys
import textwrap
from typing import List, Optional

from config import get_settings

# ─── Logger ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.WARNING,  # App exibe apenas avisos e erros críticos no log
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# ─── Cores ANSI (para terminais compatíveis) ──────────────────────────────────
class Colors:
    HEADER    = "\033[95m"
    BLUE      = "\033[94m"
    CYAN      = "\033[96m"
    GREEN     = "\033[92m"
    YELLOW    = "\033[93m"
    RED       = "\033[91m"
    BOLD      = "\033[1m"
    UNDERLINE = "\033[4m"
    RESET     = "\033[0m"

    @staticmethod
    def disable():
        """Desativa as cores (ex: em terminais sem suporte)."""
        Colors.HEADER = Colors.BLUE = Colors.CYAN = Colors.GREEN = ""
        Colors.YELLOW = Colors.RED = Colors.BOLD = Colors.UNDERLINE = Colors.RESET = ""


def _print_banner():
    """Exibe o banner de boas-vindas."""
    banner = f"""
{Colors.BOLD}{Colors.CYAN}
╔══════════════════════════════════════════════════════════╗
║         🤖  Text-to-SQL com RAG  |  DeepSeek R1         ║
║         Powered by LangChain + Ollama + ChromaDB        ║
╚══════════════════════════════════════════════════════════╝
{Colors.RESET}
{Colors.YELLOW}  Dicas:
  • Digite sua pergunta em português e pressione ENTER.
  • Digite 'sair' ou 'exit' para encerrar.
  • Digite 'sql' para ver apenas o SQL da última consulta.
  • Digite 'ajuda' para ver os comandos disponíveis.
{Colors.RESET}"""
    print(banner)


def _print_help():
    """Exibe a mensagem de ajuda."""
    help_text = f"""
{Colors.BOLD}Comandos disponíveis:{Colors.RESET}
  {Colors.GREEN}<pergunta>{Colors.RESET}    → Converte sua pergunta em SQL e executa no banco.
  {Colors.GREEN}sair / exit{Colors.RESET}  → Encerra o programa.
  {Colors.GREEN}ajuda{Colors.RESET}        → Exibe esta mensagem.
  {Colors.GREEN}sql{Colors.RESET}          → Exibe o SQL da última consulta executada.
  {Colors.GREEN}historico{Colors.RESET}    → Lista as perguntas feitas nesta sessão.
  {Colors.GREEN}limpar{Colors.RESET}       → Limpa a tela do terminal.
"""
    print(help_text)


def _format_table(columns: list, rows: list, max_col_width: int = 40) -> str:
    """
    Formata os resultados como uma tabela ASCII legível.

    Args:
        columns: Lista de nomes de colunas.
        rows: Lista de tuplas com os dados.
        max_col_width: Largura máxima de cada coluna (trunca valores maiores).

    Returns:
        String formatada da tabela.
    """
    if not rows:
        return f"  {Colors.YELLOW}(Nenhuma linha retornada){Colors.RESET}"

    # Converte todos os valores para string e trunca se necessário
    str_rows = []
    for row in rows:
        str_row = []
        for val in row:
            cell = str(val) if val is not None else "NULL"
            if len(cell) > max_col_width:
                cell = cell[:max_col_width - 3] + "..."
            str_row.append(cell)
        str_rows.append(str_row)

    # Calcula larguras das colunas
    col_widths = []
    for i, col in enumerate(columns):
        max_w = len(str(col))
        for row in str_rows:
            if i < len(row):
                max_w = max(max_w, len(row[i]))
        col_widths.append(min(max_w, max_col_width))

    # Linhas da tabela
    def _row_line(values, widths, color=""):
        cells = []
        for val, w in zip(values, widths):
            cells.append(f" {str(val):<{w}} ")
        return color + "│" + "│".join(cells) + "│" + Colors.RESET

    separator = "├" + "┼".join("─" * (w + 2) for w in col_widths) + "┤"
    top_border = "┌" + "┬".join("─" * (w + 2) for w in col_widths) + "┐"
    bot_border = "└" + "┴".join("─" * (w + 2) for w in col_widths) + "┘"

    lines = [
        top_border,
        _row_line(columns, col_widths, Colors.BOLD + Colors.CYAN),
        separator,
    ]
    for row in str_rows:
        lines.append(_row_line(row, col_widths))
    lines.append(bot_border)

    return "\n".join(lines)


def _display_result(result: dict) -> None:
    """Exibe o resultado de uma consulta ao agente."""
    attempts = result.get("attempts", 1)
    sql = result.get("sql") or ""
    columns = result.get("columns", [])
    rows = result.get("rows", [])
    error = result.get("error")
    answer = result.get("answer")

    if answer:
        print(f"\n{Colors.BOLD}{Colors.GREEN}── Resposta ──{Colors.RESET}")
        print(f"  {answer}")
        if not sql:
            print()
            return

    # SQL gerado
    print(f"\n{Colors.BOLD}{Colors.BLUE}── SQL Gerado {'(após correção automática) ' if attempts > 1 else ''}──{Colors.RESET}")
    print(f"{Colors.CYAN}{textwrap.indent(sql, '  ')}{Colors.RESET}")
    if attempts > 1:
        print(f"  {Colors.YELLOW}⚡ Auto-correção ativada: {attempts} tentativa(s) necessárias.{Colors.RESET}")

    if error:
        print(f"\n{Colors.RED}✗ Erro após {attempts} tentativa(s):{Colors.RESET}")
        print(f"  {Colors.RED}{error}{Colors.RESET}")
        return

    # Resultado
    print(f"\n{Colors.BOLD}{Colors.GREEN}── Resultado ({len(rows)} linha(s)) ──{Colors.RESET}")
    print(_format_table(columns, rows))
    print()


def run_interactive(agent) -> None:
    """Loop interativo do CLI com histórico de sessão."""
    _print_banner()
    last_sql: Optional[str] = None

    # Histórico local da sessão CLI — cada entrada é um ConversationTurn
    session_history: List[dict] = []

    while True:
        try:
            # Exibe o número do turno atual no prompt
            turn_num = len(session_history) + 1
            user_input = input(
                f"{Colors.BOLD}{Colors.GREEN}[#{turn_num}] Você:{Colors.RESET} "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            print(f"\n{Colors.YELLOW}Encerrando...{Colors.RESET}")
            break

        if not user_input:
            continue

        # ── Comandos especiais ────────────────────────────────────
        if user_input.lower() in ("sair", "exit", "quit", "q"):
            print(f"\n{Colors.CYAN}Até logo! 👋{Colors.RESET}\n")
            break

        if user_input.lower() in ("ajuda", "help", "?"):
            _print_help()
            continue

        if user_input.lower() == "sql":
            if last_sql:
                print(f"\n{Colors.CYAN}{textwrap.indent(last_sql, '  ')}{Colors.RESET}\n")
            else:
                print(f"  {Colors.YELLOW}Nenhuma consulta realizada ainda.{Colors.RESET}\n")
            continue

        if user_input.lower() in ("historico", "histórico", "history"):
            if not session_history:
                print(f"  {Colors.YELLOW}Nenhuma consulta realizada nesta sessão.{Colors.RESET}\n")
            else:
                print(f"\n{Colors.BOLD}{Colors.BLUE}── Histórico da Sessão ──{Colors.RESET}")
                for i, turn in enumerate(session_history, start=1):
                    status = f"{Colors.GREEN}✓{Colors.RESET}" if not turn.get("error") else f"{Colors.RED}✗{Colors.RESET}"
                    print(f"  {status} [{i}] {turn['question']}")
                print()
            continue

        if user_input.lower() in ("limpar", "clear", "cls"):
            import os
            os.system("cls" if os.name == "nt" else "clear")
            _print_banner()
            continue

        # ── Consulta ao agente ────────────────────────────────────────────────
        print(f"\n{Colors.YELLOW}⏳ Processando...{Colors.RESET}")
        try:
            result = agent.run(user_input)
            last_sql = result.get("sql")
            _display_result(result)
        except Exception as exc:
            print(f"\n{Colors.RED}✗ Erro inesperado: {exc}{Colors.RESET}\n")


def run_single_shot(agent, question: str) -> int:
    """Executa uma única consulta e retorna o exit code."""
    print(f"\n{Colors.BOLD}Pergunta:{Colors.RESET} {question}\n")
    print(f"{Colors.YELLOW}⏳ Processando...{Colors.RESET}")

    result = agent.run(question)
    _display_result(result)

    return 0 if not result.get("error") else 1


# ─── Entry-point ──────────────────────────────────────────────────────────────
def main():
    settings = get_settings()

    parser = argparse.ArgumentParser(
        description=(
            "Text-to-SQL com RAG | DeepSeek R1 + LangChain + ChromaDB\n\n"
            "Exemplos:\n"
            "  python app.py                          → modo interativo\n"
            "  python app.py --ingest                 → ingere metadados e inicia o chat\n"
            "  python app.py --ingest --reset         → reseta ChromaDB, re-ingere e inicia\n"
            '  python app.py "Quais os 10 produtos mais vendidos?"\n'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "question",
        nargs="?",
        default=None,
        help="Pergunta em linguagem natural (modo single-shot). "
             "Omita para iniciar o modo interativo.",
    )
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="Executa a ingestão de metadados no ChromaDB antes de iniciar.",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reseta o ChromaDB antes de re-ingerir (usar com --ingest).",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Desativa as cores ANSI no terminal.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Ativa logs detalhados de debug.",
    )
    args = parser.parse_args()

    # Configurações de exibição
    if args.no_color:
        Colors.disable()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    else:
        logging.getLogger("sql_agent").setLevel(logging.INFO)
        logging.getLogger("vector_store").setLevel(logging.INFO)

    # ── Ingestão (opcional) ────────────────────────────────────────────────────
    if args.ingest:
        from vector_store import ingest_metadata

        print(f"{Colors.CYAN}🔄 Iniciando ingestão de metadados...{Colors.RESET}")
        ingest_metadata(reset=args.reset)
        print(f"{Colors.GREEN}✓ Ingestão concluída!{Colors.RESET}\n")

    # ── Inicialização do Agente ────────────────────────────────────────────────
    print(f"{Colors.CYAN}🤖 Inicializando o agente SQL...{Colors.RESET}")
    try:
        from sql_agent import SQLAgent
        agent = SQLAgent()
    except Exception as exc:
        print(f"\n{Colors.RED}✗ Falha ao inicializar o agente: {exc}{Colors.RESET}")
        print(
            f"\n{Colors.YELLOW}Verifique se:\n"
            "  1. O Ollama está em execução (ollama serve)\n"
            "  2. O modelo foi baixado (ollama pull deepseek-r1:32b)\n"
            "  3. O modelo de embeddings está disponível (ollama pull nomic-embed-text)\n"
            "  4. O ChromaDB foi populado (python app.py --ingest)\n"
            f"  5. As credenciais do banco estão corretas no arquivo .env{Colors.RESET}\n"
        )
        sys.exit(1)

    # ── Modo de execução ──────────────────────────────────────────────────────
    if args.question:
        exit_code = run_single_shot(agent, args.question)
        sys.exit(exit_code)
    else:
        run_interactive(agent)


if __name__ == "__main__":
    main()
