# ai-yt-thought-leader-tracker

A daily YouTube channel monitor for AI / automation thought leaders. Built it because keeping up with the AI space manually was eating my week. I wanted a tool that did the watching for me and only surfaced what mattered.

## What it does

1. **Polls** a configurable list of YouTube channels via RSS feeds (no API key required for the core flow).
2. **Extracts transcripts** for any new videos - via Supadata API if you have a key (preferred, server-side, bypasses YouTube's IP rate limits) or falls back to `yt-dlp` subtitle extraction (free, local).
3. **Scores relevance** against a category-weighted keyword config (`high` / `medium` / `low`).
4. **Detects resource links** in video descriptions (templates, swipe files, lead magnets, downloads, gumroad / notion / google docs links).
5. **Generates a daily markdown digest** sorted by relevance, categorised into MUST WATCH / WORTH WATCHING / SKIM / SKIP, with resource acquisition checklists.
6. **Persistently dedupes** new vs. seen videos in a JSON state file so the same video isn't surfaced twice.

Designed to run unattended on a daily cron and write digests to a folder you actually read.

## Why it exists

The AI / automation YouTube space generates more content than any human can keep up with. Half of it is repetition. I wanted a daily 5-minute scan that told me which videos were new, which were worth watching, and which had downloadable resources I could grab without watching the whole thing first.

## Stack

- Python 3.9+
- `feedparser` (RSS parsing)
- `yt-dlp` (transcript + description fallback)
- `requests` (optional, for Supadata API)

Install:

```bash
pip install -r requirements.txt
```

`yt-dlp` should be available on `python3 -m yt_dlp`.

## Setup

1. **Configure channels** - edit `channels.json` to list the YouTube channels you want to track. Each entry needs `name`, `channel_id`, and `priority`. To find a channel ID, view a channel's page source and search for `"channelId":"UC...".`

2. **Configure keywords** - edit `keywords.json` with your relevance terms in three weighted categories (`high` / `medium` / `low`). The example shipped is tuned for AI agency / automation content.

3. **(Optional) Set up Supadata** - if you want to bypass YouTube's IP rate limits on transcript extraction, get a Supadata API key and export it:

   ```bash
   export SUPADATA_API_KEY=your_key_here
   ```

   Without it, the tool falls back to `yt-dlp` for transcripts (works fine for personal use).

## Usage

```bash
# Full run - all channels in channels.json, write digest to ./digests/
python youtube_monitor.py

# Single channel by partial name match
python youtube_monitor.py --channel "Liam"

# Skip transcript extraction (much faster, scores from titles only)
python youtube_monitor.py --no-transcripts

# Custom paths
python youtube_monitor.py \
    --channels ./my-channels.json \
    --keywords ./my-keywords.json \
    --output-dir ./my-digests \
    --state ./my-state/seen.json

# Override the lookback window
python youtube_monitor.py --lookback 7
```

## Cron setup

Run it daily at 7am via cron:

```
0 7 * * * cd /path/to/ai-yt-thought-leader-tracker && python youtube_monitor.py >> ./logs/cron.log 2>&1
```

Or wrap it in a `launchd` plist on macOS, a GitHub Action on a `schedule` trigger, or any other scheduler.

## Output format

Daily digests are written to `./digests/YYYY-MM-DD.md`:

```markdown
# Content Digest - 2026-04-09

**4 new video(s)** across 3 channel(s)

| Tier | Count |
|------|-------|
| MUST WATCH | 1 |
| WORTH WATCHING | 2 |
| SKIM | 1 |
| SKIP | 0 |

**2 video(s) have downloadable resources**

---

## MUST WATCH

### [Video title](https://youtube.com/watch?v=...)
**Channel name** | Score: 18 | 4502 words
Keywords: [H] ai agency, [H] cold email, [M] automation, ...

**Resources available:**
- https://docs.google.com/...
```

## Scope and limitations

- **Relevance scoring is keyword-based, not semantic.** Could be extended with embeddings or an LLM scoring pass.
- **Doesn't watch videos** - only reads transcripts and descriptions. Visual-only tutorials get scored from the title alone.
- **Transcript quality varies.** Auto-generated captions are noisier than manual ones. Some videos have no captions at all.
- **YouTube's RSS feed only returns the latest ~15 videos per channel** - if a channel posts 20 videos in a day you'll miss some.
- **Don't commit digest output** - transcripts are under copyright. The bundled `.gitignore` already excludes `digests/` and `state/`.

## License

MIT
