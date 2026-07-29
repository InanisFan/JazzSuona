# 吹响！小唢呐 🎺

一款 HTML5 手机音游：导入任意本地歌曲 → 自动转成唢呐旋律谱面 → 触屏滑动模拟吹唢呐 → 评分。

## 架构

```
用户导入音频
  → 音源分离 (Demucs, 未安装时自动降级直接分析混音)
    → 基频追踪 (librosa pyin)
      → 音符分割 + 节奏量化 (能量门限 + 音高跳变切分 + 十六分音符网格)
        → 生成谱面 JSON + 标准 MIDI
          → 缓存 (cache/<hash>/) + 播放原曲 + 加载谱面游玩
```

- `server/` — Python FastAPI 预处理服务（含静态托管前端）
- `web/` — HTML5 游戏本体（零依赖单文件）
- `cache/` — 每首歌的谱面 JSON / MIDI / 原曲缓存

## 启动

```bash
./start.sh
```

- 电脑浏览器: http://localhost:8787
- 手机（同一 WiFi）: http://<电脑IP>:8787

## 玩法

- 单指在屏幕**左侧红色区域**上下滑动：手指高度 = 音高，按住 = 吹奏，抬起 = 停
- 音符从右向左滚动，到达金色判定线时对准它的高度按住
- ● 圆点 = 短音（点一下）；▬ 横条 = 长音（按住直到结束）
- 判定 Perfect / Good / Miss，连击提升倍率，结算评级 SS/S/A/B/C/D

## 谱面 JSON 格式

```json
{
  "bpm": 100, "duration": 30.5,
  "pitchRange": {"low": 60, "high": 72},
  "notes": [
    {"type": "tap|hold", "time": 1.2, "dur": 0.3, "midi": 64.0, "y": 0.33}
  ]
}
```

## 可选增强

安装 Demucs 获得真正的音源分离（更准的人声旋律提取，体积约 2GB 含 torch）：

```bash
server/venv/bin/pip install demucs
```

未安装时流水线自动降级为直接分析混音，对旋律突出的歌曲效果依然可用。
