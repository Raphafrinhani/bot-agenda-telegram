# Bot de agenda no Telegram

Assistente em Python que cria, consulta, reagenda e cancela compromissos no **Google Agenda** pelo Telegram e envia lembretes. Entende frases como *"dentista quinta às 17h"* com um **modelo de linguagem local** (Ollama), sem custo por mensagem. Nenhuma alteração é feita sem um resumo e a confirmação do usuário.

## O problema que ele resolve

Agendar por mensagem parece simples até a internet cair no meio do caminho. Se o Google criou o evento, mas a resposta se perdeu, tentar de novo duplica o compromisso. O foco deste projeto é tratar bem esses casos.

```mermaid
flowchart LR
    U[Telegram] --> A[Autorização por user ID]
    A -->|comando| V[Validação com Pydantic]
    A -->|frase| L[LLM local extrai trechos]
    L --> C[Código confere e calcula a data]
    C --> V
    V --> R[Resumo e conflitos]
    R -->|Confirmar| G[Google Calendar API]
    G --> S[(SQLite)]
    S --> W[Worker de lembretes]
    W -->|confere no Google antes| U
```

## O que ele faz

| Comando | Ação |
|---|---|
| `/agenda` | Mostra até 10 eventos dos próximos 7 dias |
| `/criar Dentista \| 07/10/2027 \| 17:00 \| 60 \| 30` | Cria evento de 60 min com lembrete 30 min antes |
| `/reagendar ID \| 08/10/2027 \| 16:00 \| 90` | Muda o horário e preserva o lembrete |
| `/cancelar ID` | Cancela o evento |
| `/lembrar ID \| 30` e `/lembretes` | Configura e consulta avisos |
| `/pendentes` | Recupera pedidos interrompidos |

Com a IA ligada, criar e consultar também funcionam por frase: *"marca dentista quinta às 17h por 30 minutos e me avisa 1 hora antes"*. Reagendar e cancelar continuam por comando.

## Como a IA é usada

O modelo **não decide nada**. Ele só copia trechos da mensagem para um JSON com formato fixo:

1. **Extração:** o modelo devolve intenção, título, dia, hora, duração e lembrete, com as palavras da pessoa.
2. **Conferência:** trechos com palavras que não estão na mensagem são descartados. Horário inventado vira pergunta.
3. **Cálculo:** "quinta" e "5 da tarde" viram data e hora por código, com testes. Pedido ambíguo, como "às 5", também vira pergunta.
4. **Confirmação:** o resumo aparece no Telegram e só o botão grava na agenda.

### Avaliação

Medido com `qwen3.5:4b` em um notebook com RTX 3050 de 4 GB, em 24 frases reservadas, escritas antes da última correção e não usadas para ajustar nada:

| Medida | Resultado |
|---|---|
| Interpretação toda correta | 21 de 24 (88%) |
| Propostas de evento erradas (data ou hora erradas, ou evento indevido) | 0 de 24 |
| Tempo por mensagem | mediana de 3,2 s |
| Custo de API | zero, roda localmente |

As três falhas: "oito e meia da manhã" não foi entendido e o bot pediu o horário de novo; "uns 20 minutos" virou lembrete em vez de duração; e um título saiu encurtado. O conjunto é pequeno e foi escrito para o projeto, não veio de usuários reais.

**Um defeito achado no uso real:** em "médico amanhã às 5", o modelo devolveu "5 da tarde". A conferência percebeu que "tarde" não estava na mensagem, mas descartou o horário inteiro e respondeu que ele faltava. Agora só a parte inventada sai, e o bot pergunta se é manhã ou tarde. As frases já vistas foram para `evals/ajuste.jsonl`, que serve de teste de regressão (47 de 47).

Para repetir, com o Ollama ligado: `.\.venv\Scripts\python.exe evals/avaliar.py`

## Decisões técnicas

- **Sem duplicação:** o ID do evento é gerado e salvo antes do envio. Se a resposta se perder, o bot consulta o mesmo ID em vez de criar outro.
- **Sem sobrescrever mudanças:** alterações usam ETag com `If-Match`. Se o evento mudou no Google depois do resumo, o pedido é recusado.
- **Conflitos conferidos duas vezes:** no resumo e na confirmação.
- **Lembretes que sobrevivem a reinício:** ficam no SQLite, com lease, até três tentativas e conferência no Google antes do envio.
- **Acesso fechado:** só responde ao usuário configurado, em conversa privada. Tokens não aparecem em logs nem em mensagens de erro.

Mais detalhes em [docs/decisoes.md](docs/decisoes.md).

## Estado atual

- **150 testes automatizados**, com Telegram, Google e modelo simulados.
- **Validado com serviços reais** em uma agenda de teste: criação, consulta, reagendamento, cancelamento e entrega de lembrete.
- **Uso:** um único usuário, rodando localmente. Não está hospedado em nuvem.
- **Linguagem natural:** criação de evento e pergunta sobre horário ambíguo validadas em conversa real no Telegram. Cada frase é lida sozinha, sem memória da anterior.

## Como rodar

Requer Python 3.12 ou superior. No PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe scripts/run_tests.py
```

Os testes não precisam de credenciais. Para usar o bot de verdade, siga [docs/configuracao.md](docs/configuracao.md).

## Como foi feito

Desenvolvido em etapas pequenas, com ferramentas de código com IA: escopo e regras definidos antes, testes a cada etapa e validação manual nos serviços reais.

## Licença

MIT
