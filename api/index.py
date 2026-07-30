"""Vercel Serverless — 歌曲数据 API（无用户/排行榜）"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

app = FastAPI(title="Suona - Vercel")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache"
WEB = ROOT / "web"


# ─── 曲库 API ─────────────────────────────────────────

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
    chart = json.loads(f.read_text())
    chart["official"] = json.loads((CACHE / cache_id / "meta.json").read_text()).get("official", False)
    return chart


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


# ─── 前端静态文件 ──────────────────────────────────────

@app.get("/{full_path:path}")
def serve_frontend(full_path: str):
    file_path = WEB / full_path if full_path else WEB / "index.html"
    if file_path.exists() and file_path.is_file():
        return FileResponse(file_path)
    index = WEB / "index.html"
    if index.exists():
        return FileResponse(index)
    return JSONResponse({"detail": "Not Found"}, status_code=404)
