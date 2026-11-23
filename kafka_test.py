"""Send one test message to a Kafka topic.

Install:  pip install kafka-python
Run:      python send_message.py              -> sends to anpr.folders
          python send_message.py anpr.ocr     -> sends to another topic
"""
import json
import sys

from kafka import KafkaProducer

BOOTSTRAP_SERVER = "10.10.134.59:9092"
DEFAULT_TOPIC = "anpr.folders"

# Change this to whatever your bot expects to read.
PAYLOAD = {
    "folder_path": "/data/parking/test_folder_001",
    "source": "manual-test",
}

topic = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TOPIC

# The producer turns the Python dict into JSON bytes before sending.
producer = KafkaProducer(
    bootstrap_servers=BOOTSTRAP_SERVER,
    value_serializer=lambda value: json.dumps(value).encode("utf-8"),
)

try:
    # send() is async; .get() waits for the broker to confirm (or raises an error).
    result = producer.send(topic, value=PAYLOAD).get(timeout=10)
    print(f"Sent to {result.topic} | partition {result.partition} | offset {result.offset}")
    print(f"Message: {PAYLOAD}")
finally:
    producer.flush()
    producer.close()