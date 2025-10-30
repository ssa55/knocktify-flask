#!/usr/bin/env python3
"""
split_by_language.py

Usage:
    python split_by_language.py input.mp3 --model base --outdir ./out --min_duration 0.3

What it does:
 - Transcribes audio with Whisper (gets segments with start/end timestamps)
 - Detects language of each segment's text using langdetect
 - Merges contiguous segments that share the same detected language
 - Exports:
     1) per-segment audio files (e.g. 000_en_0-3.45.mp3)
     2) per-language concatenated files (e.g. all_en.mp3)
"""

import os
import argparse
import math
import uuid
from typing import List, Dict, Tuple
from pydub import AudioSegment
import whisper
from langdetect import detect, DetectorFactory
DetectorFactory.seed = 0  # deterministic langdetect

def transcribe_with_whisper(path: str, model_name: str="base"):
    model = whisper.load_model(model_name)
    # we want timestamps -> return segments
    print(f"[+] Transcribing with Whisper model='{model_name}' ... (this may take a while)")
    result = model.transcribe(path, word_timestamps=False)  # segments returned
    segments = result.get("segments", [])
    # segments: list of dicts with 'start', 'end', 'text'
    print(f"[+] Transcription done: {len(segments)} segments returned")
    return segments

def detect_lang_of_text(text: str) -> str:
    # langdetect returns language code like 'en','ar','ur' etc.
    try:
        lang = detect(text)
    except Exception:
        lang = "un"  # unknown
    return lang

def merge_adjacent_by_lang(segments: List[dict]) -> List[dict]:
    merged = []
    for seg in segments:
        s = seg["start"]
        e = seg["end"]
        text = seg["text"].strip()
        lang = detect_lang_of_text(text) if text else "un"
        if not merged:
            merged.append({"start": s, "end": e, "text": text, "lang": lang})
        else:
            last = merged[-1]
            if last["lang"] == lang:
                # extend
                last["end"] = e
                last["text"] = (last["text"] + " " + text).strip()
            else:
                merged.append({"start": s, "end": e, "text": text, "lang": lang})
    return merged

def export_segments_and_concat(audio_path: str, merged_segments: List[dict], outdir: str, min_duration: float=0.2):
    os.makedirs(outdir, exist_ok=True)
    audio = AudioSegment.from_file(audio_path)
    per_lang_segments: Dict[str, List[str]] = {}

    def sec_to_ms(t): return int(round(t * 1000))

    print(f"[+] Exporting {len(merged_segments)} merged segments...")
    for i, seg in enumerate(merged_segments):
        start_ms = sec_to_ms(seg["start"])
        end_ms = sec_to_ms(seg["end"])
        dur_s = (end_ms - start_ms) / 1000.0
        if dur_s < min_duration:
            print(f"    [-] skipping very short segment #{i} ({dur_s:.2f}s) lang={seg['lang']}")
            continue
        clip = audio[start_ms:end_ms]
        safe_text = (seg["text"][:40].strip().replace("\n", " ").replace(" ", "_"))
        fname = f"{i:03d}_{seg['lang']}_{seg['start']:.2f}-{seg['end']:.2f}.mp3"
        outpath = os.path.join(outdir, fname)
        clip.export(outpath, format="mp3")
        print(f"    [+] saved: {outpath} ({dur_s:.2f}s) lang={seg['lang']}")
        per_lang_segments.setdefault(seg["lang"], []).append(outpath)

    # For each language, concatenate clips and save single file
    print("[+] Concatenating per-language files...")
    for lang, files in per_lang_segments.items():
        if not files:
            continue
        combined = None
        for f in files:
            seg_audio = AudioSegment.from_file(f)
            if combined is None:
                combined = seg_audio
            else:
                combined = combined + seg_audio
        lang_file = os.path.join(outdir, f"all_{lang}.mp3")
        combined.export(lang_file, format="mp3")
        print(f"    [+] concatenated {len(files)} clips -> {lang_file}")

    return per_lang_segments

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input", help="input mp3 file")
    ap.add_argument("--model", default="base", help="whisper model (tiny, base, small, medium, large)")
    ap.add_argument("--outdir", default="./out", help="output directory")
    ap.add_argument("--min_duration", type=float, default=0.25, help="minimum clip duration in seconds")
    args = ap.parse_args()

    segments = transcribe_with_whisper(args.input, model_name=args.model)
    merged = merge_adjacent_by_lang(segments)
    per_lang = export_segments_and_concat(args.input, merged, args.outdir, args.min_duration)
    print("[+] Done.")
    print("[+] Languages detected:", ", ".join(per_lang.keys()))

if __name__ == "__main__":
    main()
