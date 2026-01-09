from pathlib import Path
import subprocess

FONTS_DIR = Path("/Users/mierli/祷告（Youtube)/fonts")

# Check if fonts exist
font_files = list(FONTS_DIR.glob("*.otf"))
print(f"Found {len(font_files)} font files:")
for f in font_files:
    print(f"  - {f.name}")

# Test FFmpeg font detection
cmd = [
    "ffmpeg",
    "-f", "lavfi",
    "-i", "color=black:s=1280x720:d=1",
    "-vf", f"drawtext=fontfile={FONTS_DIR}/SourceHanSerifSC-Regular.otf:text='测试':fontsize=48:fontcolor=white:x=(w-text_w)/2:y=(h-text_h)/2",
    "-frames:v", "1",
    "test_font.png",
    "-y"
]
subprocess.run(cmd)
print("\nIf test_font.png was created successfully, your font setup works!")