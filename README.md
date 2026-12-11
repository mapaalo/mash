# Mash

A deliberately dumb mashup maker for Mac. Free and open source.

1. Drop in two songs.
2. Mash splits each one into vocals, drums, bass and music, and matches the tempo for you.
3. Tap the parts you want to hear together.
4. Drag one slider to set when Song A joins. It snaps to the beat.
5. Play, then Export a WAV.

There is nothing to configure and nothing to beat-match by hand.

## Install

You need a Mac with [Homebrew](https://brew.sh). Then:

```bash
git clone https://github.com/mapaalo/mash.git
cd mash
./setup.sh
```

The script installs Rust, Node, ffmpeg, Rubber Band and uv through Homebrew, sets up the audio
engine, and builds `Mash.app`. Drag the app to Applications. Keep the `mash` folder where it is,
because the app runs its audio engine from there. If you move the folder, run `./setup.sh` again.

The first song you load downloads the stem-splitting model (about 80 MB). After that, a song
takes around 20 seconds to split on an M1 Pro.

## Privacy

Everything happens on your Mac. Your songs are never uploaded. The only network use is the
one-time model download. The audio engine listens on `127.0.0.1` only.

Split audio is cached in `~/Library/Application Support/Mash` (about 150 MB per song, safe to
delete). Exports go to `~/Music/Mash`.

## Good to know

- Song A is stretched onto Song B's tempo. Half-time and double-time fits are used when closer.
- "Match key" shifts Song A into Song B's key. Key detection can guess wrong; untick it if the
  vocals sound off.
- The slider snaps to beats, not bars. If the vocals feel a beat off, tap an arrow.
- Songs played to a drifting live tempo will slide out of sync.
- Only mash up music you have the right to use.

## How it is built

A small [Tauri](https://tauri.app) window (`src-tauri/`) starts a local Python engine
(`engine/`) and shows one page (`ui/index.html`). The engine uses
[Demucs](https://github.com/adefossez/demucs) for stems, [librosa](https://librosa.org) for the
beat grid and key, and [Rubber Band](https://breakfastquay.com/rubberband/) for time-stretching.

## License

MIT. See [LICENSE](LICENSE). Rubber Band is a separate GPL program that Mash calls from the
command line.
