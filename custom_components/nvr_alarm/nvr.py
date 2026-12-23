"""Cliente ONVIF Profile G de solo lectura para un NVR. Sin dependencias.

Todo es bloqueante: se llama siempre desde un hilo, nunca desde el bucle de HA.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
import hashlib
import os
import re
import socket
import struct
import time
import unicodedata
import urllib.error
from urllib.parse import urljoin, urlparse
import urllib.request
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

DEV = "http://www.onvif.org/ver10/device/wsdl"
REC = "http://www.onvif.org/ver10/recording/wsdl"
REP = "http://www.onvif.org/ver10/replay/wsdl"
ESQ = "http://www.onvif.org/ver10/schema"
WSS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
NTP_1970 = 2208988800
ESPERA = 10
ESPERA_VIDEO = 2


# Palabras que no distinguen una camara de otra
GENERICAS = {"cam", "camara", "camera", "main", "sub", "indoor", "outdoor", ""}


def _palabras(nombre: str) -> set[str]:
    plano = unicodedata.normalize("NFKD", nombre.lower()).encode("ascii", "ignore").decode()
    return set(re.split(r"[^a-z0-9]+", plano)) - GENERICAS


class ErrorNvr(Exception):
    """El NVR no responde como se espera."""


class ErrorConexion(ErrorNvr):
    """No se llega al NVR."""


class ErrorPermiso(ErrorNvr):
    """Usuario o contrasena no validos, o sin permiso para las grabaciones."""


def _busca(nodo: ET.Element, nombre: str) -> list[ET.Element]:
    return [e for e in nodo.iter() if e.tag.rsplit("}", 1)[-1] == nombre]


def _texto(nodo: ET.Element, nombre: str, defecto: str = "") -> str:
    hallados = _busca(nodo, nombre)
    return (hallados[0].text or defecto).strip() if hallados else defecto


class SinCamara(ErrorNvr):
    """La camara pedida no esta en el NVR."""


class Nvr:
    """Acceso a las grabaciones del NVR."""

    def __init__(self, host: str, puerto: int, usuario: str, clave: str) -> None:
        self.url = f"http://{host}:{puerto}/onvif/device_service"
        self.usuario, self.clave = usuario, clave
        self._servicios: dict[str, str] = {}
        self._desfase = timedelta(0)
        self._lista: tuple[float, dict[str, str]] = (0.0, {})

    def _soap(self, url: str, cuerpo: str, auth: bool = True) -> ET.Element:
        cab = ""
        if auth:
            nonce = os.urandom(16)
            creado = (datetime.now(UTC) + self._desfase).strftime("%Y-%m-%dT%H:%M:%SZ")
            resumen = base64.b64encode(
                hashlib.sha1(nonce + creado.encode() + self.clave.encode()).digest()
            ).decode()
            cab = (
                f'<s:Header><w:Security xmlns:w="{WSS}wssecurity-secext-1.0.xsd" '
                f'xmlns:u="{WSS}wssecurity-utility-1.0.xsd"><w:UsernameToken>'
                f"<w:Username>{escape(self.usuario)}</w:Username>"
                f'<w:Password Type="{WSS}username-token-profile-1.0#PasswordDigest">{resumen}</w:Password>'
                f'<w:Nonce EncodingType="{WSS}soap-message-security-1.0#Base64Binary">'
                f"{base64.b64encode(nonce).decode()}</w:Nonce>"
                f"<u:Created>{creado}</u:Created></w:UsernameToken></w:Security></s:Header>"
            )
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
            f"{cab}<s:Body>{cuerpo}</s:Body></s:Envelope>"
        ).encode()
        abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        pet = urllib.request.Request(
            url, xml, {"Content-Type": "application/soap+xml; charset=utf-8"}
        )
        try:
            with abre.open(pet, timeout=ESPERA) as resp:
                return ET.fromstring(resp.read())
        except urllib.error.HTTPError as err:
            try:
                motivo = _texto(ET.fromstring(err.read()), "Text", str(err))
            except ET.ParseError:
                motivo = str(err)
            if err.code in (401, 403) or "authorized" in motivo.lower():
                raise ErrorPermiso(motivo) from None
            raise ErrorNvr(motivo) from None
        except ET.ParseError as err:
            raise ErrorNvr("respuesta no valida") from err
        except OSError as err:
            raise ErrorConexion(str(err)) from err

    def _servicio(self, espacio: str) -> str:
        if not self._servicios:
            reloj = _busca(
                self._soap(self.url, f'<GetSystemDateAndTime xmlns="{DEV}"/>', auth=False),
                "UTCDateTime",
            )
            if reloj:
                partes = [
                    int(_texto(reloj[0], k, "0"))
                    for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")
                ]
                self._desfase = datetime(*partes, tzinfo=UTC) - datetime.now(UTC)
            resp = self._soap(
                self.url,
                f'<GetServices xmlns="{DEV}"><IncludeCapability>false</IncludeCapability></GetServices>',
            )
            self._servicios = {
                _texto(s, "Namespace"): urljoin(self.url, _texto(s, "XAddr"))
                for s in _busca(resp, "Service")
            }
        if espacio not in self._servicios:
            raise ErrorNvr("el NVR no ofrece las grabaciones por ONVIF")
        return self._servicios[espacio]

    def grabaciones(self) -> dict[str, str]:
        """Grabaciones en alta calidad: {nombre de la camara: identificador}."""
        resp = self._soap(self._servicio(REC), f'<GetRecordings xmlns="{REC}"/>')
        res = {}
        for item in _busca(resp, "RecordingItem"):
            ident = _texto(item, "RecordingToken")
            fuente = _busca(item, "Source")
            if fuente and "-main" in ident:
                res[_texto(fuente[0], "Name")] = ident
        return res

    def busca(self, camara: str) -> str:
        """Grabacion de una camara de HA: cam_norte -> la que se llama "... Norte"."""
        if time.monotonic() - self._lista[0] > 600 or not self._lista[1]:
            self._lista = (time.monotonic(), self.grabaciones())
        pedidas = _palabras(camara)
        mejor = max(
            self._lista[1].items(), key=lambda x: len(pedidas & _palabras(x[0])), default=None
        )
        if mejor and pedidas & _palabras(mejor[0]):
            return mejor[1]
        raise SinCamara(f"no hay grabaciones de '{camara}'")

    def uri(self, grabacion: str) -> str:
        """Direccion RTSP para reproducir una grabacion."""
        resp = self._soap(
            self._servicio(REP),
            f'<GetReplayUri xmlns="{REP}"><StreamSetup><Stream xmlns="{ESQ}">RTP-Unicast</Stream>'
            f'<Transport xmlns="{ESQ}"><Protocol>RTSP</Protocol></Transport></StreamSetup>'
            f"<RecordingToken>{escape(grabacion)}</RecordingToken></GetReplayUri>",
        )
        if not (uri := _texto(resp, "Uri")):
            raise ErrorNvr("el NVR no da la direccion del video")
        return uri

    def video(
        self, uri: str, desde: datetime, hasta: datetime, ps: dict[int, bytes]
    ) -> Iterator[tuple[float, bool, bytes]]:
        """Fotogramas de desde a hasta: (hora unix, es_clave, datos). Rellena ps."""
        try:
            sesion = _Rtsp(uri, self.usuario, self.clave)
        except OSError as err:
            raise ErrorConexion(str(err)) from err
        try:
            yield from sesion.reproduce(desde, hasta, ps)
        except OSError as err:
            raise ErrorConexion(str(err)) from err
        finally:
            sesion.cierra()


class _Rtsp:
    def __init__(self, uri: str, usuario: str, clave: str) -> None:
        u = urlparse(uri)
        self.uri, self.usuario, self.clave = uri, usuario, clave
        self.s = socket.create_connection((u.hostname, u.port or 554), ESPERA)
        self.f = self.s.makefile("rb")
        self.n = 0
        self.reto: dict[str, str] | None = None
        self.fin: tuple[str, str] | None = None

    def cierra(self) -> None:
        try:
            if self.fin:
                self._manda("TEARDOWN", self.fin[0], {"Session": self.fin[1]})
        except OSError:
            pass
        self.f.close()
        self.s.close()

    def _digest(self, metodo: str, uri: str) -> str:
        def h(x: str) -> str:
            return hashlib.md5(x.encode()).hexdigest()

        r = self.reto
        a1 = h(f"{self.usuario}:{r['realm']}:{self.clave}")
        a2 = h(f"{metodo}:{uri}")
        base = (
            f'Digest username="{self.usuario}", realm="{r["realm"]}", '
            f'nonce="{r["nonce"]}", uri="{uri}"'
        )
        if "auth" in r.get("qop", ""):
            cn, nc = os.urandom(8).hex(), f"{self.n:08x}"
            resp = h(":".join([a1, r["nonce"], nc, cn, "auth", a2]))
            return f'{base}, qop=auth, nc={nc}, cnonce="{cn}", response="{resp}"'
        return f'{base}, response="{h(":".join([a1, r["nonce"], a2]))}"'

    def _manda(self, metodo: str, uri: str, cab: dict[str, str]) -> None:
        self.n += 1
        lineas = [f"{metodo} {uri} RTSP/1.0", f"CSeq: {self.n}"]
        lineas += [f"{k}: {v}" for k, v in cab.items()]
        if self.reto:
            lineas.append("Authorization: " + self._digest(metodo, uri))
        self.s.sendall(("\r\n".join(lineas) + "\r\n\r\n").encode())

    def _pide(self, metodo: str, uri: str, cab: dict[str, str], reintento: bool = True):
        self._manda(metodo, uri, cab)
        while (c := self.f.read(1)) == b"$":
            _, largo = struct.unpack("!BH", self._lee(3))
            self._lee(largo)
        if not c:
            raise ErrorNvr("el NVR ha cerrado la conexion")
        estado = (c + self.f.readline()).decode(errors="replace").split(None, 2)
        resp: dict[str, str] = {}
        reto = None
        while linea := self.f.readline().decode(errors="replace").strip():
            k, _, v = linea.partition(":")
            resp[k.lower()] = v.strip()
            if k.lower() == "www-authenticate" and v.strip().lower().startswith("digest"):
                reto = dict(re.findall(r'(\w+)="?([^",]+)"?', v))
        cuerpo = self._lee(int(resp.get("content-length", 0))).decode(errors="replace")
        codigo = int(estado[1])
        if codigo == 401:
            if reintento and reto:
                self.reto = reto
                return self._pide(metodo, uri, cab, False)
            raise ErrorPermiso("el NVR rechaza el usuario")
        if codigo != 200:
            raise ErrorNvr(f"{metodo}: {codigo}")
        return resp, cuerpo

    def _lee(self, n: int) -> bytes:
        datos = self.f.read(n)
        if len(datos) < n:
            raise ErrorNvr("el NVR ha cortado el video")
        return datos

    def reproduce(self, desde: datetime, hasta: datetime, ps: dict[int, bytes]):
        requiere = {"Require": "onvif-replay"}
        cab, sdp = self._pide("DESCRIBE", self.uri, {"Accept": "application/sdp", **requiere})
        pista = re.search(r"m=video.*?(?=\nm=|\Z)", sdp, re.S)
        codec = re.search(r"a=rtpmap:\d+ (H26[45])/", pista[0], re.I) if pista else None
        if not codec:
            raise ErrorNvr("formato de video no admitido")
        h265 = codec[1].upper() == "H265"
        for x in re.findall(r"sprop-(?:vps|sps|pps)=([A-Za-z0-9+/=]+)", pista[0]):
            nal = base64.b64decode(x)
            ps.setdefault(nal[0] >> 1 & 63, nal)
        if juego := re.search(r"sprop-parameter-sets=([A-Za-z0-9+/=,]+)", pista[0]):
            for x in filter(None, juego[1].split(",")):
                nal = base64.b64decode(x)
                ps.setdefault(nal[0] & 31, nal)
        base = cab.get("content-base") or cab.get("content-location") or self.uri
        control = re.search(r"a=control:(\S+)", pista[0])
        ctl = control[1] if control else ""
        destino = ctl if ctl.startswith("rtsp") else f"{base.rstrip('/')}/{ctl}"
        cab, _ = self._pide(
            "SETUP", destino, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1", **requiere}
        )
        sesion = cab.get("session", "").split(";")[0]
        self.fin = (base, sesion)
        f = "%Y%m%dT%H%M%S.000Z"
        self._pide(
            "PLAY", base,
            {"Session": sesion, "Rate-Control": "no",
             "Range": f"clock={desde.strftime(f)}-{hasta.strftime(f)}", **requiere},
        )
        self.s.settimeout(ESPERA_VIDEO)
        try:
            yield from self._fotogramas(ps, hasta.timestamp(), h265)
        except TimeoutError:
            return

    def _fotogramas(self, ps: dict[int, bytes], hasta: float, h265: bool):
        nals: list[bytes] = []
        clave = False
        actual: int | None = None
        hora = 0.0
        frag: bytearray | None = None

        try:
            while True:
                c = self.f.read(1)
                if not c:
                    break
                if c != b"$":
                    self.f.readline()
                    continue
                canal, largo = struct.unpack("!BH", self._lee(3))
                q = self._lee(largo)
                if canal != 0 or len(q) < 14:
                    continue
                ts = struct.unpack("!I", q[4:8])[0]
                if ts != actual:
                    if nals:
                        yield hora, clave, b"".join(nals)
                        if hora >= hasta:
                            nals = []
                            break
                    if actual is not None:
                        hora += ((ts - actual) & 0xFFFFFFFF) / 90000
                    nals, clave, actual, frag = [], False, ts, None
                i = 12 + 4 * (q[0] & 15)
                if q[0] & 16:
                    ident, palabras = struct.unpack("!HH", q[i : i + 4])
                    if ident == 0xABAC and palabras >= 2:
                        seg, frac = struct.unpack("!II", q[i + 4 : i + 12])
                        hora = seg - NTP_1970 + frac / 2**32
                    i += 4 + 4 * palabras
                d = q[i : len(q) - (q[-1] if q[0] & 32 else 0)]
                if len(d) < 3:
                    continue
                # Cabecera de 2 bytes en H265 y de 1 en H264; agregados 48/24, trozos 49/28
                cab = 2 if h265 else 1
                tipo = d[0] >> 1 & 63 if h265 else d[0] & 31
                nuevos: list[bytes] = []
                if tipo == (48 if h265 else 24):
                    j = cab
                    while j + 2 <= len(d):
                        n = struct.unpack("!H", d[j : j + 2])[0]
                        nuevos.append(d[j + 2 : j + 2 + n])
                        j += 2 + n
                elif tipo == (49 if h265 else 28):
                    marca = d[cab]
                    if marca & 128:
                        frag = bytearray(
                            [d[0] & 0x81 | (marca & 63) << 1, d[1]] if h265
                            else [d[0] & 0xE0 | marca & 31]
                        )
                    if frag is not None:
                        frag += d[cab + 1 :]
                        if marca & 64:
                            nuevos.append(bytes(frag))
                            frag = None
                else:
                    nuevos.append(d)
                for nal in nuevos:
                    if len(nal) < 3:
                        continue
                    t = nal[0] >> 1 & 63 if h265 else nal[0] & 31
                    if t in ((32, 33, 34) if h265 else (7, 8)):
                        ps[t] = nal
                    elif t < 32 if h265 else 1 <= t <= 5:
                        clave = clave or (16 <= t <= 21 if h265 else t == 5)
                        nals.append(struct.pack("!I", len(nal)) + nal)
        except TimeoutError:
            pass
        if nals and frag is None:
            yield hora, clave, b"".join(nals)
