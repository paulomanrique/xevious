! Tate HUD font for the 32X: the fg character set turned 90 degrees
! counter-clockwise (convert_graphics_md.py --tate), 256 chars x 8 bytes,
! MSB = leftmost pixel. See src/gfx_32x_font.s.

    .global _gfx_32x_font

    .section .rodata

    .align 2
_gfx_32x_font:
    .incbin "src/megadrive/tate/gfx_fg_chars.bin"
