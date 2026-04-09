#!/usr/bin/env python3
"""
YouTube Content Monitor - daily channel scanner.

Monitors a configurable list of YouTube channels via RSS feeds, extracts
transcripts for new videos, scores each video against a relevance keyword
config, extracts resource/lead-magnet links from descriptions, and writes
a markdown daily digest. Persistent dedup via a JSON state file.

Designed to run unattended on a daily cron.

Usage:
    # Full run (all channels in channels.json)
    python youtube_monitor.py

    # Single channel by partial name match
    python youtube_monitor.py --channel "Liam"

    # Skip transcript extraction (faster, scores from title only)
    python youtube_monitor.py --no-transcripts

    # Override the lookback window
    python youtube_monitor.py --lookback 7

    # Custom paths
    python youtube_monitor.py \\
        --channels ./channels.json \\
        --keywords ./keywords.json \\
        --output-dir ./digests \\
        --state ./state/seen_videos.json
"""

import argparse
import json
import logging
import re
import ssl
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import feedparser
except ImportError:
    print("ERROR: feedparser is required. Install with: pip install feedparser")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

DEFAULT_CHANNELS = Path("./channels.json")
DEFAULT_KEYWORDS = Path("./keywords.json")
DEFAULT_STATE = Path("./state/seen_videos.json")
DEFAULT_OUTPUT = Path("./digests")

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s - %(message)s"
log = logging.getLogger("youtube_monitor")

# Resource link patterns in video descriptions
RESOURCE_PATTERNS = [
    r"https?://(?:docs\.google\.com|drive\.google\.com)/\S+",
    r"https?://(?:www\.)?notion\.so/\S+",
    r"https?://(?:www\.)?gumroad\.com/\S+",
    r"https?://(?:www\.)?stan\.store/\S+",
    r"https?://(?:www\.)?whop\.com/\S+",
    r"https?://(?:www\.)?skool\.com/\S+",
    r"https?://(?:www\.)?airtable\.com/\S+",
    r"https?://\S+\.pdf",
    r"https?://\S+download\S*",
    r"https?://\S+template\S*",
    r"https?://\S+free\S*",
    r"https?://\S+resource\S*",
    r"https?://\S+lead[_-]?magnet\S*",
    r"https?://\S+cheat[_-]?sheet\S*",
    r"https?://\S+swipe[_-]?file\S*",
    r"https?://\S+blueprint\S*",
    r"https?://\S+playbook\S*",
]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_channels(path: Path) -> list[dict]:
    """Load channel configs from JSON. Expects {"channels": [...]}."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data["channels"]


def load_keywords(path: Path) -> dict:
    """Load relevance keyword config from JSON.

    Expected shape: {"high": [...], "medium": [...], "low": [...]}.
    Returns an empty default if the file doesn't exist.
    """
    if not path.exists():
        log.warning(f"Keywords file not found: {path} (relevance scoring will return 0)")
        return {"high": [], "medium": [], "low": []}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_seen(path: Path) -> dict:
    """Load seen videos tracker. Returns {video_id: {date, title, channel}}."""
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_seen(path: Path, seen: dict) -> None:
    """Persist seen videos tracker."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(seen, f, indent=2, default=str)


# ---------------------------------------------------------------------------
# Feed fetching
# ---------------------------------------------------------------------------


def fetch_rss(channel_id: str) -> list[dict]:
    """Fetch recent videos from a YouTube channel's RSS feed."""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"

    # macOS Python often has SSL cert issues - fetch XML manually
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    resp = urllib.request.urlopen(req, timeout=15, context=ctx)
    xml_data = resp.read().decode("utf-8")
    feed = feedparser.parse(xml_data)

    videos = []
    for entry in feed.entries:
        video_id = entry.get("yt_videoid", "")
        if not video_id:
            link = entry.get("link", "")
            match = re.search(r"v=([a-zA-Z0-9_-]{11})", link)
            video_id = match.group(1) if match else ""

        if not video_id:
            continue

        published = entry.get("published", "")
        videos.append({
            "video_id": video_id,
            "title": entry.get("title", "Unknown"),
            "link": f"https://www.youtube.com/watch?v={video_id}",
            "published": published,
            "summary": entry.get("summary", ""),
        })

    return videos


# ---------------------------------------------------------------------------
# Transcript extraction (Supadata first, yt-dlp fallback)
# ---------------------------------------------------------------------------


def extract_transcript(video_id: str) -> str | None:
    """Extract transcript via Supadata API (preferred) or yt-dlp (fallback)."""
    text = _extract_transcript_supadata(video_id)
    if text:
        return text
    return _extract_transcript_ytdlp(video_id)


def _extract_transcript_supadata(video_id: str) -> str | None:
    """Extract transcript via Supadata API (bypasses YouTube IP rate limits)."""
    import os

    try:
        import requests as _requests
    except ImportError:
        log.debug("requests library not available, skipping Supadata")
        return None

    api_key = os.environ.get("SUPADATA_API_KEY")
    if not api_key:
        log.debug("SUPADATA_API_KEY not set, skipping Supadata")
        return None

    try:
        resp = _requests.get(
            "https://api.supadata.ai/v1/youtube/transcript",
            headers={"x-api-key": api_key},
            params={
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "lang": "en",
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        segments = data.get("content", [])
        if segments:
            text = " ".join(s.get("text", "") for s in segments).strip()
            if text and len(text.split()) > 20:
                log.info(f"Supadata got {len(text.split())} words for {video_id}")
                return text
        log.info(f"Supadata returned empty for {video_id}")
        return None
    except Exception as e:
        log.info(f"Supadata failed for {video_id}: {e}")
        return None


def _extract_transcript_ytdlp(video_id: str) -> str | None:
    """Fallback transcript extraction using yt-dlp subtitles."""
    import json as _json
    import tempfile

    url = f"https://www.youtube.com/watch?v={video_id}"

    # Method A: download VTT subtitle file via yt-dlp
    with tempfile.TemporaryDirectory() as tmpdir:
        for sub_flag in (["--write-subs"], ["--write-auto-subs"]):
            try:
                subprocess.run(
                    [
                        "python3", "-m", "yt_dlp",
                        "--skip-download",
                        *sub_flag,
                        "--sub-lang", "en",
                        "--sub-format", "vtt",
                        "--convert-subs", "vtt",
                        "-o", f"{tmpdir}/%(id)s.%(ext)s",
                        url,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except (subprocess.TimeoutExpired, Exception) as e:
                log.debug(f"yt-dlp VTT download failed for {video_id}: {e}")
                continue

            vtt_files = list(Path(tmpdir).glob("*.vtt"))
            if not vtt_files:
                continue

            text = _parse_vtt(vtt_files[0])
            if text and len(text.split()) > 20:
                log.info(f"yt-dlp VTT fallback got {len(text.split())} words for {video_id}")
                return text

    # Method B: get json3 subtitle URL from metadata
    try:
        r = subprocess.run(
            [
                "python3", "-m", "yt_dlp",
                "--skip-download", "--dump-json", "--no-warnings",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if r.returncode == 0 and r.stdout.strip():
            data = _json.loads(r.stdout)
            for sub_key in ("subtitles", "automatic_captions"):
                subs = data.get(sub_key, {})
                en_subs = subs.get("en", [])
                for s in en_subs:
                    if s.get("ext") == "json3":
                        text = _fetch_json3_subs(s["url"])
                        if text and len(text.split()) > 20:
                            log.info(f"yt-dlp json3 fallback got {len(text.split())} words for {video_id}")
                            return text
                        break
    except Exception as e:
        log.debug(f"yt-dlp json3 fallback failed for {video_id}: {e}")

    log.warning(f"No transcript available for {video_id} (all methods failed)")
    return None


def _fetch_json3_subs(json3_url: str) -> str | None:
    """Fetch json3 subtitle data directly via urllib and extract text."""
    import json as _json

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(json3_url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    })
    try:
        resp = urllib.request.urlopen(req, timeout=15, context=ctx)
        sub_data = _json.loads(resp.read().decode("utf-8"))
        texts = []
        seen = set()
        for event in sub_data.get("events", []):
            for seg in event.get("segs", []):
                t = seg.get("utf8", "").strip()
                if t and t != "\n" and t not in seen:
                    seen.add(t)
                    texts.append(t)
        return " ".join(texts) if texts else None
    except Exception as e:
        log.debug(f"json3 fetch failed: {e}")
        return None


def _parse_vtt(vtt_path: Path) -> str:
    """Parse a VTT subtitle file into plain text, removing timestamps and duplicates."""
    raw = vtt_path.read_text(encoding="utf-8", errors="replace")
    lines = []
    seen = set()
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("WEBVTT") or line.startswith("Kind:") or line.startswith("Language:"):
            continue
        if re.match(r"^\d{2}:\d{2}:\d{2}\.\d{3}\s*-->", line):
            continue
        if re.match(r"^\d+$", line):
            continue
        clean = re.sub(r"<[^>]+>", "", line).strip()
        if not clean:
            continue
        if clean not in seen:
            seen.add(clean)
            lines.append(clean)
    return " ".join(lines)


def extract_description(video_id: str) -> str | None:
    """Extract video description using yt-dlp (no download)."""
    try:
        result = subprocess.run(
            [
                "python3", "-m", "yt_dlp",
                "--skip-download",
                "--print", "%(description)s",
                f"https://www.youtube.com/watch?v={video_id}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
        return None
    except Exception as e:
        log.warning(f"Description extraction failed for {video_id}: {e}")
        return None


def find_resource_links(description: str) -> list[str]:
    """Extract potential resource/lead magnet links from video description."""
    if not description:
        return []

    links = set()
    for pattern in RESOURCE_PATTERNS:
        for match in re.finditer(pattern, description, re.IGNORECASE):
            url = match.group(0).rstrip(".,;:)\"'")
            links.add(url)

    return sorted(links)


# ---------------------------------------------------------------------------
# Relevance scoring
# ---------------------------------------------------------------------------


def score_relevance(
    title: str,
    transcript: str | None,
    keywords: dict,
    channel_priority: str = "medium",
) -> tuple[int, list[str]]:
    """Score video relevance against the keyword config.

    Returns (score, matched_keywords).
    """
    text = (title + " " + (transcript or "")).lower()
    score = 0
    matched = []

    for keyword in keywords.get("high", []):
        if keyword in text:
            score += 3
            matched.append(f"[H] {keyword}")

    for keyword in keywords.get("medium", []):
        if keyword in text:
            score += 2
            matched.append(f"[M] {keyword}")

    for keyword in keywords.get("low", []):
        if keyword in text:
            score += 1
            matched.append(f"[L] {keyword}")

    # Channel priority boost
    if channel_priority == "high":
        score += 3
        matched.append("[P] high-priority channel")

    return score, matched


def relevance_tier(score: int) -> str:
    """Map score to a tier label."""
    if score >= 15:
        return "MUST WATCH"
    elif score >= 8:
        return "WORTH WATCHING"
    elif score >= 4:
        return "SKIM"
    else:
        return "SKIP"


# ---------------------------------------------------------------------------
# Main monitor logic
# ---------------------------------------------------------------------------


def monitor(
    channels: list[dict],
    keywords: dict,
    state_path: Path,
    skip_transcripts: bool = False,
    lookback_days: int = 3,
) -> list[dict]:
    """
    Check all channels for new videos, extract transcripts, score relevance.

    Returns list of processed video dicts.
    """
    seen = load_seen(state_path)
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    results = []

    for channel in channels:
        name = channel["name"]
        channel_id = channel["channel_id"]
        log.info(f"Checking {name} ({channel_id})...")

        videos = fetch_rss(channel_id)
        log.info(f"  Found {len(videos)} videos in feed")

        for video in videos:
            vid = video["video_id"]

            if vid in seen:
                continue

            log.info(f"  NEW: {video['title']}")

            transcript = None
            if not skip_transcripts:
                log.info(f"    Extracting transcript...")
                transcript = extract_transcript(vid)
                if transcript:
                    word_count = len(transcript.split())
                    log.info(f"    Transcript: {word_count} words")
                else:
                    log.info(f"    No transcript available")

            description = extract_description(vid)
            resource_links = find_resource_links(description)
            if resource_links:
                log.info(f"    Found {len(resource_links)} resource link(s)")

            score, matched = score_relevance(
                video["title"], transcript, keywords, channel.get("priority", "medium")
            )
            tier = relevance_tier(score)
            log.info(f"    Relevance: {score} ({tier})")

            result = {
                "video_id": vid,
                "title": video["title"],
                "link": video["link"],
                "published": video["published"],
                "channel": name,
                "channel_priority": channel.get("priority", "medium"),
                "transcript_words": len(transcript.split()) if transcript else 0,
                "relevance_score": score,
                "relevance_tier": tier,
                "matched_keywords": matched,
                "resource_links": resource_links,
                "has_resources": len(resource_links) > 0,
            }
            results.append(result)

            seen[vid] = {
                "date": datetime.now(timezone.utc).isoformat(),
                "title": video["title"],
                "channel": name,
                "score": score,
                "tier": tier,
            }

    save_seen(state_path, seen)

    # Filter out standard CTAs that appear on most videos from the same channel
    _deduplicate_resources(results)

    return results


def _deduplicate_resources(results: list[dict]) -> None:
    """Remove resource links that appear on most videos from the same channel."""
    from collections import Counter

    channel_videos: dict[str, int] = Counter()
    channel_links: dict[str, Counter] = {}
    for r in results:
        ch = r["channel"]
        channel_videos[ch] += 1
        if ch not in channel_links:
            channel_links[ch] = Counter()
        for link in r["resource_links"]:
            channel_links[ch][link] += 1

    # Standard CTAs: appear on 50%+ of a channel's videos (min 3 videos)
    standard_ctas: set[str] = set()
    for ch, link_counts in channel_links.items():
        total = channel_videos[ch]
        if total < 3:
            continue
        for link, count in link_counts.items():
            if count / total >= 0.5:
                standard_ctas.add(link)
                log.info(f"  Filtered standard CTA: {link} ({count}/{total} videos)")

    for r in results:
        r["resource_links"] = [l for l in r["resource_links"] if l not in standard_ctas]
        r["has_resources"] = len(r["resource_links"]) > 0


# ---------------------------------------------------------------------------
# Digest generation
# ---------------------------------------------------------------------------


def generate_digest(results: list[dict], today: str) -> str:
    """Generate a markdown daily digest from monitor results."""
    if not results:
        return f"# Content Digest - {today}\n\nNo new videos found today.\n"

    results.sort(key=lambda r: r["relevance_score"], reverse=True)

    must_watch = [r for r in results if r["relevance_tier"] == "MUST WATCH"]
    worth_watching = [r for r in results if r["relevance_tier"] == "WORTH WATCHING"]
    skim = [r for r in results if r["relevance_tier"] == "SKIM"]
    skip = [r for r in results if r["relevance_tier"] == "SKIP"]
    with_resources = [r for r in results if r["has_resources"]]

    lines = [
        f"# Content Digest - {today}",
        "",
        f"**{len(results)} new video(s)** across {len(set(r['channel'] for r in results))} channel(s)",
        "",
        f"| Tier | Count |",
        f"|------|-------|",
        f"| MUST WATCH | {len(must_watch)} |",
        f"| WORTH WATCHING | {len(worth_watching)} |",
        f"| SKIM | {len(skim)} |",
        f"| SKIP | {len(skip)} |",
        "",
    ]

    if with_resources:
        lines.append(f"**{len(with_resources)} video(s) have downloadable resources** (see below)")
        lines.append("")

    if must_watch:
        lines.append("---")
        lines.append("")
        lines.append("## MUST WATCH")
        lines.append("")
        for v in must_watch:
            lines.append(f"### [{v['title']}]({v['link']})")
            lines.append(f"**{v['channel']}** | Score: {v['relevance_score']} | {v['transcript_words']} words")
            lines.append(f"Keywords: {', '.join(v['matched_keywords'][:8])}")
            if v["resource_links"]:
                lines.append("")
                lines.append("**Resources available:**")
                for link in v["resource_links"]:
                    lines.append(f"- {link}")
            lines.append("")

    if worth_watching:
        lines.append("---")
        lines.append("")
        lines.append("## WORTH WATCHING")
        lines.append("")
        for v in worth_watching:
            lines.append(f"- **[{v['title']}]({v['link']})** - {v['channel']} (Score: {v['relevance_score']})")
            if v["resource_links"]:
                lines.append(f"  - Resources: {', '.join(v['resource_links'][:3])}")
        lines.append("")

    if skim:
        lines.append("---")
        lines.append("")
        lines.append("## SKIM (read title + description only)")
        lines.append("")
        for v in skim:
            lines.append(f"- [{v['title']}]({v['link']}) - {v['channel']}")
        lines.append("")

    if skip:
        lines.append("---")
        lines.append("")
        lines.append("## SKIP (low relevance)")
        lines.append("")
        for v in skip:
            lines.append(f"- ~~{v['title']}~~ - {v['channel']}")
        lines.append("")

    if with_resources:
        lines.append("---")
        lines.append("")
        lines.append("## Resource Acquisition")
        lines.append("")
        lines.append("The following videos contain downloadable resources (templates, SOPs, swipe files, etc.).")
        lines.append("")
        for v in with_resources:
            lines.append(f"### {v['title']} ({v['channel']})")
            for link in v["resource_links"]:
                lines.append(f"- [ ] {link}")
            lines.append("")

    lines.append("---")
    lines.append(f"*Generated {datetime.now().strftime('%Y-%m-%d %H:%M')} by YouTube Content Monitor*")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="YouTube Content Monitor - scan channels, extract, score, digest"
    )
    parser.add_argument("--channel", metavar="NAME", help="Monitor a single channel by partial name match")
    parser.add_argument("--no-transcripts", action="store_true", help="Skip transcript extraction (faster)")
    parser.add_argument("--lookback", type=int, default=3, help="Process videos from the last N days (default: 3)")
    parser.add_argument("--channels", type=Path, default=DEFAULT_CHANNELS, help="Path to channels.json")
    parser.add_argument("--keywords", type=Path, default=DEFAULT_KEYWORDS, help="Path to keywords.json")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE, help="Path to seen videos state file")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT, help="Output directory for digests")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = parser.parse_args()

    logging.basicConfig(level=getattr(logging, args.log_level), format=LOG_FORMAT)

    channels = load_channels(args.channels)
    keywords = load_keywords(args.keywords)

    if args.channel:
        channels = [c for c in channels if args.channel.lower() in c["name"].lower()]
        if not channels:
            log.error(f"No channel matched: {args.channel}")
            sys.exit(1)

    log.info(f"Monitoring {len(channels)} channel(s), lookback={args.lookback} days")

    results = monitor(
        channels,
        keywords,
        state_path=args.state,
        skip_transcripts=args.no_transcripts,
        lookback_days=args.lookback,
    )

    today = datetime.now().strftime("%Y-%m-%d")
    digest = generate_digest(results, today)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    output_path = args.output_dir / f"{today}.md"
    output_path.write_text(digest, encoding="utf-8")

    print(f"\n{'='*60}")
    print(f"Content Digest - {today}")
    print(f"{'='*60}")
    print(f"Videos found: {len(results)}")

    tiers = {}
    for r in results:
        tier = r["relevance_tier"]
        tiers[tier] = tiers.get(tier, 0) + 1
    for tier, count in sorted(tiers.items()):
        print(f"  {tier}: {count}")

    resources = sum(1 for r in results if r["has_resources"])
    if resources:
        print(f"  Videos with resources: {resources}")

    print(f"\nDigest saved: {output_path}")


if __name__ == "__main__":
    main()
