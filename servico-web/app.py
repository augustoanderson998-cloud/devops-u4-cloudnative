import os
import requests
from flask import Flask, jsonify

app = Flask(__name__)
DADOS_URL = os.getenv("DADOS_URL", "http://servico-dados:5001/dados")

@app.route("/health")
def health():
    return jsonify({"status": "ok", "service": "servico-web"}), 200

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
