#!/usr/bin/env python3
"""Draws timeline-light.svg and timeline-dark.svg from a recorded run: the second pair of the formal speed test, whose time on two servers is the median, to scale."""
import json, pathlib
here = pathlib.Path(__file__).parent
run = here / "../../results/2026-12-23-second-run-gcp"
rows = [line.split() for line in (run / "speed.txt").read_text().splitlines()]
alone, two = float(rows[2][1]), float(rows[3][1])
region = json.loads((run / "speed-regions.jsonl").read_text().splitlines()[1])
placed = region["steps"]["point ready"] / 1000
asked = [region["steps"][f"copy {i} asked for"] / 1000 for i in (0, 1)]
back = {c["copy"]: c["merged"] / 1000 for c in region["copies"]}
W, L, S = 960, 150, 12.6  # width, left edge of the time axis, pixels a second
x = lambda t: L + t * S
for name, ink, soft, line, paper, main, share, wait in (
    ("light", "#16202b", "#5b6876", "#d5dbe1", "#ffffff", "#0b6e6e", "#d17600", "#e9edf0"),
    ("dark", "#e8edf2", "#9aa7b4", "#30363d", "#0d1117", "#2fb5ab", "#ffa62b", "#21262d")):
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} 372" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" role="img" aria-label="Timeline of one run: {two:.1f} seconds on two servers, {alone:.1f} on one">',
         f'<rect width="{W}" height="372" fill="{paper}"/>']
    text = lambda px, py, t, size=14, fill=ink, weight=400, anchor="start": o.append(f'<text x="{px:.1f}" y="{py}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{t}</text>')
    bar = lambda a, b, y, fill, h=30: o.append(f'<rect x="{x(a):.1f}" y="{y}" width="{(b - a) * S:.1f}" height="{h}" rx="4" fill="{fill}"/>')
    for t in range(0, 61, 10):
        o.append(f'<path d="M{x(t):.1f} 34V330" stroke="{line}"/>'); text(x(t), 24, f"{t} s", 12, soft, anchor="middle")
    text(16, 66, "Server 1", 14, ink, 600); text(16, 84, "the original", 13, soft)
    text(16, 122, "Server 1", 14, ink, 600); text(16, 140, "copy 0", 13, soft)
    text(16, 178, "Server 2", 14, ink, 600); text(16, 196, "copy 1", 13, soft)
    end = max(back.values())
    bar(0, placed, 56, main); bar(placed, end, 56, wait); bar(end, two, 56, main)
    text(x(placed) + 12, 76, "waits, unchanged: what every copy started from", 13, soft)
    for copy, y in ((0, 112), (1, 168)):
        bar(asked[copy], back[copy], y, share)
        text(x(placed) + 12, y + 20, "wakes inside the same call, is dealt piece after piece", 13, "#1b1206", 500)
        o.append(f'<path d="M{x(back[copy]):.1f} {y + 4}V{94}" stroke="{share}" stroke-width="2" fill="none"/><path d="M{x(back[copy]) - 5:.1f} 95l5 -8l5 8z" fill="{share}"/>')
    text(x(0) + 4, 50, "point", 12, main, 600)
    text(x(two) + 10, 76, f"merged, and on it goes: {two:.1f} s", 14, main, 600)
    o.append(f'<path d="M16 224H{W - 16}" stroke="{line}"/>')
    text(16, 262, "Without", 14, ink, 600); text(16, 280, "one server", 13, soft)
    bar(0, alone, 252, soft); text(x(0) + 12, 272, "the same program on all 8 processors of one server", 13, paper, 500)
    text(x(alone) - 10, 272, f"{alone:.1f} s", 14, paper, 600, "end")
    text(16, 356, "One recorded run of XSBench, to scale: two n2-standard-8 servers, Google Cloud, 23 December 2026.", 12, soft)
    o.append("</svg>"); (here / f"timeline-{name}.svg").write_text("\n".join(o) + "\n")
