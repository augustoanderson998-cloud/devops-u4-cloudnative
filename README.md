# DevOps II – Unidade 4 | Cloud-Native

Projeto acadêmico com dois microsserviços Flask, containers Docker, Kubernetes, CI/CD, observabilidade e simulação de execução edge.

## Arquitetura

- **servico-dados** (namespace `default`): API central em `/dados`, `/sincronizar` e `/metrics`.
- **servico-web** (namespace `edge`): fachada HTTP em `/`, cache local, buffer JSONL e execução offline.
- **Kubernetes Services**: comunicação interna via `ClusterIP`.
- **OpenTelemetry sidecar**: cada microsserviço envia spans por OTLP HTTP ao Collector sidecar, que encaminha para Jaeger.
- **Prometheus**: descobre Pods pelas annotations `prometheus.io/*` e coleta também métricas do node-exporter.
- **Jaeger v2**: recebe traces OTLP e disponibiliza a interface de consulta.
- **Edge**: um PVC preserva cache, log rotativo e eventos pendentes do `servico-web`.

## Passo 1 — Docker, Kubernetes e CI/CD

### Secrets do GitHub

No repositório, configure em **Settings → Secrets and variables → Actions**:

| Secret | Conteúdo |
|---|---|
| `DOCKERHUB_USERNAME` | Usuário do Docker Hub que possui os repositórios `servico-dados` e `servico-web` |
| `DOCKERHUB_TOKEN` | Access Token do Docker Hub com permissão de leitura/escrita |

O deploy utiliza um runner self-hosted Windows instalado na máquina que executa o Minikube. Por isso, o workflow utiliza o contexto Kubernetes local `devops-u4`; não é necessário cadastrar `KUBE_CONFIG` como Secret. Mantenha o runner conectado e o Minikube iniciado durante a execução do deploy.

O workflow executa os testes e builds de validação em runner hospedado pelo GitHub. O job de publicação e deploy usa o runner self-hosted Windows. Na branch `main`, esse job é executado após push. Para validar a implantação antes do merge, ele também pode ser iniciado manualmente na branch `feat/edge-sync-observability`, pela opção **Actions → Deploy Microsservicos Cloud-Native → Run workflow**.

O workflow constrói imagens com a tag do commit e também atualiza `latest`, aplica os manifestos e aguarda os rollouts. O usuário/namespace Docker Hub informado no secret é utilizado também nos manifestos Kubernetes; não há um nome de imagem fixado no YAML.

**Atenção:** o runner self-hosted executa código do repositório com acesso ao ambiente local. Mantenha-o associado apenas a repositórios e branches confiáveis e não execute workflows de contribuições não confiáveis nesse runner.

## Passo 2 — Prometheus, OpenTelemetry e Jaeger

A infraestrutura é declarada em `k8s/observability.yaml`. Ela instala:

- Prometheus 3.16.0 com RBAC para descoberta de Pods em todos os namespaces;
- Jaeger 2.23.0 em modo all-in-one, com armazenamento em memória para a demonstração;
- node-exporter 1.13.1 em DaemonSet, para métricas de CPU e sistema dos nós;
- dois sidecars OpenTelemetry Collector (um por microsserviço), definidos nos manifestos de cada serviço.

As versões foram verificadas nas páginas oficiais de download/release em 1º de dezembro de 2026. Jaeger v2 substitui a linha v1, que chegou ao fim de vida em 31 de dezembro de 2025.

### Acessar as interfaces

Execute cada comando em um terminal separado, pois o `port-forward` permanece em execução enquanto a interface estiver sendo usada:

```bash
kubectl port-forward -n observability svc/prometheus 9090:9090
```

```bash
kubectl port-forward -n observability svc/jaeger 16686:16686
```

- Prometheus: http://localhost:9090
- Jaeger: http://localhost:16686

Consultas PromQL úteis:

```promql
# Requisições HTTP por serviço
sum by (service) (http_requests_total)

# Taxa de requisições por segundo
sum by (service) (rate(http_requests_total[5m]))

# Latência média aproximada por endpoint
sum by (service, endpoint) (rate(http_request_duration_seconds_sum[5m]))
/
sum by (service, endpoint) (rate(http_request_duration_seconds_count[5m]))

# Uso de CPU do nó (fração não ociosa)
1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m]))
```

Para gerar traces entre os dois microsserviços, faça requisições ao serviço web enquanto o cluster está conectado:

```bash
kubectl port-forward -n edge svc/servico-web 5002:5002
curl http://localhost:5002/
```

No Jaeger, selecione o serviço `servico-web`. A requisição de saída instrumentada pelo OpenTelemetry Requests propaga o contexto até `servico-dados`, permitindo observar os dois serviços no mesmo trace. Selecione o trace e verifique os spans dos dois serviços e suas durações.

## Passo 3 — Simulação de edge/offline

O serviço web roda no namespace `edge`, separado do serviço central no namespace `default`. O PVC `servico-web-edge-buffer` monta `/var/edge-buffer`, onde ficam:

- `cache.json`: última resposta válida do serviço central;
- `pending-events.jsonl`: eventos que aguardam sincronização;
- `edge-events.log`: log rotativo local.

As sondas verificam apenas o processo e o armazenamento local: `/live` e `/ready`. A indisponibilidade da rede central não deve reiniciar o serviço nem torná-lo não pronto.

### Simular desconexão

```bash
# Ativa política que bloqueia o acesso do Pod edge ao serviço central.
# DNS e envio de traces ao Jaeger continuam permitidos.
kubectl apply -f k8s/edge-network-isolation.yaml

kubectl port-forward -n edge svc/servico-web 5002:5002
curl http://localhost:5002/

# Ver os eventos ainda pendentes no PVC
kubectl exec -n edge deploy/servico-web -c servico-web -- \
  cat /var/edge-buffer/pending-events.jsonl

# Ver as sondas e o estado do pod
kubectl describe pod -n edge -l app=servico-web
kubectl get pods -n edge -w
```

A rota `/` deve responder em modo `offline`, servindo o cache, se houver, ou uma resposta offline explícita. A falha central registra um evento no buffer local.

### Restaurar conexão e verificar sincronização

```bash
# Remove a política de isolamento e restaura a conectividade.
kubectl delete -f k8s/edge-network-isolation.yaml

# O worker tenta sincronizar automaticamente a cada 10 segundos.
kubectl logs -n edge deploy/servico-web -c servico-web -f

# O serviço central armazena os eventos recebidos em seu arquivo JSONL.
kubectl exec -n default deploy/servico-dados -c servico-dados -- \
  cat /var/lib/synchronized-events/events.jsonl
```

O script `servico-web/sync.py` envia lotes de até 100 eventos para `POST /sincronizar`. O buffer só remove IDs confirmados em `accepted_ids` ou `duplicated_ids`; erros de rede, respostas inválidas ou IDs não confirmados mantêm os registros para uma tentativa posterior. O endpoint central deduplica pelo ID.

Para executar uma tentativa pontual dentro do contêiner web:

```bash
kubectl exec -n edge deploy/servico-web -c servico-web -- \
  python /app/sync.py --once
```

### Testes unitários do sincronizador

Na pasta `servico-web`:

```bash
python -m pip install -r requirements.txt
python -m unittest -v test_sync.py
```

Os testes verificam remoção apenas de eventos confirmados, aceitação de IDs duplicados, preservação do buffer em falhas de rede, rejeição de IDs desconhecidos e limite de 100 eventos por lote.

## Evidências para o relatório acadêmico

Registre capturas de tela ou logs com data/hora e contexto:

1. **CI/CD**: execução verde do workflow; etapas de build/push e `kubectl rollout status`.
2. **Kubernetes**: `kubectl get pods -A -o wide`, Services `ClusterIP`, PVC `Bound` e probes sem falhas.
3. **Prometheus**: página Targets com os Pods `servico-web`, `servico-dados` e node-exporter como UP; consultas de requisições, latência e CPU.
4. **Jaeger**: trace selecionado contendo spans de `servico-web` e `servico-dados`.
5. **Edge offline**: NetworkPolicy aplicada, resposta JSON com `"modo": "offline"` e evento presente no JSONL local.
6. **Reconexão**: política removida, log do worker informando sincronização e evento visível no arquivo central.

## Limitações e observações

- O Jaeger desta atividade usa armazenamento em memória; traces são perdidos quando o Pod reinicia. É apropriado para demonstração, não para produção.
- O node-exporter observa CPU e métricas do nó Kubernetes. Para CPU por contêiner, pode-se adicionar coleta do cAdvisor/kubelet.
- O PVC depende de uma StorageClass/provisionador disponível no cluster.
- NetworkPolicies dependem de um plugin CNI que implemente políticas de rede (por exemplo, Calico ou Cilium). Em clusters sem suporte a NetworkPolicy, a simulação offline poderá ser feita apontando temporariamente `DADOS_URL` e `CENTRAL_SYNC_URL` para um endereço indisponível, sem remover a necessidade de registrar evidências.
