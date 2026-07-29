"""《吹响！小唢呐》本地预处理服务
启动: venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 8787
"""
import json
import shutil
import tempfile
import threading
import uuid
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import pipeline

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache"
WEB = ROOT / "web"

app = FastAPI(title="Suona Preprocessor")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def no_cache(request, call_next):
    """开发期禁止浏览器缓存页面/资源，避免改完前端后还在看旧版。"""
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp

JOBS: dict[str, dict] = {}  # job_id -> {stage, progress, msg, done, error, cache_id}


def run_job(job_id: str, tmp_path: str, title: str):
    def cb(stage, prog, msg):
        JOBS[job_id].update(stage=stage, progress=prog, msg=msg)
    try:
        result = pipeline.process(tmp_path, title, cb)
        JOBS[job_id].update(done=True, cache_id=result["cache_id"],
                            stage="done", progress=1.0, msg="完成")
    except Exception as e:
        import traceback
        traceback.print_exc()
        JOBS[job_id].update(done=True, error=str(e))
    finally:
        Path(tmp_path).unlink(missing_ok=True)


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), title: str = Form("未命名")):
    suffix = Path(file.filename or "song.mp3").suffix or ".mp3"
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    shutil.copyfileobj(file.file, tmp)
    tmp.close()
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"stage": "queued", "progress": 0.0, "msg": "排队中",
                    "done": False, "error": None, "cache_id": None}
    threading.Thread(target=run_job, args=(job_id, tmp.name, title), daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/job/{job_id}")
def job_status(job_id: str):
    j = JOBS.get(job_id)
    if not j:
        return JSONResponse({"error": "job not found"}, status_code=404)
    return j


@app.get("/api/songs")
def list_songs():
    songs = []
    for d in sorted(CACHE.iterdir()) if CACHE.exists() else []:
        meta = d / "meta.json"
        if meta.exists():
            m = json.loads(meta.read_text())
            m["cache_id"] = d.name
            songs.append(m)
    return songs


@app.get("/api/song/{cache_id}/chart")
def get_chart(cache_id: str):
    f = CACHE / cache_id / "chart.json"
    if not f.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    return json.loads(f.read_text())


@app.get("/api/song/{cache_id}/audio")
def get_audio(cache_id: str):
    d = CACHE / cache_id
    for f in d.glob("song.*"):
        media = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
                 ".flac": "audio/flac", ".ogg": "audio/ogg", ".aac": "audio/aac"}
        return FileResponse(f, media_type=media.get(f.suffix, "application/octet-stream"))
    return JSONResponse({"error": "not found"}, status_code=404)


@app.get("/api/song/{cache_id}/midi")
def get_midi(cache_id: str):
    f = CACHE / cache_id / "melody.mid"
    if not f.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(f, media_type="audio/midi", filename="melody.mid")


@app.delete("/api/song/{cache_id}")
def delete_song(cache_id: str):
    d = CACHE / cache_id
    if d.exists() and d.is_dir() and d.parent == CACHE:
        shutil.rmtree(d)
        return {"ok": True}
    return JSONResponse({"error": "not found"}, status_code=404)


@app.get("/api/tuning")
def get_tuning():
    return pipeline.get_tuning()


@app.post("/api/tuning")
def save_tuning(data: dict = Body(...)):
    cfg = pipeline.get_tuning()
    ranges = {
        "holdThreshold": (0.2, 1.5),
        "maxMergeDur": (0.4, 3.0),
        "maxVisualHold": (0.25, 2.0),
        "maxPer10s": (2, 30),
        "pitchSplitSemitones": (0.3, 4.0),
        "holdPitchSpan": (0.0, 2.0),
        "flatHoldMinDur": (0.2, 2.0),
        "blockGap": (0.0, 0.3),
        "contourAmpScale": (0.1, 1.2),
    }
    for k, v in data.items():
        if k not in cfg:
            continue
        lo, hi = ranges.get(k, (-999, 999))
        try:
            val = max(lo, min(hi, float(v)))
        except Exception:
            continue
        cfg[k] = val
    pipeline.TUNING_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
    return cfg


def run_reprocess_job(job_id: str, cache_id=None):
    def cb(stage, prog, msg):
        JOBS[job_id].update(stage=stage, progress=prog, msg=msg)
    try:
        dirs = [CACHE / cache_id] if cache_id else [d for d in sorted(CACHE.iterdir()) if d.is_dir()]
        total = max(1, len(dirs))
        done_count = 0
        for d in dirs:
            song = next((f for f in d.glob("song.*")), None)
            meta = d / "meta.json"
            if not song or not meta.exists():
                continue
            title = json.loads(meta.read_text()).get("title", "未命名")
            (d / "chart.json").unlink(missing_ok=True)
            (d / "melody.mid").unlink(missing_ok=True)
            cb("notes", done_count / total, f"重生成《{title}》…")
            pipeline.process(str(song), title, cb)
            done_count += 1
        JOBS[job_id].update(done=True, stage="done", progress=1.0, msg="调参重生成完成")
    except Exception as e:
        import traceback
        traceback.print_exc()
        JOBS[job_id].update(done=True, error=str(e))


@app.post("/api/reprocess")
def reprocess(payload: dict = Body(default={})):
    cache_id = payload.get("cache_id") if isinstance(payload, dict) else None
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"stage": "queued", "progress": 0.0, "msg": "排队中",
                    "done": False, "error": None, "cache_id": cache_id}
    threading.Thread(target=run_reprocess_job, args=(job_id, cache_id), daemon=True).start()
    return {"job_id": job_id}


# 前端静态文件（放在 API 路由之后挂载）
app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")
