"""Read the string constants of a Java class file from its constant pool; no bytecode is read."""

import struct

_MAGIC = b"\xca\xfe\xba\xbe"
_UTF8, _STRING, _LONG, _DOUBLE = 1, 8, 5, 6
# Payload size of every other constant pool tag (JVMS 4.4).
_FIXED_SIZES = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4, 12: 4, 15: 3, 16: 2, 17: 4, 18: 4, 19: 2, 20: 2}


def _decode_modified_utf8(raw: bytes) -> str:
    text = raw.replace(b"\xc0\x80", b"\x00").decode("utf-8", "surrogatepass")
    return text.encode("utf-16", "surrogatepass").decode("utf-16")


def read_class_strings(data: bytes) -> list[str]:
    """The `CONSTANT_String` values of a class file in constant pool order, without repeats.

    Raises ValueError for data that is not a class file or whose constant pool is malformed.
    """
    if data[:4] != _MAGIC:
        raise ValueError("not a class file")
    try:
        (count,) = struct.unpack_from(">H", data, 8)
        utf8: dict[int, str] = {}
        strings: list[int] = []
        offset, index = 10, 1
        while index < count:
            tag = data[offset]
            offset += 1
            if tag == _UTF8:
                (length,) = struct.unpack_from(">H", data, offset)
                raw = data[offset + 2 : offset + 2 + length]
                if len(raw) != length:
                    raise IndexError
                utf8[index] = _decode_modified_utf8(raw)
                offset += 2 + length
            elif tag in _FIXED_SIZES:
                if tag == _STRING:
                    strings.append(struct.unpack_from(">H", data, offset)[0])
                offset += _FIXED_SIZES[tag]
            else:
                raise ValueError(f"unknown constant pool tag {tag} at entry {index}")
            # Long and Double constants take two pool entries.
            index += 2 if tag in (_LONG, _DOUBLE) else 1
        if offset > len(data):
            raise IndexError
    except (IndexError, struct.error):
        raise ValueError("truncated class file") from None
    except UnicodeDecodeError as exc:
        raise ValueError(f"invalid string constant in class file: {exc}") from None
    try:
        return list(dict.fromkeys(utf8[ref] for ref in strings))
    except KeyError as exc:
        raise ValueError(f"string constant refers to missing entry {exc.args[0]}") from None
