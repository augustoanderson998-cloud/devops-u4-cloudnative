#!/usr/bin/env python3
"""Reenvia eventos JSONL armazenados no edge para o servico central."""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import requests

REQUIRED_FIELDS = {"id", "timestamp", "service", "event", "details"}
BUFFER_DIR = Path(os.getenv("BUFFER_DIR", "/var/edge-buffer"))
DEFAULT_PENDING_FILE = BUFFER_DIR / "pending-events.jsonl"
DEFAULT_SYNC_URL = os.getenv(
    "CENTRAL_SYNC_URL",
    "http://servico-dados.default.svc.cluster.local:5001/sincronizar",
)


def _guard(lock: Any):
    return lock if lock is not None else nullcontext()


def _read_batch(path: Path, batch_size: int, lock: Any = None) -> list[dict]:
    events: list[dict] = []
    with _guard(lock):
        if not path.exists():
            return events
        with path.open("r", encoding="utf-8") as file:
            for line_number, line in enumerate(file, start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    logging.warning("Linha %s inválida no buffer; preservada.", line_number)
                    continue
                if (
                    isinstance(event, dict)
                    and REQUIRED_FIELDS.issubset(event)
                    and isinstance(event.get("details"), dict)
                ):
                    events.append(event)
                    if len(events) >= batch_size:
                        break
                else:
                    logging.warning("Evento inválido na linha %s; preservado.", line_number)
    return events


def _remove_acknowledged(
    path: Path,
    acknowledged_ids: set[str],
    lock: Any = None,
) -> int:
    """Reescreve o JSONL atomicamente, removendo apenas IDs confirmados."""

    if not acknowledged_ids:
        return 0

    removed = 0
    with _guard(lock):
        if not path.exists():
            return 0

        kept: list[str] = []
        with path.open("r", encoding="utf-8") as file:
            for line in file:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    kept.append(line)
                    continue

                if isinstance(event, dict) and event.get("id") in acknowledged_ids:
                    removed += 1
                else:
                    kept.append(line)

        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text("".join(kept), encoding="utf-8")
        os.replace(temporary, path)

    return removed


def sync_pending_events(
    pending_file: str | Path = DEFAULT_PENDING_FILE,
    sync_url: str = DEFAULT_SYNC_URL,
    lock: Any = None,
    batch_size: int = 100,
    timeout: tuple[float, float] = (3.0, 10.0),
) -> int:
    """Envia um lote. Só apaga eventos confirmados como aceitos ou duplicados."""

    if not 1 <= batch_size <= 100:
        raise ValueError("batch_size deve estar entre 1 e 100.")

    path = Path(pending_file)
    events = _read_batch(path, batch_size=batch_size, lock=lock)
    if not events:
        return 0

    submitted_ids = {event["id"] for event in events}
    response = requests.post(
        sync_url,
        json={"events": events},
        timeout=timeout,
    )
    response.raise_for_status()

    try:
        result = response.json()
    except ValueError as error:
        raise RuntimeError("Resposta JSON inválida do serviço central.") from error

    if not isinstance(result, dict) or result.get("status") != "success":
        raise RuntimeError(f"Resposta inesperada do serviço central: {result!r}")

    accepted = result.get("accepted_ids", [])
    duplicated = result.get("duplicated_ids", [])
    if not isinstance(accepted, list) or not isinstance(duplicated, list):
        raise RuntimeError("A resposta central não contém listas de IDs válidas.")

    # Ignora IDs desconhecidos na resposta e nunca remove eventos não enviados.
    acknowledged = (set(accepted) | set(duplicated)).intersection(submitted_ids)
    removed = _remove_acknowledged(path, acknowledged, lock=lock)

    logging.info(
        "Lote enviado=%s; confirmados=%s; removidos=%s.",
        len(events), len(acknowledged), removed,
    )
    return removed


def start_sync_worker(
    pending_file: str | Path,
    sync_url: str,
    lock: Any,
    interval_seconds: float = 10.0,
    batch_size: int = 100,
    logger: logging.Logger | None = None,
) -> tuple[threading.Thread, threading.Event]:
    """Inicia tentativas periódicas. Erros não removem os dados locais."""

    worker_logger = logger or logging.getLogger("edge-sync")
    stop_event = threading.Event()
    interval = max(float(interval_seconds), 1.0)

    def run() -> None:
        worker_logger.info("Sincronizador edge ativo: %s", sync_url)
        while not stop_event.is_set():
            try:
                total = 0
                while not stop_event.is_set():
                    count = sync_pending_events(
                        pending_file=pending_file,
                        sync_url=sync_url,
                        lock=lock,
                        batch_size=batch_size,
                    )
                    if count == 0:
                        break
                    total += count
                if total:
                    worker_logger.info("Sincronizados %s eventos.", total)
            except requests.RequestException as error:
                worker_logger.warning(
                    "Central indisponível; buffer preservado: %s", error
                )
            except Exception:
                worker_logger.exception(
                    "Falha na sincronização; buffer preservado para nova tentativa."
                )
            stop_event.wait(interval)

    thread = threading.Thread(target=run, name="edge-sync-worker", daemon=True)
    thread.start()
    return thread, stop_event


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pending-file", default=str(DEFAULT_PENDING_FILE))
    parser.add_argument("--sync-url", default=DEFAULT_SYNC_URL)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=10.0)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if args.once:
        count = sync_pending_events(args.pending_file, args.sync_url)
        logging.info("Execução única: %s evento(s) removido(s).", count)
        return

    _, stop_event = start_sync_worker(
        args.pending_file,
        args.sync_url,
        lock=threading.Lock(),
        interval_seconds=args.interval,
    )
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        stop_event.set()


if __name__ == "__main__":
    main()
