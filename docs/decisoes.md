# Decisões técnicas

## Google Agenda é a fonte principal

O SQLite guarda só o estado operacional: pedidos, referências curtas dos eventos e lembretes. Não existe uma agenda paralela para ficar dessincronizada.

## Ciclo de um pedido

`pending` → `executing` → `done`, ou `discarded` / `expired`.

- Um pedido pendente expira em 15 minutos.
- Um pedido em `executing` não expira nem pode ser descartado: o resultado é incerto e precisa ser conferido no Google antes.
- A mesma mensagem reutiliza o mesmo pedido. Pedidos iguais em até 5 minutos também.

## Resposta perdida

| Operação | Como o bot confere |
|---|---|
| Criar | Busca o ID já salvo e a marca privada do pedido. Um HTTP 409 passa pela mesma conferência |
| Reagendar | Procura a marca privada antes de reenviar |
| Cancelar | Considera concluído se o evento não existe mais |

Escritas nunca são repetidas automaticamente. A nova tentativa parte do usuário, pelo mesmo botão ou por `/pendentes`.

## Lembretes

- O sucesso do pedido e o lembrete são gravados na mesma transação.
- Antes de avisar, o bot consulta o evento: se foi excluído, cancela o aviso; se mudou de horário, recalcula.
- Avisos com até 15 minutos de atraso são enviados se o evento não começou. Depois disso, expiram.
- Uma revisão impede que uma tentativa antiga marque como enviado um lembrete já reagendado.

## Limites conhecidos

- Pode haver sobreposição se outra pessoa alterar a agenda entre a última conferência e a gravação.
- Se o Telegram entregar o aviso e a resposta se perder, o aviso pode chegar duplicado.
- Deve rodar uma única instância. O lease não resolve múltiplas réplicas.
- Não altera eventos recorrentes, de dia inteiro ou com convidados.
