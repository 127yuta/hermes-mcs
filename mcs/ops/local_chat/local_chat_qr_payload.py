"""QR の誤り訂正済み符号語から、文字に変換する前の元のバイト列と構造的連接を取り出す。"""

_ALPHANUMERIC = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
# モードごとの文字数フィールドの幅。型番 1〜9・10〜26・27〜40 の順。
_COUNT_WIDTHS = {1: (10, 12, 14), 2: (9, 11, 13), 4: (8, 16, 16), 8: (8, 10, 12)}
_MAX_CODEWORDS = 2956  # 型番 40、誤り訂正レベル L


def append_header(words: bytes) -> tuple[int, int, int] | None:
    """先頭 20 ビットに構造的連接の指定があれば、何枚目（0 始まり）・全体の枚数・パリティを返す。"""
    if len(words) < 3:
        raise ValueError
    if words[0] >> 4 != 0b0011:
        return None
    index, total = words[0] & 0x0F, (words[1] >> 4) + 1
    if index >= total:
        raise ValueError
    return index, total, ((words[1] & 0x0F) << 4) | (words[2] >> 4)


class _Bits:
    """符号語を上位ビットから読む。途中で切れていれば、そこまでの内容も使わない。"""

    def __init__(self, words):
        self.value = int.from_bytes(words, "big")
        self.left = 8 * len(words)

    def read(self, width):
        if width > self.left:
            raise ValueError
        self.left -= width
        return (self.value >> self.left) & ((1 << width) - 1)


def _segment(bits, mode, count, out):
    if mode == 4:  # バイト。文字の途中で別のコードに分かれることもある。
        out.extend(bits.read(count * 8).to_bytes(count, "big"))
    elif mode == 1:  # 数字。先頭の 0 もデータの一部。
        while count:
            n = min(3, count)
            number = bits.read((0, 4, 7, 10)[n])
            if number >= 10 ** n:
                raise ValueError
            out.extend(str(number).zfill(n).encode("ascii"))
            count -= n
    elif mode == 2:  # 英数字
        for _ in range(count // 2):
            first, second = divmod(bits.read(11), 45)
            if first >= 45:
                raise ValueError
            out.extend((_ALPHANUMERIC[first], _ALPHANUMERIC[second]))
        if count % 2:
            last = bits.read(6)
            if last >= 45:
                raise ValueError
            out.append(_ALPHANUMERIC[last])
    elif mode == 8:  # 漢字。13 ビットから Shift_JIS の 2 バイトに戻す。
        for _ in range(count):
            high, low = divmod(bits.read(13), 0xC0)
            value = high * 256 + low
            code = value + (0x8140 if value < 0x1F00 else 0xC140)
            if code > 0xEBBF or low + 0x40 == 0x7F or low + 0x40 > 0xFC:
                raise ValueError
            out.extend(code.to_bytes(2, "big"))


def decode(words: bytes, version: int) -> tuple[bytes, tuple[int, int, int] | None]:
    """QR の型番に従って各モードを順に読む。未対応のモード・不正な符号語は全体を拒む。"""
    if not 1 <= version <= 40 or len(words) > _MAX_CODEWORDS:
        raise ValueError
    append = append_header(words)
    bits = _Bits(words)
    if append is not None:
        if append[1] < 2:
            raise ValueError
        bits.read(20)
    group = 0 if version < 10 else 1 if version < 27 else 2
    out = bytearray()
    while bits.left >= 4:
        mode = bits.read(4)
        if mode == 0:
            break
        if mode not in _COUNT_WIDTHS:
            raise ValueError
        count = bits.read(_COUNT_WIDTHS[mode][group])
        if not count:
            raise ValueError
        _segment(bits, mode, count, out)

    # 末尾の空きが 4 ビット未満なら終端子は入る分だけ。続くバイト境界までも 0。
    if not out or bits.read(bits.left % 8):
        raise ValueError
    pad = 0xEC
    while bits.left:
        if bits.read(8) != pad:
            raise ValueError
        pad = 0x11 if pad == 0xEC else 0xEC
    return bytes(out), append
