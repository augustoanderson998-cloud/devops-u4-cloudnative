from flask import Flask, jsonify

app = Flask(__name__)

@app.route("/health")
def health():
    return jsonify({"status": "ok", "service": "servico-dados"}), 200

@app.route("/dados")
def dados():
    return jsonify({
        "modulo": "DevOps II - Unidade 4",
        "itens": [
            {"id": 1, "nome": "Kubernetes", "status": "ativo"},
            {"id": 2, "nome": "Docker", "status": "ativo"}
        ]
    }), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001)
