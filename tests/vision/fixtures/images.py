"""生成 GPU 识字用的合成图片。"""

import base64
import io
from types import SimpleNamespace
from PIL import Image, ImageDraw, ImageFont


def fixture(version):
    image = Image.new("RGB", (960, 540), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("msyh.ttc", 34)
    draw.text((70, 68), "自动换行", font=font, fill="black")
    draw.text((485, 310), f"Project {version:02d}", font=font, fill="#112244")
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=84)
    return SimpleNamespace(
        title="Synthetic",
        rect=(0, 0, 960, 540),
        version=version,
        image=base64.b64encode(buf.getvalue()).decode("ascii"),
    )
