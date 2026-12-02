
import os
import time
import json
import uuid
import logging
import threading
from pathlib import Path
from logging.handlers import RotatingFileHandler
from datetime import datetime, timezone

import requests
from flask import Flask, jsonify, request, Response
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.flask import FlaskInstrumentor
from opentelemetry.instrumentation.requests import RequestsInstrumentor


# =====================================================
# CONFIGURACOES
# =====================================================

SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "servico-web")
OTLP_ENDPOINT = os.getenv(
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "http://jaeger:4318/v1/traces"
)

DADOS_URL = os.getenv(
    "CENTRAL_DATA_URL",
    os.getenv("DADOS_URL", "http://servico-dados:5001/dados")
)

EDGE_MODE = os.getenv("EDGE_MODE", "false").lower() == "true"

BUFFER_DIR = Path(os.getenv("BUFFER_DIR", "/var/edge-buffer"))
CACHE_FILE = BUFFER_DIR / "cache.json"
PENDING_FILE = BUFFER_DIR / "pending-events.jsonl"

BUFFER_DIR.mkdir(parents=True, exist_ok=True)


# =====================================================
# LOG ROTATIVO
# =====================================================

logger = logging.getLogger("edge-service")
logger.setLevel(logging.INFO)

if not logger.handlers:
    handler = RotatingFileHandler(
        BUFFER_DIR / "edge-events.log",
        maxBytes=1024 * 1024,
        backupCount=5,
        encoding="utf-8"
    )

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s"
    )

    handler.setFormatter(formatter)
    logger.addHandler(handler)


# Protege a escrita simultanea dos eventos pendentes.
buffer_lock = threading.Lock()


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

FlaskInstrumentor().instrument_app(app)
RequestsInstrumentor().instrument()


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

OFFLINE_EVENTS = Counter(
    "edge_offline_events_total",
    "Quantidade de eventos registrados durante indisponibilidade central",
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
# BUFFER LOCAL
# =====================================================

def save_pending_event(event_type, details=None):
    """
    Registra eventos pendentes para sincronizacao posterior.
    Cada evento recebe um identificador unico.
    """

    event = {
        "id": str(uuid.uuid4()),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service": SERVICE_NAME,
        "event": event_type,
        "details": details or {}
    }

    try:
        with buffer_lock:
            with open(PENDING_FILE, "a", encoding="utf-8") as file:
                file.write(json.dumps(event, ensure_ascii=False) + "\n")

        logger.warning(
            "Evento armazenado no buffer: %s",
            event_type
        )

        return True

    except OSError:
        logger.exception("Falha ao gravar evento no buffer")
        return False


# =====================================================
# CACHE LOCAL
# =====================================================

def save_cache(data):
    """
    Salva a ultima resposta valida do servico central.
    A substituicao atomica reduz o risco de cache incompleto.
    """

    temporary_file = CACHE_FILE.with_suffix(".tmp")

    try:
        cache = {
            "data": data,
            "updated_at": datetime.now(timezone.utc).isoformat()
        }

        temporary_file.write_text(
            json.dumps(cache, ensure_ascii=False),
            encoding="utf-8"
        )

        os.replace(temporary_file, CACHE_FILE)

    except OSError:
        logger.exception("Falha ao atualizar cache local")


def load_cache():
    """
    Recupera a ultima resposta armazenada localmente.
    """

    try:
        if CACHE_FILE.exists():
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))

    except (OSError, json.JSONDecodeError):
        logger.exception("Falha ao recuperar cache local")

    return None


# =====================================================
# ENDPOINTS DE SAUDE
# =====================================================

@app.route("/health")
@app.route("/live")
def health():
    return jsonify({
        "status": "ok",
        "service": SERVICE_NAME,
        "mode": "edge" if EDGE_MODE else "central"
    }), 200


@app.route("/ready")
def readiness():
    """
    Verifica a capacidade local de receber requisicoes.
    Nao depende da conectividade com o ambiente central.
    """

    if not BUFFER_DIR.is_dir() or not os.access(BUFFER_DIR, os.W_OK):
        return jsonify({
            "status": "not_ready",
            "reason": "buffer local indisponivel"
        }), 503

    return jsonify({
        "status": "ready",
        "mode": "edge" if EDGE_MODE else "central"
    }), 200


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
# SINCRONIZACAO COM SERVICO CENTRAL
# =====================================================

def get_central_data():
    """
    Consulta o servico central e atualiza o cache.
    """

    response = requests.get(DADOS_URL, timeout=3)
    response.raise_for_status()

    data = response.json()
    save_cache(data)

    return data


# =====================================================
# ROTA PRINCIPAL
# =====================================================

@app.route("/")
def index():

    try:
        payload = get_central_data()

        return jsonify({
            "mensagem": "Resposta formatada pelo servico-web",
            "origem": DADOS_URL,
            "dados_recebidos": payload,
            "modo": "online"
        }), 200

    except requests.RequestException as error:

        logger.warning(
            "Servico central indisponivel: %s",
            str(error)
        )

        if EDGE_MODE:
            OFFLINE_EVENTS.inc()

            save_pending_event(
                "central_unavailable",
                {
                    "path": request.path,
                    "method": request.method,
                    "error": str(error)
                }
            )

        cached = load_cache()

        if cached:
            return jsonify({
                "mensagem": "Resposta fornecida pelo cache local",
                "modo": "offline",
                "dados_recebidos": cached["data"],
                "cache_atualizado_em": cached["updated_at"]
            }), 200

        return jsonify({
            "mensagem": "Servico operando em modo offline",
            "modo": "offline",
            "aviso": "Ainda nao existe cache de dados centrais.",
            "dados_recebidos": None
        }), 200


    except (ValueError, TypeError) as error:

        logger.exception("Erro ao interpretar resposta central")

        if EDGE_MODE:
            OFFLINE_EVENTS.inc()

            save_pending_event(
                "invalid_central_response",
                {"error": str(error)}
            )

        cached = load_cache()

        if cached:
            return jsonify({
                "mensagem": "Resposta fornecida pelo cache local",
                "modo": "offline",
                "dados_recebidos": cached["data"],
                "cache_atualizado_em": cached["updated_at"]
            }), 200

        return jsonify({
            "mensagem": "Resposta central invalida e cache indisponivel",
            "modo": "offline",
            "dados_recebidos": None
        }), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5002)
