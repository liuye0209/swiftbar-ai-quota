"""Offline tests for protobuf wire decoding and Antigravity SQLite token scanning."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
import unittest

from ai_quota.collectors.antigravity_tokens import collect_antigravity_daily_tokens
from ai_quota.config import load_config
from ai_quota.protobuf_wire import decode_pb_fields, pb_bytes, pb_nested, pb_num, pb_text, pb_timestamp_ms


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        chunk = value & 0x7F
        value >>= 7
        if value:
            out.append(chunk | 0x80)
        else:
            out.append(chunk)
            break
    return bytes(out)


def _pb_varint_field(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def _pb_bytes_field(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


class ProtobufWireTests(unittest.TestCase):
    def test_decode_nested_and_timestamp(self) -> None:
        ts_blob = _pb_varint_field(1, 1733500000) + _pb_varint_field(2, 500_000_000)
        usage_blob = (
            _pb_varint_field(2, 1200)
            + _pb_varint_field(3, 300)
            + _pb_varint_field(5, 4500)
            + _pb_bytes_field(11, b"req-abc-123")
        )
        root_blob = _pb_bytes_field(8, ts_blob) + _pb_bytes_field(9, usage_blob)

        decoded = decode_pb_fields(root_blob)
        self.assertEqual(pb_timestamp_ms(pb_nested(decoded, 8)), 1733500000500)
        usage = pb_nested(decoded, 9)
        self.assertEqual(pb_num(usage, 2), 1200)
        self.assertEqual(pb_num(usage, 3), 300)
        self.assertEqual(pb_num(usage, 5), 4500)
        self.assertEqual(pb_text(usage, 11), "req-abc-123")
        self.assertIsNotNone(pb_bytes(decoded, 9))

    def test_truncated_buffer_does_not_raise(self) -> None:
        bad = b"\x08\xff\xff\xff"
        self.assertEqual(decode_pb_fields(bad), {})

    def test_sqlite_dedup_and_hashed_scan_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, "fake_user_home")
            conv_a = os.path.join(fake_home, ".gemini", "antigravity", "conversations")
            conv_b = os.path.join(fake_home, ".gemini", "antigravity-backup", "conversations")
            os.makedirs(conv_a)
            os.makedirs(conv_b)

            # Build a step blob with timestamp & usage + identity key
            ts_blob = _pb_varint_field(1, 1733500000)
            usage_blob = (
                _pb_varint_field(2, 1000)   # uncached input
                + _pb_varint_field(3, 250)  # output
                + _pb_varint_field(5, 4000) # cache_read
                + _pb_varint_field(9, 100)  # reasoning
                + _pb_bytes_field(11, b"same-request-id")
            )
            step_blob = _pb_bytes_field(8, ts_blob) + _pb_bytes_field(9, usage_blob)

            for conv_dir in (conv_a, conv_b):
                db_path = os.path.join(conv_dir, "conv-secret-uuid-1234.db")
                conn = sqlite3.connect(db_path)
                try:
                    conn.execute("CREATE TABLE steps (idx INTEGER, metadata BLOB)")
                    conn.execute("INSERT INTO steps (idx, metadata) VALUES (1, ?)", (step_blob,))
                    conn.commit()
                finally:
                    conn.close()

            cfg = load_config({"HOME": fake_home})
            daily = collect_antigravity_daily_tokens(cfg)

            # Identical request across primary & backup roots must be deduplicated to 1 request
            self.assertEqual(len(daily), 1)
            bucket = next(iter(daily.values()))
            self.assertEqual(bucket["input"], 1000)
            self.assertEqual(bucket["output"], 250)
            self.assertEqual(bucket["cache_read"], 4000)
            self.assertEqual(bucket["reasoning"], 100)
            self.assertEqual(bucket["total"], 5250)
            self.assertEqual(bucket["requests"], 1)

            # Verify scan cache uses SHA-256 keys (no plaintext home path or UUID) and mode 0600
            self.assertTrue(os.path.isfile(cfg.scan_cache_path))
            file_mode = stat.S_IMODE(os.stat(cfg.scan_cache_path).st_mode)
            self.assertEqual(file_mode, 0o600)
            with open(cfg.scan_cache_path, "r", encoding="utf-8") as fh:
                raw_cache = fh.read()
                cache_obj = json.loads(raw_cache)
            self.assertEqual(cache_obj["version"], 2)
            self.assertNotIn("fake_user_home", raw_cache)
            self.assertNotIn("conv-secret-uuid-1234", raw_cache)
            self.assertTrue(all(k.startswith("sha256:") for k in cache_obj["dbs"].keys()))


if __name__ == "__main__":
    unittest.main()
