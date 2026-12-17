# Narrator Studio

**Turn books and long texts into narrated audio and ready-to-upload YouTube videos, on your own GPU.**

![License: MIT](https://img.shields.io/badge/license-MIT-green) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) ![NVIDIA GPU 8 GB](https://img.shields.io/badge/GPU-NVIDIA%208%20GB-76b900) ![Powered by Qwen3-TTS](https://img.shields.io/badge/voice-Qwen3--TTS%201.7B-7c3aed)

Narrator Studio is a self-hosted web app. The voice comes from the open
**[Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) 1.7B CustomVoice** model by the Qwen team (Alibaba).
Narrator Studio is everything around it:
- a decode engine about **3× faster** than the stock generation path;
- text cleanup and quality control;
- mastering and merging;
- video rendering and AI-written YouTube metadata;
- uploading, all in one web app.

You paste chapters (one or a hundred at a time). It cleans the text for listening, narrates it, masters it to streaming loudness, renders a video, writes the title, description and tags, and uploads to YouTube with playlists and scheduling.

![Dashboard](docs/screenshots/dashboard.png)

- **Fast on cheap hardware.** **7.1× realtime** on an 8 GB RTX 4060 *Laptop* GPU: 17 h 51 min of audio in 2 h 33 min of GPU time.
- **Long-form safe.**
  - Work resumes after a restart.
  - Each sentence is generated separately, so one bad take never ruins a chapter.
  - Every file is checked before upload.
- **One app for the whole job.** Library, queue, live listening, merging, video, YouTube, statistics.

> Tested on Ubuntu 24.04, NVIDIA RTX 4060 Laptop (8 GB), driver 595, CUDA 13.2 PyTorch wheels, Python 3.12, Node 22/24, ffmpeg 6.1.

---

## Contents

1. [Features](#features)
2. [Screenshots](#screenshots)
3. [Why it is fast](#why-it-is-fast)
4. [Requirements](#requirements)
5. [Install](#install)
6. [Run](#run)
7. [Configuration](#configuration)
8. [How to use](#how-to-use)
9. [Voice quality: recommended settings](#voice-quality-recommended-settings)
10. [Optimizations](#optimizations)
11. [Improvements and fixes](#improvements-and-fixes)
12. [Architecture](#architecture)
13. [HTTP API](#http-api)
14. [Troubleshooting](#troubleshooting)
15. [Responsible use](#responsible-use)
16. [License and credits](#license-and-credits)

---

## Features

| Area | What you get |
|---|---|
| **Library** | Books with cover, author, description, default voice and YouTube niche. Add chapters by pasting (headings like `Chapter 285 Title` are detected and split), uploading `.txt`/`.md`, or importing a whole book. Drag to reorder. |
| **Text cleanup** | A rule-based pass (translator notes, junk lines, stutters like `W-w-what`, ellipses, duplicate paragraphs), then an optional AI pass that fixes machine-translated English for the ear. The original text is always kept, so you can switch between **Read / Edit / Original** or revert. |
| **Generation queue** | Pause, resume and stop per chapter or for the whole queue. Shows progress, ETA and speed. Survives restarts. Any single segment can be re-generated. |
| **Quality control** | Each take is checked for whispering, pace and loudness against the chapter's median and re-taken once if it's off. Sentences that never stop are cut and re-sampled. |
| **Live listening** | Start listening while a chapter is still generating. |
| **Player** | Persistent bottom bar, 0.75–2× speed with pitch kept, spectrum view, ±15 s skip, previous/next, remembered position, keyboard and OS media keys. |
| **Mastering** | Hiss-tail trimming, a dynamic de-esser for the "sss" edge, EBU R128 loudness (−16 LUFS default), soft limiting. Outputs lossless FLAC plus MP3. |
| **Merging** | Join many chapters into one long video. All finished audio is reused (no regeneration), duplicates are skipped, each part announces its chapter, and YouTube chapter timestamps are written automatically. |
| **Video** | 1080p MP4 from the chapter image, book cover or a generated title card. A 6-hour video renders in seconds by looping a short pre-encoded clip. Every file is checked for length and silence before upload. |
| **Thumbnails** | 1280×720 with bold outlined headline, chapter badge and footer. |
| **YouTube** | OAuth connect, resumable uploads, one playlist per book, public/unlisted/private, scheduled release and "one every N hours" batches. Tracks processing and live status. AI writes the title, description (hook, summary, timestamps, episode links, hashtags), tags, pinned comment and thumbnail text before every upload. |
| **Research** | With an API key, competitor titles and tags for a niche, and view stats for your own videos. |
| **Stats and Playbook** | Production and upload statistics; a built-in guide for narration settings, packaging and channel growth. |
| **Sharing** | Public read-only listening page per book (`/listen/<token>`). |
| **Usability** | Ctrl+K quick jump, Alt+1…7 for the pages, filters and search on the chapter list, Shift-click range selection, "select 288-317" range input, floating bulk-action bar. Dark and light themes. |

---

## Screenshots

**Library:** every book with its cover, progress, audio length and videos.

![Library](docs/screenshots/library.png)

**Book page:** search, filter chips with counts, range selection (`288-317`), Shift-click, and a bulk bar for Generate / Merge / Upload.

![Book](docs/screenshots/book.png)

**Channel profile:** the AI uses your channel name, tagline and links in every description; the About text, keywords, profile picture and banner can be copied into YouTube.

![Channel profile](docs/screenshots/settings-channel.png)

**Audio settings:** loudness target and voice tone (the de-esser strength); changing them re-masters existing audio without regenerating.

<img src="docs/screenshots/settings-audio.png" width="520" alt="Audio settings">

---

## Why it is fast

The voice model is unchanged; the speed comes from how it is driven.

**The stock Qwen3-TTS path, per audio frame (12.5 frames per second of audio):**
- 1 talker step through Hugging Face `generate()`;
- plus a *nested* `generate()` of the code predictor for 15 more codes.

That's about 16 Python-driven forward passes per frame, each with its own kernel launches and CPU↔GPU syncs. The GPU spends most of its time waiting.

**What Narrator Studio does instead:**

| # | Technique | Effect |
|---|---|---|
| 1 | **One CUDA graph per audio frame.** The 15 code-predictor steps, the talker step and the sampling are captured once and replayed as a single launch. | Removes ~16 rounds of Python and launch overhead per frame |
| 2 | **Static, pre-allocated KV caches** for talker and code predictor | No allocation or resizing during generation; required for graph replay |
| 3 | **Sampling on the GPU** (temperature, top-k, top-p, repetition penalty via an exponential race instead of `multinomial`) | No CPU sync per token |
| 4 | **Continuous stream of sentences** (`stream_talker.py`): about 45 GPU slots on an 8 GB card, each with its own cache position. A slot whose sentence ends is refilled at once with the next sentence, across chapter boundaries. | One frame costs almost the same for 8 or 45 sentences, and no slot waits for the longest sentence of a batch. With fixed batches, 44% of all computed frames were thrown away. |
| 5 | **Per-sentence frame caps** | A sentence that never stops is cut at 1.6× its expected length and re-sampled, without holding anything else up |
| 6 | **Separate workers** for GPU, AI cleanup, mastering/video and uploads | The GPU never waits for ffmpeg, the network or YouTube |
| 7 | **Fast post-processing**: one-pass de-esser, numpy loudness, parallel MP3 chunks, loop-copied video | Minutes of post-processing instead of hours |

**Measured on an RTX 4060 Laptop (8 GB):**

| Task | Stock / before | Narrator Studio |
|---|---|---|
| Same batch of 6 sentences | 20 s (stock library path) | **7 s** (~3× faster) |
| Overall narration speed | – | **7.1× realtime** (17 h 51 min audio in 2 h 33 min GPU time; batches average 7.5×) |
| Mastering 7.4 h of audio | 285 s (first version) | **85 s** |
| Rendering a 6.5 h video | hours with a full re-encode | **~12 s**, ~0.5 GB |
| 39-chapter merge | full regeneration | **2393 of 2452 segments reused** |

Quality was checked too: with the same settings, the fast engine and the stock path scored the same on intelligibility and voicing (see [Voice quality](#voice-quality-recommended-settings)).

---

## Requirements

| | Minimum | Notes |
|---|---|---|
| GPU | NVIDIA, **8 GB VRAM** | CUDA-capable driver. CPU-only is not supported. With less free VRAM the Studio uses fewer slots (slower, same audio). |
| OS | Linux (Ubuntu 22.04+) | Windows via WSL2 should work but is untested. |
| Python | 3.12 | |
| Node.js | 20+ | Only to build the web app; not needed with Docker. |
| ffmpeg | 6+ | `sudo apt install ffmpeg` |
| Fonts | Noto or DejaVu | `sudo apt install fonts-noto-core fonts-dejavu-core` (thumbnails and title cards). |
| Disk | ~5 GB for the model plus ~75 MB per hour of finished audio | Segments are kept so chapters can be re-mastered and merged without regenerating. |

---

## Install

```bash
# 1. Get the code (this repository: Qwen3-TTS + the studio/ folder)
git clone <your-fork-url> narrator-studio
cd narrator-studio

# 2. Python environment
python3 -m venv .venv
# Install PyTorch for YOUR CUDA version: pick the command at https://pytorch.org/get-started/locally/
.venv/bin/pip install torch torchaudio
.venv/bin/pip install -e . -r studio/requirements.txt

# 3. Model weights (~4.3 GB), into the repository root
.venv/bin/pip install -U "huggingface_hub[cli]"
.venv/bin/huggingface-cli download Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice --local-dir ./Qwen3-TTS-12Hz-1.7B-CustomVoice

# 4. Settings (optional, but needed for AI cleanup and YouTube)
cp studio/.env.example studio/.env
nano studio/.env
```

The web app is built automatically on first start (`npm ci` + `npm run build` in `studio/web`).

---

## Run

### As a background service (recommended)

```bash
./studio/studio.sh start     # starts in the background, prints the URL once the model is loaded
./studio/studio.sh status    # running? GPU memory, what is generating
./studio/studio.sh logs      # follow the log (Ctrl+C leaves; the server keeps running)
./studio/studio.sh restart
./studio/studio.sh stop      # stops and frees the GPU. Nothing is deleted; unfinished work resumes on start.
```

Open **http://127.0.0.1:8010**.

### In the foreground / development

```bash
./studio/run.sh                  # same server in the foreground
STUDIO_SLOTS=24 ./studio/run.sh  # leave GPU memory for other apps
./studio/run.sh --dev            # hot-reloading UI on http://localhost:5173 (proxies /api)
```

### Docker

Needs the NVIDIA driver and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html).

```bash
docker compose up -d --build     # → http://localhost:8010
docker compose logs -f
```

The model folder is mounted read-only and `studio/data` holds everything you create.

Only one instance can run at a time. A lock file and a port check stop a second copy, because 8 GB fits one model.

---

## Configuration

All settings are environment variables, read from `studio/.env` by `run.sh`, `studio.sh` and Docker.

| Variable | Default | Purpose |
|---|---|---|
| `STUDIO_SLOTS` | what fits | Cap on the sentences spoken at once. By default the Studio uses as many slots as fit in the free VRAM (about 45 on an 8 GB card) and drops by a quarter on out-of-memory. Set e.g. `32` to leave memory for other apps. |
| `STUDIO_STREAM` | `1` | `0` switches back to the older fixed batches (about 4× slower). |
| `STUDIO_BATCH_SIZE` | `8` | Only with `STUDIO_STREAM=0`: sentences per batch. 8 = fastest, 6 leaves ~1 GB headroom, 4 for 6 GB cards. |
| `STUDIO_PORT` / `STUDIO_HOST` | `8010` / `127.0.0.1` | Where the web app listens. Use `0.0.0.0` only together with a password. |
| `STUDIO_PASSWORD` | – | Require a login. |
| `STUDIO_PUBLIC_URL` | `http://localhost:8010` | Base URL for the YouTube OAuth redirect. |
| `STUDIO_MODEL` / `STUDIO_DATA` | repo paths | Model folder and data folder. |
| `DEEPSEEK_API_KEY` | – | Enables AI cleanup and AI YouTube metadata. Any OpenAI-compatible endpoint works (`DEEPSEEK_BASE_URL`). |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Model name. |
| `DEEPSEEK_REASONING` | `off` | `off` / `low` / `high` thinking. |
| `DEEPSEEK_PARALLEL` | `4` | Parallel requests for long chapters. |
| `YOUTUBE_API_KEY` | – | Public data only: niche research and statistics. |
| `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` | – | OAuth client for uploads (can also be entered in Settings). |

In-app settings (**Settings** page):
- loudness target;
- voice tone (de-esser strength);
- video encoder (x264 or NVENC);
- automatic AI cleanup;
- your channel profile (name, tagline, About text, keywords, links), which the AI uses in every description.

---

## How to use

### 1. Create a book
**Books → New book.**
- Set the title, author, cover, and the default voice, language, style and expressiveness (see [recommended settings](#voice-quality-recommended-settings)).
- The **niche** field (e.g. `cultivation novel audiobook`) steers YouTube research and metadata.

### 2. Add chapters
Click **Add chapters** (top bar) and paste text.
- One chapter or a whole batch: lines like `Chapter 12: Title` start a new chapter.
- Preview the split, then **Save** (keep for later) or **Save & generate** (queue now).
- Cleanup runs in the background. A chapter waits for its cleanup before narration.
- You can also upload `.txt`/`.md` files from the book's menu.

### 3. Generate and listen
- Queue chapters from the book page: select them, then **Generate**, or use **Generate all** in the ⋯ menu.
- The top bar shows what is generating, the ETA and the speed.
- Press play on a generating chapter to listen live.
- Re-generate any single segment from the chapter page.

### 4. Select, filter and merge
On the book page:
- **Filters:** All, Not generated, In progress, Ready, Not on YouTube, On YouTube, Problems. A search box narrows them further.
- **Selection:**
  - Click a checkbox to select; **Shift+click** selects a range; **Ctrl+A** selects everything shown; **Esc** clears.
  - Type `288-317`, `1-9, 12` or `#1-#9` (row numbers) in the **Select** box.
- **Bulk bar:** **Generate**, **Merge**, **Merge & upload**, **Upload**.

Merging reuses every finished segment by hard link, so nothing is generated twice. It skips duplicate chapters, adds a short spoken title where a part doesn't start with its heading, and records timestamps for the YouTube description.

### 5. Video and YouTube
1. **Connect YouTube once** (Settings):
   1. In Google Cloud Console, create a project and enable **YouTube Data API v3**.
   2. Configure the OAuth consent screen (External) and add yourself as a test user.
   3. Create an OAuth client of type **Web application**. Add the redirect URI shown in Settings, e.g. `http://localhost:8010/api/youtube/callback`.
   4. Paste the client ID and secret, then click **Connect YouTube**.
2. **Upload** a chapter, a selection, or a merge. The dialog asks:
   - **Where:** the book playlist or a single video.
   - **Visibility:** public, unlisted or private.
   - **Schedule:** a fixed time, or "one every N hours" for a batch.

   AI writes fresh metadata for every upload. Tick *Use my edited details* to keep your own.
3. The app renders, checks the file (length and silence), uploads with the thumbnail, adds the video to the playlist, then shows YouTube's processing state until the video is live.

Google's limits:
- Until your Google Cloud project passes YouTube's API audit, uploads are forced to **private**.
- The default quota allows about **6 uploads per day**.
- Custom thumbnails need a phone-verified channel.

### 6. Re-master after changing the sound
Change **Voice tone** or the loudness target in Settings, then use **Save & remaster every chapter**, or **Remaster all** in a book's menu. It re-processes the existing audio (about a minute per hour of audio) and re-renders videos. Nothing is regenerated.

### Keyboard shortcuts

| Keys | Action |
|---|---|
| Ctrl/⌘ + K | Jump to any page or book |
| Alt + 1…7 | Home, Books, Queue, Stats, Activity, Playbook, Settings |
| Space, Shift + ← / → | Play/pause, skip in the player |
| Shift + click, Ctrl/⌘ + click | Range / toggle selection in a chapter list |
| Ctrl/⌘ + A, Esc | Select all shown / clear selection |

---

## Voice quality: recommended settings

These defaults were chosen by measurement, not by ear alone. Each configuration was scored on real novel text (12–18 clips each) with Whisper (word error rate), pitch tracking (pYIN), voicing, loudness and spectral balance.

| Setting | Recommended | Why |
|---|---|---|
| Voice | **Aiden** | Ryan is the model's "dynamic" voice: only ~70% of his speech frames were voiced (breathy, whisper-like), with an unsteady pace. Aiden: ~87% voiced. |
| Language | **English** (never *Auto*) | *Auto* gives the model no language tag. On text with Chinese names, the word error rate doubled (8.0% → 3.7% with English). |
| Style | Positive words only, e.g. *"A calm, composed male narrator reading an audiobook. Clear articulation, steady medium pace, warm and even tone."* | Writing "no whispering, no shouting" made output harsher and breathier. Negative instructions prime what they name. |
| Expressiveness | **0.6** | Fewer pitch jumps between sentences. |
| Sampling | talker top-k 50 / top-p 1.0; sub-talker temperature 0.3, top-k 10, top-p 0.7 | A cold sub-talker (the fine acoustic codes) gives a clearer, steadier timbre. Trimming the talker's top-p can drop the end-of-speech token and cause runaway takes. |
| Names | Write them normally (pinyin) | Phonetic respelling ("Jyahng Chun") was recognised *worse* than plain pinyin. |

Result on the same 2.5 minutes of a real chapter, old defaults vs new:

| | Before | After |
|---|---|---|
| Words misheard by Whisper | 15.1% | **2.9%** |
| Voiced (not whispered) speech | 74.9% | **88.2%** |
| Harshness (5–8 kHz vs 1–4 kHz energy) | −3.8 dB | **−15.4 dB** |
| Loudness swing (second to second) | 3.0 dB | 2.5 dB |

The fast engine was also checked against the stock library path with the same settings. Both scored the same (WER 6.6% vs 6.9%, voiced 86.7% vs 86.4%), so the speed-up does not change the sound.

---

## Optimizations

| What | How | Measured |
|---|---|---|
| **Decode loop** (`fast_talker.py`) | Replaces the model's per-frame `generate()`: static pre-allocated KV caches for talker and code predictor, the whole frame (15 sub-codes + talker step + sampling) captured as **one CUDA graph** and replayed. On-GPU sampling via an exponential race (no `multinomial`). Patches the loaded instance only; library files are unchanged. | ~3× faster than the stock path on the same batch (7 s vs 20 s); ~6–7× realtime on an RTX 4060 Laptop 8 GB at batch 6 |
| **Continuous stream** (`stream_talker.py`) | Every GPU slot runs its own sentence with its own cache column, position, frame counter, frame cap and temperature. A slot that reaches end-of-speech is harvested and refilled in the same frame with the next sentence in reading order, whatever chapter it belongs to. Prompts are encoded a few at a time ahead of need. Audio is decoded one sentence per call (fastest, and it frees the memory that used to limit the batch size). The text-embedding table lives in system RAM (a pure lookup), which makes room for ~7 more slots. Each finished take is checked, trimmed and saved on a CPU thread. | **SPEED_ROW** |
| **Same maths as the batch loop** | Fed the same codes, the stream loop's logits differ from the batch loop's by exactly as much as the batch loop differs from itself when its batch make-up changes (bf16 rounding; no drift over a sentence). Whisper word errors, voiced share, loudness and pace are the same on 120 sentences generated both ways. | |
| **Per-sentence frame caps** | Each sentence stops at 1.6× its expected length and is re-sampled once, so a runaway take costs one slot for a few seconds. | |
| **Mastering** | Loudness measured in numpy (BS.1770 K-weighting, no 192 kHz resampling). The de-esser uses O(n) moving averages and runs **once**: the shaped audio is cached as 16-bit PCM, then FLAC and parallel MP3 chunks (cut at silent segment boundaries) are encoded side by side and joined without re-encoding. | 7.4 h of audio mastered in **85 s** (was 285 s) |
| **Video** | The still frame is encoded once into a 5-minute loop clip with a keyframe every 300 frames, then looped with `-stream_loop` and copied; the MP3 track is copied, not re-encoded. | 6.5 h video in ~12 s, ~0.5 GB |
| **Merging** | Finished segments are hard-linked into the merged chapter; only missing parts (e.g. short spoken titles) are generated. | 2393 of 2452 segments reused in a 39-chapter merge |
| **AI cleanup** | Long chapters are split at paragraphs and cleaned in parallel. A length guard (0.75–1.4×) rejects anything that drops or invents text. Runs on separate worker threads, so the GPU never waits on the network. | ~5–10 s per chapter |
| **Process safety** | ffmpeg children die with the server (`PR_SET_PDEATHSIG`). Temp files get unique names, and every render is checked for duration and long silences before it replaces the old file. Single-instance lock. | |

---

## Improvements and fixes

Notable problems found in real use and fixed:

- **Silent second half in a 6-hour video.** An orphaned ffmpeg from an earlier run kept writing into the same temp file. Fixed with parent-death signals, unique temp names, and a duration and silence check before every upload.
- **Two servers at once.** This doubled VRAM use and halved the batch size. Fixed with a lock file and a port probe.
- **Sharp "sss" at the end of sentences.** The model appends ~0.2 s of hiss after the last word in about half of all takes (the stock library does it too). Each take is now trimmed of quiet, noisy tail frames, which removed 60 of 60 tails in testing. A dynamic de-esser handles sibilant peaks without dulling the voice.
- **Whispering, pitch swings, mumbled names.** Fixed by the measured voice, language, style and sampling defaults above.
- **Merges re-generating everything.** A single unfinished source chapter used to force a full re-generation. Merges now reuse audio part by part. They also skip duplicates and announce each chapter.
- **Duplicate chapter titles read twice.** Fixed by removing repeated paragraphs at import.
- **Mastering looked frozen.** Mastering now reports progress (`Master 45%`) on the book and chapter pages.
- **UI.** Calmer colour theme, grouped navigation, quick jump, filters, range selection and a bulk-action bar.

---

## Architecture

```
React + Vite + Tailwind (studio/web) ──HTTP / SSE──► FastAPI (studio/server.py)
                                                        │
              SQLite (data/studio.db) + files (data/chapters/<id>/seg_*.wav, master.*, video.mp4)
                                                        │
   ┌───────────────┬──────────────────┬─────────────────┼──────────────────┐
 GPU worker     cleanup workers     media worker       upload worker
 engine.py      cleanup.py          media.py           youtube.py + ytmeta.py
 fast_talker.py (AI, 2 threads)     master, video,     resumable upload, playlists,
                                    thumbnails         status polling, AI metadata
```

| File | Role |
|---|---|
| `server.py` | API, models, single-instance lock, static web app |
| `db.py` | SQLite store, migrations, default settings |
| `engine.py` | Text → continuous stream of sentences; slot planning for the free VRAM; OOM handling; sampling profile |
| `fast_talker.py` | CUDA-graph decode loop (frame step, sampling, fixed-batch mode) |
| `stream_talker.py` | Continuous batching on top of it: per-slot cache positions, harvest and refill |
| `textsplit.py` | Sentence/paragraph chunking with natural pauses; length estimates |
| `workers.py` | GPU queue, QC retakes, mastering, rendering, uploading, YouTube polling |
| `media.py` | Segment writing, tail trim, de-esser, loudness, master, video, thumbnails, media checks |
| `cleanup.py` | Rule-based and AI text cleanup; chapter splitting |
| `ytmeta.py` | Niche research, AI titles, descriptions and tags |
| `youtube.py` | OAuth and YouTube Data API client |
| `studio.sh`, `run.sh` | Service control and launcher |

All state is in SQLite and on disk, so stopping the server never loses work: queued and half-finished chapters continue on the next start.

---

## HTTP API

The web app uses a JSON API you can script against. A selection:

| Method & path | Does |
|---|---|
| `GET /api/status` | Engine state, current job, queue, GPU |
| `GET/POST /api/books`, `GET/PATCH/DELETE /api/books/{id}` | Books |
| `POST /api/books/{id}/import`, `POST /api/detect` | Import / preview chapter splitting |
| `POST /api/books/{id}/chapters`, `GET/PATCH /api/chapters/{id}` | Chapters |
| `POST /api/chapters/{id}/generate`, `POST /api/books/{id}/queue-all` | Queue generation |
| `POST /api/books/{id}/merge`, `POST /api/chapters/{id}/remerge` | Merge chapters |
| `POST /api/chapters/{id}/render`, `POST /api/remaster?book_id=` | Video / re-master |
| `POST /api/chapters/{id}/youtube`, `POST /api/books/{id}/youtube` | Upload one / many (scheduled) |
| `POST /api/chapters/{id}/youtube/suggest` | AI title, description and tags |
| `GET /api/stats`, `GET /api/youtube/performance` | Statistics |
| `GET /api/events` | Activity and error log |
| `GET /api/stream` | Server-sent events for live updates |

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `CUDA out of memory` | The Studio already retries with a quarter fewer slots. If it keeps happening, set `STUDIO_SLOTS` lower (e.g. 32), close other GPU apps and run only one Studio. |
| ~4 GB VRAM used while idle | Intended: the model stays loaded so the next chapter starts at once (the slot memory, ~2.7 GB, is only held while generating). `studio.sh stop` frees it. |
| Generation suddenly ~1.6× slower on a laptop | Running on battery: the NVIDIA driver caps the GPU's power. Plug in. |
| `SoX could not be found` in the log | Harmless warning from a dependency. `sudo apt install sox` silences it. |
| "Already running" / port in use | `./studio/studio.sh status`, then `stop`. Another program on 8010: set `STUDIO_PORT`. |
| YouTube uploads end up private | Your Google Cloud project hasn't passed the YouTube API audit yet. Switch them in YouTube Studio or apply for the audit. |
| `quotaExceeded` | The default daily quota allows ~6 uploads. Schedule the rest for tomorrow. |
| No AI cleanup / metadata | Set `DEEPSEEK_API_KEY` in `studio/.env` and restart. Without it, rule-based cleanup and plain titles are used. |
| Text spoken oddly (symbols, notes) | Open the chapter, then **Edit**, or **Clean again with AI**. |
| Voice too lively / too fast | Lower expressiveness, add "slow, unhurried pace" to the style, or set the book's playback speed to 0.9×. |

---

## Responsible use

- **Only narrate text you have the rights to.** Translations of web novels are usually owned by their translators or platforms. The software is neutral; your uploads are your responsibility.
- **YouTube monetization:** YouTube pays for AI-assisted videos but removes monetization from content it considers mass-produced, repetitive or generic. Give each video real value (original script or editing, consistent quality) instead of maximising volume.
- **Disclose synthetic content** where YouTube requires it. The upload settings include the AI-disclosure flag.
- **Keep your keys private.** `studio/.env` and `studio/data/` (which holds your YouTube token) are git-ignored. Never commit them.

---

## License and credits

- **Narrator Studio** (`studio/`, `docs/`, Docker files) is released under the **MIT License**. See [studio/LICENSE](studio/LICENSE).
- **Qwen3-TTS** (the `qwen_tts/` library, `finetuning/` and the model weights) is by the Qwen team, Alibaba Cloud, and licensed under **Apache-2.0**. See [LICENSE](LICENSE), the [Qwen3-TTS repository](https://github.com/QwenLM/Qwen3-TTS) and their original README in [docs/QWEN3-TTS.md](docs/QWEN3-TTS.md). Keep their license and notices when redistributing.
- The voice model used is **Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice** ([Hugging Face](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice)). Narrator Studio does not modify its weights.
- Built with FastAPI, React, Vite, Tailwind CSS, ffmpeg, NumPy and SciPy.
