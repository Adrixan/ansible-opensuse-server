"""Render one lit sprite through Wet Pixels and Godot; fail unless the lighting changed the picture."""

import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


def main() -> int:
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        sprite = Path(tmp, "sprite.png")
        lit = Path(tmp, "lit.png")
        image = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((12, 24, 19, 30), fill=(120, 80, 40, 255))
        draw.ellipse((6, 4, 25, 27), fill=(74, 222, 128, 255))
        image.save(sprite)
        command = [sys.executable, "-B", "-m", "wet_pixels", "stage", str(sprite)]
        command += ["--size", "160", "90", "--hour", "17", "-o", str(lit)]
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        with Image.open(lit) as result:
            size = result.size
            colours = len(result.convert("RGB").getcolors(160 * 90) or [])
    # An unlit frame has 4 colours; the lit stage has thousands
    if size != (160, 90) or colours < 100:
        print(f"lit render looks wrong: size {size}, {colours} colours", file=sys.stderr)
        return 1
    print(f"lit render ok: {colours} colours")
    return 0


if __name__ == "__main__":
    sys.exit(main())
