## What's new in 0.42.0

**A mark in your script can set a colour or an animation**, such as `[lights: blue, 40%]` or `[lights: breathe, red and blue on Shelf strip, 3 seconds]`. Before, it could only use a look you had saved. The remote's **Lights** list offers them, and says why if one can't be done. It needs Multicam 0.42.0.

**The low battery message says whose battery it is.** It names the Raspberry Pi, so it can't be taken for the battery of the laptop or phone you're holding.

**For the next Studio:** when Claude, or another AI, puts a script on the prompter, it comes up on the screens and is checked to be showing before a read starts.

Tried with automatic tests and a made-up LED strip. Not tried yet on real lights or a real Raspberry Pi.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.42.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.42.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.42.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
