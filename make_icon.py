"""ไอคอนโปรแกรม: ตัดรูปแว่นจากโลโก้ (ใช้ตอน build เท่านั้น)"""
import sys
from PIL import Image
im = Image.open("app/static/logo.png").convert("RGBA").crop((285, 35, 435, 430))
bg = Image.new("RGBA", (440, 440), "white")
bg.alpha_composite(im, ((440 - im.width) // 2, (440 - im.height) // 2))
bg.save(sys.argv[1], sizes=[(s, s) for s in (16, 32, 48, 64, 128, 256)])
