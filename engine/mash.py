"""Mash core: split a song into stems, find its beat grid and key,
stretch song A onto song B's tempo, and mix chosen stems together."""
import hashlib
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 44100
STEMS = ["vocals", "drums", "bass", "other"]
HOME = Path.home() / "Library" / "Application Support" / "Mash"
CACHE = HOME / "cache"
RENDERS = HOME / "renders"
EXPORTS = Path.home() / "Music" / "Mash"
for d in (CACHE, RENDERS):
    d.mkdir(parents=True, exist_ok=True)


def tool(name):
    return shutil.which(name) or f"/opt/homebrew/bin/{name}"


def file_hash(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def load_audio(path):
    """Decode anything ffmpeg can read to float32 stereo at SR. Shape (n, 2)."""
    out = subprocess.run(
        [tool("ffmpeg"), "-v", "error", "-i", str(path), "-f", "f32le",
         "-ac", "2", "-ar", str(SR), "-"],
        capture_output=True,
    )
    if out.returncode != 0 or not out.stdout:
        raise RuntimeError("Could not read that file as audio.")
    return np.frombuffer(out.stdout, dtype=np.float32).reshape(-1, 2).copy()


# ---------- stem splitting ----------

_model = None


def split(audio):
    """Demucs htdemucs. Returns {stem: (n, 2) float32}."""
    global _model
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    if _model is None:
        _model = get_model("htdemucs")
        _model.eval()
    wav = torch.from_numpy(audio.T.copy())
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    wav = (wav - mean) / std
    devices = (["mps"] if torch.backends.mps.is_available() else []) + ["cpu"]
    last = None
    for dev in devices:
        try:
            with torch.no_grad():
                src = apply_model(_model, wav[None], device=dev, split=True,
                                  overlap=0.25, progress=False)[0]
            src = (src.cpu() * std + mean).numpy()
            return {name: src[i].T.astype(np.float32)
                    for i, name in enumerate(_model.sources)}
        except Exception as e:  # MPS can fail on some torch builds; CPU always works
            last = e
    raise last


# ---------- analysis ----------

def beat_grid(mono):
    """Fit a steady grid to tracked beats. Returns (period_s, first_beat_s)."""
    import librosa
    _, beats = librosa.beat.beat_track(y=mono, sr=SR, units="time")
    beats = np.asarray(beats, dtype=float)
    if len(beats) < 8:
        raise RuntimeError("Could not find a steady beat in this song.")
    med = np.median(np.diff(beats))
    idx = np.round((beats - beats[0]) / med)
    period, phase = np.polyfit(idx, beats, 1)
    # second pass: drop beats that sit far from the fitted line
    resid = np.abs(beats - (period * idx + phase))
    keep = resid < 0.25 * period
    if keep.sum() >= 8:
        period, phase = np.polyfit(idx[keep], beats[keep], 1)
    first = phase % period
    return float(period), float(first)


_MAJ = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MIN = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
_NOTES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]


def detect_key(mono):
    """Returns (name, pitch class of the relative major)."""
    import librosa
    chroma = librosa.feature.chroma_cqt(y=mono, sr=SR).mean(axis=1)
    best = (-2, 0, "maj")
    for i in range(12):
        for prof, mode in ((_MAJ, "maj"), (_MIN, "min")):
            r = np.corrcoef(np.roll(prof, i), chroma)[0, 1]
            if r > best[0]:
                best = (r, i, mode)
    _, tonic, mode = best
    rel_major = tonic if mode == "maj" else (tonic + 3) % 12
    return f"{_NOTES[tonic]} {'major' if mode == 'maj' else 'minor'}", int(rel_major)


def first_sound(stem, floor=0.12, hold=0.3):
    """Time in seconds where this stem first plays for real."""
    hop = int(0.05 * SR)
    mono = stem.mean(axis=1)
    n = len(mono) // hop
    if n == 0:
        return 0.0
    rms = np.sqrt((mono[: n * hop].reshape(n, hop) ** 2).mean(axis=1))
    thr = floor * np.percentile(rms, 95)
    need = max(1, int(hold / 0.05))
    on = rms > thr
    run = 0
    for i, v in enumerate(on):
        run = run + 1 if v else 0
        if run >= need:
            return (i - need + 1) * 0.05
    return 0.0


def prepare(path, status=lambda s: None):
    """Split + analyze one song. Cached by file content. Returns meta dict."""
    sid = file_hash(path)
    folder = CACHE / sid
    meta_file = folder / "meta.json"
    if meta_file.exists():
        return json.loads(meta_file.read_text())
    folder.mkdir(parents=True, exist_ok=True)
    status("Reading")
    audio = load_audio(path)
    status("Splitting into parts")
    stems = split(audio)
    for name in STEMS:
        sf.write(folder / f"{name}.wav", stems[name], SR, subtype="PCM_16")
    status("Finding the beat")
    mono = audio.mean(axis=1)
    period, first = beat_grid(mono)
    key_name, key_pc = detect_key(stems["bass"].mean(axis=1) + stems["other"].mean(axis=1))
    meta = {
        "id": sid,
        "duration": len(audio) / SR,
        "period": period,
        "first_beat": first,
        "bpm": 60.0 / period,
        "key": key_name,
        "key_pc": key_pc,
        "vocals_start": first_sound(stems["vocals"]),
    }
    meta_file.write_text(json.dumps(meta))
    return meta


# ---------- pairing: put A on B's tempo (and key) ----------

def pair_plan(a, b, match_key=True):
    rate = a["period"] / b["period"]          # >1 means A must play faster
    while rate > 1.42:
        rate /= 2
    while rate < 0.71:
        rate *= 2
    shift = 0
    if match_key:
        shift = (b["key_pc"] - a["key_pc"]) % 12
        if shift > 6:
            shift -= 12
    return round(rate, 5), int(shift)


def stretch_dir(a, rate, shift):
    return CACHE / a["id"] / f"st_{rate:.5f}_{shift:+d}"


def stretch(a, rate, shift):
    """Render A's four stems at B's tempo. Drums keep their pitch."""
    out = stretch_dir(a, rate, shift)
    if (out / "done").exists():
        return out
    out.mkdir(parents=True, exist_ok=True)

    def one(name):
        src = CACHE / a["id"] / f"{name}.wav"
        dst = out / f"{name}.wav"
        cmd = [tool("rubberband"), "-q", "-3", "--tempo", f"{rate:.5f}"]
        if shift and name != "drums":
            cmd += ["--pitch", str(shift)]
            if name == "vocals":
                cmd += ["--formant"]
        r = subprocess.run(cmd + [str(src), str(dst)], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("Tempo matching failed: " + r.stderr[-300:])

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, STEMS))
    (out / "done").write_text("ok")
    return out


def timeline(a, b, rate):
    """Beat positions the vocals can join on, and the natural default."""
    pb = b["period"]
    n_beats = int((b["duration"] - b["first_beat"]) / pb)
    # A after stretching
    pa = a["period"] / rate
    fa = a["first_beat"] / rate
    va = a["vocals_start"] / rate
    anchor = fa + np.floor((va - fa) / pa + 0.25) * pa   # beat A's vocals start on
    anchor = max(anchor, fa)
    # default: where B's own vocals came in, rounded down to a 4-beat step
    k = int(max(0, np.floor((b["vocals_start"] - b["first_beat"]) / pb + 0.25)))
    k -= k % 4
    return {"beats": n_beats, "default_beat": k, "anchor": float(anchor),
            "beat_seconds": pb, "first_beat": b["first_beat"]}


_stem_cache = {}


def _read(path):
    key = str(path)
    if key not in _stem_cache:
        if len(_stem_cache) >= 8:
            _stem_cache.pop(next(iter(_stem_cache)))
        data, _ = sf.read(path, dtype="float32", always_2d=True)
        _stem_cache[key] = data
    return _stem_cache[key]


def mix(a, b, rate, shift, a_stems, b_stems, beat, out_path):
    """Sum the ticked stems. A is slid so its vocals land on beat `beat` of B."""
    t = timeline(a, b, rate)
    offset = int(round((t["first_beat"] + beat * t["beat_seconds"] - t["anchor"]) * SR))
    parts = [( _read(CACHE / b["id"] / f"{s}.wav"), 0) for s in b_stems]
    sdir = stretch_dir(a, rate, shift)
    parts += [(_read(sdir / f"{s}.wav"), offset) for s in a_stems]
    if not parts:
        raise RuntimeError("Tick at least one part to hear something.")
    if b_stems:
        length = int(b["duration"] * SR)
    else:
        length = max(len(x) + off for x, off in parts)
    out = np.zeros((length, 2), dtype=np.float32)
    for x, off in parts:
        src0 = max(0, -off)
        dst0 = max(0, off)
        n = min(len(x) - src0, length - dst0)
        if n > 0:
            out[dst0:dst0 + n] += x[src0:src0 + n]
    peak = float(np.abs(out).max())
    if peak > 0.98:
        out *= 0.98 / peak
    sf.write(out_path, out, SR, subtype="PCM_16")
    return {"duration": length / SR,
            "vocals_at": t["first_beat"] + beat * t["beat_seconds"]}
