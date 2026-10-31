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

1. Entre na **conta demo dedicada** no MT5. Habilite negociação algorítmica e negociação pela API Python nas opções do terminal.
2. Abra **Operação → Conectar MT5**. A conexão não envia ordens.
3. Em **Configurações**, a conta é preenchida automaticamente pelo MT5. Busque e selecione o contrato WDO da corretora, revise os limites e salve para confirmar as configurações.
4. Os feriados nacionais são coletados automaticamente da [Brasil API](https://brasilapi.com.br/docs#tag/Feriados-Nacionais) ao salvar as configurações e iniciar a operação. Revise os horários das sessões especiais da B3, informe até quando o calendário foi revisado e confirme. O sistema não negocia além dessa validade. Fechamentos já cadastrados são preservados; a API de feriados nacionais não substitui o calendário específico da B3.
5. Para pesquisar, escolha contrato/período na tela **Backtest** e use **Coletar histórico**. A coleta é assíncrona; o Histórico registra a conclusão ou falha.
6. Execute o backtest das seis estratégias iniciais. Elas são cadastradas aprovadas, mas os parâmetros são hipóteses de demonstração, sem rentabilidade presumida.
7. Use **Iniciar** quando desejar habilitar entradas. O SWITCH analisa no início diário e depois nas horas cheias; sem escolha válida, permanece sem entradas.

Ao buscar contratos no MT5, a tela Backtest oferece os contratos vigentes e futuros e os vencidos no ano atual disponíveis no terminal. O seletor de operação mantém apenas contratos ainda não vencidos. O histórico disponível depende da corretora. Contratos vencidos podem ser coletados se o terminal ainda os fornecer. Cada vencimento tem dados e metadados próprios; símbolos contínuos sem vencimento não são aceitos.

Os backtests coletam também os feriados dos anos do período solicitado. A consulta à Brasil API exige internet; se falhar ou retornar dados inválidos, as configurações não são salvas, a operação não é iniciada e o backtest registra a falha, conforme a ação solicitada.

## Fluxo do EXPERT

O EXPERT roda semanalmente após sexta-feira às 17h e recupera uma execução perdida na próxima sessão da aplicação. Também pode ser acionado pela tela.

1. Gera código Python e o salva no **mesmo cadastro de estratégias**, com status **pendente**.
2. Você seleciona a proposta e usa **Rodar backtest normal**.
3. O mesmo motor, ambiente Python e contrato de sinais usados pelas estratégias vigentes executam a proposta.
4. Você volta à tela **EXPERT**, consulta o resultado e aprova ou rejeita.
5. Somente versões aprovadas e habilitadas são oferecidas ao SWITCH.

Salvar a proposta não executa código nem inicia backtest. Aprovação exige um backtest concluído da mesma versão/hash, sem requisito automático de rentabilidade. Alterar código ou parâmetros cria outra versão pendente; não sobrescreve a anterior. O risco diário acumula por família da estratégia, inclusive entre versões.

**Código executa localmente, com as permissões do usuário, já no backtest.** Os processos de trabalho evitam bloquear a interface/CORE e têm timeout de resposta, mas não são sandbox nem impedem acesso ao computador. Não instale dependências sugeridas pelo modelo automaticamente.

### Seis estratégias iniciais

Cada cadastro contém seu próprio `on_bar` e o código completo dos indicadores, incluídos no hash da versão.

| Estratégia | Candle | Regra de entrada | Stop / alvo |
|---|---|---|---|
| Conservadora — tendência | M5 | Fechamento cruza a EMA20 a favor da relação EMA20/EMA50 | 1,5 ATR14 / 2R |
| Moderada — reversão | M5 | Fechamento retorna para dentro das bandas de Bollinger (20 períodos, 2 desvios), com ADX14 < 20 | 1,5 ATR14 / 1,5R |
| Moderada — rompimento | M5 | Fechamento supera a máxima ou mínima dos 20 candles anteriores, com ADX14 ≥ 20 | 1,5 ATR14 / 2R |
| Agressiva — abertura | M1 | Fechamento rompe a faixa completa de 09:00 a 09:14; uma entrada executada por direção/dia | 1 ATR14 / 2R |
| Agressiva — cruzamento | M1 | EMA9 cruza EMA21 e o fechamento confirma o lado da EMA50 | 1 ATR14 / 1,5R |
| Muito agressiva — rompimento | M1 | Fechamento supera a máxima ou mínima dos 10 candles anteriores, sem filtro ADX | 1 ATR14 / 1,5R |

As regras são simétricas para compra/venda. As estratégias aguardam 60 candles de aquecimento, exceto a de abertura,
que exige os 15 candles M1 consecutivos da faixa do próprio dia e calcula o ATR apenas com candles desse dia.
R representa a distância do stop. Stops e alvos são ajustados aos limites do contrato pelo CORE.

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
- Entradas: 09:15–16:45; zeragem: 17:00, horário de São Paulo, limitada pela sessão cadastrada.
- SWITCH apenas indica. Com posição, pendência ou envio incerto, o CORE recusa e registra; não reaplica a indicação depois.
- Patrimônio inicial diário (`E0`) vem de `equity` no MT5, antes das primeiras operações. É persistido e não muda ao reiniciar.
- Perda diária global padrão: 5% de `E0`, considerando patrimônio atual e resultado em aberto. A interface permite reduzir esse percentual, sem ultrapassar 5%.
- Cada estratégia tem risco por entrada, perda diária e máximo de contratos; o global sempre prevalece.
- Limite global: cancela ordens do robô, tenta zerar posições do robô e bloqueia o dia. Limite individual bloqueia a família da estratégia.
- Depósitos, saques, alterações externas e posições inesperadas pausam entradas para reconciliação. Não use operações manuais ou outros robôs nesta conta.
- Reiniciar ou editar limites não remove bloqueio diário. Ampliações exigem pausa e ausência de exposição.
- O dimensionamento usa tick size/value e volume do contrato fornecidos pelo MT5. Orçamento inferior a um contrato resulta em nenhuma ordem.

O patrimônio MT5 é utilizado como recebido. Débitos já efetivados pela corretora continuam refletidos nele; o projeto não calcula ou desconta custos por conta própria.

**Pausar entradas** mantém a gestão de posições. **Zerar e pausar** solicita encerramento. **Desligar motor** exige ausência de exposição. Fechar a interface mantém o backend ativo. Não encerre o backend/Windows com posição aberta; stops no servidor dependem do suporte e disponibilidade da corretora.

Em falha de banco, novas entradas param. Encerramentos emergenciais usam um diário durável em `.local/emergency.jsonl`. Ordens incertas ficam bloqueadas até encontrar evidência no histórico do MT5; não há reenvio automático às cegas nem botão para apagar esse bloqueio. Guarde esse diário junto com o banco.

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

O backend é único por banco e o CORE é único por conta. Os trabalhos de pesquisa usam fila local limitada; não há Redis, Celery ou serviços distribuídos.

Referências: [MT5 Python](https://www.mql5.com/en/docs/python_metatrader5), [contrato WDO](https://www.b3.com.br/pt_br/produtos-e-servicos/negociacao/moedas/futuro-mini-de-taxa-de-cambio-de-reais-por-dolar-comercial.htm), [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs), [TOON Python](https://github.com/toon-format/toon-python).
