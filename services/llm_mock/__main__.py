"""
A mock LLM service: it stands in for the real LLM service until that exists.

    make llm-mock        (or: python -m services.llm_mock)

It is NOT part of the pipeline and uses no database. It only talks Kafka, like the real service will:

    forever:
        read one request from the request topic
        wait mock_latency_seconds (pretend to think)
        send one answer to the result topic
        commit the request

The answer is made from the request alone, by a fixed rule, so a test always gives the same result:
    the plate        the best OCR reading in the request
    the confidence   0.95 for 4 folders of 5 (they go to trip), 0.50 for every fifth (it goes to manual)
With mock_fail_rate above 0, that share of the answers says ok=false (to test "asked again").

To replace it by the real service: stop this program and start the real one on the same two topics.
"""
import json
import random
import signal
import time

import services.common.django_setup  # noqa: F401  (only for the env files: the Kafka address)

from pipeline import kafka_client as kc
from pipeline.config import load_config

GROUP = "anpr-llm-mock"


def answer(request: dict, fail_rate: float = 0.0, started: float | None = None) -> dict:
    """The answer message for one request message."""
    started = time.monotonic() if started is None else started
    base = {"request_id": request["request_id"], "intake_folder_id": request["intake_folder_id"], "model": "mock"}
    took = lambda: int((time.monotonic() - started) * 1000)          # noqa: E731
    if fail_rate and random.random() < fail_rate:
        return {**base, "ok": False, "plate_number": "", "plate_code": "", "plate_city": "", "confidence": None,
                "duration_ms": took(), "error": "mock: pretending the LLM failed"}
    readings = [r for r in [request.get("ocr") or {}, *(request.get("images") or [])] if r.get("plate_number")]
    best = max(readings, key=lambda r: r.get("confidence") or 0, default={})
    sure = int(request["intake_folder_id"]) % 5 != 0
    return {**base, "ok": True, "plate_number": best.get("plate_number", ""), "plate_code": best.get("plate_code", ""),
            "plate_city": best.get("plate_city", ""), "confidence": (0.95 if sure else 0.50) if best else 0.0,
            "duration_ms": took(), "error": ""}


def main() -> None:
    cfg = load_config()
    k, mock = cfg["kafka"], cfg.get("llm_service", {})
    requests, results = k["topics"]["llm_requests"], k["topics"]["llm_results"]
    latency, fail_rate = float(mock.get("mock_latency_seconds", 0.5)), float(mock.get("mock_fail_rate", 0))
    stopping = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.append(1))

    kc.ensure_topics([requests, results], int(k.get("partitions", 6)))
    consumer, producer = kc.make_consumer(GROUP, [requests]), kc.make_producer()
    print(f"Mock LLM service: reads {requests}, answers on {results}, Kafka at {kc.servers()} "
          f"(latency {latency} s, fail rate {fail_rate}). Ctrl+C stops it.", flush=True)
    answered = 0
    try:
        while not stopping:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                print("Kafka:", msg.error(), flush=True)
                time.sleep(1)
                continue
            started = time.monotonic()
            try:
                request = json.loads(msg.value())
                time.sleep(latency)
                reply = answer(request, fail_rate, started)
            except (ValueError, KeyError, TypeError) as exc:
                print(f"Skipped a request that is not valid ({type(exc).__name__}: {exc})", flush=True)
                consumer.commit(message=msg, asynchronous=False)
                continue
            kc.send(producer, results, key=(msg.key() or b"").decode(errors="replace"), data=reply)
            kc.flush(producer)
            consumer.commit(message=msg, asynchronous=False)         # only after the answer is in Kafka
            answered += 1
            print(f"{answered}: {request.get('folder_id')} -> ok={reply['ok']} plate={reply['plate_number'] or '-'} "
                  f"confidence={reply['confidence']}", flush=True)
    finally:
        consumer.close()
        producer.flush(10)
        print(f"Stopped after {answered} answer(s).", flush=True)


if __name__ == "__main__":
    main()
