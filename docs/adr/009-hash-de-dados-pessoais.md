# ADR-009 — Hash de dados pessoais usados como vínculo

**Status:** aceito · **Data:** 2026-11-21

## Contexto
As regras de risco e o grafo ligam clientes que compartilham telefone, e-mail, endereço, IP ou dispositivo (spec §5.4). Para isso, o banco só precisa saber se dois valores são **iguais**. Não precisa saber qual é o valor. Guardar esses dados em claro amplia o estrago de um vazamento do banco, de um backup ou de um dump de benchmark, e não traz ganho para nenhuma consulta do projeto. Ao mesmo tempo, os vínculos dependem de grafias diferentes do mesmo dado (`+55 (21) 9…` e `5521 9…`, `Fulano@X.com` e `fulano@x.com`) caírem no mesmo valor.

## Decisão
- Os identificadores são gravados só como **HMAC-SHA256** (`src/nexus/pii.py`), em `BINARY(32)`: `customer_identifiers.value_hash` e `devices.fingerprint_hash`. Nenhuma tabela guarda o valor em claro.
- **A chave do HMAC é um pepper secreto,** `NEXUS_PII_PEPPER`, lido do ambiente (`Settings.pii_pepper`, `SecretStr` com no mínimo 16 caracteres). Ele nunca vai para o banco nem para o repositório. O `.env.example` traz um valor de exemplo apenas para uso local. Um pepper vazio levanta erro em vez de gerar hashes fracos em silêncio.
- **O tipo entra na mensagem** (`phone:…`, `email:…`, `address:…`, `ip:…`, `device:…`). Assim, o mesmo texto em tipos diferentes gera hashes diferentes, e um vínculo nunca cruza tipos por acidente.
- **Normalização antes do hash,** por tipo:
  - telefone: só os dígitos;
  - e-mail: `strip` e minúsculas;
  - endereço: `casefold`, remoção de acentos (NFKD sem os caracteres combinantes) e espaços colapsados;
  - IP: a forma canônica do `ipaddress` (o que rejeita IPs inválidos);
  - dispositivo: o fingerprint como chega, sem normalização.
- A consulta de vínculo é uma igualdade sobre o hash, apoiada pelo índice `(type, value_hash)` (por exemplo, o self-join da regra `shared_identifier` em `src/nexus/risk/rules/sharing.py`).

## Consequências
- Vazar o banco não revela os dados de vínculo, e os dumps CSV dos benchmarks (`.bench-cache/`) também não os contêm. O escopo do hash é só o dado de vínculo. O nome do cliente (`customers.full_name`) continua em claro, porque não entra em vínculo e é sintético.
- **Trocar o pepper invalida todos os vínculos.** Os hashes antigos e os novos não se casam mais. Para rotacionar o pepper, é preciso recalcular todos os hashes a partir da fonte original, que este sistema não guarda. Na prática, o pepper é fixo durante a vida do dataset. Com o gerador, basta gerar o dataset de novo.
- **A normalização faz parte do contrato.** Mudar uma regra de normalização (por exemplo, passar a tirar o DDI do telefone) quebra os vínculos com os dados já gravados, igual a uma troca de pepper. A normalização atual é deliberadamente simples: `+55 21 9…` e `21 9…` **não** se casam, porque não há inferência de código de país.
- Não dá para mostrar ao analista o telefone ou o e-mail compartilhado, só que existe um compartilhamento. Para o escopo do projeto (spec §13), isso basta.
- A spec (§5.1) fala em "SHA-256 com *pepper*". A implementação é o HMAC-SHA256 com o pepper como chave, que é a forma correta de aplicar um pepper (ver abaixo).

## Alternativas consideradas
- **SHA-256 puro, sem segredo:** o espaço de telefones e de e-mails conhecidos é pequeno. Com um dicionário, quem tem o banco reverte os hashes em minutos. O pepper fora do banco é o que impede esse ataque.
- **SHA-256 de `pepper + valor` (concatenação):** funciona para igualdade, mas é a construção ad hoc que o HMAC existe para substituir. O HMAC é o padrão para hash com chave e está disponível na biblioteca padrão.
- **Salt aleatório por linha (como em senhas) ou hash lento (bcrypt, Argon2):** o salt por linha destrói a igualdade entre linhas, que é exatamente o que o vínculo precisa. Um hash lento encarece cada geração e cada busca sem proteger mais do que o pepper secreto.
- **Criptografia reversível (AES):** permitiria mostrar o valor, mas o vínculo só precisa de igualdade. Exigiria criptografia determinística para o self-join e uma chave que, se vazar, revela tudo. Isso traria gestão de chaves e risco sem necessidade.
- **Tokenização num cofre externo:** é a escolha de um sistema real com requisitos de LGPD. Aqui seria mais um serviço para operar, fora do escopo.
