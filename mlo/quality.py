"""Checagem de qualidade do áudio.

- Dados do arquivo: bitrate baixo (MP3/AAC), taxa de amostragem baixa, mono.
- FLAC/WAV/AIFF "falsos": um MP3 convertido para FLAC continua sem as frequências altas que o MP3
  cortou. O app decodifica 3 trechos da música, mede o espectro e procura um corte abrupto
  ("parede") abaixo de ~19,5 kHz, típico de MP3/AAC. Gravações antigas perdem agudos aos poucos;
  o MP3 corta de uma vez — por isso o corte precisa ser brusco para ser apontado.
- Erro ao decodificar um trecho: o arquivo pode estar corrompido.
"""
from pathlib import Path

import mutagen

LOSSY = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma"}
LOSSLESS = {".flac", ".wav", ".aiff", ".aif"}  # formatos que o decodificador embutido lê
N_FFT = 4096
LOW_AAC = 112  # AAC, Vorbis e Opus soam bem com menos: o M4A normal de 128 kbps não é defeito


def file_info(path: Path) -> dict:
    try:
        a = mutagen.File(str(path))
    except Exception:
        from mlo.tags import wavpack_info
        wv = wavpack_info(path) if path.suffix.lower() == ".wv" else None
        if not wv:
            raise
        return {k: wv[k] for k in ("bitrate", "samplerate", "bits", "channels")}
    info = getattr(a, "info", None)
    br = getattr(info, "bitrate", None)
    return {"bitrate": round(br / 1000) if br else None, "samplerate": getattr(info, "sample_rate", None),
            "bits": getattr(info, "bits_per_sample", None), "channels": getattr(info, "channels", None)}


def spectrum(path: Path) -> tuple:
    """(frequências, nível em dB, taxa de amostragem) de 3 trechos de 6 s (20%, 50% e 80% da música)."""
    import numpy as np
    import soundfile as sf
    with sf.SoundFile(str(path)) as f:
        sr, frames = f.samplerate, f.frames
        seg = int(sr * 6)
        if frames < sr * 4:
            return None, None, sr
        chunks = []
        for pos in (0.2, 0.5, 0.8):
            start = max(0, min(frames - seg, int(frames * pos)))
            f.seek(start)
            x = f.read(min(seg, frames), dtype="float32", always_2d=True)
            chunks.append(x.mean(axis=1))
    x = np.concatenate(chunks)
    n = (len(x) // N_FFT) * N_FFT
    if n < N_FFT * 8:
        return None, None, sr
    blocks = x[:n].reshape(-1, N_FFT) * np.hanning(N_FFT).astype("float32")
    power = (np.abs(np.fft.rfft(blocks, axis=1)) ** 2).mean(axis=0)
    db = 10 * np.log10(power + 1e-20)
    k = 9  # suaviza ~100 Hz
    db = np.convolve(np.pad(db, k // 2, mode="edge"), np.ones(k) / k, mode="valid")  # sem efeito de borda
    return np.fft.rfftfreq(N_FFT, 1 / sr), db, sr


def find_cutoff(freqs, db) -> tuple[int | None, float]:
    """(frequência do corte em Hz, tamanho do degrau em dB). None se o som vai até o fim."""
    import numpy as np
    top = float(np.median(db[freqs > freqs[-1] - 1000]))  # ruído no último 1 kHz antes do limite
    alive = np.where((db > top + 15) & (freqs > 2000))[0]  # onde ainda há som de verdade
    if not len(alive):
        return None, 0.0  # som parecido até o fim: sem corte
    i = int(alive[-1])
    cut = float(freqs[i])
    if cut >= freqs[-1] - 1200:
        return None, 0.0
    hz = freqs[1] - freqs[0]
    w = max(2, int(700 / hz))
    below = float(np.mean(db[max(0, i - 2 * w):max(1, i - w // 2)]))
    above = float(np.mean(db[i + w // 2:i + 2 * w])) if i + 2 * w < len(db) else top
    return int(round(cut, -2)), below - above


def check(path: Path, ext: str, info: dict | None = None) -> tuple[list[str], int | None, dict]:
    """(problemas, corte em Hz, dados técnicos). Lê só o necessário."""
    ext = (ext or path.suffix).lower()
    info = dict(info or {})
    if not info.get("samplerate"):
        try:
            info.update({k: v for k, v in file_info(path).items() if v})
        except Exception:
            pass
    issues: list[str] = []
    br, sr, ch = info.get("bitrate"), info.get("samplerate"), info.get("channels")
    if ext in LOSSY and br and br < (160 if ext in (".mp3", ".wma") else LOW_AAC):
        issues.append(f"Qualidade baixa ({br} kbps)")
    if sr and sr < 44100:
        issues.append(f"Taxa de amostragem baixa ({sr / 1000:g} kHz)")
    if ch == 1:
        issues.append("Gravação mono")
    cutoff = None
    if ext in LOSSLESS:
        try:
            freqs, db, sr2 = spectrum(path)
        except Exception:
            # confirma com o FFmpeg (fpcalc) antes de acusar: um decodificador só pode se enganar
            from mlo import fingerprint
            if fingerprint.decodes(path) is False:
                issues.append("Erro ao decodificar: o arquivo parece corrompido")
            return issues, None, info
        if freqs is not None:
            cut, step = find_cutoff(freqs, db)
            if cut and step >= 25:  # corte brusco ("parede"), não a queda natural dos agudos
                cutoff = cut
                if sr2 > 48000 and cut <= 24000:
                    issues.append(f"Possível alta resolução falsa (som só até {cut / 1000:.1f} kHz, como um CD)")
                elif cut <= 16500:
                    issues.append(f"Possível {ext[1:].upper()} convertido de MP3 (corte em {cut / 1000:.1f} kHz, "
                                  "típico de 128 kbps)")
                elif cut <= 19600:
                    issues.append(f"Possível {ext[1:].upper()} convertido de MP3/AAC (corte em {cut / 1000:.1f} kHz)")
    return issues, cutoff, info
