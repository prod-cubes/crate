# Third-party software and services

crate is free software under the GNU General Public License, version 3 or (at your option) any later version (see `LICENSE`). It is built on the work below.

## Libraries in the program

| Component | License | Notes |
|---|---|---|
| [mutagen](https://github.com/quodlibet/mutagen) | GPL-2.0-or-later | Reads and writes tags. This is why crate is itself GPL. |
| [send2trash](https://github.com/arsenetar/send2trash) | BSD-3-Clause | Moves files to the Recycle Bin / Trash. |
| [NumPy](https://numpy.org) | BSD-3-Clause | Frequency analysis. |
| [PyAV](https://github.com/PyAV-Org/PyAV) | BSD-3-Clause | Reads the audio. Its wheels include the **FFmpeg** libraries (LGPL-2.1-or-later build; source at https://ffmpeg.org/download.html). |
| [python-sounddevice](https://github.com/spatialaudio/python-sounddevice) | MIT | Plays the audio. |
| [PortAudio](https://www.portaudio.com) | MIT-style (PortAudio license) | The sound-output library sounddevice uses, included with it. |
| Python and Tk | PSF License / Tcl-Tk License | |

## Programs it runs

- **ffmpeg / ffplay** ([ffmpeg.org](https://ffmpeg.org)): only a fallback now (the libraries are built in through PyAV). If an installed copy is found, crate can run it as a separate program.
- **Chromaprint / fpcalc** ([acoustid.org/chromaprint](https://acoustid.org/chromaprint)): LGPL-2.1-or-later. The official fpcalc program (version 1.6.2, unmodified) is included in the downloaded apps and run as a separate program. Its source code is at https://github.com/acoustid/chromaprint.
- **faster-whisper**: MIT. The **Whisper "base" speech model** (OpenAI Whisper, MIT; converted for faster-whisper by SYSTRAN, MIT, https://huggingface.co/Systran/faster-whisper-base) is included in the downloaded apps.

## Font

- **Silkscreen** (`fonts/`): Copyright 2001 The Silkscreen Project Authors, SIL Open Font License 1.1 (`fonts/OFL.txt`). It may be bundled and redistributed with the program, but not sold on its own.

## Online services (used with your own keys or account)

- **AcoustID / MusicBrainz**: song identification. Data is CC0 (MusicBrainz core data) and the AcoustID service is free for non-commercial use; commercial use needs a plan from acoustid.org. Each person enters their own AcoustID application key.
- **Discogs**: genre and year lookup through the Discogs API with each person's own token. Data provided by Discogs. This program is not affiliated with or endorsed by Discogs.
- **Spotify**: playlist import through the Spotify Web API. This program is not affiliated with or endorsed by Spotify.

All product names and trademarks belong to their owners.
