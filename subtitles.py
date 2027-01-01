def srt_time(t: float) -> str:
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = int(t % 60)
    ms = min(999, int(round((t - int(t)) * 1000)))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def stamp(t: float) -> str:
    t = max(0.0, float(t))
    return f"[{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}]"


def build_srt(segments) -> str:
    """segments: [(text, start_sec, end_sec)]"""
    blocks = []
    for i, (text, start, end) in enumerate(segments, 1):
        text = text.strip()
        if not text:
            continue
        if end <= start:
            end = start + 0.5
        blocks.append(f"{len(blocks) + 1}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n")
    return "\n".join(blocks)