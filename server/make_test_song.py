"""合成一段旋律清晰的测试音频（茉莉花片段风格旋律 + 简单低音伴奏），用于端到端验证流水线。"""
import numpy as np
import soundfile as sf
from pathlib import Path

SR = 22050
BPM = 100
BEAT = 60 / BPM

# (MIDI音高, 拍数) —— 茉莉花开头旋律
MELODY = [
    (64, 1), (67, 1), (69, 0.5), (72, 0.5), (72, 1), (69, 1),
    (67, 1), (69, 0.5), (67, 0.5), (64, 2),
    (64, 1), (67, 1), (69, 0.5), (72, 0.5), (72, 1), (69, 1),
    (67, 1), (69, 0.5), (67, 0.5), (64, 2),
    (64, 0.5), (64, 0.5), (64, 1), (62, 1), (60, 1),
    (62, 1), (64, 1), (67, 1), (64, 1),
    (62, 2), (60, 2),
]


def midi_to_hz(m):
    return 440 * 2 ** ((m - 69) / 12)


def synth_note(freq, dur, amp=0.5):
    n = int(dur * SR)
    t = np.arange(n) / SR
    # 类唢呐: 锯齿谐波 + 颤音
    vib = 1 + 0.006 * np.sin(2 * np.pi * 5.5 * t)
    sig = np.zeros(n)
    for h, w in [(1, 1.0), (2, 0.55), (3, 0.35), (4, 0.2), (5, 0.1)]:
        sig += w * np.sin(2 * np.pi * freq * h * np.cumsum(vib) / SR)
    # 包络
    a = int(0.02 * SR)
    r = int(min(0.08 * SR, n * 0.3))
    env = np.ones(n)
    env[:a] = np.linspace(0, 1, a)
    env[-r:] = np.linspace(1, 0, r)
    return amp * sig * env / np.max(np.abs(sig) + 1e-9)


total_beats = sum(b for _, b in MELODY)
total_len = int((total_beats * BEAT + 1.0) * SR)
mix = np.zeros(total_len)

# 旋律轨
cursor = 0.5  # 前奏留白
for midi, beats in MELODY:
    dur = beats * BEAT * 0.92
    note = synth_note(midi_to_hz(midi), dur, amp=0.55)
    s = int(cursor * SR)
    mix[s:s + len(note)] += note
    cursor += beats * BEAT

# 简单低音伴奏（弱，测试分离/混音鲁棒性）
cursor = 0.5
i = 0
bass_seq = [48, 43, 45, 43]
while cursor < total_beats * BEAT + 0.5 - BEAT:
    note = synth_note(midi_to_hz(bass_seq[i % 4]), BEAT * 0.9, amp=0.12)
    s = int(cursor * SR)
    e = min(len(mix), s + len(note))
    mix[s:e] += note[:e - s]
    cursor += BEAT
    i += 1

mix = 0.9 * mix / np.max(np.abs(mix))
out = Path(__file__).resolve().parent / "test_molihua.wav"
sf.write(out, mix, SR)
print("written:", out, f"{len(mix)/SR:.1f}s")
