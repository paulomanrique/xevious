# Xevious — Sega Mega Drive / Genesis target

A third target for the [jotd666/xevious](https://github.com/jotd666/xevious)
68000 transcode of arcade Xevious, alongside the existing NeoGeo and Amiga
ports. The platform-agnostic game core is reused unmodified (one small
`__megadrive__`-guarded clamp aside); everything Mega Drive-specific lives in
`src/megadrive/` and `assets/megadrive/`.

## What works

- Full attract mode, title, hi-score table, 1P/2P play, death/respawn, game over.
- Background map, foreground text, hardware sprites, scrolling.
- Score/lives/area/credits HUD on a right-side panel (the arcade screen is
  taller than the MD display, so the HUD is relocated off the playfield).
- 4-channel PCM sound (music + SFX) via the SGDK PCM4 Z80 driver.
- High scores saved to battery SRAM.
- Runs on Blastem, Genesis Plus GX, Kega Fusion and PicoDrive (NTSC, 60 Hz).

## Display

Arcade Xevious is a 224×288 vertical screen; the MD shows 320×224. The port
runs in H40 (320×224): the 224-px-wide playfield is centred and the game is
viewed through a fixed 224-line window onto the 288-line logical field. The
HUD that the arcade draws top/bottom is redirected to a 48-px panel on the
right (Window plane). Background scroll maps to the VDP's vertical scroll.

32X only: the two 48-px bars beside the playfield (x 0-47 and 272-319) show
a bezel (art by Sid, `assets/bezel/bezel_xevious_32x.png`, converted by
`assets/bezel/convert_bezel.py` to 125 colours in 32X CRAM 129-255). BEZEL
in the options screen turns it off; it is on at power-up. The MD build has
no bezel: the art needs ~256 unique tiles and a palette line of its own, and
the MD VRAM and all four palette lines are already in use.

### Tate builds

`py build_md.py tate` and `py build_32x.py tate` make a second pair of ROMs,
`bin/xevious_md_tate-<version>.bin` and `bin/xevious_32x_tate-<version>.32x`,
for a TV turned 90 degrees clockwise (like the arcade monitor). They show the
arcade's native 288x224 raster: the whole 288-line field with no window onto
it, and the arcade's own score bar on top and lives row at the bottom instead
of the side panel. The 16 px left over at each end of the 320-px line are
black. The boot logo, menus, options screen and easter egg are all upright
for the turned TV, so nobody has to read a sideways menu to switch modes. The
32X tate build has no bezel (there are no side bars) and no BEZEL option.

Nothing in the game logic changes. `convert_graphics_md.py --tate` and
`make_namco_logo.py --tate` turn every pattern 90 degrees counter-clockwise
into `src/megadrive/tate/` and `src/sega32x/src/tate/`, which the tate builds
search first; the platform layer (`TATE` in `megadrive.68k` and the SH-2
`main.c`) turns every position the same way. A tate frame turned back matches
the normal build's frame pixel for pixel wherever both show the field. The
busiest scene (the Andor Genesis) peaks at 17 sprites on one MD scanline (the
limit is 20).

## Controls (3-button pad)

| Input | Action |
|-------|--------|
| D-pad | move |
| B | zapper (air) |
| A | blaster (bomb) |
| C | insert coin |
| Start | start game (also coins up when there are no credits) |

## Building

Requires the SGDK m68k-elf toolchain (assumed at
`C:\Games\Sega - Mega Drive\SGDK`) and Python 3 with Pillow.

```
py assets/megadrive/convert_graphics_md.py   # arcade gfx -> MD tiles/palettes
py assets/megadrive/convert_sounds_md.py     # WAVs -> 16 kHz PCM samples
py tools/extract_tabvol.py                   # PCM4 volume table (once)
py build_md.py                               # assemble + link + checksum
```

For the tate build add `--tate` to `convert_graphics_md.py` and
`make_namco_logo.py`, then `py build_md.py tate` (`make -f makefile.md tate`).

`make -f makefile.md` runs all of the above. Output: `bin/xevious_md-<version>.bin`
(1 MB, region JUE / region-free). `py build_md.py debug` builds a faster-to-
inspect variant; `--defsym MD_AUTOPLAY=1` auto-starts a real game for testing.

## How it is put together

- `src/megadrive/startup.68k` — reset, TMSS, VDP/Z80/PSG init, RAM clear.
- `src/megadrive/header.68k` — 68000 vectors + Sega header (SRAM declared).
- `src/megadrive/megadrive.68k` — the OSD layer: the 23 `osd_*` functions the
  core calls. Tilemap writes go through per-cell VDP-command lookup (fg) or an
  inline address computation (bg); the foreground is a dynamic 1bpp→4bpp tile
  cache; sprites build a full SAT shadow each frame with an LRU streaming
  allocator for the 695 sprite frames over a resident VRAM pool.
- `src/megadrive/pcm4.68k` — uploads the PCM4 Z80 driver and implements the
  sound dispatch (the NeoGeo priority/timer logic driving 4 PCM channels).
- `assets/megadrive/convert_graphics_md.py` — parses `xevious_gfx.c` + the
  CLUT-usage JSON logs, quantises the arcade palette into 4 MD palettes, and
  emits deduplicated 4bpp tiles + combo→nametable lookup tables.
- `assets/megadrive/convert_sounds_md.py` — pure-Python WAV → 8-bit/16 kHz PCM.

## Notes / limitations

- PCM is 16 kHz mono (vs the Amiga's 24 kHz) — a deliberate trade for the
  simple, robust PCM4 protocol.
- On a PAL console the game runs at 50 Hz (slower), as is normal for a
  region-free NTSC-timed build.
- Super Xevious is present in the core but not exposed by this target.
