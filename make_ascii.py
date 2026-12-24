#!/usr/bin/env python3
"""Turn a photo into the ASCII portrait used on the profile card.

Run it once on your own computer; only the text it writes (ascii.txt and ascii_light.txt)
goes in the repo, never the photo itself. Then rebuild the card with build_svg.py.

    python3 make_ascii.py photo.png            # writes ascii.txt and ascii_light.txt
    python3 make_ascii.py photo.png --preview  # also prints the dark-card version

How it works:
- The plain light-blue backdrop is found by colour and left blank.
- The head outline is smoothed (a morphological opening, stronger on the upper left),
  which flattens stray tufts of hair.
- Brightness is sampled from slightly inside the outline, so rim light on the hair is ignored.
- Each cell's brightness is mixed with its rank among all cells and with local contrast,
  so brows, eyes and mouth stand out, then mapped onto a short ramp of characters.
- Dark card: bright skin gets dense characters. Light card: dark hair gets dense characters.

Needs Pillow and NumPy (pip install pillow numpy).
"""
import argparse
import os

import numpy as np
from PIL import Image, ImageFilter, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
RAMP = " .'`,:;!|ijlkHM%@"   # sparse to dense; the space is only used for the background
COLS, ROWS = 40, 25            # matches the card: 25 lines, 20 px apart
CELL_ASPECT = 20 / 9.6         # line height / character width of a 16 px monospace font


def blur2d(a, sigma):
    r = max(1, int(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    p = np.pad(a, r, mode="edge")
    p = np.apply_along_axis(lambda row: np.convolve(row, k, mode="valid"), 1, p)
    p = np.apply_along_axis(lambda col: np.convolve(col, k, mode="valid"), 0, p)
    return p


def head_mask(rgb, open_px, blur_px, left_open_px):
    a = np.asarray(rgb).astype(np.float32)
    r, b = a[..., 0], a[..., 2]
    bg = (b > 150) & (b - r > 18)  # the backdrop: bright, and clearly bluer than red
    fg = Image.fromarray(np.where(bg, 0, 255).astype(np.uint8))
    # The opening removes anything thinner than open_px (stray hair).
    fg = fg.filter(ImageFilter.MinFilter(open_px)).filter(ImageFilter.MaxFilter(open_px))
    if left_open_px:
        # A stronger opening on the upper left only, where the hair sticks up.
        strong = fg.filter(ImageFilter.MinFilter(left_open_px)).filter(ImageFilter.MaxFilter(left_open_px))
        w, h = fg.size
        s = np.asarray(strong).copy()
        f = np.asarray(fg).copy()
        region = np.zeros_like(f, dtype=bool)
        region[: int(h * 0.42), : int(w * 0.52)] = True
        f[region] = np.minimum(f[region], s[region])
        fg = Image.fromarray(f)
    fg = fg.filter(ImageFilter.GaussianBlur(blur_px))
    return fg.point(lambda v: 255 if v >= 128 else 0)


def to_ascii(path, a):
    cols, rows = a.cols, a.rows
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    left_open = 0
    if a.left_open:
        left_open = a.left_open | 1
    mask = head_mask(img, a.open | 1, a.blur, left_open)
    gray = img.convert("L")

    # Crop to the frame, then to the shape the text block will have.
    w, h = img.size
    l, t, r, b = a.crop
    box = [int(l * w), int(t * h), int(r * w), int(b * h)]
    target = cols / (rows * CELL_ASPECT)
    bw, bh = box[2] - box[0], box[3] - box[1]
    if bw / bh > target:
        nw = int(bh * target)
        cx = (box[0] + box[2]) // 2
        box[0], box[2] = cx - nw // 2, cx - nw // 2 + nw
    else:
        box[3] = box[1] + int(bw / target)
    gray, mask = gray.crop(box), mask.crop(box)

    # Sharpen at an intermediate size so eyes, brows and mouth survive the downscale.
    cw, ch = 8, 16
    mid = (cols * cw, rows * ch)
    g = gray.resize(mid, Image.LANCZOS)
    if a.sharpen:
        g = g.filter(ImageFilter.UnsharpMask(radius=3, percent=a.sharpen, threshold=2))
    gm = np.asarray(g).astype(np.float32) / 255
    mask_mid = mask.resize(mid, Image.BOX)
    mm = (np.asarray(mask_mid).astype(np.float32) / 255 >= 0.5).astype(np.float32)
    if a.erode:
        inner = mask_mid.filter(ImageFilter.MinFilter(a.erode | 1))
        sm = (np.asarray(inner).astype(np.float32) / 255 >= 0.5).astype(np.float32)
    else:
        sm = mm
    m = mm.reshape(rows, ch, cols, cw).sum(axis=(1, 3)) / (ch * cw)
    ss = sm.reshape(rows, ch, cols, cw).sum(axis=(1, 3))
    gs_in = (gm * sm).reshape(rows, ch, cols, cw).sum(axis=(1, 3))
    gs_all = (gm * mm).reshape(rows, ch, cols, cw).sum(axis=(1, 3))
    ms_all = mm.reshape(rows, ch, cols, cw).sum(axis=(1, 3))
    g = np.where(ss >= 8, gs_in / np.maximum(ss, 1), gs_all / np.maximum(ms_all, 1))

    fg = m >= 0.5
    lo, hi = np.percentile(g[fg], [3, 97])
    lin = np.clip((g - lo) / max(hi - lo, 1e-6), 0, 1)
    vals = np.sort(g[fg])
    rank = np.searchsorted(vals, g, side="right") / len(vals)
    v = (1 - a.eq) * lin + a.eq * rank
    if a.local:
        f = fg.astype(np.float32)
        nb = blur2d(v * f, a.sigma) / np.maximum(blur2d(f, a.sigma), 1e-6)
        d = (v - nb) * f
        sd = d[fg].std() + 1e-6
        v = np.clip((1 - a.local) * v + a.local * (0.5 + 0.22 * d / sd), 0, 1)
    v = v ** a.gamma

    n = len(RAMP) - 1
    dark, light = [], []
    for y in range(rows):
        dr, lr = [], []
        for x in range(cols):
            if not fg[y, x]:
                dr.append(" ")
                lr.append(" ")
                continue
            dr.append(RAMP[1 + min(n - 1, int(v[y, x] * n))])
            lr.append(RAMP[1 + min(n - 1, int((1 - v[y, x]) * n))])
        dark.append("".join(dr).rstrip())
        light.append("".join(lr).rstrip())
    return dark, light


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("photo")
    p.add_argument("--out-dir", default=HERE)
    p.add_argument("--cols", type=int, default=COLS)
    p.add_argument("--rows", type=int, default=ROWS)
    p.add_argument("--crop", type=lambda v: [float(x) for x in v.split(",")], default=[0.10, 0.07, 0.90, 0.83],
                   help="left,top,right,bottom as fractions of the photo, to frame the head")
    p.add_argument("--open", type=int, default=21, help="px; hair thinner than this is smoothed away")
    p.add_argument("--left-open", type=int, default=61, help="px; stronger smoothing on the upper left (0 = off)")
    p.add_argument("--blur", type=float, default=6, help="px; rounds the outline")
    p.add_argument("--erode", type=int, default=25, help="px; how far inside the outline to sample (rim light)")
    p.add_argument("--eq", type=float, default=0.5, help="0-1; weight of the rank (equalised) brightness")
    p.add_argument("--local", type=float, default=0.5, help="0-1; weight of local contrast")
    p.add_argument("--sigma", type=float, default=2.0, help="cells; neighbourhood size for local contrast")
    p.add_argument("--gamma", type=float, default=0.9, help="above 1 darkens, below 1 brightens")
    p.add_argument("--sharpen", type=int, default=120, help="unsharp-mask percent (0 = off)")
    p.add_argument("--preview", action="store_true")
    a = p.parse_args()

    dark, light = to_ascii(a.photo, a)
    for name, lines in (("ascii.txt", dark), ("ascii_light.txt", light)):
        with open(os.path.join(a.out_dir, name), "w") as f:
            f.write("\n".join(lines) + "\n")
    if a.preview:
        print("\n".join(dark))
    print(f"wrote ascii.txt and ascii_light.txt in {a.out_dir} ({a.cols}x{a.rows})")


if __name__ == "__main__":
    main()
