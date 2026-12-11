"""Draw the HR AI Assistant icon (assets/images/app.ico) used by the desktop shortcut."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "assets" / "images" / "app.ico"
S = 256

img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, S - 8, S - 8), radius=56, fill=(37, 99, 235))      # blue tile
white = (255, 255, 255)
d.ellipse((62, 52, 142, 132), fill=white)                                       # head
d.rounded_rectangle((36, 146, 168, 216), radius=34, fill=white)                 # shoulders
# AI sparkle
cx, cy, r = 186, 82, 34
d.polygon([(cx, cy - r), (cx + 9, cy - 9), (cx + r, cy), (cx + 9, cy + 9),
           (cx, cy + r), (cx - 9, cy + 9), (cx - r, cy), (cx - 9, cy - 9)], fill=white)

img.save(OUT, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(f"Icon written to {OUT}")
