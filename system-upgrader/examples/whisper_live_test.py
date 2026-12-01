# Live proof of the Whisper fallback machinery: FFmpeg audio extract (download_audio)
# + faster-whisper transcribe, on a ~18s clip. Re-run anytime to re-validate the heavy path.
import sys, os
sys.path.insert(0, r"C:\Users\pceci\.claude\skills\video-system-upgrader\scripts")
import ingest_video as iv

url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"  # "Me at the zoo" (~18s)
outdir = r"C:\Users\pceci\Claude\Projects\video-system-upgrader\outputs"
os.makedirs(outdir, exist_ok=True)

print("1) download_audio (yt-dlp + FFmpegExtractAudio)...")
audio = iv.download_audio(url, None, outdir)
print("   audio:", os.path.basename(audio), "| exists:", os.path.exists(audio))

print("2) transcribe (faster-whisper tiny, cpu/int8 — first run downloads weights)...")
text = iv.transcribe(audio, model="tiny")
print("   TRANSCRIPT:", repr(text[:300]))
print("   non-empty & non-degenerate:", bool(text and not iv.is_degenerate_captions(text)))

if os.path.exists(audio):
    os.remove(audio)
print("3) audio cleaned up:", not os.path.exists(audio))
