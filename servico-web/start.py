"""Inicialização do Flask com o sincronizador edge no mesmo processo."""

import os

import app as web_app
from sync import start_sync_worker


if __name__ == "__main__":
    if web_app.EDGE_MODE:
        sync_url = os.getenv(
            "CENTRAL_SYNC_URL",
            "http://servico-dados.default.svc.cluster.local:5001/sincronizar",
        )
        interval = float(os.getenv("SYNC_INTERVAL_SECONDS", "10"))

        start_sync_worker(
            pending_file=web_app.PENDING_FILE,
            sync_url=sync_url,
            lock=web_app.buffer_lock,
            interval_seconds=interval,
            logger=web_app.logger,
        )

    web_app.app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "5002")),
        use_reloader=False,
    )
