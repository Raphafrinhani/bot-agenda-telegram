# Bot de agenda no Telegram

Assistente em Python que cria, consulta, reagenda e cancela compromissos no **Google Agenda** pelo Telegram e envia lembretes. Nenhuma alteração é feita sem um resumo e a confirmação do usuário.

## O problema que ele resolve

Agendar por mensagem parece simples até a internet cair no meio do caminho. Se o Google criou o evento, mas a resposta se perdeu, tentar de novo duplica o compromisso. O foco deste projeto é tratar bem esses casos.

```mermaid
flowchart LR
    U[Telegram] --> A[Autorização por user ID]
    A --> V[Validação com Pydantic]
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

## Decisões técnicas

- **Sem duplicação:** o ID do evento é gerado e salvo antes do envio. Se a resposta se perder, o bot consulta o mesmo ID em vez de criar outro.
- **Sem sobrescrever mudanças:** alterações usam ETag com `If-Match`. Se o evento mudou no Google depois do resumo, o pedido é recusado.
- **Conflitos conferidos duas vezes:** no resumo e na confirmação.
- **Lembretes que sobrevivem a reinício:** ficam no SQLite, com lease, até três tentativas e conferência no Google antes do envio.
- **Acesso fechado:** só responde ao usuário configurado, em conversa privada. Tokens não aparecem em logs nem em mensagens de erro.

Mais detalhes em [docs/decisoes.md](docs/decisoes.md).

## Estado atual

- **90 testes automatizados**, com Telegram e Google simulados.
- **Validado com serviços reais** em uma agenda de teste: criação, consulta, reagendamento, cancelamento e entrega de lembrete.
- **Uso:** um único usuário, rodando localmente. Não está hospedado em nuvem.
- **Próxima etapa:** entender linguagem natural com um modelo local (Ollama). A IA só extrairá os dados; a validação e a confirmação continuam no código. **Ainda não implementado.**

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
