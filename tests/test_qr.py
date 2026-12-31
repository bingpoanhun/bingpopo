import pytest


def test_make_matrix_and_render_terminal():
    from biliwatch import qr

    m = qr.make_matrix("https://account.bilibili.com/h5/account-h5/auth/scan-web?x=1234567890")
    n = len(m)
    assert 21 <= n <= 177 and (n - 17) % 4 == 0
    # 三个角的定位图案：7x7，外框 + 中间 3x3 实心
    for (r0, c0) in ((0, 0), (0, n - 7), (n - 7, 0)):
        for r in range(7):
            for c in range(7):
                edge = r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4)
                assert m[r0 + r][c0 + c] is edge
    lines = qr.render_terminal(m, border=2)
    assert len(lines) == (n + 4 + 1) // 2
    assert all(len(line) == n + 4 for line in lines)
    assert set("".join(lines)) <= set(" ▀▄█")
    # 静区第一行应为空白
    assert lines[0].strip() == ""


def test_make_matrix_deterministic_and_png(tmp_path):
    from biliwatch import qr

    m1 = qr.make_matrix("hello")
    m2 = qr.make_matrix(b"hello")
    assert m1 == m2
    p = tmp_path / "q.png"
    qr.qr_png("hello", str(p), scale=4, border=2)
    data = p.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert b"IHDR" in data and b"IDAT" in data and b"IEND" in data

    with pytest.raises(ValueError):
        qr.make_matrix("x" * 3000)
