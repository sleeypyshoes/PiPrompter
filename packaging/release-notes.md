## What's new in 0.24.0

**Choose what listens to finished recordings**
- For subtitles in AnySync 0.18, and for editing by what was said in GORILLAGEAR Studio, there are now three engines. They hear English only.
- **Quick** comes with PiPrompter. It writes no full stops and gets a good few words wrong.
- **Accurate** is new. It is free and works on your own computer, with capitals and punctuation and far fewer mistakes. It is one 460 MB download, made only when you pick it in AnySync, and wants about 1.5 GB of free memory.
- **Online** is AssemblyAI, with the key you've set in PiPrompter. It uploads the sound and they charge for it, so it is only used when you pick it. PiPrompter asks them to delete the recording afterwards.

**Fixed**
- **On Windows and Mac**, the menus no longer offer what only a Raspberry Pi can do, such as Send to computer, the card reader and shutting down the Pi. Send to computer comes back if another computer asks for a session.
- **Sound page:** the line under Hear yourself should no longer be cut off on Windows. It hasn't been seen on a real Windows PC yet.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.24.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.24.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.24.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
