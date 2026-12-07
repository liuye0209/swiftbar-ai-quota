"""Pure-Python Protobuf wire-format decoder for Antigravity SQLite telemetry."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def decode_pb_fields(data: bytes) -> Dict[int, List[Any]]:
    """Decode raw protobuf wire bytes into {field_num: [values...]}."""
    result: Dict[int, List[Any]] = {}
    if not data:
        return result
    n = len(data)
    offset = 0

    def read_varint() -> int:
        nonlocal offset
        value = 0
        shift = 0
        while shift < 70:
            if offset >= n:
                raise ValueError("Truncated protobuf varint")
            byte = data[offset]
            offset += 1
            value |= (byte & 0x7F) << shift
            if byte < 0x80:
                return value
            shift += 7
        raise ValueError("Malformed protobuf varint")

    while offset < n:
        try:
            tag = read_varint()
        except ValueError:
            break
        field_num = tag >> 3
        wire = tag & 7
        if field_num == 0:
            break
        if wire == 0:
            try:
                val = read_varint()
            except ValueError:
                break
            result.setdefault(field_num, []).append(val)
        elif wire in (1, 2, 5):
            if wire == 2:
                try:
                    length = read_varint()
                except ValueError:
                    break
            elif wire == 1:
                length = 8
            else:
                length = 4
            if length < 0 or length > n - offset:
                break
            chunk = data[offset:offset + length]
            offset += length
            if wire == 2:
                result.setdefault(field_num, []).append(chunk)
        else:
            break
    return result


def pb_num(fields: Dict[int, List[Any]], key: int) -> int:
    vals = fields.get(key)
    if not vals:
        return 0
    v = vals[0]
    return int(v) if isinstance(v, int) else 0


def pb_bytes(fields: Dict[int, List[Any]], key: int) -> Optional[bytes]:
    vals = fields.get(key)
    if not vals:
        return None
    v = vals[0]
    return bytes(v) if isinstance(v, (bytes, bytearray, memoryview)) else None


def pb_nested(fields: Dict[int, List[Any]], key: int) -> Dict[int, List[Any]]:
    b = pb_bytes(fields, key)
    if not b:
        return {}
    try:
        return decode_pb_fields(b)
    except Exception:
        return {}


def pb_text(fields: Dict[int, List[Any]], key: int) -> str:
    b = pb_bytes(fields, key)
    if not b:
        return ""
    try:
        return b.decode("utf-8").strip()
    except UnicodeDecodeError:
        return ""


def pb_timestamp_ms(fields: Dict[int, List[Any]]) -> Optional[int]:
    seconds = pb_num(fields, 1)
    if seconds <= 0:
        return None
    nanos = pb_num(fields, 2)
    return seconds * 1000 + (nanos // 1_000_000)
