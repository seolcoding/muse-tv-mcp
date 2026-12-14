# /// script
# requires-python = ">=3.11"
# dependencies = ["fonttools[woff]==4.61.1"]
# ///
"""Run with uv run scripts/font.py after editing Korean copy."""
from pathlib import Path
from fontTools import subset
from fontTools.ttLib import TTFont

root = Path(__file__).resolve().parents[1]
site = root / 'site'
source = root / 'fonts/PretendardVariable.woff2'
text = ''.join(p.read_text() for p in site.iterdir() if p.suffix in {'.html','.js','.css','.json','.vtt'})
font = TTFont(source, recalcTimestamp=False)
opts = subset.Options()
opts.name_IDs = ['*']
opts.name_languages = ['*']
sub = subset.Subsetter(options=opts)
sub.populate(text=text + ''.join(chr(i) for i in range(32,127)) + '0123456789▶↗↓→↑↻×✓…재생중장면링크복사했어요대본준비하느라시작했어요분초이동화면보기연결실패선택')
sub.subset(font)
# Use a different family name for the modified font, preserving its license.
for item in font['name'].names:
    if item.nameID in (1,3,4,6,16,21,25):
        item.string = ('HubTextSubset' if item.nameID != 6 else 'HubTextSubset-Regular').encode(item.getEncoding())
font.flavor = 'woff2'
font.save(site / 'hub.woff2')
