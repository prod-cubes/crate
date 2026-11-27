# Third-party software and services

crate is free software under the GNU General Public License, version 3 or (at your option) any later version (see `LICENSE`). It is built on the work below.

## Libraries in the program

| Component | License | Notes |
|---|---|---|
| [mutagen](https://github.com/quodlibet/mutagen) | GPL-2.0-or-later | Reads and writes tags. This is why crate is itself GPL. |
| [send2trash](https://github.com/arsenetar/send2trash) | BSD-3-Clause | Moves files to the Recycle Bin / Trash. |
| [NumPy](https://numpy.org) | BSD-3-Clause | Frequency analysis. |
| Python and Tk | PSF License / Tcl-Tk License | |

## Programs it runs

- **ffmpeg / ffplay** ([ffmpeg.org](https://ffmpeg.org)): LGPL-2.1-or-later when built without `--enable-gpl` and `--enable-nonfree`. crate runs it as a separate program. If you ship ffmpeg with a download, use an LGPL build, include its license text, and say where its source can be had (https://ffmpeg.org/download.html).
- **Chromaprint / fpcalc** ([acoustid.org/chromaprint](https://acoustid.org/chromaprint)): LGPL-2.1-or-later. Optional, run as a separate program.
- **faster-whisper** (optional add-on): MIT.

## Font

- **Silkscreen** (`fonts/`): Copyright 2001 The Silkscreen Project Authors, SIL Open Font License 1.1 (`fonts/OFL.txt`). It may be bundled and redistributed with the program, but not sold on its own.

## Online services (used with your own keys or account)

- **AcoustID / MusicBrainz**: song identification. Data is CC0 (MusicBrainz core data) and the AcoustID service is free for non-commercial use; commercial use needs a plan from acoustid.org. Each person enters their own AcoustID application key.
- **Discogs**: genre and year lookup through the Discogs API with each person's own token. Data provided by Discogs. This program is not affiliated with or endorsed by Discogs.
- **Spotify**: playlist import through the Spotify Web API. This program is not affiliated with or endorsed by Spotify.

All product names and trademarks belong to their owners.
