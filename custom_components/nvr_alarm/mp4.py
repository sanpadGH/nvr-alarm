"""Empaqueta video H265 o H264 en MP4 fragmentado (para HLS) sin recodificar."""

from __future__ import annotations

import struct

RELOJ = 90000


class _Bits:
    def __init__(self, nal: bytes) -> None:
        datos = nal.replace(b"\0\0\3", b"\0\0")
        self.v, self.n, self.i = int.from_bytes(datos, "big"), len(datos) * 8, 0

    def u(self, k: int) -> int:
        self.i += k
        if self.i > self.n:
            raise ValueError("SPS incompleto")
        return (self.v >> (self.n - self.i)) & ((1 << k) - 1)

    def ue(self) -> int:
        ceros = 0
        while not self.u(1):
            ceros += 1
        return (1 << ceros) - 1 + (self.u(ceros) if ceros else 0)


def _lee_sps(sps: bytes):
    b = _Bits(sps)
    b.u(16 + 4)
    sub = b.u(3)
    anidado = b.u(1)
    ptl = b.u(96).to_bytes(12, "big")
    if sub:
        capas = [(b.u(1), b.u(1)) for _ in range(sub)]
        b.u(2 * (8 - sub))
        for perfil, nivel in capas:
            b.u(88 * perfil + 8 * nivel)
    b.ue()
    croma = b.ue()
    if croma == 3:
        b.u(1)
    ancho, alto = b.ue(), b.ue()
    if b.u(1):
        sx, sy = {0: (1, 1), 1: (2, 2), 2: (2, 1), 3: (1, 1)}[croma]
        izq, der, arr, aba = b.ue(), b.ue(), b.ue(), b.ue()
        ancho, alto = ancho - sx * (izq + der), alto - sy * (arr + aba)
    return ancho, alto, ptl, croma, b.ue(), b.ue(), sub + 1, anidado


def _caja(tipo: bytes, *partes: bytes) -> bytes:
    datos = b"".join(partes)
    return struct.pack("!I", len(datos) + 8) + tipo + datos


def _u(*valores: int) -> bytes:
    return struct.pack(f"!{len(valores)}I", *valores)


def _se(b: _Bits) -> int:
    v = b.ue()
    return (v + 1) // 2 if v & 1 else -(v // 2)


def _avc(ps: dict[int, bytes]) -> tuple[int, int, bytes, bytes]:
    """H264: ancho, alto, tipo y configuracion."""
    sps, pps = ps[7], ps[8]
    b = _Bits(sps)
    b.u(8)
    perfil = b.u(8)
    b.u(16)
    b.ue()
    croma, bl, bc = 1, 0, 0
    alto_perfil = perfil in (100, 110, 122, 244, 44, 83, 86, 118, 128)
    if alto_perfil:
        croma = b.ue()
        if croma == 3:
            b.u(1)
        bl, bc = b.ue(), b.ue()
        b.u(1)
        if b.u(1):
            for i in range(8 if croma != 3 else 12):
                if b.u(1):
                    ultimo = sig = 8
                    for _ in range(16 if i < 6 else 64):
                        if sig:
                            sig = (ultimo + _se(b)) & 255
                        ultimo = sig or ultimo
    b.ue()
    orden = b.ue()
    if orden == 0:
        b.ue()
    elif orden == 1:
        b.u(1)
        _se(b)
        _se(b)
        for _ in range(b.ue()):
            _se(b)
    b.ue()
    b.u(1)
    ancho = (b.ue() + 1) * 16
    filas = b.ue() + 1
    solo_marcos = b.u(1)
    alto = filas * 16 * (2 - solo_marcos)
    if not solo_marcos:
        b.u(1)
    b.u(1)
    if b.u(1):
        sx = 2 if croma in (1, 2) else 1
        sy = (2 if croma == 1 else 1) * (2 - solo_marcos)
        izq, der, arr, aba = b.ue(), b.ue(), b.ue(), b.ue()
        ancho, alto = ancho - sx * (izq + der), alto - sy * (arr + aba)
    conf = b"\1" + sps[1:4] + b"\xff\xe1" + struct.pack("!H", len(sps)) + sps
    conf += b"\1" + struct.pack("!H", len(pps)) + pps
    if alto_perfil:
        conf += bytes([0xFC | croma, 0xF8 | bl, 0xF8 | bc, 0])
    return ancho, alto, b"avc1", _caja(b"avcC", conf)


def _hevc(ps: dict[int, bytes]) -> tuple[int, int, bytes, bytes]:
    """H265: ancho, alto, tipo y configuracion."""
    ancho, alto, ptl, croma, bl, bc, capas, anidado = _lee_sps(ps[33])
    hvcc = _caja(
        b"hvcC", b"\1", ptl,
        struct.pack("!HBBBBHBB", 0xF000, 0xFC, 0xFC | croma, 0xF8 | bl, 0xF8 | bc,
                    0, capas << 3 | anidado << 2 | 3, 3),
        *[bytes([0x80 | t]) + struct.pack("!HH", 1, len(ps[t])) + ps[t] for t in (32, 33, 34)],
    )
    return ancho, alto, b"hvc1", hvcc


def completo(ps: dict[int, bytes]) -> bool:
    """Si ya han llegado los datos de formato."""
    return {32, 33, 34} <= set(ps) or {7, 8} <= set(ps)


def _muestra(ps: dict[int, bytes]) -> tuple[int, int, bytes]:
    ancho, alto, tipo, conf = _hevc(ps) if 33 in ps else _avc(ps)
    return ancho, alto, _caja(
        tipo, bytes(6), struct.pack("!H", 1), bytes(16),
        struct.pack("!HHIIIH", ancho, alto, 0x480000, 0x480000, 0, 1),
        bytes(32), struct.pack("!Hh", 24, -1), conf,
    )


def _moov(ancho: int, alto: int, total: int, stbl: bytes, extra: bytes = b"") -> bytes:
    matriz = _u(0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    minf = _caja(
        b"minf", _caja(b"vmhd", _u(1), bytes(8)),
        _caja(b"dinf", _caja(b"dref", _u(0, 1), _caja(b"url ", _u(1)))), stbl,
    )
    mdia = _caja(
        b"mdia", _caja(b"mdhd", _u(0, 0, 0, RELOJ, total), struct.pack("!HH", 0x55C4, 0)),
        _caja(b"hdlr", _u(0, 0), b"vide", bytes(12), b"video\0"), minf,
    )
    trak = _caja(
        b"trak",
        _caja(b"tkhd", _u(3, 0, 0, 1, 0, total), bytes(16), matriz, _u(ancho << 16, alto << 16)),
        mdia,
    )
    mvhd = _caja(b"mvhd", _u(0, 0, 0, RELOJ, total, 0x10000), struct.pack("!H", 0x100), bytes(10),
                 matriz, bytes(24), _u(2))
    return _caja(b"moov", mvhd, trak, extra)


def fichero(ps: dict[int, bytes], fotos: list[tuple[int, bool, bytes]]) -> bytes:
    """MP4 corriente, para guardar o adjuntar. fotos = [(duracion, es_clave, datos)]."""
    ancho, alto, muestra = _muestra(ps)
    claves = [i + 1 for i, f in enumerate(fotos) if f[1]]
    total = sum(f[0] for f in fotos)

    def moov(inicio: int) -> bytes:
        return _moov(ancho, alto, total, _caja(
            b"stbl", _caja(b"stsd", _u(0, 1), muestra),
            _caja(b"stts", _u(0, len(fotos)), *[_u(1, f[0]) for f in fotos]),
            _caja(b"stss", _u(0, len(claves), *claves)),
            _caja(b"stsc", _u(0, 1, 1, len(fotos), 1)),
            _caja(b"stsz", _u(0, 0, len(fotos), *[len(f[2]) for f in fotos])),
            _caja(b"stco", _u(0, 1, inicio)),
        ))

    ftyp = _caja(b"ftyp", b"isom", _u(512), b"isomiso2mp41")
    inicio = len(ftyp) + len(moov(0)) + 8
    return ftyp + moov(inicio) + _caja(b"mdat", *[f[2] for f in fotos])


def cabecera(ps: dict[int, bytes]) -> bytes:
    """Segmento inicial. ps = {32: VPS, 33: SPS, 34: PPS} o {7: SPS, 8: PPS}."""
    ancho, alto, muestra = _muestra(ps)
    stbl = _caja(
        b"stbl", _caja(b"stsd", _u(0, 1), muestra), _caja(b"stts", _u(0, 0)),
        _caja(b"stsc", _u(0, 0)), _caja(b"stsz", _u(0, 0, 0)), _caja(b"stco", _u(0, 0)),
    )
    mvex = _caja(b"mvex", _caja(b"trex", _u(0, 1, 1, 0, 0, 0)))
    return _caja(b"ftyp", b"iso6", _u(1), b"iso6isommp41") + _moov(ancho, alto, 0, stbl, mvex)


def fragmento(numero: int, inicio: int, fotos: list[tuple[int, bool, bytes]]) -> bytes:
    """Un segmento. fotos = [(duracion, es_clave, datos)], inicio en ticks de 90 kHz."""
    filas = b"".join(
        _u(dur, len(datos), 0x02000000 if clave else 0x01010000) for dur, clave, datos in fotos
    )

    def moof(desplazamiento: int) -> bytes:
        return _caja(
            b"moof", _caja(b"mfhd", _u(0, numero)),
            _caja(
                b"traf", _caja(b"tfhd", _u(0x020000, 1)),
                _caja(b"tfdt", _u(0x01000000), struct.pack("!Q", inicio)),
                _caja(b"trun", _u(0x000701, len(fotos), desplazamiento), filas),
            ),
        )

    return moof(len(moof(0)) + 8) + _caja(b"mdat", *[f[2] for f in fotos])
