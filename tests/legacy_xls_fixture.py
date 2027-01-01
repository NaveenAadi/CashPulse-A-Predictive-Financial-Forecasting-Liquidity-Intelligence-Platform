"""Generate a synthetic XOR-encrypted BIFF8 XLS for local tests.

Requires xlwt (test-only). No real statement data is used.
"""
import io
import struct

import olefile
import xlwt
from msoffcrypto.method.xor_obfuscation import DocumentXOR


def encrypted_xls(password="legacy-test"):
    workbook = xlwt.Workbook()
    sheet = workbook.add_sheet("Statement")
    for r, row in enumerate([
        ["Date", "Description", "Debit", "Credit", "Balance"],
        ["2026-06-01", "Office rent", 100, 0, 10700],
    ]):
        for c, value in enumerate(row):
            sheet.write(r, c, value)
    container = io.BytesIO()
    workbook.save(container)
    container.seek(0)
    with olefile.OleFileIO(container, write_mode=True) as ole:
        original = ole.openstream("Workbook").read()
        records = []
        pos = 0
        while pos + 4 <= len(original):
            kind, size = struct.unpack_from("<HH", original, pos)
            if kind == 0 and size == 0:
                break
            records.append((kind, bytearray(original[pos + 4:pos + 4 + size])))
            pos += 4 + size
        verifier = 0
        for byte in reversed([len(password)] + list(password.encode("ascii"))):
            verifier = (((verifier << 1) & 0x7fff) | ((verifier >> 14) & 1)) ^ byte
        verifier ^= 0xce4b
        key = DocumentXOR.create_xor_key_method1(password)
        records.insert(1, (0x002f, bytearray(struct.pack("<HHH", 0, key, verifier))))
        for kind, data in records:
            if kind == 0x0085:
                offset = struct.unpack_from("<I", data)[0]
                struct.pack_into("<I", data, 0, offset + 10)
        # Use a complete padding record so BIFF readers can traverse the
        # entire fixed-size OLE stream without encountering a partial header.
        padding = len(original) - sum(4 + len(data) for _, data in records) - 4
        if padding < 0:
            raise ValueError("Fixture workbook has insufficient padding")
        records.append((0, bytearray(padding)))
        plain, stream = [], bytearray()
        for kind, data in records:
            header = struct.pack("<HH", kind, len(data))
            stream.extend(header)
            plain.extend(header)
            if kind == 0x002f:
                stream.extend(data)
                plain.extend(data)
            elif kind in (0x0809, 0x0194, 0x0195, 0x00e1, 0x01a4, 0x0196):
                stream.extend(data)
                plain.extend(data)
            elif kind == 0x0085:
                stream.extend(data[:4] + bytes(len(data) - 4))
                plain.extend([*data[:4]] + [-2] * (len(data) - 4))
            else:
                stream.extend(bytes(len(data)))
                plain.extend([-1] * len(data))
        xor = DocumentXOR.create_xor_array_method1(password)
        pos = 0
        while pos < len(plain):
            if plain[pos] >= 0:
                pos += 1
                continue
            end = pos + 1
            while end < len(plain) and plain[end] < 0:
                end += 1
            index = (pos + end - pos + (4 if plain[pos] == -2 else 0)) % 16
            # The original payload is recovered from the record sequence.
            for i in range(pos, end):
                stream[i] = xor[index]
                index = (index + 1) % 16
            pos = end
        # Populate encrypted payload bytes using the same record boundaries.
        pos = 0
        for kind, data in records:
            start = pos + 4
            for j, byte in enumerate(data):
                if plain[start + j] < 0:
                    rotated = ((byte << 5) | (byte >> 3)) & 255
                    stream[start + j] ^= rotated
            pos = start + len(data)
        if len(stream) > len(original):
            raise ValueError("Fixture workbook has insufficient padding")
        ole.write_stream("Workbook", bytes(stream).ljust(len(original), b"\0"))
    return container.getvalue()
