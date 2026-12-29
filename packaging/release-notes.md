## What's new in 0.45.0

**One set-up on every device.** From the next GORILLAGEAR Studio, connecting another device copies what you chose under After filming to it, and signs it in to your Google Drive, AssemblyAI, Auphonic and Claude, with one **Allow**. The keys go straight from one device to the other on your own network, and you can leave your accounts out.

**A recording says whether all of it is in your Google Drive**, in its list of jobs.

Tried with automatic tests, and between two set-ups on one computer with made-up accounts. Not tried yet between two real devices or with a real Google sign-in.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.45.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.45.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.45.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
