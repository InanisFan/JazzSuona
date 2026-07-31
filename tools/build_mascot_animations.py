#!/usr/bin/env python3
"""Build consistent transparent mascot GIF/WebP loops from approved pose art."""

from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
POSE_DIR = ROOT / "web/assets/mascot/poses"
OUT_DIR = ROOT / "web/assets/mascot/animations"
CANVAS = 512
OUTPUT_SIZE = 320
random.seed(20260730)


def load_pose(name: str) -> Image.Image:
    image = Image.open(POSE_DIR / f"{name}.png").convert("RGBA")
    bbox = image.getchannel("A").getbbox()
    if not bbox:
        raise RuntimeError(f"empty pose: {name}")
    image = image.crop(bbox)
    ratio = min(448 / image.width, 454 / image.height)
    return image.resize(
        (max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
        Image.Resampling.LANCZOS,
    )


POSES = {name: load_pose(name) for name in ("idle", "perfect", "miss", "pause")}
POSES.update({
    "blow-normal": load_pose("blow-normal-v2"),
    "blow-puff": load_pose("blow-puff-v2"),
    "blow-down": load_pose("blow-down-v2"),
})
# 状态组合图中的“吹奏”默认展示鼓腮帧。
POSES["blow"] = POSES["blow-puff"]


def place_pose(
    pose: Image.Image,
    *,
    scale_x: float = 1,
    scale_y: float = 1,
    angle: float = 0,
    dx: float = 0,
    dy: float = 0,
    bottom: int = 500,
) -> Image.Image:
    w = max(1, round(pose.width * scale_x))
    h = max(1, round(pose.height * scale_y))
    item = pose.resize((w, h), Image.Resampling.LANCZOS)
    if angle:
        item = item.rotate(angle, Image.Resampling.BICUBIC, expand=True)
    frame = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    x = round((CANVAS - item.width) / 2 + dx)
    y = round(bottom - item.height + dy)
    frame.alpha_composite(item, (x, y))
    return frame


def draw_star(draw: ImageDraw.ImageDraw, x: float, y: float, r: float, color: tuple[int, ...]):
    points = []
    for i in range(10):
        radius = r if i % 2 == 0 else r * 0.42
        a = -math.pi / 2 + i * math.pi / 5
        points.append((x + math.cos(a) * radius, y + math.sin(a) * radius))
    draw.polygon(points, fill=color)


def add_hit_fx(frame: Image.Image, phase: float, strong: bool) -> None:
    draw = ImageDraw.Draw(frame, "RGBA")
    alpha = round(255 * max(0, 1 - phase))
    radius = 76 + phase * 70
    draw.ellipse((256-radius, 210-radius, 256+radius, 210+radius), outline=(245,197,66,alpha), width=5)
    count = 9 if strong else 5
    for i in range(count):
        a = i * math.tau / count + phase * 0.7
        rr = 105 + phase * 64
        draw_star(draw, 256 + math.cos(a) * rr, 210 + math.sin(a) * rr, 12 if strong else 8, (255,220,85,alpha))


def add_blow_fx(frame: Image.Image, phase: float, downward: bool = False) -> None:
    draw = ImageDraw.Draw(frame, "RGBA")
    pressure = (math.sin(phase*math.tau*2)+1)/2
    alpha = round(105 + pressure*105)
    origin_x, origin_y = (48, 340) if downward else (56, 102)
    for index in range(3):
        radius = 22 + index*13 + pressure*8
        draw.arc(
            (origin_x-radius, origin_y-radius, origin_x+radius, origin_y+radius),
            112, 248, fill=(255,226,126,max(30,alpha-index*34)), width=4,
        )


def add_miss_fx(frame: Image.Image, phase: float) -> None:
    draw = ImageDraw.Draw(frame, "RGBA")
    alpha = round(230 * max(0, 1 - phase))
    for i in range(4):
        x = 92 - phase * 80 - i * 16
        y = 250 - i * 15 - phase * 24
        r = 16 + i * 4 + phase * 8
        draw.ellipse((x-r, y-r, x+r, y+r), fill=(55,42,38,alpha))
    draw.line((380, 86, 430, 136), fill=(224,83,60,alpha), width=14)
    draw.line((430, 86, 380, 136), fill=(224,83,60,alpha), width=14)


def add_confetti(frame: Image.Image, phase: float) -> None:
    draw = ImageDraw.Draw(frame, "RGBA")
    colors = ((224,83,60,230), (245,197,66,240), (94,157,114,230), (244,121,164,220))
    for i in range(16):
        x = 30 + (i * 83) % 450
        y = 40 + ((i * 61 + int(phase * 260)) % 420)
        color = colors[i % len(colors)]
        draw.rounded_rectangle((x, y, x+8, y+14), radius=2, fill=color)


def build_frames(kind: str) -> tuple[list[Image.Image], int]:
    specs = {
        "idle": (12, 95), "prepare": (10, 85), "blow": (12, 70),
        "perfect": (12, 65), "good": (10, 75), "miss": (12, 75),
        "pause": (8, 145), "result-win": (14, 75), "result-lose": (10, 110),
    }
    count, duration = specs[kind]
    frames = []
    for i in range(count):
        p = i / count
        wave = math.sin(p * math.tau)
        if kind == "idle":
            frame = place_pose(POSES["idle"], scale_x=1-wave*.008, scale_y=1+wave*.012, dy=-2-wave*3)
        elif kind == "prepare":
            ease = (1-math.cos(min(1, p*1.35)*math.pi))/2
            frame = place_pose(POSES["blow-normal"], scale_x=.94+ease*.06, scale_y=.96+ease*.04, angle=(1-ease)*-3, dy=(1-ease)*14)
        elif kind == "blow":
            # 完整原画关键帧循环，不再对脸部进行任何局部缩放或变形。
            keyframes = (
                "blow-normal", "blow-normal", "blow-puff", "blow-puff",
                "blow-down", "blow-down", "blow-down", "blow-puff",
                "blow-puff", "blow-normal", "blow-normal", "blow-normal",
            )
            pose_name = keyframes[i]
            frame = place_pose(POSES[pose_name])
            add_blow_fx(frame, p, downward=pose_name == "blow-down")
        elif kind in ("perfect", "good"):
            strong = kind == "perfect"
            # 命中反馈严格复用完整鼓腮吹奏原画，仅叠加反馈特效。
            frame = place_pose(POSES["blow-puff"])
            add_hit_fx(frame, p, strong)
        elif kind == "miss":
            shake = (1-p) * math.sin(i*2.8) * 12
            frame = place_pose(POSES["miss"], angle=shake*.25, dx=shake, dy=p*8)
            add_miss_fx(frame, p)
        elif kind == "pause":
            frame = place_pose(POSES["pause"], scale_x=1-wave*.004, scale_y=1+wave*.005, dy=-1-wave)
        elif kind == "result-win":
            jump = math.sin(p*math.pi) * 42
            frame = place_pose(POSES["perfect"], angle=wave*4.5, dy=-jump)
            add_hit_fx(frame, p, True)
            add_confetti(frame, p)
        else:
            sink = min(1, p*1.5)
            frame = place_pose(POSES["miss"], scale_x=1+sink*.04, scale_y=1-sink*.08, angle=-3*sink, dy=sink*30)
            add_miss_fx(frame, p)
        frames.append(frame)
    return frames, duration


def gif_frame(frame: Image.Image) -> Image.Image:
    alpha = frame.getchannel("A")
    pal = frame.convert("RGB").quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    palette = pal.getpalette()[:255*3] + [0, 255, 0]
    pal.putpalette(palette)
    pal.paste(255, mask=alpha.point(lambda a: 255 if a < 96 else 0))
    pal.info["transparency"] = 255
    return pal


def save_animation(name: str) -> None:
    frames, duration = build_frames(name)
    frames = [frame.resize((OUTPUT_SIZE, OUTPUT_SIZE), Image.Resampling.LANCZOS) for frame in frames]
    gif_frames = [gif_frame(frame) for frame in frames]
    gif_frames[0].save(
        OUT_DIR / f"{name}.gif", save_all=True, append_images=gif_frames[1:],
        duration=duration, loop=0, transparency=255, disposal=2, optimize=True,
    )
    frames[0].save(
        OUT_DIR / f"{name}.webp", save_all=True, append_images=frames[1:],
        duration=duration, loop=0, lossless=True, quality=92, method=6,
    )


def build_state_sheet() -> None:
    sheet = Image.new("RGB", (1536, 1024), (248, 238, 211))
    draw = ImageDraw.Draw(sheet)
    font_path = Path("/System/Library/Fonts/STHeiti Medium.ttc")
    font = ImageFont.truetype(str(font_path), 34) if font_path.exists() else ImageFont.load_default()
    title_font = ImageFont.truetype(str(font_path), 48) if font_path.exists() else font
    draw.text((52, 30), "黑礼帽海星 · 核心状态组合图", fill=(43,29,22), font=title_font)
    cells = [
        ("idle", "待机", 0, 0), ("blow", "吹奏", 1, 0), ("hit", "命中庆祝", 2, 0),
        ("miss", "漏判", 0, 1), ("pause", "暂停", 1, 1),
    ]
    for pose_name, label, col, row in cells:
        x, y = 42 + col*500, 110 + row*440
        draw.rounded_rectangle((x, y, x+460, y+400), radius=26, fill=(255,252,241), outline=(91,62,42), width=4)
        if pose_name == "hit":
            pose = build_frames("perfect")[0][2]
            bbox = pose.getchannel("A").getbbox()
            pose = pose.crop(bbox) if bbox else pose
        else:
            pose = POSES[pose_name].copy()
        ratio = min(370/pose.width, 325/pose.height)
        pose = pose.resize((round(pose.width*ratio), round(pose.height*ratio)), Image.Resampling.LANCZOS)
        sheet.paste(pose, (x+(460-pose.width)//2, y+12), pose)
        box = draw.textbbox((0, 0), label, font=font)
        draw.text((x+(460-(box[2]-box[0]))/2, y+350), label, fill=(122,82,18), font=font)
    draw.text((1080, 690), "状态优先级", fill=(192,57,43), font=font)
    for idx, line in enumerate(("暂停 > 漏判", "Perfect > Good", "吹奏 > 准备 > 待机")):
        draw.text((1060, 750+idx*56), line, fill=(43,29,22), font=font)
    sheet.save(ROOT / "web/assets/mascot/star-mascot-state-sheet.png", quality=96)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("idle", "prepare", "blow", "perfect", "good", "miss", "pause", "result-win", "result-lose"):
        save_animation(name)
    build_state_sheet()
    print(f"Built mascot assets in {OUT_DIR}")


if __name__ == "__main__":
    main()
