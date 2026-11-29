# VidSlice

Cut long videos into clips and 9:16 shorts with ffmpeg. No Python packages required.

## Requirements

- ffmpeg + ffprobe on PATH (`winget install Gyan.FFmpeg`)
- Python 3.11+

## Commands

```powershell
# Inspect
python vidslice.py probe input.mp4

# Fast cut (stream copy, starts on the nearest keyframe)
python vidslice.py cut input.mp4 --start 0:10 --end 0:25 -o clip.mp4

# Frame-accurate cut (re-encodes, slower)
python vidslice.py cut input.mp4 --start 1:02:03 --end 1:02:33 -o clip.mp4 --accurate

# 9:16 short with a blurred background
python vidslice.py vertical input.mp4 --start 12:00 --duration 45 -o short.mp4

# Split into 60-second chunks
python vidslice.py split input.mp4 --every 60 -o clips

# Batch from CSV
python vidslice.py batch clips.csv
```

## Batch CSV

Header row is optional. Paths are relative to the CSV file. `mode` is `cut` (default)
or `vertical`.

```csv
input,start,end,output,mode
raw/episode1.mp4,0:15,0:52,shorts/e1_hook.mp4,vertical
raw/episode1.mp4,1:10,1:40,clips/e1_story.mp4,cut
```

## Notes

- `cut` defaults to stream copy: very fast, but the clip may begin at the previous
  keyframe. Use `--accurate` when timing matters.
- `vertical` always re-encodes and targets 1080x1920 by default (`--width`/`--height`
  for other sizes).
- Outputs never overwrite the input; `-y` is only passed to ffmpeg's own output file.
