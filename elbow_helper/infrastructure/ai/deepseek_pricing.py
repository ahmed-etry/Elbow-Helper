"""DeepSeek prices in billionths of a US dollar."""

from datetime import datetime, timezone

ASR_NANODOLLARS_PER_HOUR = 58_000_000  # Limited-time rate, independent of token peak hours.


def deepseek_cost(at: datetime, *, cache_hits: int, cache_misses: int, output: int,
                  audio_seconds: int = 0) -> int:
    utc = at.astimezone(timezone.utc)
    peak = utc.weekday() < 5 and (1 <= utc.hour < 4 or 6 <= utc.hour < 10)
    tokens = (2 if peak else 1) * (3 * cache_hits + 150 * cache_misses + 600 * output)
    return tokens + round(audio_seconds * ASR_NANODOLLARS_PER_HOUR / 3_600)
