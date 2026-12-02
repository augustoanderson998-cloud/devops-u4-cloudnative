import os
import time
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

SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "servico-web")
OTLP_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://jaeger:4318/v1/traces")
DADOS_URL = os.getenv("DADOS_URL", "http://servico-dados:5001/dados")

resource = Resource.create({"service.name": SERVICE_NAME})
provider = TracerProvider(resource=resource)
processor = BatchSpanProcessor(OTLPSpanExporter(endpoint=OTLP_ENDPOINT))
provider.add_span_processor(processor)
trace.set_tracer_provider(provider)

app = Flask(__name__)
FlaskInstrumentor().instrument_app(app)
RequestsInstrumentor().instrument()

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

@app.route("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)

@app.route("/health")
def health():
    return jsonify({"status": "ok", "service": SERVICE_NAME}), 200

@app.route("/")
def index():
    try:
        resp = requests.get(DADOS_URL, timeout=5)
        resp.raise_for_status()
        payload = resp.json()
        return jsonify({
            "mensagem": "Resposta formatada pelo servico-web",
            "origem": DADOS_URL,
            "dados_recebidos": payload
        }), 200
    except Exception as e:
        return jsonify({"erro": f"Falha ao consultar servico-dados: {str(e)}"}), 502

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5002)
