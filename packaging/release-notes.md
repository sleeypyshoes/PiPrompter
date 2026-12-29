## What's new in 0.43.0

**It knows the new project folders in Studio.** A new project in GORILLAGEAR Studio 0.30.0 has a folder for each editor at the top: Premiere, DaVinci Resolve and Final Cut Pro. PiPrompter no longer takes one of those for a part of the project.

**"Open in Premiere" opens the right project.** In a recording made for a part, it opens that part's cut from the project's own Premiere folder. A recording that has a Premiere project inside it still opens that one first.

**Parts can sit in a Recordings folder.** If you tidy a project's parts into a folder called Recordings, they are still found, and new recordings still go to the right part.

Tried with automatic tests. Not tried yet with a real project in Premiere, or on a real Raspberry Pi.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.43.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.43.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.43.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
