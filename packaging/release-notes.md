## What's new in 0.39.0

**Accurate words**
- Correcting a take keeps its accurate words, with their times. Takes you corrected before are mended when you open the recording.
- With nothing online, a freestyle can get its accurate words on this computer: download the engine once in Settings, Transcripts.
- Save names and product words, so that they are spelt your way.
- The subtitles of each clip leave out um and uh.

**Freestyles**
- A freestyle is no longer marked wrong for having no script, or for saying something twice, and a sentence with a pause in it stays whole.
- When you say you are finished near the end, the review offers to leave the end out. You can leave out any other line too, and put it back.
- S on the remote ends a freestyle, and so does Esc at the camera.

**Interviews by link, through Studio**
- One call is one recording, with your name for it and its own folder, however many times you press Record. It needs the next Studio.

**Webcams, through Studio**
- What Multicam records with a webcam or USB camera goes into the right session by itself, moved and not copied. Films of no session stay where they are. It needs Multicam 0.40.0. (It was in 0.38.0 already.)

Tried with automatic tests. Not tried yet with a real recording, a real call, a real webcam, or the real accurate engine.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.39.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.39.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.39.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
