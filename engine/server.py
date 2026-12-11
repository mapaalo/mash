"""Mash local engine. Serves the one-screen UI and does the audio work."""
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).parent))
import mash  # noqa: E402

PORT = 47821
UI = Path(__file__).parent.parent / "ui"
UPLOADS = mash.HOME / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)

app = FastAPI()

songs = {}   # job id -> {status, name, meta?, error?}
pairs = {}   # pair id -> {status, a, b, rate, shift, timeline?, error?}
work = threading.Lock()   # one heavy job at a time keeps the Mac responsive


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/songs")
def add_song(file: UploadFile = File(...)):
    job = uuid.uuid4().hex[:12]
    name = Path(file.filename or "song").stem
    dest = UPLOADS / f"{job}{Path(file.filename or '').suffix or '.audio'}"
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    songs[job] = {"status": "Waiting", "name": name}

    def run():
        try:
            with work:
                meta = mash.prepare(dest, lambda s: songs[job].update(status=s))
            songs[job].update(status="ready", meta=meta)
        except Exception as e:
            songs[job].update(status="error", error=str(e))
        finally:
            dest.unlink(missing_ok=True)

    threading.Thread(target=run, daemon=True).start()
    return {"job": job, "name": name}


@app.get("/songs/{job}")
def song_status(job: str):
    s = songs.get(job)
    if not s:
        raise HTTPException(404)
    out = {"status": s["status"], "name": s["name"], "error": s.get("error")}
    if s.get("meta"):
        out.update(bpm=round(s["meta"]["bpm"], 1), key=s["meta"]["key"],
                   duration=s["meta"]["duration"])
    return out


class PairReq(BaseModel):
    a: str
    b: str
    match_key: bool = True


@app.post("/pair")
def make_pair(req: PairReq):
    a, b = songs.get(req.a, {}).get("meta"), songs.get(req.b, {}).get("meta")
    if not a or not b:
        raise HTTPException(400, "Both songs need to finish loading first.")
    rate, shift = mash.pair_plan(a, b, req.match_key)
    pid = f"{a['id']}_{b['id']}_{rate}_{shift}"
    if pid not in pairs or pairs[pid]["status"] == "error":
        pairs[pid] = {"status": "Matching tempo", "a": a, "b": b, "rate": rate, "shift": shift}

        def run():
            try:
                with work:
                    mash.stretch(a, rate, shift)
                pairs[pid].update(status="ready", timeline=mash.timeline(a, b, rate))
            except Exception as e:
                pairs[pid].update(status="error", error=str(e))

        threading.Thread(target=run, daemon=True).start()
    return {"pair": pid}


@app.get("/pair/{pid}")
def pair_status(pid: str):
    p = pairs.get(pid)
    if not p:
        raise HTTPException(404)
    out = {"status": p["status"], "error": p.get("error"), "shift": p["shift"],
           "speed": round((p["rate"] - 1) * 100, 1)}
    if p.get("timeline"):
        t = p["timeline"]
        out.update(beats=t["beats"], default_beat=t["default_beat"],
                   beat_seconds=t["beat_seconds"], first_beat=t["first_beat"])
    return out


class MixReq(BaseModel):
    pair: str
    a_stems: list[str]
    b_stems: list[str]
    beat: int


def _render(req: MixReq, path: Path):
    p = pairs.get(req.pair)
    if not p or p["status"] != "ready":
        raise HTTPException(400, "Songs are not matched yet.")
    ok = set(mash.STEMS)
    try:
        return mash.mix(p["a"], p["b"], p["rate"], p["shift"],
                        [s for s in req.a_stems if s in ok],
                        [s for s in req.b_stems if s in ok], req.beat, path)
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@app.post("/mix")
def mix(req: MixReq):
    for old in mash.RENDERS.glob("*.wav"):      # keep only fresh previews
        if time.time() - old.stat().st_mtime > 600:
            old.unlink(missing_ok=True)
    name = f"{uuid.uuid4().hex[:10]}.wav"
    info = _render(req, mash.RENDERS / name)
    return {"url": f"/audio/{name}", **info}


@app.get("/audio/{name}")
def audio(name: str):
    path = mash.RENDERS / Path(name).name
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="audio/wav")


class ExportReq(MixReq):
    title: str = "Mashup"


@app.post("/export")
def export(req: ExportReq):
    mash.EXPORTS.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in req.title if c.isalnum() or c in " -_&'()").strip() or "Mashup"
    path = mash.EXPORTS / f"{safe}.wav"
    n = 2
    while path.exists():
        path = mash.EXPORTS / f"{safe} {n}.wav"
        n += 1
    _render(req, path)
    subprocess.run(["open", "-R", str(path)])
    return {"path": str(path).replace(str(Path.home()), "~")}


app.mount("/", StaticFiles(directory=UI, html=True), name="ui")

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
