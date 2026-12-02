
import os
import time
import json
import threading
from pathlib import Path

from flask import Flask, jsonify, request, Response
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.flask import FlaskInstrumentor


# =====================================================
# CONFIGURACOES
# =====================================================

SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "servico-dados")

OTLP_ENDPOINT = os.getenv(
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "http://jaeger:4318/v1/traces"
)

SYNC_EVENTS_FILE = Path(
    os.getenv(
        "SYNC_EVENTS_FILE",
        "/tmp/synchronized-events.jsonl"
    )
)

SYNC_EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)

MAX_SYNC_EVENTS = 100

sync_lock = threading.Lock()


# =====================================================
# OPEN TELEMETRY
# =====================================================

resource = Resource.create({"service.name": SERVICE_NAME})

provider = TracerProvider(resource=resource)

processor = BatchSpanProcessor(
    OTLPSpanExporter(endpoint=OTLP_ENDPOINT)
)

provider.add_span_processor(processor)
trace.set_tracer_provider(provider)


# =====================================================
# FLASK
# =====================================================

app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

FlaskInstrumentor().instrument_app(app)


# =====================================================
# PROMETHEUS
# =====================================================

REQUEST_COUNT = Counter(
    "http_requests_total",
    "Total de requisicoes HTTP",
    ["service", "method", "endpoint", "status"],
)

REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "Duracao das requisicoes HTTP em segundos",
    ["service", "endpoint"],
)

SYNC_EVENTS_TOTAL = Counter(
    "edge_sync_events_total",
    "Total de eventos recebidos para sincronizacao",
    ["result"]
)


@app.before_request
def start_timer():
    request._start_time = time.time()


@app.after_request
def record_metrics(response):

    if request.path != "/metrics" and hasattr(request, "_start_time"):

        elapsed = time.time() - request._start_time

        endpoint = request.url_rule.rule if request.url_rule else request.path

        REQUEST_COUNT.labels(
            service=SERVICE_NAME,
            method=request.method,
            endpoint=endpoint,
            status=str(response.status_code),
        ).inc()

        REQUEST_LATENCY.labels(
            service=SERVICE_NAME,
            endpoint=endpoint,
        ).observe(elapsed)

    return response


# =====================================================
# METRICAS
# =====================================================

@app.route("/metrics")
def metrics():

    return Response(
        generate_latest(),
        mimetype=CONTENT_TYPE_LATEST
    )


# =====================================================
# SAUDE
# =====================================================

@app.route("/health")
def health():

    return jsonify({
        "status": "ok",
        "service": SERVICE_NAME
    }), 200


# =====================================================
# DADOS ORIGINAIS
# =====================================================

@app.route("/dados")
def dados():

    return jsonify({
        "modulo": "DevOps II - Unidade 4",
        "itens": [
            {
                "id": 1,
                "nome": "Kubernetes",
                "status": "ativo"
            },
            {
                "id": 2,
                "nome": "Docker",
                "status": "ativo"
            }
        ]
    }), 200


# =====================================================
# CONSULTA DE EVENTOS SINCRONIZADOS
# =====================================================

def get_received_ids():

    received_ids = set()

    if not SYNC_EVENTS_FILE.exists():
        return received_ids

    with open(SYNC_EVENTS_FILE, "r", encoding="utf-8") as file:

        for line in file:

            try:
                event = json.loads(line)
                received_ids.add(event["id"])

            except (json.JSONDecodeError, KeyError):
                continue

    return received_ids


# =====================================================
# SINCRONIZACAO EDGE -> CENTRAL
# =====================================================

@app.route("/sincronizar", methods=["POST"])
def sincronizar():

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({
            "erro": "Corpo JSON invalido"
        }), 400

    events = payload.get("events")

    if not isinstance(events, list) or not events:
        return jsonify({
            "erro": "Informe uma lista nao vazia de eventos"
        }), 400

    if len(events) > MAX_SYNC_EVENTS:
        return jsonify({
            "erro": f"Limite de {MAX_SYNC_EVENTS} eventos por envio"
        }), 400

    required_fields = [
        "id",
        "timestamp",
        "service",
        "event",
        "details"
    ]

    for event in events:

        if not isinstance(event, dict):
            return jsonify({
                "erro": "Evento invalido"
            }), 400

        if any(field not in event for field in required_fields):
            return jsonify({
                "erro": "Evento com campos obrigatorios ausentes"
            }), 400

        if not all(
            isinstance(event[field], str) and event[field].strip()
            for field in ["id", "timestamp", "service", "event"]
        ):
            return jsonify({
                "erro": "Campos de identificacao devem ser textos nao vazios"
            }), 400

        if not isinstance(event["details"], dict):
            return jsonify({
                "erro": "O campo details deve ser um objeto JSON"
            }), 400

    accepted = []
    duplicated = []

    try:

        with sync_lock:

            received_ids = get_received_ids()

            with open(
                SYNC_EVENTS_FILE,
                "a",
                encoding="utf-8"
            ) as file:

                for event in events:

                    event_id = event["id"]

                    if event_id in received_ids:

                        duplicated.append(event_id)

                        continue

                    file.write(
                        json.dumps(event, ensure_ascii=False) + "\n"
                    )

                    file.flush()

                    received_ids.add(event_id)

                    accepted.append(event_id)

        SYNC_EVENTS_TOTAL.labels(result="accepted").inc(len(accepted))
        SYNC_EVENTS_TOTAL.labels(result="duplicated").inc(len(duplicated))

        return jsonify({
            "status": "success",
            "mensagem": "Sincronizacao processada",
            "recebidos": len(accepted),
            "duplicados": len(duplicated),
            "accepted_ids": accepted,
            "duplicated_ids": duplicated
        }), 200

    except OSError:

        app.logger.exception("Falha ao armazenar eventos sincronizados")

        return jsonify({
            "status": "error",
            "mensagem": "Falha ao armazenar eventos"
        }), 500


if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=5001
    )
