# crate

![crate](logo.png)

**crate is free and open source (GPL-3.0).** Download the Mac and Windows apps from the [Releases page](../../releases/latest).
If it saves you time, you can support it with a donation: [donate on PayPal](https://www.paypal.com/donate/?hosted_button_id=HAKKDFLBLM4UJ).

Tidy a DJ music library (Serato / Rekordbox friendly): scan, find duplicates, fill missing tags, guess artists,
find genres and cover art from the audio, check explicit content, measure loudness, play tracks, rename and move files.

Choose a look in **Setup (the gear, top right) → Colours**: **Midnight** (navy and purple), **Sapphire** (blue and violet), **Forest** (deep green), **Ember** (warm charcoal and orange), **Slate** (cool grey and blue), **High contrast** (black, white and yellow), **Light** (lavender) or **Paper** (warm cream). Every theme is checked for readable text, buttons, selection and charts. The choice is remembered.

On the **Duplicates** tab, right-click a track (or press Space) to unmark it, keep only the ones you pick, or move or delete just those.

## What is in this folder

| File | What it is |
|---|---|
| `crate_gui.py`, `crate.py`, `cratepet.py` | the program (keep all three in the same folder; `cratepet.py` is the creature) |
| `explicit_words.txt` | the word list for the explicit-content check (edit freely) |
| `app.png`, `app.ico`, `app.icns`, `logo.png` | the logo: a pixel-art record crate (the builds use these files as they are) |
| `make_icon.py` | draws the original isometric-crate logo; the builds no longer run it, so running it by hand replaces the current logo files |
| `build_windows.bat` | builds the Windows `.exe` |
| `build_mac.sh` | builds the Mac `.app` and `.dmg` (run it on a Mac) |
| `.github/workflows/build.yml` | builds **both** on GitHub's computers, no Mac needed (tag a version like `v1.0` to publish a Release) |
| `requirements.txt` | the Python packages it uses |

## 1. Run it with Python

```
pip install -r requirements.txt
python crate_gui.py
```

That installs everything, including **PyAV** (reads the audio) and **sounddevice** (plays it). Nothing else is needed:
ffmpeg does not have to be installed. `faster-whisper` (the audio-transcription check) is in the list too.

## 2. Build the Windows program (.exe)

1. Install Python from python.org if you have not (tick **Add python.exe to PATH**).
2. Put all the files from this folder in one place.
3. Double-click **`build_windows.bat`** and wait a minute or two.
4. Your program is `dist\crate.exe`. Copy it anywhere and double-click it.

Prefer a folder over one file? Run `build_windows.bat folder`. It starts a little faster and antivirus programs
are less suspicious of it. You then share the whole folder `dist\crate`.

The download on the Releases page is an installer, **`crate-windows-setup.exe`**, made by the GitHub build with
[Inno Setup](https://jrsoftware.org/isinfo.php) from the folder version and `crate.iss`. It installs for your user
only (no administrator prompt), adds crate to the Start menu and to Settings → Apps for uninstalling, and opens fast
because nothing has to unpack at each start. Your library and settings (in `%APPDATA%\crate`) are kept when you update
or uninstall. To make it yourself: `build_windows.bat folder`, then `ISCC.exe /DAppVersion=1.3 crate.iss`.

**Windows may warn you** ("Windows protected your PC") because the program is not code-signed, which costs money.
Click **More info → Run anyway**. If an antivirus quarantines the one-file version, use the folder version.

## 3. Build the Mac app (.dmg)

**On a Mac:** open Terminal in this folder and run `bash build_mac.sh`. You get `dist/crate.app` and
`dist/crate-mac.dmg`.

**Without a Mac:** use GitHub, free:
1. Create a repository on github.com and upload all these files to its top folder.
2. Move `github-actions-build.yml` to `.github/workflows/build.yml` (create those folders).
3. Open the **Actions** tab, choose **Build apps**, click **Run workflow**. After a few minutes the `.exe` and the
   `.dmg` appear under **Artifacts**.
4. To publish public download links, create a **tag** named like `v1.0`; the files are attached to a Release page.

The Mac build made by GitHub is for Apple-silicon Macs. **Macs will warn** about an app from an unidentified developer:
right-click the app, choose **Open**, then **Open** again. If it still refuses: `xattr -cr "/Applications/crate.app"`.

## 4. Audio and helper programs

crate reads and plays audio by itself: the ffmpeg libraries come built in (through PyAV), so you do **not** need to
install ffmpeg. Playback, loudness, frequency range, the waveform, cover previews and the transcription check all use them.

`fpcalc` (Chromaprint), for audio fingerprints (**Setup → AcoustID key…**), is built into the downloaded app too. When
running from Python, put it on your PATH or in a folder called **`tools`** next to the program. Click **about** (bottom
right) to see what was found.

(If the built-in reader is missing or cannot read a file, crate still uses an installed ffmpeg/ffplay as a fallback.)

## 5. Where your data lives

| | Folder |
|---|---|
| Running with Python | the folder holding `crate.py` |
| Windows program | `%APPDATA%\crate` |
| Mac app | `~/Library/Application Support/crate` |

It holds `djlib.db` (your library, loudness results and so on), `djlib_settings.json` (theme and AcoustID key),
`explicit_words.txt` (your copy of the word list) and `djlib_error.log`. **About → Open data folder** opens it.

**Moving to the packaged program:** the first time it runs, it copies in a `djlib.db` it finds next to the program or
in the folder it was started from. Otherwise copy your old `djlib.db` into the data folder yourself.

## 6. What the packaged program leaves out

The audio-transcription check (**Verify with audio transcription**) is not in the `.exe` / `.dmg`, because it adds
hundreds of megabytes. Everything else is included. It is still available when you run from Python.

## 7. If something goes wrong

- The program never shows a console, so errors are saved to `djlib_error.log` in the data folder. **About → Open
  error log** opens it. Send me its last few lines.
- A build that fails prints its error in the window. Scroll up to the first red/`ERROR` line and send it to me.

## Playlists

The **Playlists** tab compares a playlist against your library and keeps a list of the songs you still need.

- **Add playlist ▾ → Import CSV…** reads exports from Exportify (Spotify), playlist converters such as TuneMyMusic or Soundiiz, or any spreadsheet saved as CSV. Columns are detected automatically (`Track Name`, `Artist Name(s)`, `Track Duration (ms)`, `ISRC`, …); if there is no header row you pick the columns yourself. A file holding several playlists (a "Playlist name" column) becomes one playlist each.
- **Add playlist ▾ → Paste a list…** takes lines like `Daft Punk - One More Time`.
- **Add playlist ▾ → Import link…** reads **Deezer** playlist links directly, and **Spotify** links for playlists you own or collaborate on (see below). Apple Music, YouTube and other links cannot be read without a developer key, so the app explains the export route instead (a converter such as TuneMyMusic or Soundiiz, then Import CSV).
- Each song is matched to your files and marked **Have**, **Check** (title matches but the artist or length could not be confirmed), **Other version** (you only own a remix, instrumental, etc.) or **Missing**. If you own several copies, you choose whether the best quality, the clean or the explicit one is used.
- **Comparing a song marked Check:** double-click it (or right-click > **Compare with my file…**). The window puts the playlist song and your file side by side: title, artist, album, length, quality, BPM, key, clean/explicit, file name and folder. Green means it matches, orange means it differs (a different length shows by how much; "a different version" means the same song but, say, a re-recording or another remix), grey means unknown. If several files could be the song, pick between them in the list. Use the play bar to listen to your file (From middle is handy), and the **YouTube / Beatport / Bandcamp / Spotify** buttons to hear the playlist version. Then choose **Yes, this is the song** (it stays confirmed, and re-matching will not change it) or **No, a different song**.
- **Songs I need (all playlists)** lists everything you lack, each song once. **Export ▾ → Save songs I need as CSV…** exports it (opens in Excel).
- **Match again with my library** re-checks after you add songs. Right-click a song to pick its file by hand, use the track selected in the Library, mark it missing, reorder or remove it, or search for it on Beatport, Bandcamp or Spotify.
- **Export ▾ → Export playlist (M3U8)…** (Rekordbox: File > Import > Import Playlist) and **Copy files to a folder…** (numbered in playlist order, ready to drag into a Serato crate) include only songs you have.
- In the Library, right-click tracks and choose **Add to playlist…** to build playlists from your own music.

## Spotify

Since February 2026 Spotify only lets an app read the songs of playlists that **you own or collaborate on**: not other people's public playlists, and not Spotify's own. So a Spotify link works only for your own playlists, and you connect your account once with your own free developer app (Spotify requires the app owner to have **Premium**):

1. Playlists tab > **Add playlist ▾ → My Spotify playlists…** (or paste a Spotify link with **Import link…**). The **Connect Spotify** window opens.
2. Click **Open the Spotify dashboard**, log in, and click **Create app**. Name it anything. For **Redirect URI** enter exactly `http://127.0.0.1:8888/callback` (the **Copy the redirect address** button copies it), and tick **Web API**.
3. Open the app's **Settings**, copy the **Client ID** into the window, and click **Connect**. Your browser opens Spotify's login; approve it.

After that, **My Spotify playlists…** lists the playlists you can import, and pasted links to your own playlists work. No password or secret is stored: the login uses Spotify's PKCE method and keeps only a renewable token in `djlib_settings.json` in the app's data folder. Click **Disconnect** in the same window to forget it. For playlists you cannot read this way, export a CSV (the Exportify tool or a converter) and use **Import CSV…**.

## Columns

- **Choose what you see:** right-click any column heading and choose **Choose columns…**. Tick or untick columns; the table changes at once. Besides the usual ones there are extra columns you can switch on: **Album**, **File name** and **Size**. A **Folder** column is on by default.
- **Reorder:** drag a column heading left or right. A plain click on a heading sorts by it.
- **Resize:** drag a column's edge. The width you set is remembered (also after you close the app), and the app never changes it again by itself: scanning, editing tags, moving files and so on leave your widths alone. Until you size a column yourself, columns fit their contents automatically.
- **Fit columns** (Library and Duplicates) fits every column to its contents again, on request.
- **Reset:** right-click a heading and choose **Reset columns** (this also puts widths back to fitting themselves), or use **Back to default** in the chooser.
- The choices are remembered separately for each table.

## Folders

- The **Library** tab has a **Folders** pane on the left (hide it with **Filter ▾ → Show the folder list**). It shows the folder you scanned and the folders inside it, with a track count for each. Click a folder to see only its music (subfolders included); click **All music** to see everything.
- **Move music** by dragging selected tracks onto a folder in the pane. You can also right-click a folder and choose **Move the selected tracks here**, or use **Move to folder…** in the track right-click menu. Playlists and the Duplicates tab follow the files.
- A folder only shows an open arrow if it has folders inside it. (The app finds this out in the background, so the arrow may take a moment to come off a folder that only holds files. **Refresh folders** checks again after you change folders outside the app.)
- **Arrange the order** the folders are listed in, instead of A to Z or the order you scanned them. Drag a folder to the **top or bottom edge** of another folder's row: a line shows where it will be placed. This only changes how the list is shown; nothing on your disk changes. Scanned folders can be arranged among themselves the same way. You can also right-click a folder and choose **Move up in the list** or **Move down in the list**, and **Sort the folders inside A–Z** puts a folder's contents back in order (on **All music** it sorts the scanned folders). Your arrangement is remembered, and a renamed or moved folder keeps its place. If you drop a folder beside one that is in a different place, it is moved there first (after asking), then placed.
- **Move a folder inside another** by dragging it onto the **middle** of the other folder's row, or right-click it and choose **Move folder to…**. The whole folder moves, and the library, playlists and Duplicates tab follow. A folder cannot be moved into itself, and a scanned folder stays where it is.
- Right-click a folder for **New folder here…**, **Rename folder…**, **Delete folder…**, **Show in file explorer** and **Refresh folders**. Renaming updates the library, playlists and the Duplicates tab. Deleting sends the folder to the Recycle Bin after showing what is in it (an empty folder is just removed), and takes its tracks out of the library. A folder you scanned cannot be deleted here; right-click it and choose **Remove from library…** to stop using it (your files are not touched).
- The **Folder** column shows the folder immediately below the folder you scanned. For example, if you scan `C:\Users\ease\Documents\music`, a file in `C:\Users\ease\Documents\music\clean music\2010s\song.mp3` shows **clean music**; a file directly in the scanned folder shows **(top level)**. The app remembers the folder each time you scan. Scanning a subfolder later does not change this, but scanning a parent folder does.

## Renaming files from tags

Select tracks and click **Rename from tags…** (or right-click and choose **Rename from artist & title…**, in the Library or the Duplicates tab). Pick a pattern such as `Artist - Title`, `Title - Artist`, `BPM - Artist - Title` or `Key - BPM - Artist - Title`, or type your own using `{artist} {title} {album} {genre} {bpm} {key}`. You see the new names and can edit or skip any before anything is renamed. A track missing a tag the pattern needs is left alone. The file ending is kept. Rename and move files with Serato and Rekordbox closed, and relocate them there afterwards.

## Content (clean / explicit)

**Content** is part of the edit section under the table (Library and Duplicates). Choose **Clean**, **Explicit**, **Unknown** or **Not checked** and click **Apply to selected**. It is stored in this app's library (the same place the explicit-content check saves its results), not inside the music files, so Serato and Rekordbox will not see it.

## Filling tags from file names

**Fill tags from file names** understands common ways music files are named, including `05 - Artist - Title`, `05-Artist-Title`, `Artist - Title`, disc and track numbers such as `1-1 - Artist - Title` or `CD2-05 Artist - Title`, and BPM or key prefixes such as `8A - 128 - Artist - Title`. A hyphen with no spaces around it (`Madonna-Like A Virgin`) is only treated as the separator when it is safe to: the name starts with a track number, or the text before it is an artist you already have. Hyphens inside names (`Jay-Z`, `AC-DC`, `T-Pain`) are left alone. You always see a preview before any tag is written.

## Duplicates: versions, and checking the audio

The finder groups files by title, artist and length, and it treats the **version** as part of the song: anything in brackets, or after a dash such as "- Klo Remix" or "- Taylor's Version", must match. So "Victory Lap (Klo Remix)" and "(Klean Remix)" are not duplicates, nor are "Love Story" and "Love Story (Taylor's Version)". Notes that do not describe a version are ignored, so "(Remastered 2011)", "(Official Video)", "[HQ]" and "(320kbps)" still group with the plain song. Live, acoustic, radio edit, extended mix, instrumental and similar are kept apart, and so is **"Original Version" / "Original Mix"**: "Take Me Home, Country Roads" and "Take Me Home, Country Roads - Original Version" are different recordings.

**Who is credited has to match too.** Two copies only count as the same version if they credit the same set of artists, however the credit is written: "Calvin Harris & Rihanna" and "Calvin Harris (feat. Rihanna)" are the same, as are "The Beatles" and "Beatles". But "Levitating" by Dua Lipa and "Levitating (feat. DaBaby)" by "Dua Lipa, DaBaby" are different versions, because one has a guest the other lacks. A copy with no artist at all (no tag and no "Artist - Title" in the file name) is unknown and can still match.

**Check audio…** (button, or right-click) goes one step further. It listens to the files in the selected groups (or all groups) and compares each copy with the one marked KEEP, using Chromaprint fingerprints computed on your computer. A copy that is the **same recording** stays an extra; one that is a **different recording** (or only sounds similar) is marked KEEP, so it will not be moved by mistake. The result is shown beside each track, and fingerprints are remembered so checking again is quick. It needs the small free tool **fpcalc** (the same one used for online artist guessing): download it from acoustid.org/chromaprint and put `fpcalc.exe` in a folder named `tools` next to the program.

## Selecting several tracks

Click a track, then **Shift-click** another to select everything between them, or **Ctrl-click** (Cmd-click on a Mac) to add or remove single tracks. **Ctrl+A** selects all. Everything that works on "the selected tracks" (editing tags, moving, renaming, adding to a playlist) works on the whole group. Dragging a selected group onto a folder moves them all.

## Finding genres from the audio

**Find genres…** (Library, or right-click > **Find genres from audio…**) works out a genre for each track from its sound. Each song is fingerprinted and identified through AcoustID, then its genres are read from MusicBrainz, a free community music database. Only tags that match a genre in **genres.txt** are used, and the most specific well-supported sub-genre is picked. You choose which tracks (selected, those with no genre, or all) and how specific:

- **Broad:** Electronic, Hip Hop, Pop.
- **Semi-specific (recommended):** Deep House, Trap, Dance-Pop. It goes down to a sub-genre when one clearly leads its siblings, and stays at the parent (House) when the evidence is split between several (Deep and Tech).
- **Very specific:** goes a level deeper on weaker evidence.

You then review a table of the suggestions: how sure it is, where it came from (the recording's own tags, or the artist's), and other possible genres. Edit any, skip the ones you do not want ("Skip unsure ones" removes anything under 60%), and write. DJ edits, bootlegs and unreleased tracks are often not in the database; those fall back to the artist's genres, or are left blank.

The review window has an optional checkbox, **Also put each track's other possible genres in its Grouping tag**. Genre itself always gets one clean value; with the box ticked, a track that also has other well-supported genres gets, for example, `Also: Drill, UK Drill` in Grouping (this replaces what Grouping has now, so leave it off if you already use Grouping for something else). See "Genre and Grouping in Serato and Rekordbox" below for why Genre stays a single value.

**You need:** the free AcoustID key (the same one as optional artist guessing; set it up in **Setup → AcoustID key…**) and the small free **fpcalc** tool (built into the downloaded app). It runs in the background at roughly 2 to 3 seconds per track (MusicBrainz allows one request a second), Cancel keeps what was found, and anything looked up is remembered, so repeating a scan is quick.

**genres.txt** (keep it next to `crate.py`; the packaged app copies it into its data folder) is a plain text list, one genre per line: `Genre name | Parent genre | other spellings`. Edit it to add genres, rename them (the first column is what is written to your files) or delete ones you never use.

## Clean / Explicit in the song title

Serato and Rekordbox cannot show this app's **Content** column, because it is stored in this app and not inside your music files. Serato does show the title, and its Comment and Grouping columns (read from the file's tags). To see Clean / Explicit there, use **Content in titles…** (or right-click > **Add Clean / Explicit to the title…**). It adds "(Clean)" or "(Explicit)" to the title tag of tracks whose Content you have set. Choose the style (`Song (Clean)`, `Song [Clean]` or `Song - Clean`), whether explicit tracks are called Explicit or Dirty or left unlabelled, and whether to work on the selected tracks or every track marked Clean or Explicit. You review every new title first. A title that already says Clean, Explicit or Dirty is left alone, and **Remove the labels** undoes it. File names are not changed.

## Setup (the gear, top right)

The square gear button opens **Setup**. On a Mac, ⌘, also opens it. **about** (underlined, bottom right) shows the
version, your data folder and the built-in parts. Setup keeps the one-time set-ups in one place that is always visible: **AcoustID key…**, **Spotify connection…**, **Test audio transcription (Whisper)…**, and shortcuts to edit the genre list, edit the explicit-word list and open the data folder.

### The AcoustID key

AcoustID gives out two different keys, and mixing them up gives the error **"invalid API key"**:

- The **application key** is the one this app needs. Log in on acoustid.org, register a new application (any name; the **Register an application** button opens the page) and copy the key shown for that application.
- The **user key**, on your profile's "API key" page, looks the same but is rejected for lookups.

In **Setup → AcoustID key…**, paste the key and press **Save and test the key**: the app asks AcoustID right away whether it accepts it, and says so. Quotes and spaces around a pasted key are removed. If a genre scan is stopped because the key is rejected, the app offers to open this screen.

### When "Verify with audio transcription" does not work

Use **Setup → Test audio transcription (Whisper)…**. It checks each step on a short test sound (faster-whisper installed, the audio reader works, the speech model loads, a sound can be read, the model can listen) and shows which step fails and what to do about it, with a **Copy this report** button. The usual causes: the speech model could not be downloaded (it needs the internet once, about 150 MB), or on Windows the Microsoft Visual C++ Redistributable is missing (https://aka.ms/vs/17/release/vc_redist.x64.exe).

When you verify tracks, the same test runs first, so a broken set-up is reported once, with the reason, and **nothing is changed**. If only some tracks cannot be read, they keep the Content they had, the rest are verified, and the reasons are listed in the log file. The app reads the audio itself. Singing and rapping over loud music is hard for a speech model, so the check never discards quiet vocals as silence, uses a gentle voice filter, and if that pass hears few words it listens again with no filter and keeps whichever pass heard more. A track that still has fewer than 15 words is marked Unknown ("few words heard"), with the number of words it did hear stored with it; that Unknown never replaces a Clean or Explicit you already have. If many tracks with lyrics come back "few words heard", choose a larger speech model in **Setup → Speech model size…** (Small hears noticeably more and is about three times slower; it downloads about 480 MB once).

## Finding cover art

**Find artwork…** (Library, or right-click > **Find artwork…**) adds a front cover to tracks that have none. AcoustID itself holds no pictures: it identifies the song from its sound and says which albums it is on, and the **Cover Art Archive** (a free community archive) supplies those albums' covers. When it has none, or AcoustID is not set up, **Deezer** is asked by artist and title, and its answer is used only when it is clearly the same song and version (a remix's cover is never used for the original, nor the cover of a version with a guest artist for the solo one).

You choose the tracks (selected, or all; tracks that already have a picture are skipped unless you ask to replace them) and a size (500 pixels, or about 1000). The search runs in the background and can be cancelled. You then **review every cover**: select a track to see its picture, skip the ones you do not want, or use **Choose another picture…** to give a track a JPEG or PNG of your own. Only **Embed artwork** changes your files (it asks first, with the usual reminder to close Serato and Rekordbox).

Covers can be embedded in MP3, WAV, AIFF, FLAC and M4A files (not OGG or AAC). Seeing the pictures in the review uses the built-in audio reader (or the Pillow package); without them the search and embedding still work, you just do not see a preview. AcoustID needs the key and fpcalc described above; without them only the artist and title tags are used, which finds fewer covers.

## Genre and Grouping in Serato and Rekordbox

**Keep Genre to one value.** Serato (and, as far as I know, Rekordbox) treat the Genre tag as a single piece of text. Writing several genres into it (`House; Deep House`) does not break anything, and a smart crate whose rule matches text that contains a word will still find the track, but sorting and browsing by Genre will treat every combination as its own separate genre, so your library fragments into lots of near-duplicate genres. One clean value per track keeps Genre sorting and genre crates tidy.

**Use Grouping for everything else.** In Serato, Grouping is a library column, can be sorted on, and can be a smart-crate rule, so it is the natural home for a second kind of tag. Good uses, kept to a small fixed list so searches stay reliable:

- **How you play it**: energy (1 to 5, or Low / Mid / High), or a moment in a set (Warm-up, Peak, Closer), or an event slot (Cocktail hour, Dinner, Dance floor).
- **Other genres** it also fits (the checkbox in the genre review writes these as `Also: Drill, UK Drill`).
- **Era or source**, if you sort by those.

A track can have several words in Grouping (for example `Energy 4; Dance floor; Also: Pop`), because a smart crate can match part of the text. Grouping should say *how or when you use a track*; Genre says *what it is*. Clean or Explicit belongs in the title (see "Clean / Explicit in the song title"), which both programs show and search. I could not confirm how Rekordbox shows Grouping, so before filling it across the library, set it on one file, load that file into Rekordbox and check where it appears; the Comment tag is the other field both programs show.

## Your crate creature

You start with an **egg** (level 0). It sits in the toolbar (click it to open its tab, named after it, **Cubby** until you rename it). On your first day of care it hatches into a random creature at **level 1**: a cat, a dog, a bear, a bunny, a duck, or, the rarest, a blob (about 1 in 20). Every creature also has a 0.01% chance (1 in 10,000) of hatching **shiny**: golden and always sparkling. It is drawn in the colours of the selected theme and changes when you change the theme. Click it to say hello, and use Rename… to name it.

**What feeds it: a tidier library, never more tracks.** The tab shows how tidy your library is as a percentage, from four things, weighted by how much they matter:

| What | Weight | Improve it with |
|---|---|---|
| Artist and title tags filled in | 3 | Fill tags… |
| Genre filled in | 2 | Find genres… |
| Clean or Explicit known | 2 | Check explicit content |
| Loudness measured | 1 | Measure loudness |

The creature eats when that percentage goes up, whichever way you got it there (this app, or editing in another program and reloading), and when duplicate copies actually leave the library (moved or deleted). Marking a duplicate "keep", or just finding duplicates, feeds nothing.

- **It is always a share of your library.** Tidying 1% of a 500-track library feeds it exactly as much as tidying 1% of 20,000 tracks, so a big library is no better than a small one.
- **Adding or scanning tracks never feeds it.** Untidy tracks lower the percentage, so a big import makes it hungrier. Tidying them up afterwards does feed it.
- **There is nothing to grind.** It can eat at most a fixed amount per day, small gains are saved up until they add up to a meal, and undoing and redoing the same work gets nothing extra.
- **It grows with the days you look after it, not with how much you do in a day.** A day counts when your library got even a little tidier that day (or is 90% tidy). Levels take one more day each time: level 1 on day 1, level 2 on day 3, level 3 on day 6, level 4 on day 10 and so on up to level 25; from level 10 it wears a crown.
- **It is gentle.** It gets hungrier by a little each day, and looks sad when its belly is low, but it never dies and never loses what it has grown into.

**More creatures.** Room for another needs a **bigger and tidier library together**, counted up to 20,000 songs. Room is 1 plus (songs ÷ 20,000) × (tidiness) × 9, rounded down, so a 200-song library at 100% tidy has room for one, about 2,300 songs at 100% has room for two, and 20,000 songs at 100% has room for ten. When the library earns room you get a new egg; it hatches after another day of care, and each creature levels with the days since it arrived. **Room you have earned is kept for good**, so cleaning up, merging or deleting songs never takes a creature or its progress away. Click a creature in the row under the picture to look at it.

The tab also shows each of the four things as its own bar, its belly, its recent meals, and **what would help most right now** with a button that starts that feature. Its state is kept in your settings file, so it is still there next time.

## Small windows

The window can be made as small as 760 by 520 pixels, and its buttons adapt to the room they have:

1. **Wide:** normal buttons.
2. **Narrower:** the same buttons, smaller, with shorter labels (for example "Find duplicates" becomes "Duplicates").
3. **Narrower still:** the least important buttons fold, one at a time, into a **More ▾** menu at the end of the row. The most important ones (Scan, Cancel, Apply to selected and so on) never fold. Theme and Setup become submenus inside More, with the same choices as their own buttons.

This works on the top toolbar and on the button rows of the Library, Duplicates and Playlists tabs, and in the tag-editing panels. The Library's search box shrinks first; its two filter checkboxes and the Content drop-down become menu items. The player at the bottom shortens its "now playing" text and, if there is no room at all, drops it, always keeping the seek bar and the time.

Vertically, the tag-editing panel at the bottom of the Library is always kept; it is the table that gives way when the window is short.

## Messages that close themselves

Results and warnings that do not need an answer (such as "few words heard" after verifying by audio, tracks that could not be checked, or failed lyrics lookups) now appear as a small panel in the bottom-right corner of the window, in the theme's colours, instead of a dialog you have to click. It closes by itself after a few seconds (longer for ones with details), stays open while you point at it, closes at once if you click it, and some have a button, such as **Open the log**. The result line in the toolbar also goes back to "Ready" after a while. Questions that need your decision (such as "Check 40 tracks?") are still dialogs.

**How the verdict is decided.** Every listening pass is now used (not just the better one). A strong word counts as Explicit only if the model was fairly sure of it, or both passes heard it at the same moment. Words the model often invents in singing and rap (hoe, dick, cock, fag, tits, twat) need to be heard clearly twice (or by both passes). If a strong word is doubtful, the track is marked Unknown ("audio, unsure") and the Content note names the word and its time so you can check it by ear. A track is only called Clean if enough words were heard for its length (at least about 25 per minute); otherwise it is Unknown ("audio, vocals missed"), because the model probably did not hear the vocals. An Unknown like that does replace an earlier audio result, so re-verifying fixes a wrong one. For rap and loud mixes, use **Setup → Speech model size… → Small**.


## File names with underscores

When a file name is turned into a title (Fill tags, search, duplicate matching), an underscore is read two ways: inside the ending of a word it is an **apostrophe** (`you_ll_be_mine` → you'll be mine, `Don_t Stop` → Don't Stop, `Marvin_s Room` → Marvin's Room, `I_m`, `We_ve`, `They_re`, `Who_d`), and anywhere else it is a **space** (`good_day` → good day, `Vitamin_D`, `Part_Two`). It goes by the contractions English really has, so ordinary words are not turned into apostrophes.

## Playlists the app makes

On the **Playlists** tab (or right-click a song in the Library → **Make a playlist from this song…**):

- **Playlist from a song…** Start from one song (your selected track, or type *Artist - Title*). The app asks **Deezer** (free, no account or key needed) for the artist's popular songs, Deezer's radio mix, similar artists, and the **public playlists that contain that song**: songs that keep turning up beside it score highest. Your own library adds genre, tempo (BPM) and key, so tracks that match the seed's genre, sit within a few BPM (half and double time count) and mix in key are preferred, and no more than three songs from one artist are used.
  - **From my music:** only songs you have.
  - **Best playlist:** the best matches whether or not you own them. Songs you own are your own files; the rest are listed as **Missing**, so *Save songs I need as CSV…* gives you a shopping list. Needs internet.
  - Options: how many songs, *Keep it clean* (skips anything marked Explicit, in your library or by Deezer), and *Order for smooth mixing* (each song follows the one before by tempo and key, starting from your seed).
  - Without internet, the "from my music" version still works from your own genres, tempos and keys.
- **Auto playlists…** Playlists your library makes by itself: one for every genre with at least 12 songs, and tempo groups (Warm-up, Groove, Dance floor, Peak), each in smooth mixing order. You choose which to keep; making them again replaces earlier auto playlists of the same name.

Why Deezer only: Spotify stopped letting apps read other people's playlists or ask for recommendations (early 2026), and YouTube needs a Google key and only knows video titles, so neither can find "popular playlists". Your own Spotify playlists can still be imported as before, and any Deezer playlist link can be imported too.

Good results come from a library with genres, tempos and keys filled in (Find genres, and let Serato or Rekordbox write BPM and key, then Scan again).

## Faster audio check (Setup → "Faster audio check")

**Verify with audio transcription** no longer has to listen to every song all the way through. With the Setup option on (it is on by default), for each song it:

1. **Reads the song's online lyrics first** (lrclib.net, only if they are for the same recording: the length must be within 4 seconds of your file, in English, and long enough to be a real lyric sheet). If they contain **no flagged words** and the song is **not rap or hip hop** (and has a genre filled in), it is marked **Clean (lyrics, not listened)** without any listening. Rap, hip hop, trap, drill, songs with no genre, and songs with no matching lyrics are always listened to, because lyric sites often leave out ad-libs and some are censored.
2. If the **lyrics do contain flagged words** and have line timings, it **listens only to those lines** (with a few seconds either side), and stops at the first clearly heard word. A flagged word heard there means Explicit; none heard where the lyrics say it should be means it is a clean edit (**Clean, audio (flagged lines)**).
3. **When anything is unclear** (no lyrics, a different length or edit, the singing is not where the lyrics say it is, too little heard, flagged lines covering most of the song) it listens to the **whole song** as before.

Listening to a whole song also **stops as soon as a strong word is heard clearly**, because the song is Explicit whatever else it says. Turn the Setup option off to listen to every song fully, as before. The Content column shows how each result was reached ("lyrics, not listened", "audio, flagged lines", "audio").

## Playlist makers: what changed

- At most **three songs from any one artist** in a playlist made from a song (the song you start from counts as one), and four in an auto playlist.
- Songs you have are all noted **from your library**; songs you do not have say **not in your library**.
- **Better matches.** A song is only used if it has a real link to your seed (same artist, a similar artist, or Deezer's playlists and radio put it with the seed). Songs that only share the genre can fill a few places at most (a third of the playlist, one song per artist) and must also be within a few BPM and a mixable key. Songs in another language than the seed (English unless the seed is not), karaoke, tribute, instrumental and string or piano cover acts are left out.
- **Auto playlists** are tidied the same way: cover acts and songs in another language than most of the list are removed, tempo outliers are trimmed, and each artist is limited. They can only be as right as your genre tags: if a rap song is tagged Pop, it will still land in the Pop list. Re-running Find genres, or fixing the tag, fixes it.

- A playlist made from a song counts the **seed song as one of the songs asked for**, and the three-per-artist limit counts **every artist a song credits**: a song by someone else that features the seed's artist counts against that artist. The "best" playlist asks Deezer for more similar artists and more songs from each, and if it still comes up short it tells you how many songs Deezer suggested, how many passed the filters, and how many you do not have.
- **Same kind of music.** The "best" and "from my music" playlists now stay in the seed's genre. Deezer suggestions are checked against the seed's genre (by album), and a library song in a different genre family (Pop, Latin or EDM for a rap seed; R&B is allowed with Hip Hop) is left out unless it is by the seed's artist. A song with no genre tag is only used when it has a real link to the seed.
- **Public playlists only count when they are about the same music.** A playlist that happens to include your song but is mostly other artists (an "all decades" party mix) is ignored, which stops N Sync or Sinatra turning up beside a rap song.
- **Keep it clean** no longer empties the "best" playlist: your Explicit songs are skipped, and Explicit songs you do not have are listed as Missing with "look for the clean version".
- After every playlist a notice says how many songs came from your library, why they were chosen (same artist, similar artist, Deezer's playlists and radio, same genre and tempo), how many suggestions were dropped for genre, and if the playlist is short, how many were found. **About** shows the **build** number, so you can check you are running the newest files.

## Playlist from a song: strict by default, and a report window (build 2026-10-08 f)
- The playlist maker now only uses your own songs that have a real link to the seed (they appear in the same public Deezer playlists, the artist's top songs, or similar artists). Songs that only share a genre and tempo are left out unless you tick **Also fill with songs that only share genre and tempo (less accurate)**. Playlists can come out shorter than asked.
- After every run a **Playlist report** window opens (also saved as `playlist_report.txt` in the data folder). It lists what Deezer returned, how many suggestions each filter removed, and how many songs were chosen and why. If a playlist looks wrong, press Copy and send it over.

## Playlist makers removed (build 2026-10-08 g)
The "Playlist from a song…" and "Auto playlists…" buttons and the right-click entry are gone from the app; their suggestions were not good enough. Importing, pasting, exporting and the other playlist tools are unchanged.

## Preview before saving explicit results (build 2026-10-08 h)
- **Check explicit content** and **Verify with audio transcription** now end with a preview window, like the genre preview. It lists each track with what it was, what the check found, how it was decided (lyrics, listened to, or flagged lines) and the words found. You can mark rows Clean or Explicit, leave rows out, play a song, and nothing is saved until you press **Save these results**.
- The faster audio check no longer trusts a lyric sheet that looks censored (b*tch) or sparse (under half a word per second, as in a lot of electronic music, where sheets often miss vocals). Those songs are listened to.

## See what the speech model heard (build 2026-10-08 i)
In the audio-check preview, selecting a track shows the transcript the speech model produced (with start times), and **Copy what was heard** copies it. Use it to see why a song with a swear word came back Clean: if the word is missing or misheard in the transcript, the model missed it (loud music, a quiet ad-lib). The transcripts are kept only until you close the app.
Build j: the transcript box now uses the theme colours and scrolls; Copy also saves what_was_heard.txt in the data folder, and Open as a text file opens it.
Build k: every audio check also writes audio_transcripts.txt (all tracks, what was heard) in the data folder; the preview title shows the build.

## Extra swear-word listen (build 2026-10-09 l)
Whisper often hears a sung or rapped swear word as an innocent one ("bitch" came out as "blip pill" / "blue pill" in one song). When the normal listen calls a song Clean, the app now listens once more with the model told the lyrics may be uncensored, which makes it spell such words. A clear hit makes the song Explicit; a doubtful one makes it Unknown ("audio, unsure") with the time to check by ear. It adds roughly one more listen for songs that sound clean; turn it off in Setup → "Extra swear-word listen…". Always review results in the preview, since this nudges the model and can occasionally invent a word.

Build m: the extra swear-word listen now runs without the voice filter (the filter removed every word in M Box's processed vocals), and the transcript starts with a 'Lyrics step:' line saying why lyrics were or were not used.

## Lyrics now outrank a "clean" listen (build 2026-10-09 n)
When the online lyrics for your exact recording list a swear word, the audio check can no longer call the song plain Clean. It compares what was heard, line by line, with the flagged lines:
- a word was heard in the swear word's place (it was misheard, e.g. "vision"): **Explicit**, source "lyrics + audio";
- a gap where the word is, or the line was not heard at all: **Unknown** ("audio, unsure") with the time to listen to.
Limit: an unlabeled clean edit that has an innocent word dubbed over the swear word (same length as the original) will now read Explicit; change it in the preview. Songs labeled Clean/Radio Edit in the title or file name are still labeled from that.

Build o: Setup → Speech model size now offers **Large Turbo** (large-v3-turbo), the most accurate option. The default is still Base, which is the weakest realistic choice for music.

Build p: the explicit/clean preview now has a **Confirm and save** button on its own bottom row (it could be pushed out of sight in a narrow window before), next to **Cancel (save nothing)**.

Build q: a flagged lyric line that is heard with the swear word simply cut out or silenced (the rest of the line present) is now **Clean** ("word cut out"), the usual shape of a clean edit. A word heard in its place is still Explicit ("lyrics + audio"); a line not heard at all is Unknown. The transcript is now kept for flagged-lines checks too.

## Loudness saved in the file tags (build 2026-10-15 a)
- **Setup → "Save loudness in the file tags when measuring"** writes each measured track's loudness into the file itself: exact `LUFS` and `TRUE_PEAK_DBFS` tags plus standard ReplayGain (`REPLAYGAIN_TRACK_GAIN`, `REPLAYGAIN_TRACK_PEAK`, reference -18 LUFS). The audio is not changed. Works for MP3, WAV, AIFF, M4A, FLAC, OGG and Opus.
- **Setup → "Save already-measured loudness in the file tags…"** does the same for tracks already measured.
- Scanning a folder now reads those tags back, so loudness survives a rescan or a fresh database. A value already measured is never replaced by the tag.
- A measurement that fails no longer overwrites an old value with blank.

## Build 2026-10-15 b
- **Cancel** now works while scanning a folder, measuring loudness, saving loudness in tags, and checking explicit content. Work already done is kept.
- **Right-click menus**: disabled entries now use the theme's dim colour instead of Windows' embossed grey, which looked like a colour offset.
- **Folder tree → Delete folder…** is no longer greyed out on a folder you scanned (it explains how to remove it from the library instead), and any error while deleting is now shown and logged instead of failing silently.

## Genres and years from Discogs (build 2026-10-15 c)
- **Setup → Discogs token…**: paste a free personal access token (discogs.com → Settings → Developers → Generate new token). The app checks it.
- **Genres from Discogs…** (button next to Find genres, and in the right-click menu): searches Discogs by artist and title (the tags, or else the file name, need both), matches its genre and style labels (Funky House, Tech House…) to your genre list, and also finds the year the song was first released. Releases by "Various Artists" are ignored.
- The preview is the same as for the audio genre scan: edit or skip rows, then write. A checkbox also writes the year, only to tracks that have no year; existing years are never changed (WAV and AIFF files are skipped for the year).
- Discogs allows about one question a second, so a big library takes a while; it runs in the background, Cancel keeps what was found, and answers are remembered. The label Discogs lists is shown in the "How sure" column but is not written to the file.

## Empty folders and staying in step with your folders (build 2026-10-15 d)

**Empty folders…** (toolbar) lists every folder inside your scanned folders that holds no files at all, or only other empty
folders. Only the outermost folder of a pile is listed. A folder with any file in it, even a hidden Thumbs.db, is never
listed. Pick the ones to delete, confirm, and they are removed (permanently; there is nothing inside to lose).

**Sync with disk** (toolbar, and “Refresh folders” in the folder right-click menu) compares the library with your scanned
folders using only the folder listings, so it takes seconds. New files are read and added, deleted files are dropped (their
playlist entries become “missing”), and files you moved or renamed in Explorer keep their loudness, explicit-content result
and playlist spots. Files whose size changed are re-read.

It also runs by itself when you switch back to the app and every couple of minutes while it is in front. Turn that off under
Setup → “Keep the library in step with the folders”. Safety: a folder that cannot be reached (an unplugged drive, OneDrive
offline) is left alone, and if a large share of the library suddenly looks missing, the automatic check removes nothing and
tells you; the manual button asks first.

A file whose tags you edit elsewhere without changing its size is not noticed; rescan that folder for that.

## Favorites, grouping fix, new toolbar, hover tips, Setup window (build 2026-10-30 e)

**Grouping fixed.** The app never kept the Grouping tag in its library, so the box always came back empty after you applied a
change. It is now read and kept like the other tags (tracks scanned earlier fill in the first time you select them), and
the selected tracks stay selected after you apply, so the boxes keep showing what was written.

**Favorites.** Right-click → Favorite / unfavorite, or press F with the table selected. A ★ column shows them (click its heading
to sort), and “Favorites only” in the search row filters to them. Favorites live in the app's library and survive rescans,
moves and renames; they are not written into the files.

**Toolbar.** Removed: “Genres from Discogs” (now a choice inside **Find genres…**, which asks where to look: audio fingerprint
or Discogs) and “Rename from tags” (still in the right-click menu). “Content in titles” is now **Content to titles**. New:
**Missing info…** asks what to look for (title and artist, genre, year, artwork) and opens the matching tool. Fill tags is still
there; say if you want it removed now that Missing info covers it. BPM and key are not looked up, since they come from audio analysis.

**Hover tips.** Rest the pointer on a button, a menu option or a Setup control for about a second and a half and a short note
says what it does.

**Setup** now opens a window of its own (it stays open) with Theme at the top, then accounts and keys, explicit-content
listening, loudness, library sync and files.

## Clickable ★, comments, folder names, Columns window, pet house (build 2026-10-30 f)

**Click the ★.** Clicking a row's ★ cell turns that track's favorite on or off (F and the right-click entry still work).

**Folders no longer cut off.** The folder list widens to its longest open name and the bar under it scrolls sideways when the
list is wider than the pane. It re-fits when you open or close a folder.

**Comment column.** Comments are read from, and written to, the files' own Comment tag (ID3 COMM in MP3, WAV and AIFF; the comment
atom in M4A; COMMENT in FLAC and Ogg), which is the field Serato and Rekordbox show. There is a Comment box in the edit panel and a
Comment column (search covers it too). Files scanned before this build fill in once, in the background, a few seconds after the
app starts. iTunes' own gapless/volume notes (COMM frames with a description) are never touched. Rekordbox keeps its own copy: for
tracks already in it, right-click → Reload Tag. If Serato shows an old comment, have it re-read the file's tags.

**Columns.** “Fit columns” is gone from the toolbars; it is now “Fit columns to their contents” inside the Columns… window.
Double-click the right edge of a column heading to fit just that column.

**Find missing info…** is the new name of the Missing info button.

**The pets' house.** The pets tab is now a room where every creature wanders, naps on the bed, eats and drinks, chases the ball,
chats with the others, plays tag or curls up together. Eggs wait in the basket and hop out when they hatch. Click a creature to
say hi (and select it), click the floor to call the nearest one, the water bowl to send everyone for a drink, the ball to
kick it. The food bowl is only full while the library is fed: when it is hungry the bowl is empty and the creatures just look sad
(clicking it says so), and a real meal makes everyone run over and eat. Food still comes only from a tidier library.
The tidiness bars, what would help, recent meals and how it works moved to **Pet info** (the small button in the corner; **House**
brings you back). The house only moves while its tab is showing.

## Column fit fix, Enter to apply, clearing tags (build 2026-11-02 g)

**Double-click a column edge** now works. The tables' own double-click (play a track, and so on) was replacing the column-fit
handler; both now coexist, and the edge is found from the column widths so it also works on a Mac.

**Enter applies.** Press Enter in any box of the edit panel (Library or Duplicates) to do what “Apply to selected” does.

**Clearing a tag.** Select one track, empty a box and apply: that tag is removed from the file (you are asked first). With
several tracks selected the boxes start empty, so an empty box still means “leave it alone”. Content cannot be cleared this way:
choose Not checked.


## Frequency range (build 2026-11-02 h)

New **Frequency range** button (and right-click → *Analyze frequency range*) works out the lowest and highest frequency each track really contains, e.g. `25 Hz – 16 kHz`, and shows it in a sortable **Frequency range** column (switch it on under *Columns…* if hidden).

- It decodes about 45 seconds from roughly a third of the way into the song and measures the average spectrum. The top is rounded to the nearest 500 Hz, the bottom to 5 Hz. A `+` (e.g. `22.05 kHz+`) means the sound reaches the top of what the file can hold.
- A lossless file (FLAC/WAV/AIFF) that stops at 19 kHz or lower is flagged `(lossy source?)`: usually an MP3 converted to lossless.
- Needs **numpy** (built into the app; from Python it is in `requirements.txt`). Results are kept across rescans.


## Quiet shutdown (build 2026-11-02 i)

Closing the app no longer shows an "invalid command name" error: late timer callbacks are cancelled or ignored while the window closes.


## Status line, steadier frequency range (build 2026-11-02 j)

- The status text now has its own row above the player, so messages like "Analyzing frequency range… 20/300" are no longer cut off.
- Frequency range now listens to three stretches of a song (20%, 50% and 80% in) instead of one, and keeps the highest top and lowest bottom, so a quiet intro or breakdown can't skew it. Re-analyzing gives the same answer for the same file, because the analysis has no randomness; the change is the sections it listens to.


## Re-run analysis (build 2026-11-02 k)

*Frequency range* and *Measure loudness* now offer to run again over every track when all are already done, instead of just saying there is nothing to do.


## Frequency range: gentle roll-offs (build 2026-11-02 l)

A song whose highs fade out gradually (no sharp cutoff) used to be cut short by the analysis (a 320 kbps MP3 reading 9.5 kHz). The top is now where the sound drops into silence or encoder noise, so gradual fades read correctly. Re-analyze such tracks to refresh them.


## Old frequency ranges re-measured (build 2026-11-02 m)

Frequency ranges saved by earlier builds are cleared the first time this build opens your library, so *Frequency range* analyzes every track again with the current method. From now on, whenever the analysis improves, old results are refreshed the same way.


## Review mode (build 2026-11-03 a)

One window that takes you through tracks one at a time: **listen, judge, tag, file**.

- **Open it** with the **Review…** button (goes through the tracks in the table you haven't reviewed yet, so open a folder or search first to choose what you review) or right-click selected tracks → *Review these tracks…*.
- **Listen:** each track plays automatically from 25% in (change it in the window), with a click-to-jump waveform, and 25 / 50 / 75% buttons.
- **Judge:** format and bitrate, loudness compared with your usual level, peak (clipping), and the frequency range, measured automatically for the track on screen. Notes flag low bitrates, lossless files that are really lossy, dull-sounding tracks and loudness far from your others.
- **Tag:** artist, title, genre, grouping and comment. Under the boxes, one-click genre buttons: the genres you've already given that artist, and your most used genres. The genre box filters as you type.
- **File:** the *Move to* folder is suggested from the genre: the folder you filed that genre into last time, or the folder that already holds most of your tracks of that genre. Pick a folder once and it is remembered for that genre.
- **Keys:** Enter in a tag box moves on to the folder box; Enter there (or Ctrl/⌘ + Enter) keeps & files. Ctrl/⌘ + → skip, ← back, ⌫ reject, P play/pause, 1 2 3 jump to 25 / 50 / 75%.
- **Reject** moves the track to a *Rejected* folder next to your music folder (change it in the window) and takes it out of the library. It can be undone. Or choose the Recycle Bin, which can't be undone from here.
- **Undo last** reverses the last Keep or Reject: the file goes back to its folder and the tags are restored.
- Files are changed immediately (tags written, files moved) with no per-track question, so close Serato and Rekordbox first. A first-use message says so.

## Review mode fixes (build 2026-11-03 b)

- New **Content** box (Clean / Explicit / Unknown / Not checked) in the Review window. It is saved in the library, like the Content column, and **Undo last** restores it.
- The Review window now opens tall enough to show every control, as far as your screen allows.
- The main window no longer jumps in front of Review: while Review is open, automatic sync with disk is paused and pop-up notices go to the status line instead. Review also stays in front of the main window.


## Review: no-move option, finding rejects (build 2026-11-03 c)

- **Don't move files (only change tags)** in the *File it* box: the track stays where it is, and Enter in a tag box keeps it straight away.
- Rejected tracks go to a *_Rejected* folder next to your music folder. The Review window shows the exact path, an **Open** button opens it, and the status line names it after each reject.


## Review window size (build 2026-11-03 d)

The Review window now re-checks its height after its contents settle and grows so every control is visible, as far as the screen allows.


## Pet house, Setup, font, license (build 2026-11-18 a)

- **The house is now on the pet page.** There is no House tab any more. Every creature has its own room in a little 8-bit house (more floors and a staircase as the family grows), sleeps in its bed, eats and drinks at its bowls, and now and then walks to another room to visit, play or nap together. Click a creature to say hi, a bowl to feed it, or a room's floor to call the nearest creature over.
- **Setup is simpler:** no text beside the buttons (hover for what each one does), and **Appearance** is a drop-down for the colours, plus a **Font** drop-down: *Default* or *Silkscreen* (a pixel font, capital letters only). If your computer will not load it, the normal font stays and you are told how to install it from the `fonts` folder.
- The app's name now shows at the right of the status line.
- **License:** crate is free software under the GPL-3.0-or-later (`LICENSE`). See `THIRD_PARTY_NOTICES.md` for the libraries, programs, font and services it uses.

## Renamed to crate (build 2026-11-18 b)

The app is now simply called **crate** (no period, so it is safe in file names). The window title, About box, status line, logo and build scripts all use it. Your data folder moves from `CRATE CUBE` to `crate` the first time the new packaged app starts, so nothing is lost.

## Files renamed (build 2026-11-18 c)

`djlib.py` is now `crate.py` and `djlib_gui.py` is `crate_gui.py`. Run from source with `python crate_gui.py`. The environment variable that picks the data folder is now `CRATE_HOME`. The files inside your data folder (`djlib.db`, `djlib_settings.json`) keep their names, so your library and settings carry over untouched.

## Library location, window clean-up (build 2026-11-18 d)

- **Your library now lives in one place** whether you run from source or the packaged app: `~/Library/Application Support/crate` on a Mac, `%APPDATA%\crate` on Windows. A new version unpacked in a new folder therefore keeps your library. The first time it starts and finds no library there, it looks for a `djlib.db` beside the program and in the folders around it, and copies the newest one (with its settings and word lists) in.
- **Setup** is a tidy two-column window sized to its contents, so nothing is cut off; buttons fill their boxes; hover for details.
- **Pets:** the long explanation moved to an **Info** button. The house shrinks to fit a short window instead of cutting the text off.
- **Font:** Silkscreen is sized so text takes the same width as the normal font, and buttons keep their height.
- The folder list's highlight spans the whole row, and the playlist list can be resized by dragging the divider.

## Defaults and library recovery (build 2026-11-18 e)

- **Sapphire** colours and the **Silkscreen** font are now the defaults (a choice you already made is kept). Silkscreen text may be wider than the normal font; button padding shrinks by what the text gained, so buttons stay about the same size.
- **Library recovery:** if the data folder has no library or an empty one, crate copies the biggest `djlib.db` it finds beside the program, in nearby folders, or in Desktop, Documents and Downloads (keeping a `.before-adopt` copy of whatever it replaces), once.

## Build 2026-11-18 f

- Tabs are now in the order Library, Playlists, Duplicates, Charts, Pets. **Columns…** is the first button of the second row on Library, Playlists and Duplicates.
- Silkscreen is the default font again for everyone (the font setting is stored under a new name, so an earlier choice does not hide it); pick *Default* in Setup to switch. The name at the bottom right is drawn in the logo's own pixel letters.
- Pet house: the sky outside follows the computer's clock (dawn 5–8, day 8–17, dusk 17–20, night 20–5), with sun, moon, stars and clouds, and the windows show it. The creatures' words are plain white Silkscreen text with a thin dark edge, no box.
- Hover tips now cover the Playlists and Duplicates buttons and menus, and appear after 0.6 s instead of 1.5 s.

## Build 2026-11-18 g

- Setup → Font now lists your system's own font by name (San Francisco on a Mac, Segoe UI on Windows) next to Silkscreen. Every label, heading and text box follows the chosen font. If Silkscreen is wanted but fails to load at start, crate retries once the window is up and, if it still fails, says why in the status line and the error log.
- Pet names and the creatures' words are always Silkscreen. Their words use only letters Silkscreen has, plus text faces such as `:D`, `:<`, `(._.)`, `^_^`, `<3`.
- The pet house no longer has a hand cursor or hover tip. Hover tips elsewhere appear after 0.8 s.

## Build 2026-11-18 h

- **Pet house text is drawn from Silkscreen's own pixels** (`pixfont.py`), so names and the creatures' words are always Silkscreen, whatever the system does with the font. Their emoticons: `:D`, `:<`, `(._.)`, `:)`, `^_^`, `<3`, `:P`, `>_<`, `(o_o)`, `XD`, `!`, `~`.
- **Fixing tracks by hand feeds the creatures 5 times as much** as the same fix done automatically (editing tags in Library or Duplicates, Review mode, marking Clean/Explicit). Automatic fixes (Fill tags, Find genres, explicit scans, loudness) are worth exactly what they were. Hand work has its own, larger daily allowance. The meal text says how many tracks were fixed by hand.
- **Library tab:** the buttons are on top; the second row is Search, Folders, Favorites only, Missing artist/title, Low bitrate and the content filter. The track count has its own line under the table, so it is never cut off. Playlists and Duplicates start with Columns… as well.
- **★ column:** fixed width (it cannot be dragged or auto-fitted) with the ★ centred in the heading and in every row.

## Build 2026-11-18 i

- The name at the bottom right is drawn as `crate.` (with the period) in the logo's pixel letters, and the logo picture matches.
- Library tab: the content filter now sits right beside the search box. Playlists tab: the summary line has its own row, so it is never cut off.
- Listening to tracks needs `faster-whisper`. From source: `python3 -m pip install -r requirements.txt` (it is now listed there). The built app bundles it: the build scripts now include numpy and faster-whisper (not yet tested in a built app: after building, open Setup → Test transcription).

## Version 1.1 (build 2026-11-30 a)

- New logo: a pixel-art record crate in purple. It is the app icon on Mac and Windows, the window icon and the picture in About.
- The builds use the logo files in the repository as they are (`app.icns`, `app.ico`, `app.png`, `logo.png`) instead of redrawing them.

## Version 1.2 (build 2026-11-30 b)

- Brighter logo colours, so the icon is easier to see in the Dock and taskbar.

## Version 1.2.1 (build 2026-11-30 c)

- Mac icon is now a rounded square, the shape macOS expects, so it lines up with other apps in the Dock. Windows icon unchanged.

## Version 1.3 (build 2026-12-02 a)

**Calmer layout**


- The top bar has just **Scan folder…** and **Tools ▾**. Tools holds every job: Review, Find duplicates, Fill tags, Find missing info, genres and artwork, Check explicit content, Content to titles, Measure loudness, Frequency range, Sync with disk and Empty folders. The jobs that work on tracks are also in the right-click menu.
- **Setup** is a square gear button (top right); **about** is an underlined link at the bottom right. On a Mac, crate ▸ About is in the menu bar and ⌘, opens Setup.
- **Cancel** appears in the status line only while a job can be stopped.
- Library tab: one row with the search box and **Filter ▾** (content, favorites only, missing artist/title, low bitrate, clear filters, show the folder list). The button says how many filters are on, e.g. **Filter (2) ▾**.
- The **Columns…** buttons are gone. Right-click a column heading to choose columns.
- Playlists tab: one row, **Add playlist ▾** (import CSV, link, Spotify, paste, new empty), **Match again** and **Export ▾** (M3U8, copy files, songs I need as CSV). Comparing a song is on its right-click menu.
- **Edit tags** folds away under a one-line header (it shows how many tracks are selected). Click it to open or close; the app remembers which.

**Nothing extra to install**

- crate now reads and plays audio with the ffmpeg libraries built into the app (PyAV), so nobody has to install ffmpeg.
- Playback runs inside the app: pausing and jumping around in a track is instant instead of restarting a player program.
- Loudness, frequency range and the transcription check give exactly the same results as before (checked on MP3, FLAC,
  M4A, OGG and WAV files), so measurements you already have stay valid.
- **about** shows the audio reader's version and which speakers are used. An installed ffmpeg is still used as a
  fallback if the built-in reader cannot open a file.
- **fpcalc** (for AcoustID) is now built into the downloaded app as well, so the only setup left for AcoustID is the free key.
- The **Whisper speech model** (base size) is built into the downloaded app, so the transcription check works offline from the first use. Larger sizes chosen in Setup are still downloaded once.
- **Windows download is now an installer** (`crate-windows-setup.exe`): Start menu entry, uninstaller in Settings → Apps, no administrator prompt, and quick to open (the old one-file .exe unpacked itself at every start).
