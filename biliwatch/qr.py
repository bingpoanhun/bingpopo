"""纯标准库 QR 码生成器（byte 模式 · 纠错 M · 版本 1-40 自动选版）。

供 ``bili-watch login`` 在终端渲染登录二维码，以及把二维码写成 PNG 备选。
算法依据 ISO/IEC 18004。

对外接口::

    make_matrix(data) -> list[list[bool]]      # 不含静区的 bool 矩阵
    write_png(matrix, path, scale=8, border=4)
    qr_png(data, path, scale=8, border=4)      # 一步到位
    render_terminal(matrix, border=2) -> list[str]  # 终端半块字符渲染
"""
import struct
import zlib

# ================= GF(256) =================
EXP = [0] * 512
LOG = [0] * 256
_x = 1
for _i in range(255):
    EXP[_i] = _x
    LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]


def _gmul(a, b):
    if a == 0 or b == 0:
        return 0
    return EXP[LOG[a] + LOG[b]]


def _rs_ec(data, ec_len):
    """Reed-Solomon 纠错码字计算（返回 ec_len 个纠错字节）。"""
    gen = [1]
    for i in range(ec_len):
        gen = _poly_mul(gen, [1, EXP[i]])
    res = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = res[i]
        if coef:
            for j in range(1, len(gen)):
                res[i + j] ^= _gmul(gen[j], coef)
    return res[len(data):]


def _poly_mul(a, b):
    """多项式乘法（系数高次在前）。"""
    r = [0] * (len(a) + len(b) - 1)
    for j, av in enumerate(a):
        if av == 0:
            continue
        for k, bv in enumerate(b):
            if bv:
                r[j + k] ^= _gmul(av, bv)
    return r


# ============ 纠错块表（M 级，v1-v40） ============
# 每版本：((块数, 总码字, 数据码字), ...)
_RS_M = [
    ((1, 26, 16),),
    ((1, 44, 28),),
    ((1, 70, 44),),
    ((2, 50, 32),),
    ((2, 67, 43),),
    ((4, 43, 27),),
    ((4, 49, 31),),
    ((2, 60, 38), (2, 61, 39)),
    ((3, 58, 36), (2, 59, 37)),
    ((4, 69, 43), (1, 70, 44)),
    ((1, 80, 50), (4, 81, 51)),
    ((6, 58, 36), (2, 59, 37)),
    ((8, 59, 37), (1, 60, 38)),
    ((4, 64, 40), (5, 65, 41)),
    ((5, 65, 41), (5, 66, 42)),
    ((7, 73, 45), (3, 74, 46)),
    ((10, 74, 46), (1, 75, 47)),
    ((9, 69, 43), (4, 70, 44)),
    ((3, 70, 44), (11, 71, 45)),
    ((3, 67, 41), (13, 68, 42)),
    ((17, 68, 42),),
    ((17, 74, 46),),
    ((4, 75, 47), (14, 76, 48)),
    ((6, 73, 45), (14, 74, 46)),
    ((8, 75, 47), (13, 76, 48)),
    ((19, 74, 46), (4, 75, 47)),
    ((22, 73, 45), (3, 74, 46)),
    ((3, 73, 45), (23, 74, 46)),
    ((21, 73, 45), (7, 74, 46)),
    ((19, 75, 47), (10, 76, 48)),
    ((2, 74, 46), (29, 75, 47)),
    ((10, 74, 46), (23, 75, 47)),
    ((14, 74, 46), (21, 75, 47)),
    ((14, 74, 46), (23, 75, 47)),
    ((12, 75, 47), (26, 76, 48)),
    ((6, 75, 47), (34, 76, 48)),
    ((29, 74, 46), (14, 75, 47)),
    ((13, 74, 46), (32, 76, 48)),
    ((40, 75, 47), (7, 76, 48)),
    ((18, 75, 47), (31, 76, 48)),
]

# ============ 对齐图案位置（v1-v40） ============
_ALIGN_POS = [
    [],
    [6, 18], [6, 22], [6, 26], [6, 30], [6, 34],
    [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
    [6, 30, 54], [6, 32, 58], [6, 34, 62], [6, 26, 46, 66],
    [6, 26, 48, 70], [6, 26, 50, 74], [6, 30, 54, 78],
    [6, 30, 56, 82], [6, 30, 58, 86], [6, 34, 62, 90],
    [6, 28, 50, 72, 94], [6, 26, 50, 74, 98], [6, 30, 54, 78, 102],
    [6, 28, 54, 80, 106], [6, 32, 58, 84, 110], [6, 30, 58, 86, 114],
    [6, 34, 62, 90, 118], [6, 26, 50, 74, 98, 122], [6, 30, 54, 78, 102, 126],
    [6, 26, 52, 78, 104, 130], [6, 30, 56, 82, 108, 134],
    [6, 34, 60, 86, 112, 138], [6, 30, 58, 86, 114, 142],
    [6, 34, 62, 90, 118, 146], [6, 30, 54, 78, 102, 126, 150],
    [6, 24, 50, 76, 102, 128, 154], [6, 28, 54, 80, 106, 132, 158],
    [6, 32, 58, 84, 110, 136, 162], [6, 26, 54, 82, 110, 138, 166],
    [6, 30, 58, 86, 114, 142, 170],
]

# ============ 容量 ============


def _data_cw_total(version):
    return sum(cnt * d for (cnt, _tot, d) in _RS_M[version - 1])


def byte_capacity(version):
    """给定版本在 byte 模式下可容纳的最大字节数（纠错 M）。"""
    bits = _data_cw_total(version) * 8
    len_bits = 8 if version < 10 else 16
    return (bits - 4 - len_bits) // 8


# ============ 数据码字 ============


def _build_data_codewords(data, version):
    total_bits = _data_cw_total(version) * 8
    len_bits = 8 if version < 10 else 16
    bits = []

    def put(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    put(0b0100, 4)              # byte 模式
    put(len(data), len_bits)    # 长度
    for b in data:
        put(b, 8)
    for _ in range(min(4, total_bits - len(bits))):
        bits.append(0)          # 终止符
    while len(bits) % 8:
        bits.append(0)          # 补齐字节
    pad = (0xEC, 0x11)
    i = 0
    while len(bits) < total_bits:
        put(pad[i % 2], 8)
        i += 1
    cw = []
    for i in range(0, len(bits), 8):
        b = 0
        for j in range(8):
            b = (b << 1) | bits[i + j]
        cw.append(b)
    return cw


def _final_codewords(data, version):
    cw = _build_data_codewords(data, version)
    blocks = []
    off = 0
    for (cnt, tot, dc) in _RS_M[version - 1]:
        ec = tot - dc
        for _ in range(cnt):
            blocks.append((cw[off:off + dc], ec))
            off += dc
    ecs = [_rs_ec(b, ec) for b, ec in blocks]
    out = []
    maxd = max(len(b) for b, _ in blocks)
    for i in range(maxd):
        for (b, _) in blocks:
            if i < len(b):
                out.append(b[i])
    maxe = max(ec for _, ec in blocks)
    for i in range(maxe):
        for (_, ec), e in zip(blocks, ecs):
            if i < ec:
                out.append(e[i])
    return out


# ============ 矩阵 ============

_G15 = 0b10100110111
_G15_MASK = 0b101010000010010
_G18 = 0b1111100100101


def _bch15(data):
    d = data << 10
    while d.bit_length() - 11 >= 0:
        d ^= _G15 << (d.bit_length() - 11)
    return ((data << 10) | d) ^ _G15_MASK


def _bch18(version):
    d = version << 12
    while d.bit_length() - 13 >= 0:
        d ^= _G18 << (d.bit_length() - 13)
    return (version << 12) | d


def _mask_fn(m, r, c):
    if m == 0:
        return (r + c) % 2 == 0
    if m == 1:
        return r % 2 == 0
    if m == 2:
        return c % 3 == 0
    if m == 3:
        return (r + c) % 3 == 0
    if m == 4:
        return (r // 2 + c // 3) % 2 == 0
    if m == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if m == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _render(version, codewords, mask, test=False):
    size = version * 4 + 17
    mat = [[None] * size for _ in range(size)]

    # 1) 定位图案 + 分隔符
    for (br, bc) in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = br + r, bc + c
                if not (0 <= rr < size and 0 <= cc < size):
                    continue
                if (0 <= r <= 6 and c in (0, 6)) or (0 <= c <= 6 and r in (0, 6)) \
                        or (2 <= r <= 4 and 2 <= c <= 4):
                    mat[rr][cc] = True
                else:
                    mat[rr][cc] = False

    # 2) 对齐图案
    pos = _ALIGN_POS[version - 1]
    for r0 in pos:
        for c0 in pos:
            if mat[r0][c0] is not None:
                continue
            for r in range(-2, 3):
                for c in range(-2, 3):
                    if r in (-2, 2) or c in (-2, 2) or (r == 0 and c == 0):
                        mat[r0 + r][c0 + c] = True
                    else:
                        mat[r0 + r][c0 + c] = False

    # 3) 时序图案
    for r in range(8, size - 8):
        if mat[r][6] is None:
            mat[r][6] = r % 2 == 0
    for c in range(8, size - 8):
        if mat[6][c] is None:
            mat[6][c] = c % 2 == 0

    # 4) 格式信息（M 级指示符 = 0）
    bits = _bch15((0 << 3) | mask)
    for i in range(15):
        v = (not test) and ((bits >> i) & 1) == 1
        if i < 6:
            mat[i][8] = v
        elif i < 8:
            mat[i + 1][8] = v
        else:
            mat[size - 15 + i][8] = v
    for i in range(15):
        v = (not test) and ((bits >> i) & 1) == 1
        if i < 8:
            mat[8][size - i - 1] = v
        elif i < 9:
            mat[8][15 - i] = v
        else:
            mat[8][14 - i] = v
    mat[size - 8][8] = not test

    # 5) 版本信息（v>=7）
    if version >= 7:
        vbits = _bch18(version)
        for i in range(18):
            v = (not test) and ((vbits >> i) & 1) == 1
            mat[i // 3][i % 3 + size - 11] = v
            mat[i % 3 + size - 11][i // 3] = v

    # 6) 数据映射（zigzag，从右下向上）
    inc = -1
    row = size - 1
    bit_index = 7
    byte_index = 0
    data_len = len(codewords)
    for col in range(size - 1, 0, -2):
        if col <= 6:
            col -= 1
        col_range = (col, col - 1)
        while True:
            for c in col_range:
                if mat[row][c] is None:
                    dark = False
                    if byte_index < data_len:
                        dark = ((codewords[byte_index] >> bit_index) & 1) == 1
                    if _mask_fn(mask, row, c):
                        dark = not dark
                    mat[row][c] = dark
                    bit_index -= 1
                    if bit_index == -1:
                        byte_index += 1
                        bit_index = 7
            row += inc
            if row < 0 or row >= size:
                row -= inc
                inc = -inc
                break
    return mat


def _lost_point(mat):
    n = len(mat)
    lost = 0
    # L1: 行/列连续同色段
    for line in range(n):
        for is_row in (True, False):
            seq = mat[line] if is_row else [mat[r][line] for r in range(n)]
            prev = seq[0]
            run = 1
            for v in seq[1:]:
                if v == prev:
                    run += 1
                else:
                    if run >= 5:
                        lost += run - 2
                    prev = v
                    run = 1
            if run >= 5:
                lost += run - 2
    # L2: 2x2 同色块
    for r in range(n - 1):
        for c in range(n - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] and v == mat[r + 1][c] and v == mat[r + 1][c + 1]:
                lost += 3
    # L3: 1:1:3:1:1 模式（前后 4 静默）
    pat1 = [True, False, True, True, True, False, True, False, False, False, False]
    pat2 = [False, False, False, False, True, False, True, True, True, False, True]
    for line in range(n):
        for is_row in (True, False):
            seq = mat[line] if is_row else [mat[r][line] for r in range(n)]
            for i in range(n - 10):
                w = seq[i:i + 11]
                if w == pat1 or w == pat2:
                    lost += 40
    # L4: 深色比例
    dark = sum(1 for r in range(n) for c in range(n) if mat[r][c])
    percent = float(dark) / (n * n)
    lost += int(abs(percent * 100 - 50) / 5) * 10
    return lost


def make_matrix(data):
    """生成 QR 矩阵（不含静区）。data: str 按 UTF-8 编码。"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    data = bytes(data)
    version = None
    for v in range(1, 41):
        if byte_capacity(v) >= len(data):
            version = v
            break
    if version is None:
        raise ValueError("数据过长（超过 QR v40-M 容量 %d 字节）" % byte_capacity(40))
    codewords = _final_codewords(data, version)
    # 选最优 mask
    best_mask = 0
    best_lost = None
    for m in range(8):
        test_mat = _render(version, codewords, m, test=True)
        lp = _lost_point(test_mat)
        if best_lost is None or lp < best_lost:
            best_lost = lp
            best_mask = m
    return _render(version, codewords, best_mask, test=False)


# ============ 输出 ============


def write_png(matrix, path, scale=8, border=4):
    """把 bool 矩阵写成灰度 PNG（0=黑模块，255=白底）。"""
    n = len(matrix)
    dim = (n + border * 2) * scale
    raw = bytearray()
    for y in range(dim):
        raw.append(0)  # filter: None
        my = y // scale - border
        for x in range(dim):
            mx = x // scale - border
            dark = 0 <= mx < n and 0 <= my < n and matrix[my][mx]
            raw.append(0 if dark else 255)
    comp = zlib.compress(bytes(raw), 9)

    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", dim, dim, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", comp)
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return path


def qr_png(data, path, scale=8, border=4):
    """一步：数据 -> PNG 文件。"""
    return write_png(make_matrix(data), path, scale=scale, border=border)


def render_terminal(matrix, border=2):
    """把矩阵渲染成 Unicode 半块字符行（每字符 = 上下两个模块），用于终端扫码。

    深色模块用实心块表示，适合浅色背景终端；深色主题终端请用同时保存的 PNG。
    """
    n = len(matrix)
    size = n + border * 2

    def dark(r, c):
        r -= border
        c -= border
        return 0 <= r < n and 0 <= c < n and bool(matrix[r][c])

    glyph = {(True, True): "█", (True, False): "▀",
             (False, True): "▄", (False, False): " "}
    lines = []
    for r in range(0, size, 2):
        row = []
        for c in range(size):
            top = dark(r, c)
            bot = dark(r + 1, c) if r + 1 < size else False
            row.append(glyph[(top, bot)])
        lines.append("".join(row))
    return lines
