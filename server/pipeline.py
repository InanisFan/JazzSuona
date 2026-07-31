"""
《吹响！小唢呐》音频预处理流水线
流程（顺序不可变）:
  音频 → 音源分离(人声 vocals) → 基频追踪(pyin) → 音符分割+节奏量化 → MIDI + 谱面JSON → 缓存
说明: 安装 Demucs 后只提取「人声」轨并据此生成谱面；未安装 Demucs 时降级直接分析混音。
"""
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache"
CACHE_DIR.mkdir(exist_ok=True)
TUNING_FILE = Path(__file__).resolve().parent / "tuning.json"

SR = 22050
FRAME_LENGTH = 2048
HOP_LENGTH = 256  # ~11.6ms 分辨率
FMIN = librosa.note_to_hz("C3")   # 人声/唢呐音域下限（限制在人声段，抑制八度误判）
FMAX = librosa.note_to_hz("C6")
N_BINS = 48  # CQT 频段数 (≈4 八度)
PLAYBACK_TARGET_PEAK = 0.80  # 逐曲统一到同一解码峰值，给浏览器混音留出余量

MIN_NOTE_DUR = 0.09        # 最短音符 90ms
HOLD_THRESHOLD = 0.70      # >= 该时长为 hold（横条），否则 tap（圆点）；接近长号冠军的点/短条混合
MAX_MERGE_DUR = 1.25       # 合并后单音符最长 1.25s，避免一整句变成长滑条
MAX_HOLD_DUR = 0.98        # 单条可视滑块最长约 1 秒，长唱腔拆成多个短块
PITCH_SPLIT_SEMITONES = 1.25  # 明显音高变化切分为新节奏点，小滑音仍留在短弧线里

DEFAULT_TUNING = {
    "holdThreshold": 0.50,                   # >= 该时长才可能输出 hold；降低可增加短条
    "maxMergeDur": MAX_MERGE_DUR,            # 前期相邻片段最多合并到多长
    "maxVisualHold": 0.80,                   # 最终可视 hold 最大长度
    "maxPer10s": 18,                         # 可玩性处理阶段每 10 秒最多起点数
    "pitchSplitSemitones": PITCH_SPLIT_SEMITONES,
    "holdPitchSpan": 0.22,                   # 曲线音高跨度 >= 该半音数，更倾向 hold
    "flatHoldMinDur": 0.58,                  # 平直条至少多长才保留为 hold
    "blockGap": 0.055,                       # 拆分短块之间的间隔
    "contourAmpScale": 0.82,                 # 曲线幅度保留比例
}


def analyze_playback_level(audio_path: str) -> dict:
    """分块读取原曲，计算播放峰值及校准增益，不把整首歌载入内存。"""
    peak = 0.0
    with sf.SoundFile(audio_path) as audio:
        for block in audio.blocks(blocksize=262144, dtype="float32", always_2d=True):
            if block.size:
                peak = max(peak, float(np.max(np.abs(block))))
    safe_peak = max(peak, 1e-4)
    gain = float(np.clip(PLAYBACK_TARGET_PEAK / safe_peak, 0.25, 1.25))
    return {"audioPeak": round(peak, 5), "playbackGain": round(gain, 5)}


def ensure_playback_level(cdir: Path, chart: dict, audio_path: str | None = None) -> dict:
    """为已有缓存补齐音量数据，并同步 chart/meta；已有数据不会重复分析。"""
    if "playbackGain" in chart and "audioPeak" in chart:
        return chart
    song = Path(audio_path) if audio_path else next(cdir.glob("song.*"), None)
    if not song or not song.exists():
        return chart
    chart.update(analyze_playback_level(str(song)))
    (cdir / "chart.json").write_text(json.dumps(chart, ensure_ascii=False))
    meta_file = cdir / "meta.json"
    if meta_file.exists():
        meta = json.loads(meta_file.read_text())
        meta.update({k: chart[k] for k in ("audioPeak", "playbackGain")})
        meta_file.write_text(json.dumps(meta, ensure_ascii=False))
    return chart


def get_tuning():
    """读取可调谱面参数。前端调参面板会写 server/tuning.json。"""
    cfg = dict(DEFAULT_TUNING)
    try:
        if TUNING_FILE.exists():
            data = json.loads(TUNING_FILE.read_text())
            if isinstance(data, dict):
                for k, v in data.items():
                    if k in cfg:
                        cfg[k] = float(v)
    except Exception:
        pass
    return cfg


def file_hash(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- 音源分离
def separate_melody(audio_path: str, workdir: str, progress_cb=None, cached_vocals=None) -> str:
    """用 Demucs 分离出「人声(vocals)」轨，仅基于人声生成谱面。
    未安装 Demucs 时降级直接分析混音并返回原曲。
    cached_vocals 指向已缓存的人声 wav（曲库目录内），存在则直接复用，跳过 Demucs。
    返回用于谱面生成的音轨 wav 路径。"""
    if cached_vocals and Path(cached_vocals).exists():
        if progress_cb:
            progress_cb("separate", 1.0, "复用已分离的人声轨")
        return str(cached_vocals)

    try:
        import demucs  # noqa: F401
        has_demucs = True
    except Exception:
        has_demucs = False

    if not has_demucs:
        if progress_cb:
            progress_cb("separate", 1.0, "Demucs 未安装，降级直接分析混音（建议安装以只识别人声）")
        return audio_path

    if progress_cb:
        progress_cb("separate", 0.05, "Demucs 分离人声轨中…")
    out_dir = Path(workdir) / "demucs_out"
    cmd = [sys.executable, "-m", "demucs", "--two-stems", "vocals",
           "-n", "htdemucs", "-o", str(out_dir), audio_path]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=1800)
        stem_name = Path(audio_path).stem
        vocals = out_dir / "htdemucs" / stem_name / "vocals.wav"
        if vocals.exists():
            if progress_cb:
                progress_cb("separate", 1.0, "人声轨分离完成，仅基于人声生成谱面")
            return str(vocals)
    except Exception as e:
        print("demucs failed:", e, file=sys.stderr)
    if progress_cb:
        progress_cb("separate", 1.0, "分离失败，降级直接分析混音")
    return audio_path


# ---------------------------------------------------------------- 基频追踪
# 人声/主旋律常用频段（用于 CQT 主音高提取，避开低音垫底）
VOICE_FMIN = librosa.note_to_hz("C4")
VOICE_FMAX = librosa.note_to_hz("C6")


def track_pitch(melody_path: str, progress_cb=None):
    """谐波分离(HPSS) + pyin 基频 + 人声频段 CQT 主音高(仅作振幅参考)。
    返回 (times, f0, voiced_prob, y, y_harm, sr, cqt_midi, cqt_amp, f0_midi)。
    f0_midi 是 pyin 基频转成 MIDI(半音)，nan 表示无歌声 —— 谱面音高以它为准，
    这样吹奏音高与真实人声/唱腔严格对应。"""
    if progress_cb:
        progress_cb("pitch", 0.1, "加载音频…")
    y, sr = librosa.load(melody_path, sr=SR, mono=True)
    if progress_cb:
        progress_cb("pitch", 0.25, "谐波分离(增强旋律)…")
    # HPSS 谐波分离：压制鼓/打击乐，让旋律音高更清晰(穷人的音源分离)
    y_harm = librosa.effects.harmonic(y, margin=2.0)
    if progress_cb:
        progress_cb("pitch", 0.45, "基频追踪(pyin)…")
    f0, voiced_flag, voiced_prob = librosa.pyin(
        y_harm, fmin=FMIN, fmax=FMAX, sr=sr,
        frame_length=FRAME_LENGTH, hop_length=HOP_LENGTH,
        fill_na=np.nan,
    )
    # pyin 基频 → MIDI(半音)，作为谱面音高的权威来源
    f0_midi = librosa.hz_to_midi(f0)
    times = librosa.times_like(f0, sr=sr, hop_length=HOP_LENGTH)
    if progress_cb:
        progress_cb("pitch", 0.85, "CQT 振幅(人声频段)…")
    # 人声频段 CQT：仅用于估算各段振幅(冲突择优)，不参与音高判定
    C = np.abs(librosa.cqt(
        y_harm, sr=sr, fmin=VOICE_FMIN, n_bins=48,
        hop_length=HOP_LENGTH, bins_per_octave=12))
    cqt_freqs = librosa.cqt_frequencies(n_bins=48, fmin=VOICE_FMIN, bins_per_octave=12)
    cqt_dom = cqt_freqs[np.argmax(C, axis=0)]
    cqt_midi = librosa.hz_to_midi(cqt_dom)
    cqt_amp = C.max(axis=0) / (C.max() + 1e-9)
    if progress_cb:
        progress_cb("pitch", 1.0, "基频追踪完成")
    return times, f0, voiced_prob, y, y_harm, sr, cqt_midi, cqt_amp, f0_midi


def _median_smooth(midi, valid, win=5):
    """对音高序列做中值滤波去抖。"""
    smooth = np.copy(midi)
    n = len(midi)
    for i in range(n):
        if valid[i]:
            lo, hi = max(0, i - win // 2), min(n, i + win // 2 + 1)
            seg = midi[lo:hi]
            seg = seg[~np.isnan(seg)]
            if len(seg):
                smooth[i] = np.median(seg)
    return smooth


def _smooth_vocal_midi(f0_midi, voiced, win=11):
    """平滑人声基频轨，保留旋律走向，抹掉 pyin 帧级抖动/颤音毛刺。
    win=11 约 128ms，适合把歌手的连续唱腔整理成可玩的旋律线。"""
    arr = np.array(f0_midi, dtype=float)
    out = np.copy(arr)
    n = len(arr)
    half = win // 2
    for i in range(n):
        if not voiced[i] or np.isnan(arr[i]):
            continue
        lo, hi = max(0, i - half), min(n, i + half + 1)
        seg = arr[lo:hi]
        seg = seg[~np.isnan(seg)]
        if len(seg):
            out[i] = float(np.median(seg))
    # 轻微指数平滑，进一步让曲线从「折线」变成「旋律滑线」
    last = np.nan
    for i in range(n):
        if not voiced[i] or np.isnan(out[i]):
            last = np.nan
            continue
        if np.isnan(last):
            last = out[i]
        else:
            last = last * 0.72 + out[i] * 0.28
            out[i] = last
    return out


def _segment_runs(times, track_midi, voiced, sr):
    """把 voiced 连续段按音高跳变切成音符事件（pyin 回退路径用）。"""
    notes = []
    n = len(times)
    i = 0
    while i < n:
        if not voiced[i]:
            i += 1
            continue
        seg_start = i
        cur = [track_midi[i]]
        j = i
        while j + 1 < n and voiced[j + 1]:
            nxt = track_midi[j + 1]
            if abs(nxt - np.median(cur)) > PITCH_SPLIT_SEMITONES and (j + 1 - seg_start) >= 3:
                break
            cur.append(nxt)
            j += 1
        t0 = times[seg_start]
        t1 = times[j] + HOP_LENGTH / sr
        dur = t1 - t0
        if dur >= MIN_NOTE_DUR:
            notes.append({"start": float(t0), "dur": float(dur),
                          "midi": float(np.median(cur))})
        i = j + 1
    return notes


def _segment_by_pyin(f0_midi, voiced_prob, times, sr, cqt_amp):
    """用 pyin 基频切分「旋律短语」。
    旧逻辑把同半音稳定段当音符，容易把歌手滑音/颤音/换气抖动切成很多碎点。
    新逻辑先平滑 f0，再按连续有声短语切分：只有明显断气或大跳进才切开，
    让横条更多贴合歌手正在唱的旋律线。"""
    n = len(f0_midi)
    if n == 0:
        return []
    cfg = get_tuning()
    pitch_split = float(cfg["pitchSplitSemitones"])
    voiced = (~np.isnan(f0_midi)) & (voiced_prob > 0.30) & (cqt_amp > 0.04)
    smooth = _smooth_vocal_midi(f0_midi, voiced, win=7)
    notes = []
    i = 0
    max_gap_frames = max(1, int(round(0.055 * sr / HOP_LENGTH)))
    min_phrase_frames = max(3, int(round(0.10 * sr / HOP_LENGTH)))
    while i < n:
        if not voiced[i]:
            i += 1
            continue
        start = i
        j = i
        cur = [smooth[i]]
        silent = 0
        while j + 1 < n:
            nxt = j + 1
            if voiced[nxt]:
                silent = 0
                # 明显音高变化切分为新的节奏点；小滑音/颤音仍保留在同一条 hold 曲线
                if len(cur) >= min_phrase_frames and abs(smooth[nxt] - np.median(cur[-min(len(cur), 10):])) > pitch_split:
                    break
                cur.append(smooth[nxt])
                j = nxt
            else:
                silent += 1
                if silent > max_gap_frames:
                    break
                j = nxt
        vals = [float(v) for v in cur if not np.isnan(v)]
        if not vals:
            i = j + 1
            continue
        t0 = float(times[start])
        t1 = float(times[j]) + HOP_LENGTH / sr
        dur = t1 - t0
        if dur < MIN_NOTE_DUR:
            i = j + 1
            continue
        notes.append({
            "start": t0,
            "dur": dur,
            "midi": float(np.median(vals)),
            "amp": float(np.max(cqt_amp[start:j + 1])),
        })
        i = j + 1
    return notes


def _note_contour(nt, f0_midi, times, sr):
    """为 hold 生成平滑旋律曲线。
    目标不是逐帧复刻歌手颤音，而是把唱腔整理成玩家能顺手跟随的主旋律：
      - 先对 f0 做约 80~100ms 平滑，去掉 pyin 毛刺但保留上下律动；
      - 按音符时长取 3~6 个控制点，既顺滑又能看出旋律走向；
      - 适度压缩离谱跳动，但保留真实音高起伏，保证滑动发声贴近原唱。
    返回 [(dt_seconds, midi), ...]；dt 相对音符起点。"""
    hop = HOP_LENGTH / sr
    start, end = nt["start"], nt["start"] + nt["dur"]
    i0 = max(0, int(round(start / hop)))
    i1 = min(len(f0_midi) - 1, int(round(end / hop)))
    base = float(nt.get("midi", nt.get("midi_round", 60)))
    if i1 < i0:
        return [(0.0, base), (float(nt["dur"]), base)]

    raw = np.array(f0_midi[i0:i1 + 1], dtype=float)
    valid = ~np.isnan(raw)
    if valid.sum() < 2:
        return [(0.0, base), (float(nt["dur"]), base)]

    smooth = _smooth_vocal_midi(raw, valid, win=7)
    vals = smooth[~np.isnan(smooth)]
    if len(vals):
        base = float(np.median(vals))

    dur = float(nt["dur"])
    # 时长越短控制点越少，但保留足够上下律动，避免曲线过平导致不像原唱
    max_pts = 2 if dur < 0.55 else 3 if dur < 1.05 else 4 if dur < 1.5 else 5
    sample_dts = np.linspace(0.0, dur, max_pts)
    AMP_SCALE = float(get_tuning()["contourAmpScale"])
    MAX_DEV = 6.0
    pts = []
    for dt in sample_dts:
        idx = int(round(dt / max(hop, 1e-6)))
        lo = max(0, idx - 5)
        hi = min(len(smooth), idx + 6)
        seg = smooth[lo:hi]
        seg = seg[~np.isnan(seg)]
        if len(seg):
            m0 = float(np.median(seg))
        else:
            m0 = base
        dev = max(-MAX_DEV, min(MAX_DEV, (m0 - base) * AMP_SCALE))
        m = base + dev
        # 极小的毛刺吸附到基准；半音级以上的律动保留给玩家跟随
        if abs(m - base) < 0.18:
            m = base
        pts.append((float(dt), float(m)))

    # 去掉几乎共线/同音高的中间点
    cleaned = [pts[0]]
    for p in pts[1:-1]:
        if abs(p[1] - cleaned[-1][1]) >= 0.35:
            cleaned.append(p)
    cleaned.append((dur, pts[-1][1]))
    if len(cleaned) > 2:
        final = [cleaned[0]]
        for a, b, c in zip(cleaned, cleaned[1:], cleaned[2:]):
            slope1 = (b[1] - a[1]) / max(1e-6, b[0] - a[0])
            slope2 = (c[1] - b[1]) / max(1e-6, c[0] - b[0])
            if abs(slope1 - slope2) > 0.55:
                final.append(b)
        final.append(cleaned[-1])
        cleaned = final
    if len(cleaned) < 2:
        cleaned = [(0.0, base), (dur, base)]
    cleaned[0] = (0.0, cleaned[0][1])
    cleaned[-1] = (dur, cleaned[-1][1])
    return cleaned


def _merge_nearby(notes, gap=0.22, semi=3.0, max_dur=None):
    """合并相邻唱腔片段，抑制 pyin 抖动/换气毛刺产生的碎音符。
    只要间隔很短、音高仍在同一句旋律附近，就合成一条更完整的 hold。"""
    if max_dur is None:
        max_dur = float(get_tuning()["maxMergeDur"])
    notes = sorted(notes, key=lambda x: x["start"])
    out = []
    for nt in notes:
        if out and (nt["start"] - (out[-1]["start"] + out[-1]["dur"])) < gap \
           and abs(nt["midi"] - out[-1]["midi"]) < semi \
           and (nt["start"] + nt["dur"] - out[-1]["start"]) <= max_dur:
            old_end = out[-1]["start"] + out[-1]["dur"]
            new_end = max(old_end, nt["start"] + nt["dur"])
            old_w = max(0.001, out[-1]["dur"])
            new_w = max(0.001, nt["dur"])
            out[-1]["midi"] = float((out[-1]["midi"] * old_w + nt["midi"] * new_w) / (old_w + new_w))
            out[-1]["dur"] = new_end - out[-1]["start"]
            out[-1]["amp"] = max(float(out[-1].get("amp", 0.0)), float(nt.get("amp", 0.0)))
        else:
            out.append(dict(nt))
    return out


def _split_long_phrases(notes, max_dur=None, gap=None):
    """模仿 Trombone Champ 的短块谱面：长唱腔不做一整条超长 hold，
    而是切成若干短横条/短弧线，中间留一点节奏间隔。
    这样既保留与歌曲互动的旋律走向，又不会让玩家一直拖着一条长线。"""
    cfg = get_tuning()
    if max_dur is None:
        max_dur = float(cfg["maxVisualHold"])
    if gap is None:
        gap = float(cfg["blockGap"])
    out = []
    for nt in sorted(notes, key=lambda x: x["start"]):
        dur = float(nt["dur"])
        if dur <= max_dur * 1.12:
            out.append(dict(nt))
            continue
        usable = max(MIN_NOTE_DUR, dur)
        # 以 0.55~0.95s 为主，优先拆成 2~4 个小乐句块
        parts = max(2, min(4, int(math.ceil(usable / max_dur))))
        block = max(MIN_NOTE_DUR, (usable - gap * (parts - 1)) / parts)
        if block > max_dur:
            parts = int(math.ceil(usable / max_dur))
            block = max(MIN_NOTE_DUR, (usable - gap * (parts - 1)) / parts)
        for i in range(parts):
            seg = dict(nt)
            seg["start"] = float(nt["start"] + i * (block + gap))
            seg["dur"] = float(max(MIN_NOTE_DUR, min(block, nt["start"] + dur - seg["start"])))
            # 长句拆块后，交替轻微保留原中位音高，具体上下律动由 contour 重新采样得到
            out.append(seg)
    return out


def _clamp_short_blocks(notes, min_gap=None):
    """拆块后的最终防守：只做顺序夹紧/去重叠，不再合并，保证长条不会被重新拼回去。"""
    cfg = get_tuning()
    if min_gap is None:
        min_gap = float(cfg["blockGap"])
    max_hold = float(cfg["maxVisualHold"])
    out = []
    prev_end = 0.0
    for nt in sorted(notes, key=lambda x: x["start"]):
        seg = dict(nt)
        seg["start"] = max(float(seg["start"]), prev_end)
        if seg["dur"] > max_hold * 1.08:
            seg["dur"] = max_hold
        if seg["dur"] < MIN_NOTE_DUR:
            continue
        out.append(seg)
        prev_end = seg["start"] + seg["dur"] + min_gap
    return out


def _note_amp(nt, cqt_amp, times):
    """估算音符在 onset 附近的 CQT 振幅(0~1)，用于冲突择优。"""
    i = int(np.searchsorted(times, nt["start"]))
    lo = max(0, i - 2)
    step = (times[1] - times[0]) if len(times) > 1 else (HOP_LENGTH / SR)
    span = max(2, int(nt["dur"] / step + 0.5))
    hi = min(len(cqt_amp), i + span)
    seg = cqt_amp[lo:hi]
    return float(np.max(seg)) if len(seg) else 0.0


def _enforce_playable(notes, tempo, cqt_amp, times, sr, progress_cb=None):
    """保证单指可演奏：单声部(无重叠) + 最小间隔 + 密度均衡。
    冲突或密度超限时，优先保留 CQT 振幅更大的音符(更突出的旋律音)。"""
    grid = 60.0 / tempo / 4.0
    cfg = get_tuning()
    MIN_GAP = max(0.16, grid * 0.85)  # 保持单指可玩，但允许合理节奏点出现
    WIN = 10.0                        # 密度均衡窗口(秒)
    MAX_PER_WIN = int(max(1, round(cfg["maxPer10s"])))  # 每 10 秒最多起点数

    notes = sorted(notes, key=lambda x: x["start"])
    for nt in notes:
        nt["amp"] = _note_amp(nt, cqt_amp, times)

    # 第一轮：单声部 + 最小间隔（冲突保留高振幅者）
    mono = []
    for nt in notes:
        if not mono:
            mono.append(nt)
            continue
        prev = mono[-1]
        prev_end = prev["start"] + prev["dur"]
        if nt["start"] >= prev_end + MIN_GAP:
            mono.append(nt)
        elif abs(nt["midi"] - prev["midi"]) <= 3.0 and (nt["start"] + nt["dur"] - prev["start"]) <= float(cfg["maxMergeDur"]):
            # 同一句唱腔内的贴近片段 → 融合，避免「圆点/短条」把旋律线打碎
            old_w = max(0.001, prev["dur"])
            new_w = max(0.001, nt["dur"])
            prev["midi"] = float((prev["midi"] * old_w + nt["midi"] * new_w) / (old_w + new_w))
            prev["dur"] = max(prev["dur"], nt["start"] + nt["dur"] - prev["start"])
            prev["amp"] = max(float(prev.get("amp", 0.0)), float(nt.get("amp", 0.0)))
        elif nt["amp"] >= prev["amp"]:
            # 真正的大跳/新句更突出 → 替换为新句，前句若空间不足则丢弃
            room = nt["start"] - prev["start"] - MIN_GAP
            if room >= MIN_NOTE_DUR:
                prev["dur"] = min(prev["dur"], room)
                mono.append(nt)
            else:
                mono[-1] = nt
        else:
            # 保留更突出的前一句，丢弃贴脸弱碎音，避免视觉/判定零碎
            continue
    notes = mono

    # 第二轮：分窗口均衡密度（抑制开头扎堆、控制整体滑块数量）
    if notes:
        end = notes[-1]["start"] + notes[-1]["dur"]
        n_win = max(1, int(math.ceil(end / WIN)))
        kept = []
        for w in range(n_win):
            w0, w1 = w * WIN, (w + 1) * WIN
            seg = [n for n in notes if w0 <= n["start"] < w1]
            if len(seg) > MAX_PER_WIN:
                seg = sorted(seg, key=lambda n: -n["amp"])[:MAX_PER_WIN]
            kept.extend(sorted(seg, key=lambda n: n["start"]))
    notes = kept

    # 轻微量化到节拍网格（仅当已非常接近时，尽量保留真实演唱时机）
    for nt in notes:
        q = round(nt["start"] / grid) * grid
        if abs(q - nt["start"]) < grid * 0.3:
            nt["start"] = float(q)
        nt["dur"] = max(MIN_NOTE_DUR, round(nt["dur"] / grid) * grid)
        nt["midi_round"] = int(round(nt["midi"]))
        nt.pop("amp", None)
    # 最终前向夹紧：严格单声部 + 最小间隔，过短/无处安放的音符直接丢弃，
    # 彻底消除横条与圆点时间重叠、视觉叠加的问题
    strict = []
    prev_end = 0.0
    for i, nt in enumerate(notes):
        nxt = notes[i + 1]["start"] if i + 1 < len(notes) else float("inf")
        start = max(nt["start"], prev_end)
        room = nxt - start - MIN_GAP
        if room <= 0:
            continue  # 与下一音符贴脸，无容纳空间，丢弃
        dur = min(nt["dur"], room)
        if dur < MIN_NOTE_DUR * 0.8:
            continue  # 太短，丢弃以免挤占他人
        nt["start"] = start
        nt["dur"] = dur
        strict.append(nt)
        prev_end = start + dur
    return strict


def _segment_by_pitch(cqt_midi, cqt_amp, times, sr):
    """按主导音高稳定性切分音符：音高持续稳定的片段=一个音符，
    音高跳变或静音=切分。能正确区分连奏(长音)与断奏(短音)，混音鲁棒。"""
    n = len(cqt_midi)
    if n == 0:
        return []
    amp_th = 0.045                      # CQT 能量门限(相对全局最大)
    valid = (~np.isnan(cqt_midi)) & (cqt_amp > amp_th)
    notes = []
    i = 0
    while i < n:
        if not valid[i]:
            i += 1
            continue
        j = i
        cur = [cqt_midi[i]]
        while j + 1 < n and valid[j + 1]:
            if abs(cqt_midi[j + 1] - np.median(cur)) > PITCH_SPLIT_SEMITONES and (j + 1 - i) >= 3:
                break
            cur.append(cqt_midi[j + 1])
            j += 1
        t0 = float(times[i])
        t1 = float(times[j]) + HOP_LENGTH / sr
        dur = t1 - t0
        if dur < MIN_NOTE_DUR:
            i = j + 1
            continue
        notes.append({
            "start": t0,
            "dur": dur,
            "midi": float(np.median(cur)),
            "amp": float(np.max(cqt_amp[i:j + 1])),
        })
        i = j + 1
    return notes


# ---------------------------------------------------------------- 音符分割
def segment_notes(times, f0, voiced_prob, y, y_harm, sr, cqt_midi, cqt_amp, f0_midi, progress_cb=None):
    """把时间-音高序列切成音符事件，节奏按节拍网格量化。
    主路径: pyin 基频切分(_segment_by_pyin) —— 音高来自真实基频，与唱腔严格对应；
    回退: onset 起音检测 + CQT 主音高(主路径音符过少时补充，用于器乐曲等无人声场景)。"""
    if progress_cb:
        progress_cb("notes", 0.1, "音符分割中…")

    tempo, _ = librosa.beat.beat_track(y=y_harm, sr=sr, hop_length=512)
    tempo = float(np.atleast_1d(tempo)[0]) or 120.0
    if tempo < 60:
        tempo *= 2
    grid = 60.0 / tempo / 4.0  # 十六分音符

    # ---------- 主路径: pyin 基频切分（音高 = 真实唱腔） ----------
    notes = _segment_by_pyin(f0_midi, voiced_prob, times, sr, cqt_amp)
    used = "pyin"

    # ---------- 回退: onset + CQT 主音高(主路径音符过少时) ----------
    if len(notes) < 8:
        onsets = librosa.onset.onset_detect(
            y=y_harm, sr=sr, hop_length=HOP_LENGTH,
            backtrack=True, wait=int(0.16 * SR / HOP_LENGTH), delta=0.15)
        n_ons = len(onsets)
        for k, o in enumerate(onsets):
            t0 = float(times[o])
            t1 = float(times[onsets[k + 1]]) if k + 1 < n_ons else t0 + grid * 2
            dur = t1 - t0
            if dur < 0.09 or dur > 2.5:
                continue
            end_f = onsets[k + 1] if k + 1 < n_ons else o + int(0.25 * SR / HOP_LENGTH)
            seg = cqt_midi[o:end_f]
            seg = seg[~np.isnan(seg)]
            if len(seg) < 3:
                continue
            p = float(np.median(seg))
            q = round(t0 / grid) * grid
            if abs(q - t0) < grid * 0.5:
                t0 = q
            notes.append({"start": t0, "dur": max(grid, round(dur / grid) * grid), "midi": p})
        used = "onset+cqt"

    notes = _merge_nearby(notes)
    if progress_cb:
        progress_cb("notes", 0.6, f"检测到 {len(notes)} 个音符({used})，可演奏性处理中…")

    # 强制单声部 + 最小间隔 + 密度均衡（保证单指可演奏、分布均匀）
    merged = _enforce_playable(notes, tempo, cqt_amp, times, sr, progress_cb)

    # 把过长唱腔拆成短横条/短弧线块，接近 Trombone Champ 的谱面节奏。
    # 拆分后只做最终夹紧，不再合并，避免短块又被拼回超长 hold。
    merged = _clamp_short_blocks(_split_long_phrases(merged))

    # 为 hold 音符附上「音高曲线」轮廓（真实基频采样），让短弧线跟随歌曲旋律/转调
    hold_threshold = float(get_tuning()["holdThreshold"])
    for nt in merged:
        if nt["dur"] >= hold_threshold:
            nt["contour"] = _note_contour(nt, f0_midi, times, sr)

    if progress_cb:
        progress_cb("notes", 1.0, f"谱面优化完成，BPM≈{tempo:.0f}，{len(merged)} 音符")
    return merged, tempo


# ---------------------------------------------------------------- MIDI 导出
def export_midi(notes, tempo, out_path: str):
    """输出标准 MIDI 文件（格式0，单轨）。纯手写字节，零依赖。"""
    ticks_per_beat = 480

    def vlq(v):
        buf = [v & 0x7F]
        v >>= 7
        while v:
            buf.append((v & 0x7F) | 0x80)
            v >>= 7
        return bytes(reversed(buf))

    events = []  # (tick, priority, bytes)
    us_per_beat = int(60_000_000 / tempo)
    events.append((0, 0, b"\xff\x51\x03" + us_per_beat.to_bytes(3, "big")))
    events.append((0, 0, b"\xc0\x6f"))  # program 111 shanai(唢呐近亲)
    for nt in notes:
        p = max(0, min(127, nt["midi_round"]))
        on = int(nt["start"] * tempo / 60 * ticks_per_beat)
        off = int((nt["start"] + nt["dur"]) * tempo / 60 * ticks_per_beat)
        events.append((on, 1, bytes([0x90, p, 96])))
        events.append((max(off, on + 1), 2, bytes([0x80, p, 0])))
    events.sort(key=lambda e: (e[0], e[1]))

    track = b""
    last = 0
    for tick, _, data in events:
        track += vlq(tick - last) + data
        last = tick
    track += vlq(0) + b"\xff\x2f\x00"

    header = b"MThd" + (6).to_bytes(4, "big") + (0).to_bytes(2, "big") \
        + (1).to_bytes(2, "big") + ticks_per_beat.to_bytes(2, "big")
    with open(out_path, "wb") as f:
        f.write(header + b"MTrk" + len(track).to_bytes(4, "big") + track)


def _slice_contour(contour, offset, dur):
    """把原 contour 截取到子块区间，dt 重新从 0 开始。"""
    if not contour or dur <= 0:
        return None
    pts = []
    # 采样起点/中点/终点，确保子块跟随原唱音高律动而不是复制平直中位音
    sample_count = 2 if dur < 0.55 else 3
    for local in np.linspace(0.0, dur, sample_count):
        x = offset + float(local)
        if x <= contour[0][0]:
            m = contour[0][1]
        elif x >= contour[-1][0]:
            m = contour[-1][1]
        else:
            m = contour[-1][1]
            for i in range(1, len(contour)):
                a, b = contour[i - 1], contour[i]
                if x <= b[0]:
                    f = (x - a[0]) / max(1e-6, b[0] - a[0])
                    m = a[1] + (b[1] - a[1]) * f
                    break
        pts.append((float(local), float(m)))
    return pts


def _finalize_trombone_blocks(notes):
    """最终输出防守：Trombone Champ 风格的短碎条/音点混排。
    - 任何可视 hold 最长约 0.85s；
    - 长唱腔拆成多个短块；
    - 平直且不随音调律动的短块降为 tap，减少无意义长条。"""
    out = []
    cfg = get_tuning()
    MAX_VISUAL_HOLD = float(cfg["maxVisualHold"])
    GAP = float(cfg["blockGap"])
    for nt in sorted(notes, key=lambda x: x["start"]):
        dur = float(nt["dur"])
        contour = nt.get("contour")
        if dur <= MAX_VISUAL_HOLD:
            out.append(dict(nt))
            continue
        parts = int(math.ceil(dur / MAX_VISUAL_HOLD))
        block = max(MIN_NOTE_DUR, (dur - GAP * (parts - 1)) / parts)
        for i in range(parts):
            seg = dict(nt)
            offset = i * (block + GAP)
            seg["start"] = float(nt["start"] + offset)
            seg["dur"] = float(max(MIN_NOTE_DUR, min(block, nt["start"] + dur - seg["start"])))
            if contour:
                seg["contour"] = _slice_contour(contour, offset, seg["dur"])
            out.append(seg)

    # 最后按顺序夹紧，不再合并
    strict = []
    prev_end = -1e9
    for nt in sorted(out, key=lambda x: x["start"]):
        seg = dict(nt)
        if seg["start"] < prev_end + GAP:
            seg["start"] = prev_end + GAP
        seg["dur"] = min(float(seg["dur"]), MAX_VISUAL_HOLD)
        if seg["dur"] < MIN_NOTE_DUR:
            continue
        strict.append(seg)
        prev_end = seg["start"] + seg["dur"]
    return strict


def _is_playable_hold(nt):
    """是否输出为长条：不能只看时长，还要看它是否有可跟随的音高律动。"""
    cfg = get_tuning()
    hold_threshold = float(cfg["holdThreshold"])
    pitch_span_need = float(cfg["holdPitchSpan"])
    flat_hold_min = float(cfg["flatHoldMinDur"])
    if nt["dur"] < hold_threshold:
        return False
    contour = nt.get("contour") or []
    if not contour:
        return nt["dur"] >= flat_hold_min
    midis = [m for _, m in contour]
    span = max(midis) - min(midis) if midis else 0.0
    # 有半音级律动：适合作短弧线；完全平直：只有较长时才保留短横，否则转 tap
    return span >= pitch_span_need or nt["dur"] >= flat_hold_min


# ---------------------------------------------------------------- 谱面 JSON
def build_chart(notes, tempo, duration, title):
    """生成谱面 JSON。必含字段: type(tap/hold), time, dur, midi, y(归一化), freq(精确频率)。
    pitchRange 取真实音高 min/max（不裁剪），保证 yToFreq 是精确反函数，
    吹奏音高与真实唱腔逐音对应。"""
    notes = _finalize_trombone_blocks(notes)
    if notes:
        midis = [nt["midi"] for nt in notes]
        for nt in notes:
            if nt.get("contour"):
                midis.extend([m for _, m in nt["contour"]])
        lo, hi = float(np.min(midis)), float(np.max(midis))
        if hi - lo < 7:
            mid = (hi + lo) / 2
            lo, hi = mid - 3.5, mid + 3.5
    else:
        lo, hi = 60, 72

    chart_notes = []
    for nt in notes:
        y_norm = (nt["midi"] - lo) / (hi - lo)
        y_norm = float(min(1.0, max(0.0, y_norm)))
        freq = 440.0 * (2.0 ** ((nt["midi"] - 69) / 12.0))
        is_hold = _is_playable_hold(nt)
        cn = {"type": "hold" if is_hold else "tap",
              "time": round(nt["start"], 4),
              "dur": round(nt["dur"], 4),
              "midi": round(nt["midi"], 2),
              "y": round(y_norm, 4),
              "freq": round(freq, 3)}
        # 长条携带音高折线：手指沿曲线滑动即可奏出歌曲调子
        if nt.get("contour") is not None and is_hold:
            cn["curve"] = [
                {"dt": round(dt, 3),
                 "y": round(float(min(1.0, max(0.0, (m - lo) / (hi - lo)))), 4),
                 "midi": round(float(m), 2),
                 "freq": round(440.0 * (2.0 ** ((float(m) - 69) / 12.0)), 3)}
                for dt, m in nt["contour"]
            ]
        chart_notes.append(cn)
    return {
        "version": 1,
        "title": title,
        "bpm": round(tempo, 1),
        "duration": round(float(duration), 3),
        "pitchRange": {"low": round(float(lo), 2), "high": round(float(hi), 2)},
        "noteCount": len(chart_notes),
        "notes": chart_notes,
    }


# ---------------------------------------------------------------- 主入口
def process(audio_path: str, title: str, progress_cb=None) -> dict:
    """完整流水线。返回 {chart_json, midi_path, audio_cache_path, cache_id}"""
    cid = file_hash(audio_path)
    cdir = CACHE_DIR / cid
    chart_file = cdir / "chart.json"
    if chart_file.exists():
        chart = json.loads(chart_file.read_text())
        ensure_playback_level(cdir, chart, audio_path)
        if progress_cb:
            progress_cb("done", 1.0, "命中缓存")
        return {"cache_id": cid, "chart": chart}

    cdir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as workdir:
        # 1. 音源分离（复用曲库内已缓存的人声轨，跳过 Demucs）
        vcache = cdir / "vocals.wav"
        melody_path = separate_melody(audio_path, workdir, progress_cb, str(vcache))
        # 把分离出的人声轨缓存到曲库，便于后续重生成快速复用
        try:
            if Path(melody_path).resolve() != vcache.resolve():
                shutil.copy(melody_path, vcache)
        except Exception:
            pass
        # 2. 基频追踪
        times, f0, vprob, y, y_harm, sr, cqt_midi, cqt_amp, f0_midi = track_pitch(melody_path, progress_cb)
        # 3. 音符分割 + 节奏量化
        notes, tempo = segment_notes(times, f0, vprob, y, y_harm, sr, cqt_midi, cqt_amp, f0_midi, progress_cb)
        # 4. MIDI + 谱面 JSON
        duration = librosa.get_duration(y=y, sr=sr)
        export_midi(notes, tempo, str(cdir / "melody.mid"))
        chart = build_chart(notes, tempo, duration, title)
        chart.update(analyze_playback_level(audio_path))
        chart_file.write_text(json.dumps(chart, ensure_ascii=False))
        # 5. 缓存原曲供播放（源文件已在缓存目录内时跳过拷贝，避免 SameFileError）
        ext = Path(audio_path).suffix or ".audio"
        dest_song = cdir / f"song{ext}"
        if Path(audio_path).resolve() != dest_song.resolve():
            shutil.copy(audio_path, dest_song)
        (cdir / "meta.json").write_text(json.dumps(
            {"title": title, "ext": ext, "bpm": chart["bpm"],
             "duration": chart["duration"], "noteCount": chart["noteCount"],
             "audioPeak": chart["audioPeak"], "playbackGain": chart["playbackGain"]},
            ensure_ascii=False))
    if progress_cb:
        progress_cb("done", 1.0, "谱面生成完成")
    return {"cache_id": cid, "chart": chart}
