"""QR の誤り訂正済み符号語から、文字に変換する前の元のバイト列と構造的連接を取り出す。"""

_ALPHANUMERIC = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
# モードごとの文字数フィールドの幅。型番 1〜9・10〜26・27〜40 の順。
_COUNT_WIDTHS = {1: (10, 12, 14), 2: (9, 11, 13), 4: (8, 16, 16), 8: (8, 10, 12)}
# デンソーウェーブ「QRコードの情報量とバージョン」のデータビット数を 8 で割った値。
# https://www.qrcode.com/about/version.html （型番 1〜40、各行の組は L/M/Q/H の順）
# 終端子を含む区切りで欠けた場合も、指定の型番と誤り訂正レベルの長さを満たさなければ読まない。
_LEVELS = "LMQH"
_DATA_BYTES = (
    (19, 16, 13, 9), (34, 28, 22, 16), (55, 44, 34, 26), (80, 64, 48, 36),
    (108, 86, 62, 46), (136, 108, 76, 60), (156, 124, 88, 66), (194, 154, 110, 86),
    (232, 182, 132, 100), (274, 216, 154, 122), (324, 254, 180, 140), (370, 290, 206, 158),
    (428, 334, 244, 180), (461, 365, 261, 197), (523, 415, 295, 223), (589, 453, 325, 253),
    (647, 507, 367, 283), (721, 563, 397, 313), (795, 627, 445, 341), (861, 669, 485, 385),
    (932, 714, 512, 406), (1006, 782, 568, 442), (1094, 860, 614, 464), (1174, 914, 664, 514),
    (1276, 1000, 718, 538), (1370, 1062, 754, 596), (1468, 1128, 808, 628), (1531, 1193, 871, 661),
    (1631, 1267, 911, 701), (1735, 1373, 985, 745), (1843, 1455, 1033, 793), (1955, 1541, 1115, 845),
    (2071, 1631, 1171, 901), (2191, 1725, 1231, 961), (2306, 1812, 1286, 986), (2434, 1914, 1354, 1054),
    (2566, 1992, 1426, 1096), (2702, 2102, 1502, 1142), (2812, 2216, 1582, 1222), (2956, 2334, 1666, 1276),
)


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


def decode(words: bytes, version: int, level: str) -> tuple[bytes, tuple[int, int, int] | None]:
    """QR の型番に従って各モードを順に読む。未対応のモード・不正な符号語は全体を拒む。"""
    if not 1 <= version <= len(_DATA_BYTES) or len(level) != 1 or level not in _LEVELS:
        raise ValueError
    if len(words) != _DATA_BYTES[version - 1][_LEVELS.index(level)]:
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
