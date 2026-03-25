# cakto-mini-split-engine

Mini Split Engine + Ledger + Outbox — Teste Prático Backend Sênior (Cakto).

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

## Endpoints

### POST /api/v1/payments

Header obrigatório: `Idempotency-Key: <uuid>`

```json
{
  "amount": "297.00",
  "currency": "BRL",
  "payment_method": "card",
  "installments": 3,
  "splits": [
    { "recipient_id": "producer_1", "role": "producer", "percent": 70 },
    { "recipient_id": "affiliate_9", "role": "affiliate", "percent": 30 }
  ]
}
```

### POST /api/v1/checkout/quote

Mesma request — apenas retorna os valores calculados, sem persistir.

## Documentação interativa (Swagger)

Com o servidor rodando (`python manage.py runserver`), acesse:

| Interface | URL |
|-----------|-----|
| Swagger UI | http://127.0.0.1:8000/api/docs/ |
| ReDoc | http://127.0.0.1:8000/api/redoc/ |
| OpenAPI JSON/YAML | http://127.0.0.1:8000/api/schema/ |

### Como testar via Swagger UI

1. Acesse http://127.0.0.1:8000/api/docs/
2. Clique no endpoint desejado (`POST /api/v1/payments` ou `POST /api/v1/checkout/quote`).
3. Clique em **Try it out**.

#### Testando `POST /api/v1/payments`

4. No campo **Idempotency-Key** (parâmetro de header), informe um UUID único, por exemplo:
   ```
   550e8400-e29b-41d4-a716-446655440000
   ```
5. No corpo da requisição, use um dos exemplos pré-carregados (dropdown **Examples**) ou edite livremente:
   ```json
   {
     "amount": "297.00",
     "currency": "BRL",
     "payment_method": "card",
     "installments": 3,
     "splits": [
       { "recipient_id": "producer_1", "role": "producer", "percent": 70 },
       { "recipient_id": "affiliate_9", "role": "affiliate", "percent": 30 }
     ]
   }
   ```
6. Clique em **Execute**. A resposta `201 Created` retorna o breakdown completo:
   - `gross_amount`, `platform_fee_amount`, `net_amount`
   - `receivables` com o valor de cada recebedor
   - `outbox_event` com `status: "pending"`

7. Execute novamente **com a mesma `Idempotency-Key` e mesmo payload** → resposta `200 OK` (sem duplicar registros).
8. Execute com a **mesma key e payload diferente** (ex.: troque o `amount`) → resposta `409 Conflict`.

#### Testando `POST /api/v1/checkout/quote`

4. Não requer header `Idempotency-Key`.
5. Informe o body normalmente e clique em **Execute**.
6. A resposta retorna os valores calculados — nenhum dado é persistido no banco.

---

## Rodando os testes

```bash
python manage.py test app.tests --verbosity=2
```

## Decisões técnicas

### 1. Precisão e arredondamento

Todos os valores monetários são representados com `Decimal` (módulo `decimal` do Python). Nenhum float é usado internamente nos cálculos — a conversão para `float` ocorre somente na serialização da resposta JSON.

O arredondamento usa `ROUND_HALF_UP` com duas casas decimais (`Decimal("0.01")`), que é o padrão mais intuitivo para contextos financeiros (ex.: R$ 2,675 → R$ 2,68).

### 2. Regra de centavos no split

A distribuição de recebíveis percorre os N-1 primeiros recebedores calculando cada parcela com `ROUND_HALF_UP`. O último recebedor recebe o restante exato (`net_amount - soma_anterior`). Isso garante que:

- `sum(receivables) == net_amount` **sempre**, sem divergência de centavo.
- A estratégia é "o último absorve o ajuste", que é simples, auditável e determinística. O "erro" máximo é de ±1 centavo sobre a parcela proporcional do último recebedor, o que é aceitável para splits de 2–5 recebedores.

Alternativa considerada: "largest remainder method" — distribui os centavos residuais por ordem decrescente de parte fracionária. Mais justo para splits com muitos recebedores, mas adiciona complexidade desnecessária para o escopo de 1–5 recebedores deste teste.

### 3. Estratégia de idempotência

- O header `Idempotency-Key` é obrigatório no endpoint `/payments`.
- O hash SHA-256 do payload bruto é armazenado em `Payment.payload_hash`.
- Na chegada de uma nova request:
  - **Mesma key + mesmo payload**: retorna `200 OK` com o resultado original (sem criar registros).
  - **Mesma key + payload diferente**: retorna `409 Conflict`.
  - **Key nova**: processa normalmente e retorna `201 Created`.
- A coluna `idempotency_key` tem `unique=True` no banco, então mesmo em cenários de race condition (duas requests simultâneas com a mesma key), somente uma inserção será aceita — a segunda cai no `except IntegrityError` e faz lookup seguro.

### 4. Métricas que colocaria em produção (lista curta)

- `payments.created.count` — total de pagamentos capturados (contador)
- `payments.fee_amount` — distribuição de valores de taxa (histograma)
- `outbox_events.pending.gauge` — quantidade de eventos ainda não publicados (gauge — alerta se crescer indefinidamente)
- `payments.idempotency_conflict.count` — conflitos de idempotência (contador — detecta clientes com bug de retry)
- `payments.p99_latency_ms` — latência p99 do endpoint `/payments` (histograma)

### 5. Se tivesse mais tempo, o que faria a seguir

- **Worker de outbox**: um processo/celery task que lê `OutboxEvent.status = "pending"` e publica em um broker (Kafka, SQS, RabbitMQ), atualizando `status = "published"` e `published_at`.
- **Autenticação**: JWT ou API key para proteger os endpoints.
- **Paginação e listagem**: `GET /api/v1/payments/{id}` e listagem com filtros.
- **Larger remainder method**: para splits com percentuais irregulares e muitos recebedores.
- **Suporte a outras moedas**: USD, EUR — com tabelas de taxas por moeda.
- **Rate limiting e throttling** por `Idempotency-Key` / IP.
- **Observabilidade**: integração com OpenTelemetry (traces + métricas).

## Como usei IA

Usei IA (Verdent/Claude) para:
- Scaffoldar a estrutura do projeto Django a partir da especificação do PDF.
- Rascunhar os modelos, serializers, views e serviço de cálculo.
- Gerar os testes automatizados cobrindo os cenários obrigatórios (PIX zero fee, CARD 3x 70/30, arredondamento, idempotência same/diff payload).
- Revisar edge cases nas regras de arredondamento e idempotência.

Toda lógica de negócio foi revisada manualmente para garantir corretude financeira.

## Link do PR

https://github.com/willebabi/cakto-mini-split-engine/pull/1
