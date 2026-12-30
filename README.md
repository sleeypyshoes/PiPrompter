# PiPrompter

A teleprompter that listens to you and follows your script, by GORILLAGEAR. It runs on a Raspberry Pi, Windows or a Mac.
The program and its commands are still called `autocue`.

**Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting**, a free, open-source teleprompter under the MIT
licence (see [LICENSE](LICENSE)). Recognising speech on your own computer and matching it to the script word by word is Ed's
work, and it is still at the heart of PiPrompter. Thank you, Ed.

Most of what follows is the original autocue's own guide.

## What autocue is

A low-latency teleprompter/autocue with local speech recognition. Paste your
script (with Markdown support), and the display scrolls automatically as you
speak—including detecting when you backtrack to restart a sentence.

## Note on AI-written code (Ed Nutting's, from autocue)

The code was written with help from Claude, with me prompting it for
improvements. While the implementation uses only local AI (speech recognition)
to do transcription, AI-generated code comes with other risks. I make no
promises about this code being production-worthy or safe. This is really just a
hobby project to support my own work on YouTube.

Use at your own risk / judgement.

Contributions are welcome. Contributions written by AI will be subject to equal
scrutiny.

(After Claude had a first go at this autocue program, I ended up heavily
rewriting the core tracking algorithms because it had become so messy and wasn't
reliable, and Claude simply couldn't reason about this complex tracking task.)

## Demo Videos

See Autocue in action with these video demonstrations:

**Sample Script** - A recording showing the autocue tracking while reading the "Sample Script", with Picture-in-Picture video and audio:

[![Sample Script Demo](https://img.youtube.com/vi/juMx3NvDu8s/0.jpg)](https://youtu.be/juMx3NvDu8s)

**Number Expansion Test Script** - A recording showing the autocue handling number expansion, with Picture-in-Picture video and audio:

[![Number Expansion Test Script Demo](https://img.youtube.com/vi/Xs6Is0MsocE/0.jpg)](https://youtu.be/Xs6Is0MsocE)

## Platforms

Primarily developed and tested on macOS (M3), but should work on Windows and
Linux with appropriate audio dependencies installed.

## Features

- **Sub-250ms latency** using Vosk or Sherpa-ONNX streaming speech recognition
- **Multiple transcription providers** - choose between Vosk (en-US, en-GB) or Sherpa-ONNX
- **Backtrack detection** - automatically rewinds when you restart a sentence
- **Markdown support** - format your script for easy reading
- **Other languages** - words in another language don't hold the prompter up. Most are spotted; `[language: Spanish]`
  marks them by hand, up to the end of the paragraph or `[language: English]`
- **Camera marks** - `[camera: Wide]` (or its number, `[camera: 2]`) before some words cuts multicam to that
  camera when you reach them, while its Auto chooses the camera; `[camera: auto]` hands back to it. Never read or counted
- **Light marks** - `[lights: Thunderstorm]` before some words brings on that look, saved in multicam's Lights, when you
  reach them; `[lights: Thunderstorm, 4 seconds]` fades it in, and `[flash]` is one burst of light that goes back to how
  it was. A mark can also say a colour or an animation: `[lights: blue]`, `[lights: warm white, 40%]`,
  `[lights: breathe, red and blue]`, or for some of the lights `[lights: purple on Desk lamp, 3 seconds]` (all of it is in
  multicam's docs/lights.md). A read that starts further up or down gets the lights of that place. When you stop the
  read, part way or at the end, the lights go back to how they were before its first mark, once the cameras have stopped. Tap a mark on the remote to try it
- **Fully local & private** - no cloud services, all processing on your device
- **Configurable display** - font size, colors, line count, etc.
- **Web-based UI** - works on any browser, easy to put on a separate monitor

## Requirements

- macOS with Apple Silicon (M1/M2/M3/M4) or Intel
- Python 3.10+
- ~40MB for the small speech model (or ~1.8GB for medium)

## Installation

**On Windows or a Mac**, download the app from the [latest release](https://github.com/sleeypyshoes/PiPrompter/releases/latest),
which says how to open it the first time. The steps below are for running it from this source.

### 1. Install PortAudio (required for microphone access)

**macOS:**

```bash
brew install portaudio
```

**Windows:**

Option A - Using pip (recommended):

```bash
pip install pyaudio
```

Option B - Using conda/anaconda:

```bash
conda install portaudio
```

**Linux (Ubuntu/Debian):**

```bash
sudo apt-get install portaudio19-dev
```

### 2. Install Autocue

```bash
# Clone or download this directory, then:
cd autocue
pip install -e .
```

### 3. Download a speech recognition model

**Using Vosk (default, recommended for most users):**

```bash
autocue --download-model
```

This downloads the Vosk "small" en-US model (~40MB). For other models:

```bash
# List all available models
autocue --list-models

# Download a specific model
autocue --download-model --model-id vosk-en-us-medium
autocue --download-model --model-id vosk-en-gb-small
```

**Using Sherpa-ONNX (optional, alternative provider):**

First, install the Sherpa-ONNX package:

```bash
pip install sherpa-onnx
```

Then download a Sherpa model:

```bash
# List available Sherpa models
autocue --list-models

# Download a specific Sherpa model
autocue --download-model --model-id sherpa-zipformer-en-20M-2023-02-17
```

## Usage

### Start Autocue

```bash
autocue
```

Then open <http://127.0.0.1:8000> in your browser.

### The first time

The first time it starts, Autocue offers **Show me how**: a practice of about two minutes, with a script of its own, that
records and changes nothing. The button stays on the front page (and in the remote, behind the three dots) for anyone new to it.
*Set up this prompter* asks its owner five questions, one of which is whether to greet people this way at every start, as
for a hire kit. The words and steps are in `src/autocue/practice.json`.

### In a window, or full screen

```bash
autocue --window        # a window of its own, which remembers its size
autocue --fullscreen    # the same window, filling the screen
```

It uses Chrome, Edge or Chromium, whichever is there. F11 or the full screen button switches between the two while it runs,
and the remote has the same button. On a Mac, F11 belongs to the Mac itself: use the button, or Ctrl+Cmd+F. `Escape` stops
the prompter, so it is not the way out of full screen. Started a second time, the open window comes back, as asked.

On a Raspberry Pi without a desktop, where the prompter is all there is on the screen, `sudo bash tools/pi-screen/screen.sh
windows` adds windows: the prompter still opens full screen, "Exit full screen" makes it a window, and tapping or clicking
beside it offers the Remote and Multicam. `sudo bash tools/pi-screen/screen.sh plain` puts it back.

### Workflow

1. **Paste your script** in the editor (left panel)
2. **Adjust settings** in the right panel (font size, colors, etc.)
3. **Click "Start Prompter"** to begin
4. **Speak** - the display tracks your position automatically
5. **Make a mistake?** Just restart your sentence - the prompter will detect the
   backtrack

### The remote

`/remote` is for whoever runs the shoot. The script has most of the page, with the live cameras beside it on a computer; the
Cameras button hides them. Drag the line between the two to make either larger. Live switching and
each camera's settings are in reach there, and the microphone's level is always at the top. **Listen** beside it plays the microphone in the headphones of the device in front of you, before, during and between reads, and changes nothing in the recording. Headphones only: through a loudspeaker the microphone would hear itself. "Waiting for a mic" there means no voice has been heard since it was plugged in: an adapter
with no microphone in it, perhaps. A− and A+ size the script on this page only:
the prompter's own text size is behind the three dots. The button with the script's name opens the list: projects with their parts, a green tick on each part
that is recorded, and scripts with no project. Record on a part puts its script up, and nothing records until Start. With no
script open, the page asks what you are recording, also without a project. The three dots hold the settings.

### Choosing a Transcription Provider

Autocue supports two transcription providers:

#### Vosk (Default)

- Easy to install (no additional dependencies)
- Supports en-US and en-GB models
- Good accuracy with low latency
- Models: small (~40MB), medium (~1.8GB), large (~2.3GB)

#### Sherpa-ONNX (Alternative)

- Requires `pip install sherpa-onnx`
- Supports multiple English models
- Optimized for streaming recognition
- Models: 20M (~30MB), standard (~70MB), LSTM (~50MB)

#### Selecting via UI

1. Open <http://127.0.0.1:8000>
2. In the settings panel, find "Transcription"
3. Choose your provider and model
4. Click "Save as Default"
5. Restart the prompter to use the new model

#### Selecting via CLI

```bash
# Use Vosk with en-GB
autocue --provider vosk --model-id vosk-en-gb-small

# Use Sherpa-ONNX
autocue --provider sherpa --model-id sherpa-zipformer-en-2023-06-26
```

#### Saving configuration

```bash
# Save your preferred provider/model
autocue --provider vosk --model-id vosk-en-us-medium --save-config
```

Settings are saved to `.autocue.yaml` in your current directory.

### Keyboard Shortcuts (in prompter mode)

| Key      | Action                   |
|----------|--------------------------|
| `Escape` | Exit prompter mode       |
| `Space`  | Pause/resume tracking    |
| `R`      | Reset to start of script (starts a new take) |
| `T` / `PageDown` | New take from here (or from the next sentence if one just ended) |
| `B` / `PageUp` / `Backspace` | Redo: back to the start of the sentence as a new take. Press again within 2 s to go back one more sentence |
| `G` / `N` | Mark the current take good / no good (press again to clear) |
| `↑` / `↓` | Previous / next sentence (no new take) |
| `L`      | Show the takes list (click ✓ / ✗ to rate any take) |

Presentation clickers usually send `PageUp`/`PageDown`, so a clicker in the
presenter's hand gives "redo that line" and "next take" with no other setup.

### On the prompter's own screen

A Raspberry Pi whose one screen is the prompter's opens on Studio's Home: the next part to record, **Projects**, **Mic and
cameras** and **Last recording**, all with the controller. **Record** on a part opens the script, **Start** records it, and
afterwards it offers the next part. *Flip this screen for the glass*, under **Mic and cameras**, or holding ☰ on the controller, flips the whole screen for the glass,
the menus with the script, from any page. Computers, phones and tablets have the ready screen instead.

### Game controller

Xbox, PlayStation and most Bluetooth controllers work in Chrome or Edge. Press
any button once with the prompter page focused so the browser picks it up.

| Button | Action |
|--------|--------|
| A / B | Mark take good / no good |
| X | Redo sentence (new take) |
| Y | New take |
| LB / RB, D-pad ↑ / ↓ | Previous / next sentence |
| RT / LT | Scroll forward / back by hand, faster the harder you press (overrides voice tracking while held) |
| Menu | Pause / resume |
| View | Takes list |

### Voice control

With your hands full, or standing in front of the camera, say "Hey Studio" and then a command. It is off until you turn
it on in the remote: Settings, Voice, Voice control.

| Say "Hey Studio" and | What happens |
|---|---|
| "start" or "stop" | Starts or stops the read, and the cameras with it |
| "fresh take" | Back to the top of the script, recording |
| "take that again" | Back to the start of the line, or of the one just read |
| "pause", "carry on" | Holds the script where it is, and goes on |
| "freestyle" | Records without a script |
| "new project", "open a project", "open a script" | Asks for the name on the screen: say it |

Say it all in one go, after a short pause. Each command is listened to twice, and one that sounds like the script is left
alone. What it did shows on the prompter with the words it heard and an Undo, and the last ones are listed in Settings. The
script follows your voice whether this is on or off. It works on the machine itself, with no internet and no AI, and needs the Vosk
speech model. Nothing said can delete or upload anything. Other programs on the machine can send the same commands to
`POST /control`, such as `{"do": "top"}`.

`POST /sound/stop` stops anything being played back, on every screen.

They can also ask how things are, which is how GORILLAGEAR Studio's connector works (`src/autocue/assist.py`): `GET /assist` for
what is on the screen and whether the sound is being recorded, `GET /assist/sound` for the microphone and its level, `GET
/assist/look` for the text, and `GET /assist/recording/{id}?words=1&sound=1` for what a read is like, line by line: what to read
again, and the words said beside the script. `POST /assist/do` clears the prompter, starts the retakes, and edits or deletes a
script, always keeping the one that was. `put_script` puts one in another project, by its id here or in Studio, and
`copy_script` makes another of it.

### Listening to finished recordings

AnySync and GORILLAGEAR Studio ask PiPrompter what is said in a film or sound file (`python -m autocue.hear FILE [ENGINE]`).
There are three engines, all English only: `quick` (Vosk, comes with it), `accurate` (NVIDIA Parakeet, on this computer after
one 460 MB download) and `online` (AssemblyAI, with your key: it uploads the sound and they charge for it, so it is never used
unless it is named). `--engines` lists them and `--get accurate` downloads that one. From source, `accurate` needs
`pip install -e ".[hear]"`.

### Changing settings while prompting

Press `S` (or the ⚙ button) in the prompter to open settings over it.
Changes apply immediately, with no restart:

- **Audio input and channel** switch on the spot (pick a single input of a
  multi-channel interface, or mix all)
- **Transcription model** loads in the background; the current one keeps
  working until the new one is ready, and stays if loading fails
- **Script words only** (on by default) limits the recogniser to the words in
  the script, which makes tracking faster and more accurate. Turn it off if
  lots of ad-libbing confuses it.

The status pill shows the speech-to-screen delay (e.g. `On Air · 240 ms`).

### Live script editing

Open `http://<address>:8000/edit` on a phone, tablet or laptop. Edits save
automatically after a short pause and appear on the prompter straight away.
The presenter keeps their place: the word they are on stays on the eye-line
even when text is added or removed before it. The editor shows the sentence
being read, and **Find** selects it in the text. Edits during a take are
noted in the take log.

### Take logging

Each time you start prompting, a new take log is written to `./takes/` as
`takes_<date>_<time>.csv` (rewritten after every change, so nothing is lost if
the app closes). Each row is one take:

| Column | Meaning |
|--------|---------|
| Take | Take number |
| Rating | GOOD, NG or blank |
| Start TC / End TC | Time-of-day timecode (default 25 fps). Match against a camera or recorder running time-of-day TC |
| Duration | Length of the take |
| Script covered | From where the take started to the furthest point reached |
| Note | e.g. `redo from: …`, `stopped for redo`, `from the top` |
| Heard | What the speech recogniser heard during the take |

Options: `--takes-dir PATH` and `--tc-fps 25|30|…` (also `takes_dir` and
`tc_fps` in the config file).

### Command Line Options

```text
autocue --help

Transcription Options:
  --provider {vosk,sherpa}
                        Transcription provider (default: vosk)
  --model-id MODEL_ID   Model identifier (e.g., 'vosk-en-us-small',
                        'sherpa-zipformer-en-2023-06-26')
  --model-path PATH     Path to custom model directory (optional)
  --list-models         List all available transcription models
  --download-model      Download the specified model

Server Options:
  --host HOST           Web server host (default: 127.0.0.1)
  --port, -p PORT       Web server port (default: 8000)

Audio Options:
  --device, -d INDEX    Audio input device index
  --channel, -c N       Listen to one input channel, 1-based (default: mix all)
  --list-devices        List available audio input devices
  --chunk-ms MS         Audio chunk size in milliseconds (default: 100)

Configuration:
  --save-config         Save current CLI options to config file
  --save-transcript     Save a transcript of recognized speech

Legacy (Deprecated):
  --model, -m {small,medium,large}
                        [DEPRECATED] Use --model-id instead
```

### Select a specific microphone

```bash
# List available microphones
autocue --list-devices

# Use a specific device (e.g., device 2)
autocue --device 2

# Listen only to input 2 of a multi-channel interface (e.g. a lav on input 2)
autocue --device 2 --channel 2
```

Interfaces that only open in stereo, at 44.1/48 kHz, or in float format are
handled automatically: the input is converted to 16 kHz mono with an
anti-aliasing filter. If transcription falls behind (for example on a busy
Raspberry Pi), the oldest audio is dropped so the prompter never lags further
and further behind the speaker. A warning is logged when that happens.

### Access from another device on your network

```bash
autocue --host 0.0.0.0
```

Then access via your Mac's IP address from another device.

## Display Configuration

The settings panel lets you configure:

| Setting       | Description                                     |
|---------------|------------------------------------------------|
| **Font Size** | Text size in pixels (24-120)                   |
| **Font** | Choose from several readable fonts |
| **Line Height** | Spacing between lines |
| **Past Lines** | Lines of already-spoken text to show (default: 1) |
| **Future Lines** | Lines of upcoming text to show (default: 8) |
| **Colors** | Highlight, text, dim, and background colors |
| **Mirror Horizontal / Vertical** | Flip the prompter for beam-splitter glass |
| **Eye-line** | Where the current line sits, as % of screen height from the top (default: 35) |
| **Show Eye-line** | Show or hide the reading-line marker |

## Your settings on your other machine

With [GORILLAGEAR Studio](https://github.com/sleeypyshoes/gorillagear-studio) on two linked machines, a setting changed on one is on
the other a few seconds later, or once a read there has ended. The latest change counts, and there is nothing to press. This is for
the font, line height, lines shown, colours, how the script follows you and at what speed, the sound cleaning, pauses in the edit and
the bits of a recording. Text size, mirroring and margins stay with each screen, and so do sound devices and levels, folders, PINs and
keys. `src/autocue/carried.py` has the list.

## How It Works

1. **Audio Capture**: Your Mac's microphone captures audio in 100ms chunks
2. **Streaming Transcription**: Vosk processes audio in real-time, providing
   partial results as you speak (not waiting for complete sentences)
3. **Fuzzy Matching**: The tracker uses `rapidfuzz` to match transcribed text to
   your script, tolerating minor recognition errors
4. **Backtrack Detection**: If the matched position jumps backwards
   significantly, it's detected as a backtrack (you restarted a sentence)
5. **Web UI**: Updates are pushed via WebSocket to provide smooth, real-time
   scrolling

## Troubleshooting

### "Model not found" error

Run `autocue --download-model` to download the speech model.

### High latency

- Try the "small" model instead of "medium": `autocue --model small`
- Reduce chunk size: `autocue --chunk-ms 75`
- Close other applications using the microphone

### Poor recognition accuracy

- Try the "medium" model: `autocue --download-model --model medium`
- Ensure your microphone is positioned correctly
- Reduce background noise

### Microphone not detected

```bash
# List devices and check your microphone is present
autocue --list-devices

# Grant microphone permission to Terminal/your terminal app in System Preferences
```

### WebSocket connection issues

- Check that port 8000 is not in use by another application
- Try a different port: `autocue --port 8766`

## Model Comparison

### Vosk Models

| Model ID          | Language | Size   | Accuracy | Latency | Recommended For      |
|-------------------|----------|--------|----------|---------|----------------------|
| vosk-en-us-small  | en-US    | ~40MB  | Good     | Fastest | Most use cases       |
| vosk-en-us-medium | en-US    | ~1.8GB | Better   | Fast    | Noisy environments   |
| vosk-en-us-large  | en-US    | ~2.3GB | Best     | Slower  | Maximum accuracy     |
| vosk-en-gb-small  | en-GB    | ~40MB  | Good     | Fastest | British English      |

### Sherpa-ONNX Models

| Model ID                              | Size   | Type      | Description           |
|---------------------------------------|--------|-----------|-----------------------|
| sherpa-zipformer-en-20M-2023-02-17    | ~30MB  | Zipformer | Small, fast model     |
| sherpa-zipformer-en-2023-02-21        | ~70MB  | Zipformer | Standard model        |
| sherpa-zipformer-en-2023-06-21        | ~70MB  | Zipformer | Updated standard      |
| sherpa-zipformer-en-2023-06-26        | ~70MB  | Zipformer | Latest standard       |
| sherpa-lstm-en-2023-02-17             | ~50MB  | LSTM      | Alternative approach  |

**Note**: All models run entirely locally. No internet connection required after download.

## The look

The colours, fonts and wordmark come from the shared GorillaGear theme: the `gg-` files in `src/autocue/static/gg`. They are copies, so
don't edit them here (a test checks). The pages use the theme's names, never a typed-in colour. Two things are not the theme's: the script on
the glass, whose font, size and colours are the presenter's own, and the plain black round camera pictures.

The Inter and Jost fonts are under the SIL Open Font Licence (`gg-LICENSE-Inter.txt` and `gg-LICENSE-Jost.txt` beside them), and so are the
reading fonts (`src/autocue/static/fonts/LICENCE.txt`). The GorillaGear name and wordmark are **not** covered by this project's MIT licence or
by the font licences: if you fork this, replace them with your own.
