#!/usr/bin/env python3
"""Draws parts-light.svg and parts-dark.svg: what runs where, with the numbers of the steps in the README."""
import pathlib
here = pathlib.Path(__file__).parent
W, H = 960, 430
panel = lambda i: 16 + 316 * i  # the left edge of a server
for name, ink, soft, line, paper, main, share, wait in (
    ("light", "#16202b", "#5b6876", "#d5dbe1", "#ffffff", "#0b6e6e", "#d17600", "#f4f6f8"),
    ("dark", "#e8edf2", "#9aa7b4", "#30363d", "#0d1117", "#2fb5ab", "#ffa62b", "#161b22")):
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" role="img" aria-label="Three servers over a pool of shared storage. The original and copy 0 are on server 1, copies 1 and 2 on the others, a host service on each. The original asks its host service, which takes a point into the pool; a copy wakes from it on each server, and sends the pages it wrote back to the original.">',
         f'<rect width="{W}" height="{H}" fill="{paper}"/>']
    text = lambda x, y, t, size=14, fill=ink, weight=400, anchor="start": o.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{t}</text>')
    box = lambda x, y, w, h, stroke, fill, width=1.5: o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="{width}"/>')
    path = lambda d, stroke, dash="": o.append(f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="2"{dash and f" stroke-dasharray={chr(34)}{dash}{chr(34)}"}/>')
    head = lambda x, y, to, fill: o.append(f'<path d="M{x} {y}' + {"up": "l-5 9h10z", "down": "l-5 -9h10z", "left": "l9 -5v10z"}[to] + f'" fill="{fill}"/>')
    def step(x, y, n, fill):
        o.append(f'<circle cx="{x}" cy="{y}" r="10" fill="{fill}"/>'); text(x, y + 4.5, n, 13, paper, 700, "middle")
    box(16, 316, 928, 98, line, wait, 1); text(252, 337, "The pool: storage that every server reaches", 13, soft)
    box(32, 348, 896, 50, main, paper); text(46, 369, "a point", 14, main, 700); text(46, 387, "the whole machine, saved in the middle of the call: memory, threads and disk", 13, soft)
    text(914, 387, "each copy wakes from it, inside the same call", 13, soft, 400, "end")
    for i in range(3):
        box(panel(i), 14, 296, 270, line, wait, 1); text(panel(i) + 16, 37, f"Server {i + 1}", 14, ink, 600)
        box(panel(i) + 48, 152, 232, 48, share, paper); text(panel(i) + 62, 173, f"copy {i}", 14, share, 700); text(panel(i) + 62, 190, "does a share of the loop", 13, soft)
        box(panel(i) + 16, 234, 128, 34, line, paper); text(panel(i) + 80, 256, "host service", 13, ink, 500, "middle")
        path(f"M{panel(i) + 214} 347V211", share, "5 4"); head(panel(i) + 214, 201, "up", share)
    box(32, 50, 264, 62, main, paper); text(46, 73, "your program", 14, main, 700); text(46, 93, "waits, unchanged, then merges", 13, soft); step(277, 69, 5, main)
    path("M46 112V225", main); head(46, 234, "down", main); step(46, 176, 1, main)                  # the original asks
    path("M96 268V338", main); head(96, 347, "down", main); step(96, 303, 2, main)                  # a point is taken
    step(panel(0) + 214, 222, 3, share); step(panel(1) + 214, 222, 3, share); step(panel(2) + 214, 222, 3, share)
    path("M180 152V122", share); head(180, 113, "up", share)                                        # what they wrote goes back
    path(f"M{panel(2) + 164} 152V84H307", share); path(f"M{panel(1) + 164} 152V84", share); head(297, 84, "left", share); step(340, 84, 4, share)
    text(panel(1) + 184, 74, "the pages each copy wrote, over the machines' own network", 13, soft)
    o.append("</svg>"); (here / f"parts-{name}.svg").write_text("\n".join(o) + "\n")
