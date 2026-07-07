# Documentação de Integração - Endpoint WhatsApp (`/wpp`)

Este documento descreve o fluxo de comunicação necessário entre a aplicação do WhatsApp (Bot) e a API de Text-to-SQL. 

Houve uma atualização na API e agora o antigo fluxo monolítico foi dividido em um sistema de controle de sessão explícito e um endpoint dedicado e restrito por setor.

---

## 1. Fluxo Principal da Conversa

O agente da API agora retém o contexto da conversa. Para que o bot do WhatsApp funcione corretamente, ele precisa **iniciar uma sessão** e **armazenar o ID dessa sessão** enquanto a conversa do vendedor durar.

### Passo A: Criar a Sessão (Quando o chat inicia)
Sempre que um usuário (vendedor) iniciar uma interação nova ou limpar o histórico, o Bot deve requisitar um novo `session_id`.

- **Endpoint:** `POST /session`
- **Body:** Vazio (`{}`)
- **Retorno Esperado (JSON):**
  ```json
  {
    "session_id": "f3a2c1d0-1234-5678-abcd-ef0123456789",
    "message": "Sessão criada com sucesso...",
    "expires_in_minutes": 60
  }
  ```
> **Ação no Bot:** O Bot deve salvar a string do campo `session_id` e atrelar ao número de WhatsApp daquele vendedor.

### Passo B: Enviar as Perguntas (Durante a conversa)
Para toda pergunta que o vendedor fizer, o Bot deve enviar para o endpoint especializado em WhatsApp, que obriga o banco a filtrar os dados apenas para o setor daquele vendedor.

- **Endpoint:** `POST /wpp`
- **Headers:** `Content-Type: application/json`
- **Body (JSON):**
  ```json
  {
    "session_id": "f3a2c1d0-1234-5678-abcd-ef0123456789", 
    "question": "Qual foi a minha meta atingida esse mês?",
    "setor": "SUDOESTE" 
  }
  ```
  - `session_id`: O ID salvo no **Passo A**.
  - `question`: O texto digitado pelo vendedor.
  - `setor`: A sigla/nome do setor (exato como está no banco) para aquele vendedor. **Atenção:** É obrigatório enviar este campo.

- **Retorno Esperado (JSON):**
  A API processará e responderá um JSON grande contendo dados internos. O que interessa para exibir ao vendedor é a propriedade `"answer"`.
  ```json
  {
    "session_id": "f3a2c1d0-1234-5678-abcd-ef0123456789",
    "question": "Qual foi a minha meta atingida esse mês?",
    "sql": "SELECT ...",
    "columns": [...],
    "rows": [...],
    "answer": "Sua meta atingida este mês foi de R$ 50.000, correspondendo a 110% do esperado. Parabéns!",
    "error": null,
    "turn_number": 1
  }
  ```

> **Ação no Bot:** Pegar o conteúdo da chave `"answer"` e encaminhar como mensagem de texto para o vendedor no WhatsApp. (Caso `"answer"` venha vazio e a chave `"error"` possua valor, significa que houve um erro que pode ser retornado amigavelmente ao usuário).

---

## 2. Como "Limpar" o histórico (Nova Conversa)

Caso o vendedor queira mudar de assunto bruscamente ou solicitar "nova conversa", ou se o tempo de ociosidade (60 min) for atingido, o Bot não precisa enviar nenhum parâmetro especial.

**Para reiniciar o histórico, o Bot deve apenas:**
1. Fazer uma requisição `POST /session` novamente.
2. Sobrescrever o `session_id` antigo na sua memória pelo **novo** `session_id` retornado.
3. Passar a usar o novo ID nas requisições do `POST /wpp`.

## Resumo das Responsabilidades do Bot
1. Fazer o Request de Sessão.
2. Salvar o `session_id` vinculado ao número do WhatsApp.
3. Obter o `setor` atrelado àquele número.
4. Chamar o `POST /wpp` passando o `session_id`, a `question` e o `setor`.
5. Extrair e enviar o `answer` para o usuário.
