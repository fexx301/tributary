#!/usr/bin/env python3
"""Writes the logo's files from its geometry. The word is set in Figtree (SIL Open Font License), kept here as outlines in word.txt."""
import pathlib
here = pathlib.Path(__file__).parent
width, cap, word = (here / "word.txt").read_text().splitlines()
width, cap = float(width), float(cap)
RIGHT = "M328 21H260A122.5 122.5 0 0 0 137.5 143.5"
def mark(amber, teal):  # on a grid of 328 by 280: the copies from the left, the original from the right
    return f'''<mask id="m" maskUnits="userSpaceOnUse" x="0" y="0" width="328" height="280"><path d="M0 0H164V280H0z" fill="#fff"/><path d="{RIGHT}" fill="none" stroke="#000" stroke-width="64"/></mask>
<g fill="none" stroke-width="42"><path d="M0 21H68A122.5 122.5 0 0 1 190.5 143.5" stroke="{amber}" mask="url(#m)"/><path d="{RIGHT}" stroke="{teal}"/><path d="M328 74H260A69.5 69.5 0 0 0 190.5 143.5V280" stroke="{teal}"/><path d="M0 74H68A69.5 69.5 0 0 1 137.5 143.5V280" stroke="{amber}"/></g>'''
def save(name, w, h, body): (here / name).write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" role="img" aria-label="Tributary">\n{body}\n</svg>\n')
COLOURS = {"light": ("#d17600", "#0b6e6e", "#16202b"), "dark": ("#ffa62b", "#2fb5ab", "#e8edf2")}
for name, (amber, teal, ink) in COLOURS.items():
    k = 1.32  # the word's capitals stand on the stem's foot
    save(f"logo-{name}.svg", 328 + 74 + width * k, 340, f'{mark(amber, teal)}\n<path transform="translate(402 {140 + cap * k / 2:.1f}) scale({k})" d="{word}" fill="{ink}"/>')
    save(f"mark-{name}.svg", 328, 280, mark(amber, teal))
amber, teal, ink = COLOURS["dark"]
save("icon.svg", 512, 512, f'<rect width="512" height="512" rx="112" fill="#0d1117"/><g transform="translate(108 130) scale(.902)">{mark(amber, teal)}</g>')
save("social.svg", 1280, 640, f'<rect width="1280" height="640" fill="#0d1117"/><g transform="translate({(1280 - (402 + width * 1.32) * .6) / 2:.0f} 170) scale(.6)">{mark(amber, teal)}<path transform="translate(402 {140 + cap * 1.32 / 2:.1f}) scale(1.32)" d="{word}" fill="{ink}"/></g><text x="640" y="470" text-anchor="middle" font-family="Figtree,-apple-system,Helvetica" font-size="34" fill="#9aa7b4">Fork a running program across every server. Get one program back.</text>')
