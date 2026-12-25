"""Correções em bibliotecas de terceiros, aplicadas ao importar o pacote mlo."""
import struct

from mutagen import wavpack

_orig_info = wavpack.WavPackInfo.__init__


def _wavpack_info(self, fileobj):
    # WavPack com taxa fora da tabela (flag 15, ex.: 176,4 kHz) quebrava o mutagen com IndexError;
    # a taxa real está no cabeçalho WAV ("fmt ") guardado logo no primeiro bloco
    start = fileobj.tell()
    try:
        _orig_info(self, fileobj)
        return
    except IndexError:
        pass
    fileobj.seek(start)
    head = fileobj.read(65536)
    fileobj.seek(start)
    i = head.find(b"fmt ")
    rate = struct.unpack("<I", head[i + 12:i + 16])[0] if i >= 0 and len(head) >= i + 16 else 0
    if not rate:
        raise wavpack.WavPackHeaderError("taxa de amostragem desconhecida")
    header = wavpack._WavPackHeader.from_fileobj(fileobj)
    self.version = header.version
    self.channels = bool(header.flags & 4) or 2
    self.sample_rate = rate
    self.bits_per_sample = ((header.flags & 3) + 1) * 8
    samples = header.total_samples if header.total_samples not in (-1, 0xFFFFFFFF) else 0
    self.length = float(samples) / rate


wavpack.WavPackInfo.__init__ = _wavpack_info
