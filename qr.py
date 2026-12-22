"""Minimal QR encoder (byte mode, error correction level M, versions 1-10). No dependencies."""

from __future__ import annotations

from functools import lru_cache

# version: (ec codewords per block, [(blocks, data codewords per block), ...])
_BLOCKS = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)]),
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}

_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x = (_x << 1) ^ (0x11D if _x & 0x80 else 0)
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _ec(data: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, g in enumerate(gen):
            nxt[j] ^= g
            nxt[j + 1] ^= _mul(g, _EXP[i])
        gen = nxt
    rem = list(data) + [0] * n
    for i in range(len(data)):
        lead = rem[i]
        if lead:
            for j, g in enumerate(gen):
                rem[i + j] ^= _mul(g, lead)
    return rem[len(data):]


def _codewords(data: bytes, version: int) -> list[int]:
    ec_len, groups = _BLOCKS[version]
    capacity = sum(n * size for n, size in groups)
    count_bits = 8 if version < 10 else 16
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range(count_bits - 1, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    words += [pad[i % 2] for i in range(capacity - len(words))]
    blocks, pos = [], 0
    for n, size in groups:
        for _ in range(n):
            blocks.append(words[pos:pos + size])
            pos += size
    ecs = [_ec(b, ec_len) for b in blocks]
    out = [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)]
    return out + [e[i] for i in range(ec_len) for e in ecs]


def _bch(value: int, poly: int, shift: int) -> int:
    rem = value << shift
    for i in range(rem.bit_length() - 1, shift - 1, -1):
        if rem >> i & 1:
            rem ^= poly << (i - shift)
    return value << shift | rem


_MASKS = [
    lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: r * c % 2 + r * c % 3 == 0,
    lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0,
]


def _penalty(m: list[list[int]]) -> int:
    n, score = len(m), 0
    for grid in (m, [list(col) for col in zip(*m)]):
        for row in grid:
            run = 1
            for i in range(1, n + 1):
                if i < n and row[i] == row[i - 1]:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run = 1
            line = "".join(map(str, row))
            for pattern in ("10111010000", "00001011101"):
                at = line.find(pattern)
                while at != -1:
                    score += 40
                    at = line.find(pattern, at + 1)
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    dark = sum(map(sum, m)) * 100 // (n * n)
    return score + abs(dark - 50) // 5 * 10


@lru_cache(maxsize=16)
def matrix(text: str) -> list[list[int]]:
    """Return the QR module matrix (1 = dark), without quiet zone."""
    data = text.encode("utf-8")
    version = next((v for v, (_, groups) in _BLOCKS.items()
                    if len(data) * 8 + 4 + (8 if v < 10 else 16) <= sum(n * s for n, s in groups) * 8), None)
    if version is None:
        raise ValueError("text too long for a QR code")
    n = 17 + 4 * version
    grid: list[list[int | None]] = [[None] * n for _ in range(n)]

    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                if 0 <= r0 + r < n and 0 <= c0 + c < n:
                    ring = max(abs(r - 3), abs(c - 3))
                    grid[r0 + r][c0 + c] = int(ring != 2 and ring <= 3)
    for i in range(8, n - 8):
        grid[6][i] = grid[i][6] = int(i % 2 == 0)
    centers = _ALIGN[version]
    for r0 in centers:
        for c0 in centers:
            if (r0, c0) in ((6, 6), (6, n - 7), (n - 7, 6)):
                continue
            for r in range(-2, 3):
                for c in range(-2, 3):
                    grid[r0 + r][c0 + c] = int(max(abs(r), abs(c)) != 1)
    grid[n - 8][8] = 1
    fmt_a = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8), (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    fmt_b = [(n - 1 - i, 8) for i in range(7)] + [(8, n - 8 + i) for i in range(8)]
    for r, c in fmt_a + fmt_b:
        grid[r][c] = 0
    if version >= 7:
        info = _bch(version, 0x1F25, 12)
        for i in range(18):
            bit = info >> i & 1
            grid[i // 3][n - 11 + i % 3] = grid[n - 11 + i % 3][i // 3] = bit

    bits = [(w >> i) & 1 for w in _codewords(data, version) for i in range(7, -1, -1)]
    cells, col, up = [], n - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        for r in (range(n - 1, -1, -1) if up else range(n)):
            for c in (col, col - 1):
                if grid[r][c] is None:
                    cells.append((r, c))
        up = not up
        col -= 2

    best, best_score = None, None
    for k, rule in enumerate(_MASKS):
        m = [[v or 0 for v in row] for row in grid]
        for i, (r, c) in enumerate(cells):
            m[r][c] = (bits[i] if i < len(bits) else 0) ^ int(rule(r, c))
        fmt = _bch(0b00 << 3 | k, 0x537, 10) ^ 0x5412  # 00 = level M
        for i in range(15):
            bit = fmt >> (14 - i) & 1
            for r, c in (fmt_a[i], fmt_b[i]):
                m[r][c] = bit
        score = _penalty(m)
        if best_score is None or score < best_score:
            best, best_score = m, score
    return best  # type: ignore[return-value]
