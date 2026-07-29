"""重生成已有曲库谱面：用新 pipeline（Demucs 仅人声）覆盖旧谱面。
用法: ./venv/bin/python reprocess.py
会逐个读取 cache/<id>/song.* 与 meta.json，删除旧 chart.json/melody.mid 后重跑 process。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pipeline  # noqa: E402

CACHE = Path(__file__).resolve().parent.parent / "cache"


def main():
    dirs = [d for d in sorted(CACHE.iterdir()) if d.is_dir()]
    print(f"发现 {len(dirs)} 个曲库目录")
    for d in dirs:
        song = next((f for f in d.glob("song.*")), None)
        meta = d / "meta.json"
        if not song or not meta.exists():
            print(f"跳过 {d.name}（缺少 song/meta）")
            continue
        title = json.loads(meta.read_text()).get("title", "未命名")
        # 删除旧谱面，强制重新生成（音频文件 song.* 保留）
        (d / "chart.json").unlink(missing_ok=True)
        (d / "melody.mid").unlink(missing_ok=True)
        print(f"\n=== 重生成: {title} ({d.name}) ===")
        try:
            res = pipeline.process(str(song), title,
                                   lambda s, p, m: print(f"  [{s}] {p:.0%} {m}"))
            chart = res["chart"]
            print(f"  完成: {chart['noteCount']} 音符, BPM {chart['bpm']}, "
                  f"时长 {chart['duration']:.1f}s")
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"  失败: {e}")


if __name__ == "__main__":
    main()
