#!/usr/bin/env python3
"""Draws timeline-light.svg and timeline-dark.svg from a recorded run on three servers, whose time is the median of three, to scale."""
import json, pathlib, re
here = pathlib.Path(__file__).parent
run = here / "../../results/2026-12-23-fourth-run-gcp"
rows = [line.split() for line in (run / "speed.txt").read_text().splitlines()]
alone, three = float(rows[3][1]), float(rows[5][1])
fastest = min(float(t) for t in re.findall(r"Runtime: ([0-9.]+)", (run / "each-server-alone.txt").read_text()))
region = json.loads((run / "speed-regions.jsonl").read_text().splitlines()[3])
placed = region["steps"]["point ready"] / 1000
asked = [region["steps"][f"copy {i} asked for"] / 1000 for i in range(3)]
back = {c["copy"]: c["merged"] / 1000 for c in region["copies"]}
W, L, S = 960, 150, 12.6  # width, left edge of the time axis, pixels a second
x = lambda t: L + t * S
for name, ink, soft, line, paper, main, share, wait in (
    ("light", "#16202b", "#5b6876", "#d5dbe1", "#ffffff", "#0b6e6e", "#d17600", "#e9edf0"),
    ("dark", "#e8edf2", "#9aa7b4", "#30363d", "#0d1117", "#2fb5ab", "#ffa62b", "#21262d")):
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} 462" font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" role="img" aria-label="Timeline of one run: {three:.1f} seconds on three servers, {alone:.1f} on the first of them alone and {fastest:.1f} on the fastest">',
         f'<rect width="{W}" height="462" fill="{paper}"/>']
    text = lambda px, py, t, size=14, fill=ink, weight=400, anchor="start": o.append(f'<text x="{px:.1f}" y="{py}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{t}</text>')
    bar = lambda a, b, y, fill, h=30: o.append(f'<rect x="{x(a):.1f}" y="{y}" width="{(b - a) * S:.1f}" height="{h}" rx="4" fill="{fill}"/>')
    for t in range(0, 61, 10):
        o.append(f'<path d="M{x(t):.1f} 34V420" stroke="{line}"/>'); text(x(t), 24, f"{t} s", 12, soft, anchor="middle")
    text(16, 66, "Server 1", 14, ink, 600); text(16, 84, "the original", 13, soft)
    end = max(back.values())
    bar(0, placed, 56, main); bar(placed, end, 56, wait); bar(end, three, 56, main)
    text(x(placed) + 12, 76, "waits, unchanged", 13, soft)
    for copy in range(3):
        y = 112 + 52 * copy
        text(16, y + 10, f"Server {copy + 1}", 14, ink, 600); text(16, y + 28, f"copy {copy}", 13, soft)
        bar(asked[copy], back[copy], y, share); text(x(placed) + 12, y + 20, "is dealt piece after piece", 13, "#1b1206", 500)
    o.append(f'<path d="M{x(end):.1f} 220V94" stroke="{share}" stroke-width="2" fill="none"/><path d="M{x(end) - 5:.1f} 95l5 -8l5 8z" fill="{share}"/>')
    text(x(0) + 4, 50, "point", 12, main, 600)
    text(x(three) + 10, 76, f"merged, and on it goes: {three:.1f} s", 14, main, 600)
    o.append(f'<path d="M16 276H{W - 16}" stroke="{line}"/>')
    for y, who, what, t in ((302, "Without", "server 1", alone), (354, "Without", "server 2, the fastest", fastest)):
        text(16, y + 10, who, 14, ink, 600); text(16, y + 28, what, 13, soft)
        bar(0, t, y, soft); text(x(0) + 12, y + 20, "the same program on all 8 processors", 13, paper, 500); text(x(t) - 10, y + 20, f"{t:.1f} s", 14, paper, 600, "end")
    text(16, 446, "One recorded run of XSBench, to scale: three n2-standard-8 servers, Google Cloud, 23 December 2026.", 12, soft)
    o.append("</svg>"); (here / f"timeline-{name}.svg").write_text("\n".join(o) + "\n")
