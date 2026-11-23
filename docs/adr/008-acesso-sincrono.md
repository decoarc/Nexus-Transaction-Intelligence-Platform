# ADR-008 — Acesso síncrono ao MySQL (SQLAlchemy + PyMySQL)

**Status:** aceito · **Data:** 2026-11-19

## Contexto
O FastAPI aceita rotas síncronas (`def`, executadas num threadpool) e assíncronas (`async def`, num event loop). Para a API usar o modo assíncrono de ponta a ponta, o acesso ao banco também precisaria ser assíncrono (`asyncmy`/`aiomysql` com o engine assíncrono do SQLAlchemy).

## Decisão
Acesso **síncrono**: rotas `def`, SQLAlchemy Core síncrono e PyMySQL, o mesmo engine usado pelo gerador e pelo loader da Fase 1.

## Motivo
- **O gargalo é o banco, não a espera de I/O.** Uma transferência ocupa uma conexão do início ao `COMMIT` nos dois modelos, e o MySQL comporta algumas centenas de conexões ativas. Com o modelo assíncrono, as requisições esperariam numa fila do pool de conexões em vez de numa fila de threads; o ritmo continuaria ditado pelo banco e pelas travas de linha (`FOR UPDATE`).
- **A conta de concorrência é pequena.** Uma transferência leva poucos milissegundos no banco. Com 1 000 transferências por segundo, ficam cerca de 10 em andamento ao mesmo tempo, o que o threadpool padrão (40 threads por processo) atende com folga. Para escalar, somam-se processos (`uvicorn --workers`) e instâncias.
- **Um único estilo de acesso.** Gerador, loader, invariantes, serviço e API compartilham o mesmo engine e o mesmo código.
- **Testes de concorrência mais fiéis.** Threads reais disputam as mesmas contas, que é exatamente o cenário de produção.

## Quando mudaria
O modelo assíncrono passaria a valer a pena se o caminho da requisição incluísse **esperas longas fora do banco**: uma consulta antifraude externa de centenas de milissegundos dentro da transferência, chamadas paralelas a vários serviços, ou conexões longas (WebSocket, streaming de alertas). Nesses casos, uma thread parada esperando a rede vira gargalo, e um event loop administra milhares dessas esperas. A mudança poderia ficar restrita a essa parte do sistema.

## Consequências
- Rotas nunca usam `async def` com chamadas bloqueantes (bloquearia o event loop inteiro).
- O tamanho do pool de conexões e o número de workers são os parâmetros de capacidade; a vazão foi medida no benchmark 4 ([`bench-concurrency.md`](../results/bench-concurrency.md)). Chamando `post_transfer` direto de N threads, sem HTTP, ela para de crescer a partir de 16 threads: ~229 transferências/s com contas espalhadas e ~147/s com contas quentes, em 1M de transferências, e ~215/s e ~149/s em 10M. A partir daí, mais threads só aumentam a latência, o que é coerente com o banco e as travas ditando o ritmo.
