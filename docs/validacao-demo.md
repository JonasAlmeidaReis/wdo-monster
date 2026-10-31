# Validação acompanhada em conta demo

Esta etapa depende de acesso à corretora, histórico MT5 e credenciais OpenAI. Não foi substituída por testes unitários.

Antes de iniciar, confira conta demo dedicada, calendário, contrato e seus metadados, patrimônio inicial, limites, permissões do terminal e backup.

| Pregão | Verificação | Evidência a guardar |
|---|---|---|
| 1 | Coleta, horários, ticks e seleção inicial do SWITCH | Eventos, checkpoints e amostra comparada com o terminal |
| 2 | Entrada, stop/alvo, volume e reconciliação de negócios | Intenção de ordem, tickets e histórico MT5 |
| 3 | Troca com posição aberta e sem posição | Recusa registrada sem troca posterior automática; troca aplicada quando permitida |
| 4 | Pausa, reconexão e reinício controlado sem exposição | Capital inicial preservado, ausência de duplicações e candles recuperados |
| 5 | Proposta EXPERT, backtest manual e aprovação | Código/hash, resultado e aprovação da mesma versão |

Em demo e com exposição mínima, valide também limite individual, limite global e a zeragem às 17h. Não force desconexão deliberada com posição desprotegida. Compare as divergências entre simulação e execução; registre rejeições, slippage e lacunas.

Critério de conclusão: cinco pregões revisados, sem ordens duplicadas, trocas durante exposição ou rompimento das regras de autorização; falhas encontradas corrigidas e novamente verificadas. Lucro não é critério de correção técnica.

Gaps, slippage e indisponibilidade podem causar perda final acima do gatilho diário de 5%. Conta real permanece fora desta versão.
