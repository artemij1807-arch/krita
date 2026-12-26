# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone CLI. Run with an external Python, not inside Krita."""
import argparse
import base64
import json
from pathlib import Path
import subprocess
import sys
import bridge


def call(op, doc=None, rev=None, **args):
    return bridge.request(dict(op=op, doc=doc, rev=rev, args=args))


def smoke():
    status = call("status")
    if status["backend"] == "none":
        raise RuntimeError("No native painting API. Use the agent-environment build.")
    names = call("presets", query="Basic-5")["names"] or call("presets", query="Basic")["names"]
    if not names:
        raise RuntimeError("Install a Basic paint preset and retry")
    preset = next((name for name in names if "Size" in name), names[0])
    c = call("new", width=512, height=320, name="Cortex smoke")
    d = c["doc"]
    call("see", d, mode="baseline")
    g = dict(preset=preset, size=20, color="#105B9D",
             points=[[48, 202], [160, 92], [280, 220], [450, 98]],
             count=3, offset=[0, 16], jitter=2, seed=3)
    if status["backend"] == "pen":
        g["taper"] = 0.22
    report = call("draw", d, c["rev"], layer=c["layer"], strokes=[g])
    after = call("see", d, mode="diff")
    if not after["changed_pixels"]:
        raise RuntimeError("API returned but the composite did not change")
    report["changed_pixels"] = after["changed_pixels"]
    report["preset"] = preset
    report["kra"] = call("export", d, format="kra")["path"]
    report["png"] = call("export", d, format="png")["path"]
    return report


def main():
    parser = argparse.ArgumentParser(description="Cortex local client")
    parser.add_argument("op", help="status, presets, new, state, draw, see, ... or smoke / movie")
    parser.add_argument("params", nargs="?", default="{}", help="JSON args, @file.json or - for stdin")
    parser.add_argument("--doc")
    parser.add_argument("--rev", type=int)
    parser.add_argument("--out", type=Path)
    opt = parser.parse_args()
    if opt.op == "movie":
        if not opt.out:
            parser.error("movie requires --out filename.mp4")
        subprocess.run(["ffmpeg", "-n", "-framerate", "12", "-i",
                        str(Path(opt.params)/"frame-%06d.png"), "-vf",
                        "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p",
                        "-c:v", "libx264", str(opt.out.resolve())], check=True)
        return
    if opt.op == "smoke":
        result = smoke()
    else:
        raw = opt.params
        if raw == "-":
            raw = sys.stdin.read()
        elif raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8")
        result = bridge.request(dict(op=opt.op, doc=opt.doc, rev=opt.rev, args=json.loads(raw)))
    if opt.out and "png" in result and opt.op == "see":
        with opt.out.open("xb") as file:
            file.write(base64.b64decode(result.pop("png"), validate=True))
        result["file"] = str(opt.out)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(str(exc))
