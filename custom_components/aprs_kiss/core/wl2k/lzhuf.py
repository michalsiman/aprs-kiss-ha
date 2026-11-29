"""LZHUF compression as Winlink's B2F protocol uses it.

LZHUF (Haruhiko Okumura, Haruyasu Yoshizaki, 1988): an LZSS dictionary of 2048 bytes with matches of 3–60
bytes, coded with an adaptive Huffman tree. B2F puts a CRC-16 (XMODEM) of the rest in front:

  crc16 (2 B, little endian) · uncompressed length (4 B, little endian) · LZHUF bit stream

The bit stream has to match the other implementations bit for bit (Winlink Express, RMS, Pat), so this
follows the classic lzhuf.c step by step.
"""

from __future__ import annotations

import binascii
import struct

N = 2048  # dictionary size
F = 60  # longest match
THRESHOLD = 2  # a match shorter than this + 1 is sent as plain bytes
NIL = N  # "no node" in the search tree
N_CHAR = 256 - THRESHOLD + F  # symbols: 256 bytes and the match lengths
T = N_CHAR * 2 - 1  # size of the Huffman tree
R = T - 1  # its root
MAX_FREQ = 0x8000  # the tree is rebuilt when the root's count reaches this

# the upper 6 bits of a match position, Huffman coded with these fixed codes
P_LEN = bytes([3] * 1 + [4] * 3 + [5] * 8 + [6] * 12 + [7] * 24 + [8] * 16)
P_CODE = bytes([
    0x00, 0x20, 0x30, 0x40, 0x50, 0x58, 0x60, 0x68, 0x70, 0x78, 0x80, 0x88, 0x90, 0x94, 0x98, 0x9C,
    0xA0, 0xA4, 0xA8, 0xAC, 0xB0, 0xB4, 0xB8, 0xBC, 0xC0, 0xC2, 0xC4, 0xC6, 0xC8, 0xCA, 0xCC, 0xCE,
    0xD0, 0xD2, 0xD4, 0xD6, 0xD8, 0xDA, 0xDC, 0xDE, 0xE0, 0xE2, 0xE4, 0xE6, 0xE8, 0xEA, 0xEC, 0xEE,
    0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8, 0xF9, 0xFA, 0xFB, 0xFC, 0xFD, 0xFE, 0xFF])


def _decode_tables() -> tuple[list[int], list[int]]:
    """The decoder's view of P_CODE/P_LEN: for every leading byte, the position's upper bits and code length."""
    d_code, d_len = [0] * 256, [0] * 256
    for upper in range(64):
        length, code = P_LEN[upper], P_CODE[upper]
        span = 1 << (8 - length)
        for b in range(code, code + span):
            d_code[b], d_len[b] = upper, length
    return d_code, d_len


D_CODE, D_LEN = _decode_tables()


class ChecksumError(ValueError):
    pass


class _Huffman:
    """The adaptive Huffman tree shared by the encoder and the decoder."""

    def __init__(self) -> None:
        self.freq = [0] * (T + 1)
        self.prnt = [0] * (T + N_CHAR)
        self.son = [0] * T
        for i in range(N_CHAR):
            self.freq[i] = 1
            self.son[i] = i + T
            self.prnt[i + T] = i
        i, j = 0, N_CHAR
        while j <= R:
            self.freq[j] = self.freq[i] + self.freq[i + 1]
            self.son[j] = i
            self.prnt[i] = self.prnt[i + 1] = j
            i += 2
            j += 1
        self.freq[T] = 0xFFFF
        self.prnt[R] = 0

    def _reconst(self) -> None:
        freq, son, prnt = self.freq, self.son, self.prnt
        j = 0
        for i in range(T):  # the leaves to the front, their counts halved
            if son[i] >= T:
                freq[j] = (freq[i] + 1) // 2
                son[j] = son[i]
                j += 1
        i, j = 0, N_CHAR
        while j < T:  # connect them again, keeping the counts sorted
            f = freq[i] + freq[i + 1]
            freq[j] = f
            k = j - 1
            while f < freq[k]:
                k -= 1
            k += 1
            freq[k + 1:j + 1] = freq[k:j]
            freq[k] = f
            son[k + 1:j + 1] = son[k:j]
            son[k] = i
            i += 2
            j += 1
        for i in range(T):
            k = son[i]
            prnt[k] = i
            if k < T:
                prnt[k + 1] = i

    def update(self, c: int) -> None:
        freq, son, prnt = self.freq, self.son, self.prnt
        if freq[R] == MAX_FREQ:
            self._reconst()
        c = prnt[c + T]
        while True:
            freq[c] += 1
            k = freq[c]
            l = c + 1
            if k > freq[l]:  # out of order: swap with the last node of a lower count
                while k > freq[l + 1]:
                    l += 1
                freq[c] = freq[l]
                freq[l] = k
                i = son[c]
                prnt[i] = l
                if i < T:
                    prnt[i + 1] = l
                j = son[l]
                son[l] = i
                prnt[j] = c
                if j < T:
                    prnt[j + 1] = c
                son[c] = j
                c = l
            c = prnt[c]
            if c == 0:
                break


def crc16(data: bytes) -> int:
    """CRC-16/XMODEM, as Winlink uses it."""
    return binascii.crc_hqx(data, 0)


def compress(data: bytes) -> bytes:
    """B2F compression: CRC, length and the LZHUF stream."""
    body = _encode(data)
    head = struct.pack("<i", len(data))
    return struct.pack("<H", crc16(head + body)) + head + body


def decompress(blob: bytes) -> bytes:
    """The inverse of compress(); raises ChecksumError when the CRC or the length does not match."""
    if len(blob) < 6:
        raise ChecksumError("too short")
    (crc,) = struct.unpack_from("<H", blob, 0)
    if crc16(blob[2:]) != crc:
        raise ChecksumError("bad CRC")
    (size,) = struct.unpack_from("<i", blob, 2)
    out = _decode(blob[6:], size)
    if len(out) != size:
        raise ChecksumError("length mismatch")
    return out


def _encode(data: bytes) -> bytes:
    huff = _Huffman()
    prnt, update = huff.prnt, huff.update
    out = bytearray()
    putbuf = 0
    putlen = 0

    def put_code(length: int, code: int) -> None:
        nonlocal putbuf, putlen
        putbuf |= code >> putlen
        putlen += length
        if putlen >= 8:
            out.append((putbuf >> 8) & 0xFF)
            putlen -= 8
            if putlen >= 8:
                out.append(putbuf & 0xFF)
                putlen -= 8
                putbuf = (code << (length - putlen)) & 0xFFFF
            else:
                putbuf = (putbuf << 8) & 0xFFFF

    def encode_char(c: int) -> None:
        code = 0
        bits = 0
        k = prnt[c + T]
        while True:  # walk to the root, collecting the bits from the bottom
            code >>= 1
            if k & 1:
                code += 0x8000
            bits += 1
            k = prnt[k]
            if k == R:
                break
        put_code(bits, code)
        update(c)

    def encode_position(c: int) -> None:
        upper = c >> 6
        put_code(P_LEN[upper], P_CODE[upper] << 8)
        put_code(6, (c & 0x3F) << 10)

    # the LZSS search: binary trees over the dictionary, as in lzhuf.c
    text = bytearray(b" " * (N + F - 1))
    dad = [NIL] * (N + 1)
    lson = [NIL] * (N + 1)
    rson = [NIL] * (N + 257)
    match = [0, 0]  # length, position

    def insert_node(r: int) -> None:
        cmp = 1
        p = N + 1 + text[r]
        rson[r] = lson[r] = NIL
        match[0] = 0
        while True:
            if cmp >= 0:
                if rson[p] != NIL:
                    p = rson[p]
                else:
                    rson[p] = r
                    dad[r] = p
                    return
            else:
                if lson[p] != NIL:
                    p = lson[p]
                else:
                    lson[p] = r
                    dad[r] = p
                    return
            i = 1
            while i < F:
                cmp = text[r + i] - text[p + i]
                if cmp != 0:
                    break
                i += 1
            if i > THRESHOLD:
                if i > match[0]:
                    match[1] = ((r - p) & (N - 1)) - 1
                    match[0] = i
                    if i >= F:
                        break
                if i == match[0]:
                    c = ((r - p) & (N - 1)) - 1
                    if c < match[1]:
                        match[1] = c
        dad[r] = dad[p]
        lson[r] = lson[p]
        rson[r] = rson[p]
        dad[lson[p]] = r
        dad[rson[p]] = r
        if rson[dad[p]] == p:
            rson[dad[p]] = r
        else:
            lson[dad[p]] = r
        dad[p] = NIL

    def delete_node(p: int) -> None:
        if dad[p] == NIL:
            return
        if rson[p] == NIL:
            q = lson[p]
        elif lson[p] == NIL:
            q = rson[p]
        else:
            q = lson[p]
            if rson[q] != NIL:
                while rson[q] != NIL:
                    q = rson[q]
                rson[dad[q]] = lson[q]
                dad[lson[q]] = dad[q]
                lson[q] = lson[p]
                dad[lson[p]] = q
            rson[q] = rson[p]
            dad[rson[p]] = q
        dad[q] = dad[p]
        if rson[dad[p]] == p:
            rson[dad[p]] = q
        else:
            lson[dad[p]] = q
        dad[p] = NIL

    if not data:
        return bytes(out)
    pos = 0
    s = 0
    r = N - F
    length = 0
    while length < F and pos < len(data):
        text[r + length] = data[pos]
        pos += 1
        length += 1
    for i in range(1, F + 1):
        insert_node(r - i)
    insert_node(r)
    while True:
        if match[0] > length:
            match[0] = length
        if match[0] <= THRESHOLD:
            match[0] = 1
            encode_char(text[r])
        else:
            encode_char(255 - THRESHOLD + match[0])
            encode_position(match[1])
        last = match[0]
        i = 0
        while i < last and pos < len(data):
            c = data[pos]
            pos += 1
            delete_node(s)
            text[s] = c
            if s < F - 1:
                text[s + N] = c
            s = (s + 1) & (N - 1)
            r = (r + 1) & (N - 1)
            insert_node(r)
            i += 1
        while i < last:
            i += 1
            delete_node(s)
            s = (s + 1) & (N - 1)
            r = (r + 1) & (N - 1)
            length -= 1
            if length:
                insert_node(r)
        if length <= 0:
            break
    if putlen:
        out.append((putbuf >> 8) & 0xFF)
    return bytes(out)


def _decode(stream: bytes, size: int) -> bytes:
    huff = _Huffman()
    son, update = huff.son, huff.update
    out = bytearray()
    text = bytearray(b" " * (N + F - 1))
    r = N - F
    pos = 0  # bit position in the stream
    nbits = len(stream) * 8

    def get_bits(n: int) -> int:
        nonlocal pos
        if pos + n > nbits:
            raise ChecksumError("unexpected end of data")
        v = 0
        for _ in range(n):
            v = (v << 1) | ((stream[pos >> 3] >> (7 - (pos & 7))) & 1)
            pos += 1
        return v

    while len(out) < size:
        c = son[R]
        while c < T:
            c = son[c + get_bits(1)]
        c -= T
        update(c)
        if c < 256:
            out.append(c)
            text[r] = c
            r = (r + 1) & (N - 1)
            continue
        i = get_bits(8)
        upper = D_CODE[i] << 6
        j = D_LEN[i] - 2
        while j > 0:
            i = (i << 1) + get_bits(1)
            j -= 1
        position = upper | (i & 0x3F)
        start = (r - position - 1) & (N - 1)
        for k in range(c - 255 + THRESHOLD):
            b = text[(start + k) & (N - 1)]
            out.append(b)
            text[r] = b
            r = (r + 1) & (N - 1)
    return bytes(out[:size])
