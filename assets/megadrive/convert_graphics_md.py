"""Convert arcade Xevious graphics to Mega Drive format.

Inputs (assets/amiga): xevious_gfx.c, bg_tile_clut.json, sprite_tile_clut.json
Outputs (src/megadrive):
  graphics_md.68k        equates, palettes, .incbin hooks
  gfx_bg_patterns.bin    resident game bg patterns (32B 4bpp tiles)
  gfx_title_patterns.bin title-mode bg patterns (loaded into the sprite pool)
  gfx_bg_combo.bin       64K words: (clut7<<9 | code9) -> nametable word (0=unused)
  gfx_sprite_frames.bin  unique 16x16 frames, 128B each (MD sprite tile order)
  gfx_sprite_combo.bin   64K words: (clut7<<9 | sprite9) -> frame descriptor (0xFFFF=unused)
  gfx_fg_chars.bin       256 x 8 bytes, 1bpp char rows
  gfx_fg_color_map.bin   64 bytes: arcade fg colour -> PAL0 slot (1..15)
Also dumps PNG preview sheets in assets/megadrive/dumps for visual checks.

--tate: the tate (vertical-monitor) build. The arcade graphics in
xevious_gfx.c are upright for the 224x288 portrait screen; the tate build
shows the arcade's native 288x224 raster (the player turns the TV 90 degrees
clockwise, like the arcade monitor), so every pattern is turned back 90
degrees counter-clockwise before anything else. The outputs go to
src/megadrive/tate and src/sega32x/src/tate; build_md.py / build_32x.py with
"tate" put those folders first on the include path.

Combo table word formats:
  bg:     0x8000 + (pal<<13) + (vflip<<12) + (hflip<<11) + tile_index (tile in
          VRAM tiles; pal = MD palette line 1-3, bits 14-13 as in a nametable
          word; 0x0000 = unused combo). Title combos are PAL1 (title palette)
          and their tile_index is relative to the sprite-pool base.
  sprite: (vflip<<15) + (hflip<<14) + (pal<<13) + frame_id  (0xFFFF = unused;
          pal: 0 -> PAL2, 1 -> PAL3)
"""
import ast, json, os, re, sys, collections
from PIL import Image

TATE = "--tate" in sys.argv[1:]

this_dir = os.path.dirname(os.path.abspath(__file__))
amiga_dir = os.path.join(this_dir, "..", "amiga")
out_dir = os.path.normpath(os.path.join(this_dir, "..", "..", "src", "megadrive",
                                        *(["tate"] if TATE else [])))
dump_dir = os.path.join(this_dir, "dumps", *(["tate"] if TATE else []))
# 32X outputs: folder, and the same folder as the SH-2 build's .incbin sees it
sega_sub = "src/tate" if TATE else "src"

TITLE_TILES = set(range(416, 512)) | {240, 241, 242, 243, 244, 245, 246, 247, 248, 249}
TRANSPARENT = (255, 0, 255)

# ---------------- parsing ----------------

def parse_gfx_c(path):
    block_dict = {}
    with open(path) as f:
        block, name, started = [], "", False
        for line in f:
            if "uint8" in line:
                if block:
                    block_dict[name] = ast.literal_eval("".join(block).strip().strip(";"))
                    block = []
                started = True
                name = line.split()[1].split("[")[0]
            elif started:
                line = re.sub("//.*", "", line)
                block.append(line.replace("{", "[").replace("}", "]"))
        if block:
            block_dict[name] = ast.literal_eval("".join(block).strip().strip(";"))
    return block_dict

def load_usage(path):
    with open(path) as f:
        return {int(k): sorted(v) for k, v in json.load(f).items()}

# ---------------- colour helpers ----------------

def md_round(rgb):
    """round an 8-bit RGB tuple to the nearest MD-representable colour"""
    return tuple(round(round(c * 7 / 255) * 255 / 7) for c in rgb)

def md_cram(rgb):
    """MD CRAM word 0000BBB0GGG0RRR0 from an (already rounded) RGB tuple"""
    r, g, b = (round(c * 7 / 255) for c in rgb)
    return (b << 9) | (g << 5) | (r << 1)

def quantize_colors(colors, target):
    """map a set of RGB colours onto <= target colours (PIL median cut).
    returns dict orig -> reduced (all MD-rounded)."""
    colors = sorted(set(colors))
    if len(colors) <= target:
        return {c: c for c in colors}
    strip = Image.new("RGB", (len(colors), 1))
    for i, c in enumerate(colors):
        strip.putpixel((i, 0), c)
    reduced = strip.quantize(colors=target, dither=0).convert("RGB")
    return {c: md_round(reduced.getpixel((i, 0))) for i, c in enumerate(colors)}

# ---------------- joint palette optimisation ----------------
# The Mega Drive has 4 lines of 15 colours. PAL0 belongs to the fg/HUD text and
# PAL1 is swapped for the title palette on menu screens, so the in-game
# graphics share PAL1-PAL3: every game bg tile combo picks the line (1, 2 or 3)
# that shows it best, every sprite clut picks PAL2 or PAL3 (never PAL1: it
# changes on the title). Each line holds only colours that occur in the arcade
# palette - nothing is invented - chosen to minimise the perceptual error
# (CIELAB dE) summed over every pixel of every used combo. This replaced an
# unweighted median cut that turned the grey metal sprites yellow/blue, the
# Solvalou's blue teal, and left 4 sprite slots unused.

def _srgb_lin(u):
    u /= 255.0
    return ((u + 0.055) / 1.055) ** 2.4 if u > 0.04045 else u / 12.92

def rgb_to_lab(c):
    r, g, b = (_srgb_lin(v) for v in c)
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    fx, fy, fz = f(x), f(y), f(z)
    return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))

_lab_cache = {}
def lab_dist(a, b):
    key = (a, b)
    d = _lab_cache.get(key)
    if d is None:
        la, lb = rgb_to_lab(a), rgb_to_lab(b)
        d = sum((x - y) ** 2 for x, y in zip(la, lb)) ** 0.5
        _lab_cache[key] = d
    return d

def nearest(col, cols):
    return min(cols, key=lambda p: (lab_dist(col, p), p))

def hist_err(hist, cols):
    if not hist:
        return 0.0
    if not cols:
        return float("inf")
    return sum(n * min(lab_dist(c, p) for p in cols) for c, n in hist.items())

def choose_colours(hist, k=15, fixed=()):
    """weighted k-medoids: <= k colours, all taken from the histogram itself;
    the colours in `fixed` are always kept"""
    cands = sorted(hist)
    cols = list(fixed)
    while len(cols) < min(k, len(cands)):
        cols.append(min((c for c in cands if c not in cols),
                        key=lambda c: (hist_err(hist, cols + [c]), c)))
    improved = True
    while improved:
        improved = False
        base = hist_err(hist, cols)
        for i in range(len(fixed), len(cols)):
            for c in cands:
                if c in cols:
                    continue
                trial = cols[:i] + [c] + cols[i + 1:]
                e = hist_err(hist, trial)
                if e < base - 1e-9:
                    cols, base, improved = trial, e, True
    return sorted(cols)

def optimise_palettes(items, n_lines=3, restarts=16, iters=16, caps=None):
    """items: list of (histogram, allowed_lines). Alternates between choosing
    each line's colours (at most caps[i] each) and moving every item to its best
    allowed line, from several deterministic random starts.
    Returns (lines, assignment)."""
    caps = caps or [15] * n_lines
    import random
    best = None
    for seed in range(restarts):
        rnd = random.Random(seed)
        asg = [rnd.choice(allowed) for _, allowed in items]
        lines = None
        for _ in range(iters):
            hists = [collections.Counter() for _ in range(n_lines)]
            for (hist, _), a in zip(items, asg):
                hists[a].update(hist)
            lines = [choose_colours(h, caps[i]) for i, h in enumerate(hists)]
            new = [min(allowed, key=lambda i: (hist_err(hist, lines[i]), i))
                   for hist, allowed in items]
            if new == asg:
                break
            asg = new
        total = sum(hist_err(h, lines[a]) for (h, _), a in zip(items, asg))
        if best is None or total < best[0]:
            best = (total, lines, asg)
    return best[1], best[2]

# ---------------- pattern helpers ----------------

def flip_h(px, w, h):
    return tuple(px[r * w + (w - 1 - c)] for r in range(h) for c in range(w))

def flip_v(px, w, h):
    return tuple(px[(h - 1 - r) * w + c] for r in range(h) for c in range(w))

def canon(px, w, h):
    """canonical form under flips: returns (canonical, hflip, vflip) where
    px == flip(canonical, hflip, vflip)"""
    fh = flip_h(px, w, h)
    fv = flip_v(px, w, h)
    fhv = flip_v(fh, w, h)
    cands = [(tuple(px), 0, 0), (fh, 1, 0), (fv, 0, 1), (fhv, 1, 1)]
    best = min(cands, key=lambda t: t[0])
    return best

def rot_ccw(px, n):
    """turn an n x n pattern 90 degrees counter-clockwise (portrait -> the
    arcade's native raster): out(x, y) = in(n-1-y, x)"""
    return [px[x * n + (n - 1 - y)] for y in range(n) for x in range(n)]

def load_font(size):
    for path in ("C:/Windows/Fonts/arialbd.ttf",
                 "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
                 "/usr/share/fonts/TTF/LiberationSans-Bold.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"):
        try:
            from PIL import ImageFont
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    from PIL import ImageFont
    return ImageFont.load_default()

def tile_4bpp(slots8x8):
    """pack 64 pixel slot values (0-15) into 32 bytes of MD 4bpp"""
    out = bytearray()
    for i in range(0, 64, 2):
        out.append((slots8x8[i] << 4) | slots8x8[i + 1])
    return bytes(out)

def frame_to_md_tiles(slots16):
    """16x16 slot values -> 128 bytes: MD sprite tile order
    (top-left, bottom-left, top-right, bottom-right)"""
    tiles = []
    for tx in (0, 1):
        for ty in (0, 1):
            t = []
            for r in range(8):
                for c in range(8):
                    t.append(slots16[(ty * 8 + r) * 16 + tx * 8 + c])
            tiles.append(tile_4bpp(t))
    return b"".join(tiles)

# ---------------- main ----------------

def main():
    os.makedirs(dump_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    gfx = parse_gfx_c(os.path.join(amiga_dir, "xevious_gfx.c"))
    palette = [tuple(c) for c in gfx["palette"]]
    bg_cluts = gfx["bg_tile_clut"]
    sprite_cluts = gfx["sprite_clut"]
    bg_tiles = gfx["bg_tile"]
    sprites = gfx["sprite"]
    fg_tiles = gfx["fg_tile"]
    if TATE:
        bg_tiles = [rot_ccw(t, 8) for t in bg_tiles]
        sprites = [rot_ccw(t, 16) for t in sprites]
        fg_tiles = [rot_ccw(t, 8) for t in fg_tiles]

    bg_usage = load_usage(os.path.join(amiga_dir, "bg_tile_clut.json"))
    sprite_usage = load_usage(os.path.join(amiga_dir, "sprite_tile_clut.json"))

    report = []

    # ---------- BG (game + title) ----------
    def bake_bg(tile, clut):
        cl = bg_cluts[clut]
        px = bg_tiles[tile]
        return tuple(md_round(palette[cl[p]]) for p in px)

    game_combos, title_combos = [], []
    game_colors, title_colors = set(), set()
    for tile, cluts in bg_usage.items():
        for clut in cluts:
            baked = bake_bg(tile, clut)
            if tile in TITLE_TILES:
                title_combos.append((tile, clut, baked))
                title_colors.update(baked)
            else:
                game_combos.append((tile, clut, baked))
                game_colors.update(baked)

    black = (0, 0, 0)
    tmap = quantize_colors(title_colors - {black}, 15)
    tmap[black] = black

    # palette line 1, slot 0 = black (transparent -> backdrop, set black)
    def build_pal(cmap):
        cols = sorted(set(cmap.values()) - {black})
        assert len(cols) <= 15, len(cols)
        slot = {black: 0}
        for i, c in enumerate(cols, start=1):
            slot[c] = i
        return slot, [black] + cols + [black] * (15 - len(cols))

    tslot, tpal = build_pal(tmap)
    report.append(f"bg title colors (from {len(title_colors)})")

    def dedup_patterns(combos, cmap, slot):
        patterns = []          # list of 32-byte tiles
        pattern_ids = {}
        combo_entries = {}     # (tile,clut) -> (idx, hf, vf)
        for tile, clut, baked in combos:
            slots = tuple(slot[cmap[c]] for c in baked)
            can, hf, vf = canon(slots, 8, 8)
            pid = pattern_ids.get(can)
            if pid is None:
                pid = len(patterns)
                pattern_ids[can] = pid
                patterns.append(tile_4bpp(can))
            combo_entries[(tile, clut)] = (pid, hf, vf)
        return patterns, combo_entries

    t_patterns, t_entries = dedup_patterns(title_combos, tmap, tslot)
    report.append(f"bg title: {len(title_combos)} combos -> {len(t_patterns)} patterns "
                  f"({len(t_patterns)*32} bytes)")

    # ---------- sprites ----------
    def bake_sprite(idx, clut):
        cl = sprite_cluts[clut]
        px = sprites[idx]
        return tuple(TRANSPARENT if cl[p] >= 128 else md_round(palette[cl[p]])
                     for p in px)

    sp_combos = []
    clut_cols = collections.defaultdict(set)
    for idx, cluts in sprite_usage.items():
        if idx >= len(sprites):
            continue
        for clut in cluts:
            baked = bake_sprite(idx, clut)
            sp_combos.append((idx, clut, baked))
            clut_cols[clut].update(c for c in baked if c != TRANSPARENT)

    # ---------- Andor Genesis glow: one CRAM entry instead of frame swaps ----------
    # The core cycles andor_genesis_colour through cluts 2,3,4,5,6,5,4,3 every
    # 8 frames (cycle_andor_genesis_colour, xevious_main.68k). Those cluts differ
    # in ONE pixel value (a red that pulses down to black); as separate frames the
    # Andor re-uploaded ~27 frames per step, flooding the VRAM sprite pool and the
    # vblank DMA. Its frames now map that value to PAL3 slot 15 and the vblank
    # writes the current red there (md_andor_glow): one frame set, no uploads.
    ANDOR_CYCLE = (2, 3, 4, 5, 6)
    glow_values = [v for v in range(len(sprite_cluts[ANDOR_CYCLE[0]]))
                   if len({sprite_cluts[c][v] for c in ANDOR_CYCLE}) > 1]
    assert len(glow_values) == 1, glow_values
    GLOW_VALUE = glow_values[0]
    GLOW_SLOT = 15                      # PAL3 slot 15 (CRAM entry 63)
    andor_codes = {idx for idx, cl in sprite_usage.items()
                   if idx < len(sprites) and set(ANDOR_CYCLE) <= set(cl)}
    GLOW = ("glow",)

    def is_glow(idx, clut):
        return idx in andor_codes and clut in ANDOR_CYCLE

    def bake_md(idx, clut, baked):
        if not is_glow(idx, clut):
            return baked
        return tuple(GLOW if p == GLOW_VALUE else c for p, c in zip(sprites[idx], baked))

    glow_rgb = [md_round(palette[sprite_cluts[c][GLOW_VALUE]]) for c in ANDOR_CYCLE]
    report.append(f"Andor glow: {len(andor_codes)} sprite codes x cluts {ANDOR_CYCLE}, "
                  f"value {GLOW_VALUE} -> PAL3 slot {GLOW_SLOT}")

    # ---------- joint palette optimisation (game bg + sprites) ----------
    def hist_of(pixels, drop):
        h = collections.Counter(pixels)
        for d in drop:
            h.pop(d, None)
        return h

    # line index 0/1/2 = PAL1/PAL2/PAL3. bg black is slot 0 (backdrop) in every
    # line; sprite black is an opaque colour and needs a slot.
    items, item_keys = [], []
    for tile, clut, baked in game_combos:
        items.append((hist_of(baked, (black,)), (0, 1, 2)))
        item_keys.append(("bg", (tile, clut)))
    for clut in sorted(clut_cols):
        h = collections.Counter()
        for idx, c2, baked in sp_combos:
            if c2 == clut and not is_glow(idx, c2):
                h.update(px for px in baked if px != TRANSPARENT)
        if h:
            items.append((h, (1, 2)))
            item_keys.append(("sp", clut))
    hg = collections.Counter()            # the Andor's glow frames: PAL3 only
    for idx, clut, baked in sp_combos:
        if is_glow(idx, clut):
            hg.update(px for px in bake_md(idx, clut, baked) if px not in (TRANSPARENT, GLOW))
    items.append((hg, (2,)))
    item_keys.append(("sp-glow", None))
    lines, line_of = optimise_palettes(items, caps=(15, 15, 14))
    bg_line = {k: a for (kind, k), a in zip(item_keys, line_of) if kind == "bg"}
    clut_pal = {k: a - 1 for (kind, k), a in zip(item_keys, line_of) if kind == "sp"}

    def err_report(*kinds):
        tot = sum(hist_err(h, lines[a]) for (h, _), (k2, _), a
                  in zip(items, item_keys, line_of) if k2 in kinds)
        px = sum(sum(h.values()) for (h, _), (k2, _) in zip(items, item_keys) if k2 in kinds)
        return tot / max(1, px)
    report.append("palettes: game bg mean dE %.2f, sprites mean dE %.2f; "
                  "bg combos per line PAL1/2/3 = %s" % (
                      err_report("bg"), err_report("sp", "sp-glow"),
                      "/".join(str(sum(1 for a in bg_line.values() if a == i))
                               for i in range(3))))

    # PAL1: bg only (slot 0 = backdrop black)
    gslot = {black: 0}
    for i, c in enumerate(lines[0], start=1):
        gslot[c] = i
    gpal = [black] + lines[0] + [black] * (15 - len(lines[0]))

    def build_sp_pal(cols):
        # slot 0 is the hardware-transparent entry, colours start at slot 1, so
        # the emitted palette MUST lead with black -> 16 words total. Without it
        # every slot is off by one (and PAL3 lands a CRAM entry early), which
        # turns e.g. the silver Toroid ring red. (Mirrors build_pal for bg.)
        slot = {}
        for i, c in enumerate(cols, start=1):
            slot[c] = i
        return slot, [black] + list(cols) + [black] * (15 - len(cols))

    sslot = [None, None]
    spal = [None, None]
    sslot[0], spal[0] = build_sp_pal(lines[1])
    sslot[1], spal[1] = build_sp_pal(lines[2])
    assert len(lines[2]) <= GLOW_SLOT - 1
    spal[1][GLOW_SLOT] = glow_rgb[0]       # boot value; md_andor_glow rewrites it
    line_slot = [gslot, sslot[0], sslot[1]]

    # game bg patterns: dedup per (line, canonical pixels)
    g_patterns, g_entries, g_ids = [], {}, {}
    for tile, clut, baked in game_combos:
        a = bg_line[(tile, clut)]
        slots = tuple(0 if c == black else line_slot[a][nearest(c, lines[a])]
                      for c in baked)
        can, hf, vf = canon(slots, 8, 8)
        pid = g_ids.get(can)
        if pid is None:
            pid = len(g_patterns)
            g_ids[can] = pid
            g_patterns.append(tile_4bpp(can))
        g_entries[(tile, clut)] = (pid, a + 1, hf, vf)
    report.append(f"bg game: {len(game_combos)} combos -> {len(g_patterns)} patterns "
                  f"({len(g_patterns)*32} bytes)")

    frames = []
    frames32x = []          # parallel to frames (same fid): 8bpp full arcade colour
    frame_ids = {}
    sp_entries = {}
    extras32x, extra_ids32x, sp_entries32x = [], {}, {}
    for idx, clut, baked in sp_combos:
        glow = is_glow(idx, clut)
        pal = 1 if glow else clut_pal.get(clut, 0)   # all-transparent cluts: any line
        slots = tuple(0 if c == TRANSPARENT else GLOW_SLOT if c == GLOW
                      else sslot[pal][nearest(c, lines[pal + 1])]
                      for c in bake_md(idx, clut, baked))
        can, hf, vf = canon(slots, 16, 16)
        key = (pal, can)
        fid = frame_ids.get(key)
        if fid is None:
            fid = len(frames)
            frame_ids[key] = fid
            frames.append(frame_to_md_tiles(can))
            # 32X target: the same frame in 8bpp with the EXACT arcade colours
            # (pixel = arcade palette idx + 1; 0 = transparent), canonicalised to
            # match `can` so it shares the MD frame id (the 68000 resolves once).
            cl = sprite_cluts[clut]
            arc = [0 if cl[p] >= 128 else cl[p] + 1 for p in sprites[idx]]
            if hf:
                arc = list(flip_h(arc, 16, 16))
            if vf:
                arc = list(flip_v(arc, 16, 16))
            frames32x.append(bytes(arc))
        sp_entries[(idx, clut)] = (fid, pal, hf, vf)
        if glow:
            # 32X: no VRAM streaming there, so keep one frame per clut with the
            # exact arcade colours (its own combo table, extra frame ids)
            cl = sprite_cluts[clut]
            arc = [0 if cl[p] >= 128 else cl[p] + 1 for p in sprites[idx]]
            if hf:
                arc = list(flip_h(arc, 16, 16))
            if vf:
                arc = list(flip_v(arc, 16, 16))
            k = bytes(arc)
            x = extra_ids32x.get(k)
            if x is None:
                x = len(extras32x)
                extra_ids32x[k] = x
                extras32x.append(k)
            sp_entries32x[(idx, clut)] = (("x", x), pal, hf, vf)
        else:
            sp_entries32x[(idx, clut)] = (fid, pal, hf, vf)
    report.append(f"sprites: {len(sp_combos)} combos -> {len(frames)} frames "
                  f"({len(frames)*128} bytes)")

    # ---------- 32X sprite assets (8bpp + full arcade palette, by MD frame id) ----------
    sega_dir = os.path.normpath(os.path.join(this_dir, "..", "..", "src", "sega32x", sega_sub))
    if os.path.isdir(os.path.join(this_dir, "..", "..", "src", "sega32x")):
        os.makedirs(sega_dir, exist_ok=True)
        pal32x = bytearray()
        for r, g, b in palette:                       # arcade 8-bit RGB -> 32X 5:5:5
            w = ((r >> 3) & 0x1F) | (((g >> 3) & 0x1F) << 5) | (((b >> 3) & 0x1F) << 10)
            pal32x += bytes((w >> 8, w & 0xFF))       # big-endian for the SH-2
        with open(os.path.join(sega_dir, "gfx_32x_palette.bin"), "wb") as f:
            f.write(bytes(pal32x))
        with open(os.path.join(sega_dir, "gfx_32x_sprites.bin"), "wb") as f:
            f.write(b"".join(frames32x) + b"".join(extras32x))
        with open(os.path.join(sega_dir, "gfx_32x_data.s"), "w") as f:
            f.write("! generated by assets/megadrive/convert_graphics_md.py - DO NOT EDIT\n")
            f.write(f"! {len(palette)} arcade colours, {len(frames32x) + len(extras32x)} sprite frames"
                    " (8bpp, numbered by MD frame id)\n\n")
            f.write("    .global _gfx_32x_palette\n")
            f.write("    .global _gfx_32x_sprites\n")
            f.write("    .global _gfx_32x_nframes\n\n")
            f.write("    .section .rodata\n\n")
            f.write(f"    .align 2\n_gfx_32x_palette:\n    .incbin \"{sega_sub}/gfx_32x_palette.bin\"\n\n")
            f.write(f"    .align 2\n_gfx_32x_sprites:\n    .incbin \"{sega_sub}/gfx_32x_sprites.bin\"\n\n")
            f.write("    .align 2\n_gfx_32x_nframes:\n    .long " + str(len(frames32x) + len(extras32x)) + "\n")
        report.append(f"32X: {len(frames32x) + len(extras32x)} frames "
                      f"({(len(frames32x) + len(extras32x))*256} bytes), "
                      f"{len(palette)}-colour palette")

    # ---------- fg ----------
    # 6-bit colour indexes the arcade palette directly
    fg_colors = [md_round(palette[c & 0x7F]) if (c & 0x7F) < len(palette) else black
                 for c in range(64)]
    # 54 colours into 14 slots. Only a few colour codes ever reach the screen:
    # FG_SHOWN_CODES were read from fg_colorram on ares-for-ai over 7,000
    # frames of attract (title, hi-scores, demo) plus a game start, and 61 is
    # the HUD white (drawn by md_hud_render, not the fg layer). Those keep their
    # exact arcade colours; the 3 slots left go to the other codes by
    # perceptual k-medoids. The median cut this replaces turned the HUD red
    # (38) dark, its white into a pale yellow and the yellow logo (54) orange.
    FG_SHOWN_CODES = (54, 9, 38, 55, 53, 46, 49, 21, 6, 42, 61)
    shown = []
    for k in FG_SHOWN_CODES:
        if fg_colors[k] != black and fg_colors[k] not in shown:
            shown.append(fg_colors[k])
    assert len(shown) <= 14
    fhist = collections.Counter(c for c in fg_colors if c != black)
    fcols = choose_colours(fhist, 14, fixed=tuple(shown))
    fmap = {c: nearest(c, fcols) for c in set(fg_colors) - {black}}
    fmap[black] = black
    fcols = sorted(fcols)
    fslot = {black: 15}                  # black text gets the last slot
    for i, c in enumerate(fcols, start=1):
        fslot[c] = i
    fg_color_map = bytes(fslot[fmap[c]] for c in fg_colors)
    fg_pal = [black] + fcols + [black] * (14 - len(fcols)) + [black]
    report.append(f"fg: {len(set(fg_colors))} distinct colors -> {len(fcols)} slots")

    fg_bits = bytearray()
    for t in fg_tiles[:256]:
        for r in range(8):
            byte = 0
            for c in range(8):
                byte = (byte << 1) | (t[r * 8 + c] & 1)
            fg_bits.append(byte)

    # ---------- VRAM layout ----------
    N_BLANK = 1
    BG_BASE_TILE = N_BLANK
    n_bg = len(g_patterns)
    POOL_BASE_TILE = BG_BASE_TILE + n_bg
    # patterns area ends at the window NT (0xA000); the fg dynamic cache
    # lives at 0xB000-0xB7FF (64 tiles) - the hscroll table sits at 0xB800
    # and the SAT at 0xBC00, so the cache must not exceed 64 tiles
    FG_CACHE_TILES = 64
    total_tiles = 0xA000 // 32
    pool_tiles = total_tiles - POOL_BASE_TILE
    FG_CACHE_BASE = 0xB000 // 32
    assert pool_tiles >= len(t_patterns), (pool_tiles, len(t_patterns))
    assert pool_tiles >= 4 * 80, f"sprite pool too small: {pool_tiles} tiles"
    report.append(f"VRAM: bg {n_bg} tiles @{BG_BASE_TILE}, pool {pool_tiles} tiles "
                  f"@{POOL_BASE_TILE} ({pool_tiles//4} frames), fg cache @{FG_CACHE_BASE}")

    # ---------- combo tables ----------
    bg_combo = bytearray(2 * 65536)
    for (tile, clut), (pid, line, hf, vf) in g_entries.items():
        word = 0x8000 | (line << 13) | (vf << 12) | (hf << 11) | (BG_BASE_TILE + pid)
        idx = (clut << 9) | tile
        bg_combo[idx * 2] = word >> 8
        bg_combo[idx * 2 + 1] = word & 0xFF
    for (tile, clut), (pid, hf, vf) in t_entries.items():
        word = 0x8000 | (1 << 13) | (vf << 12) | (hf << 11) | (POOL_BASE_TILE + pid)
        idx = (clut << 9) | tile
        bg_combo[idx * 2] = word >> 8
        bg_combo[idx * 2 + 1] = word & 0xFF

    # Only cluts below SP_COMBO_CLUTS are stored (the highest used is 54); the
    # 68000 lookup treats any higher clut as unused. Keeps the MD ROM in 1 MB.
    SP_COMBO_CLUTS = 64
    assert all(clut < SP_COMBO_CLUTS for (_, clut) in sp_entries), "raise SP_COMBO_CLUTS"
    sp_combo = bytearray(b"\xFF" * (2 * 512 * SP_COMBO_CLUTS))
    for (idx, clut), (fid, pal, hf, vf) in sp_entries.items():
        word = (vf << 15) | (hf << 14) | (pal << 13) | fid
        i = (clut << 9) | idx
        sp_combo[i * 2] = word >> 8
        sp_combo[i * 2 + 1] = word & 0xFF
    sp_combo32x = bytearray(b"\xFF" * (2 * 512 * SP_COMBO_CLUTS))
    for (idx, clut), (fid, pal, hf, vf) in sp_entries32x.items():
        if isinstance(fid, tuple):
            fid = len(frames) + fid[1]
        assert fid < 0x800, "32X frame id overflows the 11-bit tile field"
        word = (vf << 15) | (hf << 14) | (pal << 13) | fid
        i = (clut << 9) | idx
        sp_combo32x[i * 2] = word >> 8
        sp_combo32x[i * 2 + 1] = word & 0xFF

    # ---------- write outputs ----------
    def wbin(name, data):
        with open(os.path.join(out_dir, name), "wb") as f:
            f.write(bytes(data))

    wbin("gfx_bg_patterns.bin", b"".join(g_patterns))
    wbin("gfx_title_patterns.bin", b"".join(t_patterns))
    wbin("gfx_bg_combo.bin", bg_combo)
    wbin("gfx_sprite_frames.bin", b"".join(frames))
    wbin("gfx_sprite_combo.bin", sp_combo)
    wbin("gfx_sprite_combo_32x.bin", sp_combo32x)
    wbin("gfx_fg_chars.bin", fg_bits)
    wbin("gfx_fg_color_map.bin", fg_color_map)

    # ---------- pixelpuro Konami easter-egg screen ----------
    # Compose a 320x224 screen (logo top, avatar centre, catchphrase below),
    # quantise the avatar to PAL1 and the logo/text/backdrop to PAL0, dedup the
    # 8x8 tiles (with H/V flip) and emit a 64x28 nametable. Tile indices are
    # pool-relative; the OSD adds GFX_POOL_BASE_TILE at runtime (the egg reuses
    # the sprite-pool VRAM, restored afterwards). Cols 40-63 are off-screen.
    def build_egg():
        from PIL import ImageDraw, ImageFont, ImageChops
        px_dir = os.path.join(this_dir, "easteregg")
        W, H = 320, 224
        if TATE:
            return build_egg_canvas_tate(px_dir)
        canvas = Image.new("RGB", (W, H), (0, 0, 0))
        logo = Image.open(os.path.join(px_dir, "logo.png")).convert("RGB")
        lw = 240
        lh = max(1, round(logo.height * lw / logo.width))
        logo = logo.resize((lw, lh), Image.LANCZOS)
        # the PNG has no real alpha: its "transparent" area is a light-grey
        # checker baked into RGB. Chroma-key it out (keep the yellow letters and
        # the dark outline; drop light, low-saturation greys).
        r, gg, bb = logo.split()
        mx = ImageChops.lighter(ImageChops.lighter(r, gg), bb)
        sat = ImageChops.subtract(mx, ImageChops.darker(ImageChops.darker(r, gg), bb))
        is_light = mx.point(lambda v: 255 if v > 110 else 0)
        is_grey = sat.point(lambda v: 255 if v < 40 else 0)
        keep = ImageChops.invert(ImageChops.multiply(is_light, is_grey))
        canvas.paste(logo, ((W - lw) // 2, 16), keep)
        AV, ax, ay = 96, 112, 72                         # tile-aligned: cols 14-25, rows 9-20
        avatar = Image.open(os.path.join(px_dir, "avatar.jpg")
            ).convert("RGB").resize((AV, AV), Image.LANCZOS)
        canvas.paste(avatar, (ax, ay))
        draw = ImageDraw.Draw(canvas)
        font, font2 = load_font(22), load_font(16)
        txt = "Eu sou cheteiro!!!"
        bb = draw.textbbox((0, 0), txt, font=font)
        draw.text(((W - (bb[2] - bb[0])) // 2, 184), txt, fill=(255, 230, 0), font=font)
        url = "youtube.com/PIXELpuro"
        bb = draw.textbbox((0, 0), url, font=font2)
        draw.text(((W - (bb[2] - bb[0])) // 2, 221 - bb[3]), url,
                  fill=(255, 255, 255), font=font2)
        return egg_from_canvas(canvas, ax, ay, AV)

    def logo_keyed(px_dir, lw):
        """the egg logo at width lw plus its paste mask (see build_egg)"""
        from PIL import ImageChops
        logo = Image.open(os.path.join(px_dir, "logo.png")).convert("RGB")
        lh = max(1, round(logo.height * lw / logo.width))
        logo = logo.resize((lw, lh), Image.LANCZOS)
        r, gg, bb = logo.split()
        mx = ImageChops.lighter(ImageChops.lighter(r, gg), bb)
        sat = ImageChops.subtract(mx, ImageChops.darker(ImageChops.darker(r, gg), bb))
        is_light = mx.point(lambda v: 255 if v > 110 else 0)
        is_grey = sat.point(lambda v: 255 if v < 40 else 0)
        return logo, ImageChops.invert(ImageChops.multiply(is_light, is_grey))

    def build_egg_canvas_tate(px_dir):
        """tate: the same screen composed upright for a 224x320 portrait
        monitor, then turned 90 degrees counter-clockwise into the 320x224
        raster the hardware scans (the viewer turns the TV back)"""
        from PIL import ImageDraw
        PW, PH = 224, 320
        canvas = Image.new("RGB", (PW, PH), (0, 0, 0))
        logo, keep = logo_keyed(px_dir, 208)
        canvas.paste(logo, ((PW - logo.width) // 2, 40), keep)
        AV, pax, pay = 96, 64, 112                       # tile-aligned
        avatar = Image.open(os.path.join(px_dir, "avatar.jpg")
            ).convert("RGB").resize((AV, AV), Image.LANCZOS)
        canvas.paste(avatar, (pax, pay))
        draw = ImageDraw.Draw(canvas)
        for txt, size, y, fill in (("Eu sou cheteiro!!!", 22, 232, (255, 230, 0)),
                                   ("youtube.com/PIXELpuro", 16, 276, (255, 255, 255))):
            while True:
                font = load_font(size)
                bb = draw.textbbox((0, 0), txt, font=font)
                if bb[2] - bb[0] <= PW - 12 or size <= 8:
                    break
                size -= 1
            draw.text(((PW - (bb[2] - bb[0])) // 2, y), txt, fill=fill, font=font)
        canvas = canvas.rotate(90, expand=True)          # counter-clockwise
        assert canvas.size == (320, 224)
        # the avatar box after the turn: x' = y, y' = (PW-1) - x
        return egg_from_canvas(canvas, pay, PW - pax - AV, AV)

    def egg_from_canvas(canvas, ax, ay, AV):
        W, H = canvas.size
        # ---- 32X full-colour egg: the whole 320x224 screen, up to 255 colours
        # (vs the MD's ~28). Pixel value = palette idx + 1 (1..255; 0 stays the
        # transparent slot). The SH-2 blits this image straight to its framebuffer.
        sega_dir = os.path.normpath(os.path.join(this_dir, "..", "..", "src", "sega32x", sega_sub))
        if os.path.isdir(os.path.join(this_dir, "..", "..", "src", "sega32x")):
            os.makedirs(sega_dir, exist_ok=True)
            q = canvas.quantize(colors=255, dither=0)
            with open(os.path.join(sega_dir, "gfx_egg_32x.bin"), "wb") as f:
                f.write(bytes((i + 1) for i in q.getdata()))
            rp = q.getpalette() or []
            palb = bytearray()
            for i in range(255):
                r0, g0, b0 = rp[i * 3:i * 3 + 3] if i * 3 + 2 < len(rp) else (0, 0, 0)
                w = ((r0 >> 3) & 0x1F) | (((g0 >> 3) & 0x1F) << 5) | (((b0 >> 3) & 0x1F) << 10)
                palb += bytes((w >> 8, w & 0xFF))
            with open(os.path.join(sega_dir, "gfx_egg_32x_pal.bin"), "wb") as f:
                f.write(bytes(palb))
            with open(os.path.join(sega_dir, "gfx_egg_32x.s"), "w") as f:
                f.write("! generated by assets/megadrive/convert_graphics_md.py - DO NOT EDIT\n\n")
                f.write("    .global _gfx_egg_32x\n    .global _gfx_egg_32x_pal\n\n")
                f.write("    .section .rodata\n\n")
                f.write(f"    .balign 4\n_gfx_egg_32x:\n    .incbin \"{sega_sub}/gfx_egg_32x.bin\"\n\n")
                f.write(f"    .align 2\n_gfx_egg_32x_pal:\n    .incbin \"{sega_sub}/gfx_egg_32x_pal.bin\"\n")
            report.append("32X egg: 320x224 image, 255-colour palette")

        px = canvas.load()
        ac0, ac1, ar0, ar1 = ax // 8, (ax + AV) // 8 - 1, ay // 8, (ay + AV) // 8 - 1
        # per-palette colour sets
        av_cols, bg_cols = set(), set()
        for row in range(28):
            for col in range(40):
                dst = av_cols if (ac0 <= col <= ac1 and ar0 <= row <= ar1) else bg_cols
                for py in range(8):
                    for pxx in range(8):
                        dst.add(md_round(px[col * 8 + pxx, row * 8 + py]))
        m1, m0 = quantize_colors(av_cols, 14), quantize_colors(bg_cols, 14)
        s1, p1 = build_pal(m1)
        s0, p0 = build_pal(m0)
        tiles, ids, nt = [], {}, []
        def emit(slots, palbit):
            can, hf, vf = canon(slots, 8, 8)
            k = (palbit, can)
            t = ids.get(k)
            if t is None:
                t = len(tiles); ids[k] = t; tiles.append(tile_4bpp(can))
            return 0x8000 | (palbit << 13) | (vf << 12) | (hf << 11) | t
        for row in range(28):
            for col in range(64):
                if col >= 40:
                    nt.append(0); continue
                avt = ac0 <= col <= ac1 and ar0 <= row <= ar1
                cm, sl, pb = (m1, s1, 1) if avt else (m0, s0, 0)
                slots = tuple(sl[cm[md_round(px[col * 8 + pxx, row * 8 + py])]]
                              for py in range(8) for pxx in range(8))
                nt.append(emit(slots, pb))
        # preview of what the MD will show (visible cols 0-39)
        prev = Image.new("RGB", (W, H), (0, 0, 0))
        for row in range(28):
            for col in range(40):
                w = nt[row * 64 + col]
                pat, pal = tiles[w & 0x7FF], (p1 if (w >> 13) & 1 else p0)
                pix = []
                for b in pat:
                    pix += [b >> 4, b & 0xF]
                for r in range(8):
                    for c in range(8):
                        sx = 7 - c if (w >> 11) & 1 else c
                        sy = 7 - r if (w >> 12) & 1 else r
                        prev.putpixel((col * 8 + c, row * 8 + r), pal[pix[sy * 8 + sx]])
        prev.resize((W * 2, H * 2), Image.NEAREST).save(os.path.join(dump_dir, "egg_preview.png"))
        return p0, p1, tiles, nt

    egg_p0, egg_p1, egg_tiles, egg_nt = build_egg()
    assert len(egg_tiles) <= pool_tiles, f"egg tiles {len(egg_tiles)} > pool {pool_tiles}"
    report.append(f"egg: {len(egg_tiles)} tiles (pool {pool_tiles})")
    wbin("gfx_egg_tiles.bin", b"".join(egg_tiles))
    egg_nt_bytes = bytearray()
    for w in egg_nt:
        egg_nt_bytes += bytes((w >> 8, w & 0xFF))
    wbin("gfx_egg_nt.bin", egg_nt_bytes)

    def pal_words(cols):
        return [md_cram(c) for c in cols]

    with open(os.path.join(out_dir, "graphics_md.68k"), "w") as f:
        f.write("* generated by assets/megadrive/convert_graphics_md.py - DO NOT EDIT\n\n")
        for line in report:
            f.write(f"* {line}\n")
        f.write("\n")
        f.write(f"    .equ GFX_BG_BASE_TILE, {BG_BASE_TILE}\n")
        f.write(f"    .equ GFX_N_BG, {n_bg}\n")
        f.write(f"    .equ GFX_POOL_BASE_TILE, {POOL_BASE_TILE}\n")
        f.write(f"    .equ GFX_POOL_TILES, {pool_tiles}\n")
        f.write(f"    .equ GFX_POOL_FRAMES, {pool_tiles // 4}\n")
        f.write(f"    .equ GFX_N_TITLE, {len(t_patterns)}\n")
        f.write(f"    .equ GFX_N_FRAMES, {len(frames)}\n")
        f.write(f"    .equ GFX_SP_COMBO_CLUTS, {SP_COMBO_CLUTS}\n")
        f.write(f"    .equ GFX_GLOW_FIRST, {ANDOR_CYCLE[0]}\n")
        f.write(f"    .equ GFX_GLOW_N, {len(ANDOR_CYCLE)}\n")
        f.write(f"    .equ GFX_GLOW_CRAM, {48 + GLOW_SLOT}\n")
        f.write(f"    .equ GFX_FG_CACHE_BASE, {FG_CACHE_BASE}\n")
        f.write(f"    .equ GFX_FG_CACHE_TILES, {FG_CACHE_TILES}\n")
        f.write(f"    .equ GFX_EGG_NTILES, {len(egg_tiles)}\n\n")
        for sym in ("gfx_palettes_game", "gfx_palette_title", "gfx_bg_combo_tbl",
                    "gfx_bg_patterns", "gfx_title_patterns", "gfx_sprite_combo_tbl",
                    "gfx_sprite_frames", "gfx_fg_chars", "gfx_fg_color_map",
                    "gfx_egg_palette0", "gfx_egg_palette1", "gfx_egg_tiles", "gfx_egg_nt",
                    "gfx_andor_glow"):
            f.write(f"    .global {sym}\n")
        f.write("\n    .section .rodata\n\n    .align 2\n")
        f.write("gfx_palettes_game:\n")
        for name, cols in (("PAL0 fg/hud", fg_pal), ("PAL1 bg game", gpal),
                           ("PAL2 sprites", spal[0]), ("PAL3 sprites", spal[1])):
            words = ",".join(f"0x{w:04X}" for w in pal_words(cols))
            f.write(f"    .word {words}   | {name}\n")
        f.write("gfx_palette_title:\n")
        f.write("    .word " + ",".join(f"0x{w:04X}" for w in pal_words(tpal)) + "\n\n")
        f.write("    .align 2\ngfx_bg_combo_tbl:\n    .incbin \"gfx_bg_combo.bin\"\n")
        f.write("    .align 2\ngfx_bg_patterns:\n    .incbin \"gfx_bg_patterns.bin\"\n")
        f.write("    .align 2\ngfx_title_patterns:\n    .incbin \"gfx_title_patterns.bin\"\n")
        f.write("    .align 2\ngfx_sprite_combo_tbl:\n    .incbin \"gfx_sprite_combo.bin\"\n")
        f.write("    .ifdef __sega32x__\n    .global gfx_sprite_combo_tbl_32x\n"
                "    .align 2\ngfx_sprite_combo_tbl_32x:\n    .incbin \"gfx_sprite_combo_32x.bin\"\n"
                "    .endif\n")
        f.write("    .align 2\ngfx_andor_glow:\n    .word "
                + ",".join(f"0x{md_cram(c):04X}" for c in glow_rgb)
                + "   | PAL3 slot 15 per andor_genesis_colour 2..6\n")
        # 128-byte alignment: frame DMA must not cross a 128KB source boundary
        f.write("    .balign 128\ngfx_sprite_frames:\n    .incbin \"gfx_sprite_frames.bin\"\n")
        f.write("    .align 2\ngfx_fg_chars:\n    .incbin \"gfx_fg_chars.bin\"\n")
        f.write("    .align 2\ngfx_fg_color_map:\n    .incbin \"gfx_fg_color_map.bin\"\n")
        # pixelpuro easter-egg screen
        f.write("    .align 2\ngfx_egg_palette0:\n    .word "
                + ",".join(f"0x{w:04X}" for w in pal_words(egg_p0)) + "\n")
        f.write("gfx_egg_palette1:\n    .word "
                + ",".join(f"0x{w:04X}" for w in pal_words(egg_p1)) + "\n")
        f.write("    .balign 128\ngfx_egg_tiles:\n    .incbin \"gfx_egg_tiles.bin\"\n")
        f.write("    .align 2\ngfx_egg_nt:\n    .incbin \"gfx_egg_nt.bin\"\n")

    # ---------- preview sheets ----------
    def sheet(patterns, pal_cols, w_tiles, tile_px, name, is_frame=False):
        n = len(patterns)
        rows = (n + w_tiles - 1) // w_tiles
        img = Image.new("RGB", (w_tiles * tile_px, rows * tile_px), (32, 32, 32))
        full = [black] + pal_cols if len(pal_cols) == 15 else pal_cols
        for i, pat in enumerate(patterns):
            ox, oy = (i % w_tiles) * tile_px, (i // w_tiles) * tile_px
            pix = []
            for b in pat:
                pix += [b >> 4, b & 0x0F]
            if is_frame:
                # frames stored as 4 tiles column-major
                for t in range(4):
                    tx, ty = (t // 2) * 8, (t % 2) * 8
                    for r in range(8):
                        for c in range(8):
                            v = pix[t * 64 + r * 8 + c]
                            img.putpixel((ox + tx + c, oy + ty + r), full[v])
            else:
                for r in range(8):
                    for c in range(8):
                        img.putpixel((ox + c, oy + r), full[pix[r * 8 + c]])
        img = img.resize((img.width * 2, img.height * 2), Image.NEAREST)
        img.save(os.path.join(dump_dir, name))

    sheet([bytearray(p) for p in g_patterns], gpal[1:] , 32, 8, "bg_game.png")
    sheet([bytearray(p) for p in t_patterns], tpal[1:], 32, 8, "bg_title.png")
    sheet([bytearray(p) for p in frames], spal[0], 16, 16, "sprites_pal2.png", is_frame=True)

    for line in report:
        print(line)

if __name__ == "__main__":
    main()
