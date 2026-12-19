"""Daytime review overlay using the night video's shared drawing primitives."""
from collections import defaultdict, deque
import math

import cv2
import numpy as np
from PIL import Image, ImageDraw

from verify.annotate_video import (ACCENT, COLORS, HEIGHT, INK, MUTED, WHITE, WIDTH,
                                   font, label_box, ring)


class DaytimeOverlay:
    def __init__(self, tracks, fps, count, enhanced=False):
        self.coverage = {f"T{i}": len(track) / (track[-1][0] - track[0][0] + 1)
                         for i, track in enumerate(tracks, 1)}
        self.trails = defaultdict(lambda: deque(maxlen=max(2, round(4 * fps))))
        self.count = count
        self.enhanced = enhanced

    def color(self, name):
        coverage = self.coverage[name]
        level = "high" if coverage >= .8 else "medium" if coverage >= .55 else "low"
        return COLORS[level]

    def draw(self, image, index, stamp, rows, utc_aligned=False):
        # Keep detections in native coordinates; only the review image is scaled.
        scale = min(WIDTH / image.width, (HEIGHT - 54 - 75) / image.height)
        size = round(image.width * scale), round(image.height * scale)
        offset = (WIDTH - size[0]) // 2, 54 + (HEIGHT - 54 - 75 - size[1]) // 2
        canvas = Image.new("RGB", (WIDTH, HEIGHT), INK)
        canvas.paste(image.resize(size, Image.Resampling.LANCZOS), offset)
        active = {name: (round((u + .5) * scale - .5) + offset[0],
                         round((v + .5) * scale - .5) + offset[1], observed)
                  for _, u, v, name, observed in rows}
        occupied = [(x-21, y-21, x+21, y+21) for x, y, _ in active.values()]
        crops = []
        for _, u, v, name, observed in sorted(rows, key=lambda row: row[3]):
            if len(crops) == 4:
                break
            left = WIDTH - 290 - 280 * len(crops)
            if any(left-30 <= x <= left+294 and y >= 765 for x, y, _ in active.values()):
                continue
            # Enlarge native pixels, before drawing any track marks.
            x, y = round(u), round(v)
            crop = image.crop((x-33, y-19, x+33, y+19))
            if self.enhanced and observed:
                gray = np.asarray(crop.convert("L"))
                local = gray.astype(np.int16) - cv2.GaussianBlur(gray, (0, 0), 3).astype(np.int16)
                crop = Image.fromarray(np.uint8(np.clip(128 + local * 8, 0, 255))).convert("RGB")
                crop = crop.resize((264, 152), Image.Resampling.NEAREST)
            else:
                crop = crop.resize((264, 152), Image.Resampling.BICUBIC)
            crops.append((name, left, crop, observed))
            occupied.append((left, 807, left+264, 994))

        draw = ImageDraw.Draw(canvas, "RGBA")
        for name in list(self.trails):
            if name not in active:
                del self.trails[name]
        for name, (x, y, observed) in active.items():
            color = self.color(name)
            path = self.trails[name]
            path.append((x, y))
            points = [p for p in path if math.dist(p, (x, y)) >= 16]
            if len(points) >= 2:
                draw.line(points, (*INK, 180), width=5)
                draw.line(points, color, width=2)
            box = label_box(x, y, occupied)
            occupied.append(box)
            a, b, r, bottom = box
            near = min(max(x, a), r), min(max(y, b), bottom)
            distance = math.dist((x, y), near)
            if distance > 17:
                edge = (x + 16*(near[0]-x)/distance, y + 16*(near[1]-y)/distance)
                draw.line([edge, near], color, width=2)
            ring(draw, x, y, color, observed)
            draw.rounded_rectangle(box, radius=7, fill=(*INK, 235), outline=color, width=2)
            draw.text((a+10, b+18), name, fill=color, font=font(21), anchor="lm")
            draw.text((r-10, b+18), f"{self.coverage[name]:.0%} obs", fill=WHITE, font=font(17), anchor="rm")

        for name, left, crop, observed in crops:
            color = self.color(name)
            canvas.paste(crop, (left, 840))
            draw.rectangle((left, 806, left+263, 840), fill=INK)
            draw.rectangle((left, 806, left+263, 992), outline=color, width=2)
            draw.text((left+11, 823), name, fill=color, font=font(19), anchor="lm")
            caption = "4x DETAIL" if observed else "4x / INTERPOLATED"
            if self.enhanced and observed:
                caption = "4x / LOCAL CONTRAST"
            draw.text((left+250, 823), caption, fill=MUTED, font=font(13 if self.enhanced else 15), anchor="rm")

        draw.rectangle((0, 0, WIDTH, 54), fill=INK)
        draw.text((26, 29), "UTC" if utc_aligned else "VIDEO TIME", fill=ACCENT, font=font(21), anchor="lm")
        if utc_aligned:
            display = stamp[:23].replace("T", "  ") + "Z"
        else:
            seconds = float(stamp)
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            display = f"{int(hours):02d}:{int(minutes):02d}:{seconds:06.3f}  |  UTC pending"
        draw.text((92 if utc_aligned else 170, 29), display, fill=WHITE, font=font(23), anchor="lm")
        draw.text((WIDTH-184, 29), "IE421    /    DAY VIDEO", fill=MUTED, font=font(19), anchor="rm")
        draw.text((WIDTH-26, 29), f"{len(active)} ACTIVE", fill=ACCENT, font=font(21), anchor="rm")
        if self.enhanced:
            draw.text((WIDTH // 2, 29), "EXPLORATORY LOW-CONTRAST", fill=MUTED, font=font(17), anchor="mm")

        draw.rectangle((0, 1005, WIDTH, HEIGHT), fill=INK)
        for x, observed, caption in ((38, True, "Observed"), (208, False, "Interpolated")):
            ring(draw, x, 1041, WHITE, observed, 13)
            draw.text((x+24, 1040), caption, fill=WHITE, font=font(20), anchor="lm")
        draw.text((505, 1040), "OBSERVED COVERAGE", fill=MUTED, font=font(17), anchor="lm")
        for x, level, label in ((754, "high", "80%+"), (895, "medium", "55–79%"), (1060, "low", "<55%")):
            draw.ellipse((x, 1034, x+13, 1047), fill=COLORS[level])
            draw.text((x+24, 1040), label, fill=WHITE, font=font(20), anchor="lm")
        draw.text((WIDTH-26, 1040), f"FRAME   {index+1:,} / {self.count:,}", fill=WHITE, font=font(20), anchor="rm")
        draw.rectangle((0, HEIGHT-4, round(WIDTH*(index+1)/self.count), HEIGHT), fill=ACCENT)
        return canvas
