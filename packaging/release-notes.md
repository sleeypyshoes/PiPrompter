## What's new in 0.31.0

**Your script can call a camera**
- Put `[camera: Wide]` before some words, with the camera's name in Multicam, or its number: `[camera: 2]`. When you get to those words, Multicam cuts to that camera, then goes on choosing by itself. `[camera: auto]` hands back to it sooner.
- It works when Multicam is choosing the camera (Live, then Auto), by voice and at a steady speed. A camera somebody chooses by hand still wins.
- The mark is a small label in the script. It is never read out, counted or marked as a missed word.
- When you edit a script on the remote there is a list of your cameras to put one in, and it tells you when a script names a camera that isn't there.
- This needs Multicam 0.32.0 or newer.

**A whole project can be fetched from another machine**
- Studio's Fetch button brings it over, with its scripts and its edit. This needs the next Studio, 0.20.0. Tried with stand-in machines only.

The camera marks were tried with the real Multicam, pretend cameras and a made-up read on Linux. Not tried yet with real cameras, a real voice, or on a Raspberry Pi. Try it before you use it on a show.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.31.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.31.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.31.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
