"""Detección de BPM para DJ Selector.

Decodifica ~60 s del centro de la canción (afconvert en macOS, o ffmpeg si existe),
calcula la "envolvente de ataques" (spectral flux) y busca el tempo por autocorrelación.
"""
import os
import shutil
import subprocess
import tempfile
import wave

try:
    import numpy as np
except ImportError:  # el instalador instala numpy
    np = None

SR = 11025          # frecuencia de muestreo para el análisis
SEGMENT = 60.0      # segundos analizados
MIN_BPM, MAX_BPM = 70.0, 180.0   # rango final (se dobla/divide para caer aquí)


def available():
    return np is not None and bool(shutil.which("afconvert") or shutil.which("ffmpeg"))


def _read_wav(path):
    with wave.open(path, "rb") as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        raw = w.readframes(n)
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def decode(path):
    """Devuelve audio mono float32 a SR Hz (fragmento central)."""
    x = None
    if shutil.which("ffmpeg"):
        # ffmpeg puede saltar directo al centro: más rápido
        try:
            dur = _duration_ffprobe(path)
            start = max(0.0, (dur - SEGMENT) / 2) if dur else 30.0
            out = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{start:.1f}", "-t", str(SEGMENT), "-i", path,
                 "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
            if out.stdout:
                x = np.frombuffer(out.stdout, dtype="<i2").astype(np.float32) / 32768.0
        except (subprocess.SubprocessError, OSError):
            x = None
    if (x is None or len(x) < SR * 10) and shutil.which("afconvert"):
        fd, tmp = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{SR}", "-c", "1", path, tmp],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=True)
            x, sr = _read_wav(tmp)
            seg = int(SEGMENT * sr)
            if len(x) > seg:
                mid = (len(x) - seg) // 2
                x = x[mid:mid + seg]
        except (subprocess.SubprocessError, OSError, wave.Error, EOFError):
            x = None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    if x is None or len(x) < SR * 10:
        raise ValueError("no se pudo leer el audio")
    return x


def _duration_ffprobe(path):
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", path],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
        return float(out.stdout.strip() or 0) or None
    except (subprocess.SubprocessError, OSError, ValueError):
        return None


def onset_envelope(x, n_fft=1024, hop=64):
    n = 1 + (len(x) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + hop * np.arange(n)[:, None]
    frames = x[idx] * np.hanning(n_fft).astype(np.float32)
    mag = np.abs(np.fft.rfft(frames, axis=1))[:, 1:200]   # hasta ~2.1 kHz: bombo, caja, bajo
    logm = np.log1p(100.0 * mag)
    flux = np.maximum(0.0, np.diff(logm, axis=0)).sum(axis=1)
    flux = flux - np.convolve(flux, np.ones(32) / 32, mode="same")   # quitar tendencia lenta
    return np.maximum(flux, 0.0), SR / hop


def _peak(ac, lag):
    """Interpolación parabólica alrededor de un máximo local cercano a `lag`."""
    i = int(round(lag))
    lo, hi = max(1, i - 3), min(len(ac) - 2, i + 3)
    if lo >= hi:
        return float(lag)
    i = lo + int(np.argmax(ac[lo:hi + 1]))
    a, b, c = ac[i - 1], ac[i], ac[i + 1]
    d = a - 2 * b + c
    return i + (0.5 * (a - c) / d if d else 0.0)


def estimate(x):
    env, fps = onset_envelope(x)
    env = env - env.mean()
    n = len(env)
    f = np.fft.rfft(env, 2 * n)
    ac = np.fft.irfft(f * np.conj(f))[:n]
    ac = ac / (ac[0] or 1.0)

    lag_min, lag_max = int(fps * 60 / 220), int(fps * 60 / 50)
    lags = np.arange(lag_min, lag_max)
    bpms = 60.0 * fps / lags
    # peso hacia tempos bailables (centro ~118 BPM) + refuerzo de múltiplos del pulso
    w = np.exp(-0.5 * (np.log2(bpms / 118.0) / 0.9) ** 2)
    score = ac[lags].copy()
    for k in (2, 3, 4):
        kl = lags * k
        ok = kl < n
        score[ok] += 0.5 * ac[kl[ok]]
    score *= w
    best = lags[int(np.argmax(score))]

    # afinar usando el pico de 4 tiempos (más resolución)
    lag = _peak(ac, best)
    if best * 4 < n - 4:
        lag4 = _peak(ac, lag * 4) / 4.0
        if abs(lag4 - lag) < 1.0:
            lag = lag4
    bpm = 60.0 * fps / lag
    while bpm < MIN_BPM:
        bpm *= 2
    while bpm >= MAX_BPM:
        bpm /= 2
    conf = float(max(0.0, ac[int(round(lag))]))
    return round(float(bpm), 1), conf


def detect(path):
    return estimate(decode(path))


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        try:
            print(p, *detect(p))
        except Exception as e:
            print(p, "ERROR", e)
