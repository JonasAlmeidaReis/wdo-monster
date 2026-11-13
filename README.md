# WDO Monster

Aplicação Windows para pesquisa, backtest por ticks e operação automática do WDO em **conta demo dedicada**.

**Stacks:** Python 3.13, PySide6, FastAPI e PostgreSQL.

## Instalação

Requisitos: Windows x64, Python 3.13, PostgreSQL 16 ou superior, MetaTrader 5 com conta demo e acesso ao WDO.
O Python e o terminal devem usar a mesma sessão Windows. A chave OpenAI precisa de acesso a `gpt-6-luna` e `gpt-6-astra`.

No PowerShell, dentro deste diretório:

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.lock.txt
.venv/Scripts/python -m pip install -e . --no-deps
Copy-Item .env.example .env
```

Crie um banco vazio `wdo_monster` no PostgreSQL, de preferência com um usuário próprio. Configure o `.env`:

| Variável | Conteúdo |
|---|---|
| `WDO_DATABASE_URL` | URL PostgreSQL do banco criado; escape caracteres especiais da senha na URL |
| `WDO_API_TOKEN` | Token aleatório com pelo menos 24 caracteres |
| `WDO_OPENAI_API_KEY` | Sua chave OpenAI; sem ela coleta e backtest funcionam, mas a IA não é executada |
| `WDO_MT5_PATH` | Caminho completo do `terminal64.exe` |
| `WDO_MT5_TIMEZONE` | Fuso dos timestamps do servidor MT5, padrão `UTC`; no servidor XP demo verificado, `America/Sao_Paulo` |
| `WDO_PORT` | Porta local, padrão 8765 |

Para gerar um token, execute `.venv/Scripts/python -c "import secrets; print(secrets.token_urlsafe(32))"`. Não compartilhe o `.env`, o token ou logs que contenham dados da conta.

Após configurar o `.env`, rode as migrações e inicie a interface:

```powershell
.venv/Scripts/python -m wdo_monster migrate
.venv/Scripts/python -m wdo_monster desktop
```

A interface inicia o backend local se necessário. O log fica em `.local/backend.log`.
Para acompanhar o backend no terminal, execute `.venv/Scripts/python -m wdo_monster backend` em outra janela antes de abrir a interface.
A API fica restrita a `127.0.0.1`, usa Bearer token e não habilita CORS. Documentação interativa: `http://127.0.0.1:8765/docs`.

## Primeiro uso

Em um banco novo, a preparação inicial começa automaticamente ao abrir o backend. O MT5 precisa estar aberto na conta demo. Na tela **Operação**, acompanhe as etapas:

1. Conexão e escolha automática do contrato WDO vigente mais próximo e do último vencido.
2. Coleta do último mês de negociação do vencido.
3. Coleta do mês operacional do vigente, do início do mês anterior ao vencimento até agora, em blocos de até 30 dias, reaproveitados na retomada.
4. Sete backtests das versões originais aprovadas, com **capital inicial de R$ 1.000 em cada simulação**, slippage de um tick e validação de 30%.
5. Formação dos candles históricos M1/M5 do vigente e conclusão.

A preparação não chama a IA, não habilita ordens e não marca o calendário operacional como revisado. Os backtests usam o calendário nacional coletado e as sessões padrão/cadastradas; revise sessões especiais para interpretar esses resultados. Ao concluir, revise calendário e limites em **Configurações** antes de usar **Iniciar**. Instalações já configuradas não executam essa preparação automaticamente.

## Fluxo do EXPERT

Em instalações novas, o EXPERT aguarda sete dias corridos desde a criação inicial do catálogo. A data fica persistida e não reinicia ao abrir o backend. Depois desse prazo, roda semanalmente após sexta-feira às 17h e recupera uma execução elegível perdida na próxima sessão da aplicação. O acionamento pela tela também respeita os sete dias; semanas anteriores ao prazo inicial não são recuperadas. Propostas já existentes são preservadas.

1. Gera código Python e o salva no **mesmo cadastro de estratégias**, com status **pendente**.
2. Você seleciona a proposta e usa **Rodar backtest normal**.
3. O mesmo motor, ambiente Python e contrato de sinais usados pelas estratégias vigentes executam a proposta.
4. Você volta à tela **EXPERT**, consulta o resultado e aprova ou rejeita.
5. Somente versões aprovadas e habilitadas são oferecidas ao SWITCH.

Salvar a proposta não executa código nem inicia backtest. Aprovação exige um backtest concluído da mesma versão/hash, sem requisito automático de rentabilidade. Alterar código ou parâmetros cria outra versão pendente; não sobrescreve a anterior. O risco diário acumula por família da estratégia, inclusive entre versões.

**Código executa localmente, com as permissões do usuário, já no backtest.** Os processos de trabalho evitam bloquear a interface/CORE e têm timeout de resposta, mas não são sandbox nem impedem acesso ao computador. Não instale dependências sugeridas pelo modelo automaticamente.

### Sete estratégias do catálogo inicial


| Estratégia | Candle | Risco por entrada / limite diário | Stop / alvo |
|---|---|---|---|
| Conservadora — tendência | M5 | 2% / 2% | 1,25 ATR14 / 1,25R |
| Moderada — reversão | M5 | 2% / 3% | 1,5 ATR14 / 1,5R |
| Moderada — rompimento | M5 | 2% / 2% | 1,5 ATR14 / 2R |
| Agressiva — abertura | M1 | 1,5% / 2% | 1 ATR14 / 2R |
| Agressiva — cruzamento | M1 | 1,5% / 2% | 1 ATR14 / 1R |
| Muito agressiva — rompimento | M1 | 2% / 2% | 1 ATR14 / 1,5R |
| Rompimento seletivo M5 | M5 | 2% / 2% | 1,5 ATR14 / 2R |


### Contrato de estratégia

```python
def on_bar(context, state, params):
    # context['bars']: candles FECHADOS, em ordem cronológica.
    # Campos: time_msc, open, high, low, close, volume.
    # context também contém equity (string decimal) e day (YYYY-MM-DD).
    # state é um dicionário persistente; params contém os parâmetros da versão.
    return {"side": "none"}
```

Uma entrada retorna `side='buy'` ou `'sell'`, `stop_distance` e `target_distance` positivos na unidade de cotação do contrato. O CORE determina contratos, verifica limites e instala as saídas; a estratégia não envia ordens. As saídas operacionais são stop, alvo, risco e horário.

Use biblioteca padrão, `numpy` ou indicadores de `wdo_monster.strategies`. O processo recebe até mil candles fechados. Sinais são avaliados no fechamento de candle M1 ou M5; a entrada só pode ocorrer num tick posterior. Não há execução de código gerado por IA dentro do processo do CORE.

## Operação e risco

- Uma estratégia ativa e uma posição por vez. Conta real é recusada na conexão e novamente antes de cada envio.
- A tabela **Operações finalizadas**, na tela **Operação**, mostra os últimos 200 registros de operações encerradas e recusas da conta configurada. Cada operação ocupa uma linha, com estratégia, direção, horários e preços de entrada e saída, resultado total e motivo. Execuções parciais são agrupadas por posição, com preços médios ponderados pelo volume; a operação aparece somente após a saída completa. Recusas anteriores que não foram registradas não podem ser reconstruídas.
- O SWITCH analisa somente candles da sessão atual, características das estratégias aprovadas e limites operacionais. Não recebe backtests nem resultados da conta como premissa de seleção; backtests continuam disponíveis ao EXPERT.
- O SWITCH compara todo o catálogo, incluindo as agressivas M1, sem favorecer os nomes de perfil. A justificativa deve comparar a escolha com a melhor alternativa de outro timeframe; a diversidade depende do mercado e das janelas de atuação.
- Entradas: 09:15–16:45; zeragem: 17:00, horário de São Paulo, limitada pela sessão cadastrada.
- SWITCH apenas indica. Com posição, pendência ou envio incerto, o CORE recusa e registra; não reaplica a indicação depois.
- Patrimônio inicial diário (`E0`) vem de `equity` no MT5, antes das primeiras operações. É persistido e não muda ao reiniciar.
- Perda diária global padrão: 5% de `E0`, considerando patrimônio atual e resultado em aberto. A interface permite reduzir esse percentual, sem ultrapassar 5%.
- Cada estratégia tem risco por entrada e perda diária; a quantidade de contratos por operação vem de Configurações.
- Limite global: cancela ordens do robô, tenta zerar posições do robô e bloqueia o dia. Limite individual bloqueia a família da estratégia.
- Depósitos, saques, alterações externas e posições inesperadas bloqueiam novas entradas para reconciliação, preservando a habilitação do motor. Não use operações manuais ou outros robôs nesta conta.
- Reiniciar ou editar limites não remove bloqueio diário. Ampliações exigem pausa e ausência de exposição.
- A quantidade de contratos por operação é definida somente em Configurações e vale para todas as estratégias e backtests. A entrada usa a quantidade inteira configurada; se ela exceder o orçamento de risco ou não atender aos limites de volume do MT5, nenhuma ordem é enviada.

O patrimônio MT5 é utilizado como recebido. Débitos já efetivados pela corretora continuam refletidos nele; o projeto não calcula ou desconta custos por conta própria.

**Pausar entradas** mantém a gestão de posições. **Zerar e pausar** solicita encerramento. **Desligar motor** exige ausência de exposição. Fechar a interface mantém o backend ativo. Não encerre o backend/Windows com posição aberta; stops no servidor dependem do suporte e disponibilidade da corretora.

Após o horário de zeragem, **Iniciar** permite deixar o motor habilitado, sem posições ou ordens pendentes, aguardando a próxima sessão. Nesse caso, não cria nem redefine a base de risco do dia encerrado; a base da nova data é verificada automaticamente, antes de permitir entradas. Mantenha o backend e o MT5 abertos e o Windows sem suspensão.

Em falha de banco, novas entradas param. Encerramentos emergenciais usam um diário durável em `.local/emergency.jsonl`. Ordens incertas ficam bloqueadas até encontrar evidência no histórico do MT5; não há reenvio automático às cegas nem botão para apagar esse bloqueio. Guarde esse diário junto com o banco.

Se o diário tiver registros corrompidos, o original é preservado em `.local/emergency.<id>.corrupt`. Guarde também esses arquivos no backup. O backend recupera os registros completos e mantém a gestão de posições, mas bloqueia novas entradas, inclusive após reiniciar. Reconcilie o arquivo preservado com o banco e o histórico MT5 antes de reparar os registros e remover o marcador `journal_corrupt` do diário; reinicie o backend após essa revisão.

## Backtest

Usa ticks em ordem cronológica, bid/ask, slippage configurável (padrão um tick por execução), limites de risco e sessões. O volume informado no tick precisa comportar a entrada; não simula fila da bolsa. Não calcula taxas, corretagem ou tributos.

Os resultados incluem operações, resultado sem taxas, drawdown, acerto, expectativa, exposição, lacunas e divisão cronológica desenvolvimento/validação (70%/30% por padrão). O período precisa cobrir aquecimento dos indicadores e ticks de encerramento das posições. Um período que termina com posição aberta falha, em vez de inventar o preço de saída.

Uma simulação com falha não permite aprovação. Um backtest concluído não garante lucro nem reprodução das execuções reais.

## Testes

```powershell
.venv/Scripts/python -m pip install -e '.[dev]'
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m ruff check wdo_monster tests
```

Os testes de PostgreSQL precisam de um banco de desenvolvimento. Criam e removem somente um schema temporário com nome aleatório:

```powershell
$env:WDO_TEST_DATABASE_URL='postgresql://usuario:senha@127.0.0.1:5432/wdo_test'
.venv/Scripts/python -m pytest -q
```

Sem essa variável, os testes de integração PostgreSQL são explicitamente pulados. Os testes não conectam ao seu MT5 nem chamam a API OpenAI. Veja [validação demo](docs/validacao-demo.md) para a etapa dependente da corretora.

## Dados e manutenção

As migrações são versionadas e executadas no início. Ticks são particionados por mês em UTC; não há expurgo automático. Faça backup do PostgreSQL com `pg_dump` e preserve `.local/emergency.jsonl`. Não restaure um backup antigo durante operação.

A coleta histórica grava ticks sem alterar o checkpoint da coleta ao vivo. Backtests mantêm o estado da estratégia entre dias, assim como a operação.

Após um período desligado, a coleta ao vivo recupera os intervalos desde o último checkpoint. A aba **Operação** mostra o percentual do intervalo recuperado desde a retomada, o horário já consultado e o horário atual de destino, em São Paulo. Novas entradas aguardam a atualização; a gestão de posições continua. O percentual mede o intervalo consultado, incluindo períodos sem negócios, e não estima o tempo restante.

O backend é único por banco e o CORE é único por conta. Os trabalhos de pesquisa usam fila local limitada; não há Redis, Celery ou serviços distribuídos.

Referências: [MT5 Python](https://www.mql5.com/en/docs/python_metatrader5), [contrato WDO](https://www.b3.com.br/pt_br/produtos-e-servicos/negociacao/moedas/futuro-mini-de-taxa-de-cambio-de-reais-por-dolar-comercial.htm), [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs), [TOON Python](https://github.com/toon-format/toon-python).
