"""Opt-in live check: does config.VISION_MODEL accept image input?

Run explicitly with the server key configured: python tests/live_vision_model.py
Makes one literal_vision call on a synthetic image in a throwaway workspace and
prints accepted or rejected. Never collected by pytest and never run by the suite.
If the model rejects images, set DEEPSEEK_VISION_MODEL to one that accepts them.
"""
import base64
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw, ImageFont
from tutor import config
from tutor.ai import AIUnavailable, DeepSeek, literal_vision
from tutor.db import Store


def synthetic_image():
    image = Image.new('RGB', (900, 200), 'white'); d = ImageDraw.Draw(image)
    try: font = ImageFont.truetype(r'C:\Windows\Fonts\arial.ttf', 64)
    except OSError: font = ImageFont.load_default(size=64)
    d.text((30, 55), 'Let k = y + 7.', font=font, fill='black')
    out = io.BytesIO(); image.save(out, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(out.getvalue()).decode('ascii')


def main():
    report = {'vision_model': config.VISION_MODEL, 'text_model': config.MODEL}
    if not config.KEY:
        print(json.dumps({**report, 'result': 'not_run', 'detail': 'DEEPSEEK_API_KEY is not configured.'})); return 2
    with tempfile.TemporaryDirectory(prefix='live-vision-', ignore_cleanup_errors=True) as directory:
        store = Store(Path(directory)); ai = DeepSeek(store)
        try:
            reading = literal_vision(ai, [synthetic_image()])
            text = reading['transcription']
            report.update(result='accepted', readable=reading['readable'],
                          recognized=all(x in text for x in ('k', 'y', '7')))
        except AIUnavailable as exc:
            report.update(result='rejected', detail=str(exc))
        report['calls'] = store.rows('SELECT purpose,model,status,seconds FROM ai_calls ORDER BY created')
    report['limitation'] = 'One synthetic image; shows whether the request is accepted, not reading accuracy.'
    print(json.dumps(report, indent=2))
    return 0 if report['result'] == 'accepted' else 1


if __name__ == '__main__': raise SystemExit(main())
