import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sync import sync_pending_events


def event(event_id: str) -> dict:
    return {
        "id": event_id,
        "timestamp": "2026-12-01T12:00:00+00:00",
        "service": "servico-web",
        "event": "central_unavailable",
        "details": {"path": "/"},
    }


class SyncPendingEventsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.pending = Path(self.temp_dir.name) / "pending-events.jsonl"
        self.pending.write_text(
            "".join(json.dumps(item) + "\n" for item in [
                event("event-1"), event("event-2"), event("event-3")
            ]),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("sync.requests.post")
    def test_removes_only_confirmed_events(self, post):
        response = Mock()
        response.json.return_value = {
            "status": "success",
            "accepted_ids": ["event-1"],
            "duplicated_ids": [],
        }
        response.raise_for_status.return_value = None
        post.return_value = response

        removed = sync_pending_events(self.pending, "http://central/sincronizar")

        self.assertEqual(removed, 1)
        remaining = [
            json.loads(line)["id"]
            for line in self.pending.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(remaining, ["event-2", "event-3"])

    @patch("sync.requests.post")
    def test_removes_duplicates_confirmed_by_central(self, post):
        response = Mock()
        response.json.return_value = {
            "status": "success",
            "accepted_ids": [],
            "duplicated_ids": ["event-1"],
        }
        response.raise_for_status.return_value = None
        post.return_value = response

        removed = sync_pending_events(self.pending, "http://central/sincronizar")
        self.assertEqual(removed, 1)

    @patch("sync.requests.post")
    def test_keeps_buffer_when_central_fails(self, post):
        post.side_effect = ConnectionError("offline")
        before = self.pending.read_text(encoding="utf-8")

        with self.assertRaises(ConnectionError):
            sync_pending_events(self.pending, "http://central/sincronizar")

        self.assertEqual(self.pending.read_text(encoding="utf-8"), before)

    @patch("sync.requests.post")
    def test_never_removes_unknown_acknowledgement_ids(self, post):
        response = Mock()
        response.json.return_value = {
            "status": "success",
            "accepted_ids": ["event-1", "not-sent"],
            "duplicated_ids": [],
        }
        response.raise_for_status.return_value = None
        post.return_value = response

        removed = sync_pending_events(self.pending, "http://central/sincronizar")
        self.assertEqual(removed, 1)

    def test_respects_api_maximum_of_100_events(self):
        with self.assertRaises(ValueError):
            sync_pending_events(self.pending, "http://central/sincronizar", batch_size=101)


if __name__ == "__main__":
    unittest.main()
