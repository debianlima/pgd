# U-PGD-18 — reserva federada e fencing (DEV)

**Status:** CANDIDATE / DEV
**Data:** 2026-12-06
**Dependências:** PGA-N01, RHGD-N01.
**Autoridade:** nenhuma. O simulador não cria worker, scheduler ou lease real.

## Contrato

`pgd-federated-reservation/1` declara reserva, lease, fencing e capacidade:

- `reservation_id`, `project_ref`, `resource_ref`, `provider_ref`, `requester`;
- `authorization_ref` obrigatório;
- `status` `RESERVED|RELEASED|EXPIRED|REVOKED`;
- `lease` com `lease_id`, `epoch`, `expires_at`, `revoked_at` opcional;
- `fence` com `token` e `epoch`; token antigo não libera lease novo;
- `capacity` com `units` e `exclusive`;
- `idempotency_key` e `authority_effect=NONE`.

PGD permanece dono de lease/assignment/fencing. RHGD transporta/referencia, não
reserva. Nenhum segundo scheduler é criado.

## Simulador

`tests/verify_u_pgd_18_federated_reservation.py` prova:

1. aquisição válida com autorização;
2. concorrência no mesmo recurso: uma `RESERVED`, outra `CONFLICT`;
3. `idempotency_key` repetida no mesmo recurso/requester: `IDEMPOTENT`; reutilizada
   em outro recurso/requester: `IDEMPOTENCY_MISMATCH`, sem reserva;
4. sem `authorization_ref`: `DENIED_AUTH`;
5. fencing errado: `FENCED`;
6. liberação válida: `RELEASED`;
7. lease expirado sem release: reserva antiga vira `EXPIRED` e nova aquisição incrementa `epoch`;
8. fence antigo não libera lease novo;
9. revogado: `REVOKED` e nova aquisição só com epoch maior;
10. schema rejeita autorização ausente, `authority_effect` ampliado, fence curto e epoch zero.

Execução: `py -3.14 tests/verify_u_pgd_18_federated_reservation.py`.

## Limites

- Não há lease real, scheduler, fila, worker ou provider físico.
- Não há promessa de disponibilidade do fornecedor; o contrato registra a
  autorização e o fencing, não a execução.
- Sem grant, reserva de produção ou alteração de autoridade.

## Rollback

Reverter schema, evidência, verificador e este documento remove a prova DEV;
nenhum lease, runtime, fila ou autoridade é alterado.
