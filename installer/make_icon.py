"""Gera installer/tagwise.ico: quadrado verde-azulado com uma etiqueta (tag) e uma nota."""
from pathlib import Path

from PIL import Image, ImageDraw

S = 512
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=112, fill="#10201c")
# etiqueta (tag) inclinada
tag = Image.new("RGBA", (S, S), (0, 0, 0, 0))
t = ImageDraw.Draw(tag)
t.polygon([(150, 120), (380, 120), (380, 390), (265, 470), (150, 390)], fill="#2dd4bf")
t.ellipse([242, 150, 288, 196], fill="#10201c")
# nota musical dentro da etiqueta
t.ellipse([200, 318, 262, 366], fill="#10201c")
t.rectangle([248, 228, 264, 344], fill="#10201c")
t.polygon([(264, 228), (322, 252), (322, 284), (264, 262)], fill="#10201c")
tag = tag.rotate(-18, resample=Image.BICUBIC, center=(S / 2, S / 2))
img.alpha_composite(tag)
out = Path(__file__).with_name("tagwise.ico")
img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.resize((256, 256), Image.LANCZOS).save(out.with_suffix(".png"))
print(out)
