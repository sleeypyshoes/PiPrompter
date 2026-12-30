## What's new in 0.51.0

**What you said in your own words stays.** If you tell a line in your own words, what you said now stays in the edit and the subtitles, and the line is still listed to read again. It used to be taken for a false start and left out. The ends of sentences are no longer cut off between two lines.

**Recordings you already have don't change by themselves.** To put them right, have each recording's takes fitted to what was heard, then make its edit again. Fitting can be undone, and edits already made stay as they are.

**On Windows with two screens, a prompter window that is already open can be sent to the screen you ask for**, full screen or not. Not yet tried between two real screens.

**On a Raspberry Pi: choose what each network device does.** A Network page picks which adapter is the hotspot and which has the internet. A change goes back by itself after two minutes unless you press Keep it. This has never been run on a real Pi, and it also changes how the Pi joins Wi-Fi by itself, so be beside the Pi, with a screen, the first time. It does nothing on Windows or a Mac.

Tried with automatic tests, not yet with a live read or real microphones.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.51.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.51.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.51.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
